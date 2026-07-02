"""Filesystem traversal: lazily yields candidate files.

Traversal is parallelised across a small pool of directory-scanning threads so
the per-directory latency of network / UNC drives overlaps (``os.scandir`` and
``stat`` release the GIL, so threads give a real speed-up on high-latency
shares). The public entry point stays a lazy generator; pass ``scan_workers=1``
for a deterministic single-threaded walk.

The walk is resilient to permission errors, vanished files, and symlink loops on
large or network drives.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .config import (
    DEFAULT_MAX_SIZE_BYTES,
    DEFAULT_SCAN_WORKERS,
    LOGGER_NAME,
    SKIP_DIRS,
    SKIP_FILE_PREFIXES,
    SLOW_IO_WARN_SECONDS,
)
from .models import FileEntry
from .paths import extended_path

logger = logging.getLogger(LOGGER_NAME)

#: Sentinels for the parallel walker's queues.
_DONE = object()
_SHUTDOWN = object()


def iter_files(
    root: Path,
    *,
    skip_dirs: frozenset[str] = SKIP_DIRS,
    max_size_bytes: int = DEFAULT_MAX_SIZE_BYTES,
    extensions: frozenset[str] | None = None,
    scan_workers: int = DEFAULT_SCAN_WORKERS,
) -> Iterator[FileEntry]:
    """Yield a :class:`~drive_search.models.FileEntry` for each candidate file.

    - Skips directory names in ``skip_dirs`` (case-insensitive).
    - Skips symlinked / reparse-point directories to avoid loops.
    - Skips files larger than ``max_size_bytes``.
    - If ``extensions`` is given, only yields files whose lower-cased suffix is
      in it; otherwise yields every file.

    Size and mtime are captured from the directory entry (no extra ``stat``), and
    traversal uses Windows extended-length paths so deep trees beyond the 260-char
    limit on network drives are handled.

    With ``scan_workers > 1`` (the default) directories are scanned concurrently
    to overlap network latency, so results arrive in an arbitrary order. With
    ``scan_workers <= 1`` the walk is a deterministic depth-first traversal.
    """
    skip_lower = {name.casefold() for name in skip_dirs}
    if scan_workers <= 1:
        yield from _walk_serial(root, skip_lower, max_size_bytes, extensions)
    else:
        yield from _walk_parallel(
            root, skip_lower, max_size_bytes, extensions, scan_workers
        )


def _scan_dir(
    current: Path,
    skip_lower: set[str],
    max_size_bytes: int,
    extensions: frozenset[str] | None,
) -> tuple[list[Path], list[FileEntry]]:
    """Scan one directory; return (sub-directories, file entries). Never raises.

    A directory listing or an individual file ``stat`` slower than
    :data:`~drive_search.config.SLOW_IO_WARN_SECONDS` is logged at WARNING with
    its path, so the log pinpoints the network locations that stall a scan.
    """
    subdirs: list[Path] = []
    files: list[FileEntry] = []
    entry_count = 0
    start = time.monotonic()
    try:
        with os.scandir(extended_path(current)) as entries:
            for entry in entries:
                entry_count += 1
                child = current / entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name.casefold() not in skip_lower:
                            subdirs.append(child)
                    elif entry.is_file(follow_symlinks=False):
                        if entry.name.startswith(SKIP_FILE_PREFIXES):
                            continue  # Office owner/lock file (~$...), not a doc
                        if extensions is not None and not _accepted(
                            entry.name, extensions
                        ):
                            continue
                        stat_start = time.monotonic()
                        try:
                            stat = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            logger.debug("Cannot stat %s: %s", child, exc)
                            continue
                        stat_elapsed = time.monotonic() - stat_start
                        if stat_elapsed >= SLOW_IO_WARN_SECONDS:
                            logger.warning(
                                "Slow file stat (%.1fs): %s", stat_elapsed, child
                            )
                        if stat.st_size > max_size_bytes:
                            continue
                        files.append(
                            FileEntry(
                                path=child,
                                size_bytes=stat.st_size,
                                mtime=stat.st_mtime,
                            )
                        )
                except OSError as exc:
                    logger.debug("Skipping entry %s: %s", child, exc)
    except OSError as exc:
        # PermissionError, FileNotFoundError, NotADirectoryError, etc.
        logger.debug("Cannot scan %s: %s", current, exc)
    elapsed = time.monotonic() - start
    if elapsed >= SLOW_IO_WARN_SECONDS:
        logger.warning(
            "Slow directory listing (%.1fs, %d entries): %s",
            elapsed,
            entry_count,
            current,
        )
    return subdirs, files


def _walk_serial(
    root: Path,
    skip_lower: set[str],
    max_size_bytes: int,
    extensions: frozenset[str] | None,
) -> Iterator[FileEntry]:
    """Deterministic depth-first walk (used when ``scan_workers <= 1``)."""
    stack: list[Path] = [root]
    while stack:
        subdirs, files = _scan_dir(stack.pop(), skip_lower, max_size_bytes, extensions)
        stack.extend(subdirs)
        yield from files


def _walk_parallel(
    root: Path,
    skip_lower: set[str],
    max_size_bytes: int,
    extensions: frozenset[str] | None,
    scan_workers: int,
) -> Iterator[FileEntry]:
    """Concurrent walk: a pool of threads scans directories to overlap latency.

    Each directory is one unit of work. A worker scans it, streams its files to a
    bounded output queue (back-pressure), and enqueues its sub-directories. An
    ``outstanding`` counter tracks directories not yet finished; when it reaches
    zero the walk is complete. The generator's ``finally`` tears the pool down
    cleanly even if the caller abandons iteration early (e.g. on cancel).
    """
    dir_queue: queue.Queue = queue.Queue()
    out_queue: queue.Queue = queue.Queue(maxsize=max(2000, scan_workers * 256))
    stop = threading.Event()
    lock = threading.Lock()
    outstanding = [1]  # directories enqueued but not yet fully processed

    def put_output(item: object) -> None:
        while not stop.is_set():
            try:
                out_queue.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def worker() -> None:
        while True:
            current = dir_queue.get()
            if current is _SHUTDOWN:
                return
            try:
                if stop.is_set():
                    continue
                subdirs, files = _scan_dir(
                    current, skip_lower, max_size_bytes, extensions
                )
                for entry in files:
                    if stop.is_set():
                        break
                    put_output(entry)
                if subdirs and not stop.is_set():
                    with lock:
                        outstanding[0] += len(subdirs)
                    for sub in subdirs:
                        dir_queue.put(sub)
            finally:
                with lock:
                    outstanding[0] -= 1
                    finished = outstanding[0] == 0
                if finished:
                    put_output(_DONE)

    threads = [
        threading.Thread(target=worker, name=f"scan-{i}", daemon=True)
        for i in range(scan_workers)
    ]
    for thread in threads:
        thread.start()
    dir_queue.put(root)

    try:
        while True:
            item = out_queue.get()
            if item is _DONE:
                break
            yield item
    finally:
        stop.set()
        for _ in range(scan_workers):
            dir_queue.put(_SHUTDOWN)
        try:
            while True:
                out_queue.get_nowait()
        except queue.Empty:
            pass
        for thread in threads:
            thread.join(timeout=1.0)


def _suffix(name: str) -> str:
    """Lower-cased file suffix including the dot, or '' if none."""
    dot = name.rfind(".")
    return name[dot:].casefold() if dot > 0 else ""


def _accepted(name: str, extensions: frozenset[str]) -> bool:
    """Whether ``name`` matches one of the wanted ``extensions``.

    Beyond a plain suffix match, this also accepts Creo/Pro-E version-numbered
    files such as ``bracket.prt.3`` or ``housing.asm.12`` whose real type is the
    suffix *before* the trailing numeric version (``.prt`` / ``.asm``). This lets
    a file-type filter capture (or exclude) the thousands of numbered CAD files
    on an engineering drive by their base type.
    """
    suffix = _suffix(name)
    if suffix in extensions:
        return True
    if len(suffix) > 1 and suffix[1:].isdigit():
        base = _suffix(name[: name.rfind(".")])
        if base in extensions:
            return True
    return False
