"""Search orchestration: scan -> match (filename inline, content threaded) -> rank."""
from __future__ import annotations

import logging
import multiprocessing.process
import ntpath
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from .config import (
    DEFAULT_MAX_CONTENT_BYTES,
    DEFAULT_MAX_SIZE_BYTES,
    DEFAULT_SCAN_WORKERS,
    DEFAULT_WORKERS,
    LOCAL_SCAN_WORKERS,
    LOGGER_NAME,
    MatchStrictness,
)
from .index import ContentIndex
from .matchers import FilenameMatcher, matcher_for
from .matchers.base import Segment
from .models import FileEntry, Match, SearchProgress, SearchQuery
from .paths import extended_path
from .ranker import rank_multi
from .scanner import iter_files

logger = logging.getLogger(LOGGER_NAME)

#: Called with a :class:`~drive_search.models.SearchProgress` as the search runs.
ProgressCallback = Callable[[SearchProgress], None]
#: Polled once per file; return ``True`` to stop the search early.
CancelCallback = Callable[[], bool]
#: Called with newly found matches (unranked) as they are discovered.
MatchCallback = Callable[[list[Match]], None]

#: Progress is emitted at most this often (seconds / files); phase starts and finals always pass.
_PROGRESS_INTERVAL_S = 0.05
_PROGRESS_EVERY_N = 256
#: Content futures allowed in flight per pool worker before the scan waits for one.
_INFLIGHT_PER_WORKER = 4
#: How often a blocked wait on content reads re-checks ``should_cancel``.
_CANCEL_POLL_S = 0.1


class _ProgressThrottle:
    """Rate-limits :class:`SearchProgress` events."""

    def __init__(self, callback: ProgressCallback | None) -> None:
        self._callback = callback
        self._phase: str | None = None
        self._time = 0.0
        self._count = 0

    def report(
        self,
        phase: str,
        processed: int,
        total: int | None,
        current: str | None = None,
        *,
        force: bool = False,
    ) -> None:
        if self._callback is None:
            return
        now = time.monotonic()
        due = (
            force
            or phase != self._phase
            or processed - self._count >= _PROGRESS_EVERY_N
            or now - self._time >= _PROGRESS_INTERVAL_S
        )
        if not due:
            return
        self._phase, self._time, self._count = phase, now, processed
        self._callback(SearchProgress(phase, processed, total, current))


def _dedupe_roots(roots: Sequence[Path]) -> list[Path]:
    """Drop roots equal to or inside another root, keeping first-occurrence order."""
    keyed: dict[str, Path] = {}
    for root in roots:
        keyed.setdefault(os.path.normcase(os.path.abspath(root)), root)
    prefixes = {key: os.path.join(key, "") for key in keyed}
    return [
        root
        for key, root in keyed.items()
        if not any(other != key and key.startswith(prefixes[other]) for other in keyed)
    ]


def _fold(
    future: Future[list[Match]],
    path: Path,
    matches: list[Match],
    stream_match: MatchCallback,
) -> None:
    """Fold one finished content read into ``matches``; a failed read is logged and skipped."""
    try:
        found = future.result()
    except Exception as exc:  # noqa: BLE001 - matchers already guard; stay safe
        logger.warning("Content match failed for %s: %s", path, exc)
        return
    matches.extend(found)
    stream_match(found)


def _await_done(
    pending: dict[Future[list[Match]], Path], should_cancel: CancelCallback | None
) -> set[Future[list[Match]]] | None:
    """Block until at least one read finishes; ``None`` if cancelled meanwhile."""
    if not pending:  # wait() on an empty set returns at once; don't spin on it
        return set()
    while True:
        if should_cancel is not None and should_cancel():
            return None
        done, _ = wait(pending, timeout=_CANCEL_POLL_S, return_when=FIRST_COMPLETED)
        if done:
            return done


def _terminate_workers(workers: list[multiprocessing.process.BaseProcess]) -> None:
    """Kill pool worker processes still parsing after a cancel or error."""
    for worker in workers:
        try:
            worker.terminate()
        except (OSError, ValueError, AttributeError) as exc:
            logger.debug("Could not terminate parse worker: %s", exc)
    for worker in workers:
        try:
            worker.join(timeout=1)
        except (OSError, ValueError, AttributeError) as exc:
            logger.debug("Could not join parse worker: %s", exc)


class _ParseGate:
    """Guards parse-pool submissions against cancel and against a crashed pool."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.closed = threading.Event()  # set once the search is cancelled or failing
        self.degraded = threading.Event()  # set once a parse worker has crashed

    def degrade(self) -> None:
        """Switch the rest of the search to in-thread parsing, logging the crash once."""
        with self.lock:
            first = not self.degraded.is_set()
            self.degraded.set()
        if first:
            logger.error(
                "Content parsing worker crashed; continuing with remaining files in thread mode"
            )


def _make_live_stream(
    queries: Sequence[SearchQuery], on_match: MatchCallback | None
) -> Callable[[list[Match]], None]:
    """Build a live-results callback that respects AND coverage.

    The live results a UI shows *while* a search runs must obey the same AND
    semantics as the final ranked output: a file is surfaced only once every
    needle of some query is covered, not on the first single-term hit. Without
    this, a broad extra term -- an over-general word, or a single letter like
    ``"G"`` in ``39-0097-5QTP Issue G`` -- floods the live view with files that
    are then dropped from the ranked results (and can fill a UI's live-row cap
    before the real match is even found). Coverage is accumulated per
    ``(query, path)`` across the filename and content phases, and each file is
    forwarded to ``on_match`` at most once, represented by the match that
    completed its coverage.
    """
    if on_match is None:
        return lambda found: None

    required = {query.raw: frozenset(query.needles) for query in queries}
    covered: dict[tuple[str, Path], set[str]] = {}
    emitted: set[tuple[str, Path]] = set()

    def stream(found: list[Match]) -> None:
        if not found:
            return
        newly: list[Match] = []
        for match in found:
            key = (match.query, match.path)
            if key in emitted:
                continue
            needles = required.get(match.query)
            if not needles:  # no needles to satisfy: forward as-is
                emitted.add(key)
                newly.append(match)
                continue
            seen = covered.setdefault(key, set())
            if match.needle:
                seen.add(match.needle)
            if needles.issubset(seen):
                emitted.add(key)
                covered.pop(key, None)  # fully covered; stop tracking to free memory
                newly.append(match)
        if newly:
            try:
                on_match(newly)
            except Exception as exc:  # noqa: BLE001 - a UI callback must not abort the search
                logger.warning("on_match callback failed: %s", exc)

    return stream


def run_search(
    query: SearchQuery | None = None,
    *,
    root: Path | None = None,
    roots: Sequence[Path] | None = None,
    extensions: frozenset[str] | None = None,
    content: bool = False,
    max_size_bytes: int = DEFAULT_MAX_SIZE_BYTES,
    max_content_bytes: int = DEFAULT_MAX_CONTENT_BYTES,
    workers: int = DEFAULT_WORKERS,
    scan_workers: int | None = None,
    processes: int = 0,
    top: int | None = None,
    show_progress: bool = True,  # ignored: kept for API compatibility; bars live in cli.py
    on_progress: ProgressCallback | None = None,
    should_cancel: CancelCallback | None = None,
    on_match: MatchCallback | None = None,
    queries: Sequence[SearchQuery] | None = None,
    strictness: MatchStrictness | None = None,
    index: ContentIndex | None = None,
) -> list[Match]:
    """Run the full pipeline over one or more roots and return ranked results.

    Provide a single ``root`` or a sequence of ``roots``; files from every root
    feed one ranking pass (duplicates from overlapping roots are merged).

    Provide a single ``query`` or, for a multi-query scan, a list of ``queries``:
    every file is read at most once and tested against all of them, and results
    are ranked per query (each result is tagged with the query it matched).

    Filename matching runs inline while scanning (cheap); when ``content`` is set,
    each supported file's content match is dispatched to a thread pool so slow,
    I/O-bound parsing (PDF/DOCX/XLSX/PPTX) overlaps with traversal.

    Files larger than ``max_content_bytes`` still match by filename but skip the
    content read: parsing very large files is slow and, at high concurrency,
    their in-memory buffers can exhaust RAM.

    Content matching uses a thread pool (``workers`` threads) by default, which
    suits I/O-bound network drives. Set ``processes`` > 0 to parse in a pool of
    that many worker *processes* instead, bypassing the GIL to use every core --
    a win when parsing dominates (local disks, or Excel/Word-heavy scans whose
    pure-Python parsers cannot run in parallel across threads). ``processes``
    takes precedence over ``workers`` when both are given. In that mode each parse
    worker process reads and parses its own files; the threads only wait on them.

    If ``on_progress`` is given it is called with a :class:`SearchProgress` during
    traversal (phase ``"scanning"``, total unknown) and, when ``content`` is set,
    during content reading (phase ``"reading"`` with a known total) so a UI can
    show a progress bar, ETA, and the path currently being processed.

    If ``should_cancel`` is given it is polled once per file; when it returns
    ``True`` the search stops early and returns the results gathered so far
    (any already-running content reads are allowed to finish).

    ``strictness`` controls how much of an engineering identifier must be present
    for a *partial* filename/folder match to qualify (see
    :class:`~drive_search.config.MatchStrictness`); ``None`` keeps the default
    ``Balanced`` behaviour.

    ``index`` (opt-in) reuses a :class:`~drive_search.index.ContentIndex` of extracted
    segments: unchanged files skip parsing. The caller owns the index and closes it.
    """
    query_list: list[SearchQuery] = (
        list(queries)
        if queries is not None
        else [query] if query is not None else []
    )
    if not query_list:
        return []
    search_roots = (
        list(roots) if roots is not None else ([root] if root is not None else [])
    )
    filename_matcher = FilenameMatcher(strictness)
    matches: list[Match] = []
    stream_match = _make_live_stream(query_list, on_match)
    progress = _ProgressThrottle(on_progress)
    files = _iter_all_files(
        _dedupe_roots(search_roots),
        max_size_bytes=max_size_bytes,
        extensions=extensions,
        scan_workers=scan_workers,
    )

    if not content:
        scanned = 0
        for entry in files:
            if should_cancel is not None and should_cancel():
                break
            try:
                found = filename_matcher.search_all(entry, query_list)
                matches.extend(found)
                stream_match(found)
            except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                logger.warning("Skipping %s: %s", entry.path, exc)
            scanned += 1
            progress.report("scanning", scanned, None, str(entry.path))
        progress.report("scanning", scanned, scanned, force=True)
        return rank_multi(matches, query_list, top=top)

    use_processes = bool(processes and processes > 0)
    # Created on the first content read, so filename-only searches never start workers.
    pool: ThreadPoolExecutor | None = None
    parse_pool: ProcessPoolExecutor | None = None
    max_inflight = (processes if use_processes else workers) * _INFLIGHT_PER_WORKER
    pending: dict[Future[list[Match]], Path] = {}
    gate = _ParseGate()
    scanned = 0
    submitted = 0
    completed = 0
    cancelled = False
    wait_on_exit = False
    try:
        for entry in files:
            if should_cancel is not None and should_cancel():
                cancelled = True
                break
            try:
                found = filename_matcher.search_all(entry, query_list)
                matches.extend(found)
                stream_match(found)
                if (
                    entry.size_bytes <= max_content_bytes
                    and matcher_for(entry.path) is not None
                ):
                    while len(pending) >= max_inflight:
                        done = _await_done(pending, should_cancel)
                        if done is None:
                            cancelled = True
                            break
                        for future in done:
                            _fold(future, pending.pop(future), matches, stream_match)
                            completed += 1
                    if cancelled:
                        break
                    if pool is None:
                        pool = ThreadPoolExecutor(max_workers=workers)
                        if use_processes:
                            parse_pool = ProcessPoolExecutor(max_workers=processes)
                    if index is not None:
                        future = pool.submit(
                            _index_task, entry, query_list, index, parse_pool, gate
                        )
                    elif parse_pool is not None:
                        future = pool.submit(
                            _parse_in_pool, entry, query_list, parse_pool, gate
                        )
                    else:
                        future = pool.submit(_content_match, entry, query_list)
                    pending[future] = entry.path
                    submitted += 1
            except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                logger.warning("Skipping %s: %s", entry.path, exc)
            scanned += 1
            progress.report("scanning", scanned, None, str(entry.path))

        progress.report("scanning", scanned, scanned, force=True)

        if not cancelled:
            progress.report("reading", completed, submitted, force=True)
        while pending and not cancelled:
            done = _await_done(pending, should_cancel)
            if done is None:
                cancelled = True
                break
            for future in done:
                path = pending.pop(future)
                _fold(future, path, matches, stream_match)
                completed += 1
                progress.report(
                    "reading",
                    completed,
                    submitted,
                    str(path),
                    force=completed == submitted,
                )
        wait_on_exit = not cancelled
    finally:
        # Closing under the lock stops new parse submissions before workers are snapshotted.
        with gate.lock:
            gate.closed.set()
        try:
            if parse_pool is not None:
                # ponytail: reads private ProcessPoolExecutor._processes; no public terminate API exists.
                workers_left = list((getattr(parse_pool, "_processes", None) or {}).values())
                parse_pool.shutdown(wait=wait_on_exit, cancel_futures=True)
                if not wait_on_exit:
                    # Terminating the parsers also unblocks reader threads waiting on a parse.
                    _terminate_workers(workers_left)
        finally:
            if pool is not None:
                # Reads already running finish in the background, as in thread mode.
                pool.shutdown(wait=wait_on_exit, cancel_futures=True)

    return rank_multi(matches, query_list, top=top)


#: Ceiling on the total bytes being read for content matching at once, across all
#: content-worker threads in a process. A content read buffers the file in memory
#: (PDFs especially), so at a high ``workers`` count many simultaneous large reads
#: could exhaust RAM and crash the app. This budget bounds that: the many small
#: files still read fully in parallel, while large reads queue so peak memory
#: stays on the order of a few hundred MB regardless of the worker count. (Parser
#: overhead means the true peak is a small multiple of this.) In process mode each
#: parse worker reserves against its own copy of this budget; a worker parses one
#: file at a time, so it holds at most one file's bytes.
_READ_BUDGET_BYTES = 512 * 1024 * 1024  # 512 MB


class _ByteBudget:
    """A memory budget shared by the content-read workers.

    :meth:`reserve` blocks until ``amount`` bytes fit within the budget, then
    records the reservation; :meth:`release` frees it. A file bigger than the
    whole budget is let through on its own (only when nothing else is reserved) so
    a single large file can never deadlock the pool.
    """

    def __init__(self, budget: int) -> None:
        self._budget = max(1, budget)
        self._used = 0
        self._cond = threading.Condition()

    def reserve(self, amount: int) -> int:
        amount = max(0, min(amount, self._budget))
        with self._cond:
            while self._used and self._used + amount > self._budget:
                self._cond.wait()
            self._used += amount
        return amount

    def release(self, amount: int) -> None:
        if amount <= 0:
            return
        with self._cond:
            self._used -= amount
            self._cond.notify_all()


#: Process-local budget instance shared by the content threads in this process.
_read_budget = _ByteBudget(_READ_BUDGET_BYTES)


def _read_bytes(entry: FileEntry) -> bytes | None:
    """Read a file for a parse worker; an unreadable file is logged once and skipped."""
    try:
        with open(extended_path(entry.path), "rb") as handle:
            return handle.read()
    except OSError as exc:
        logger.warning("Skipping %s: cannot read content (%s)", entry.path, exc)
        return None


def _parse_in_pool(
    entry: FileEntry,
    queries: Sequence[SearchQuery],
    parse_pool: ProcessPoolExecutor,
    gate: _ParseGate | None = None,
) -> list[Match]:
    """Process mode: a parse worker reads and parses the file; this thread only waits.

    (The T2.3 read-in-parent split was reverted after an A/B showed < 10% gain.)
    If a parse worker crashes, the file is parsed in-thread and the rest of the
    search follows.
    """
    gate = gate or _ParseGate()
    if not gate.degraded.is_set():
        try:
            with gate.lock:
                if gate.closed.is_set():
                    return []
                future = parse_pool.submit(_content_match, entry, queries)
            return future.result()
        except BrokenProcessPool:
            if gate.closed.is_set():
                return []
            gate.degrade()
    if gate.closed.is_set():
        return []
    return _content_match(entry, queries)


def _content_match(
    entry: FileEntry, queries: Sequence[SearchQuery], data: bytes | None = None
) -> list[Match]:
    """Content-match one file; top-level (picklable) so it runs in a thread *or*
    a spawned worker process (see ``run_search(processes=...)``).

    ``data`` optionally carries bytes the caller already read and budgeted; the
    engine passes none, so the matcher reads the file under the budget.

    The matcher is re-derived inside the worker rather than sent across the
    process boundary, so only the picklable ``FileEntry`` and queries travel in
    and a ``list[Match]`` travels back. Matchers already convert parser errors on
    corrupt/locked files into an empty result, so this stays quiet on those.

    The read is gated by a shared byte budget (:data:`_read_budget`) so that many
    concurrent large reads cannot exhaust memory at a high worker count.
    """
    matcher = matcher_for(entry.path)
    if matcher is None:
        return []
    if data is not None:
        return matcher.search_all(entry, queries, data)
    reserved = _read_budget.reserve(entry.size_bytes)
    try:
        return matcher.search_all(entry, queries)
    finally:
        _read_budget.release(reserved)


def _extract_segments_task(entry: FileEntry, data: bytes) -> tuple[list[Segment], str | None]:
    """Index miss: extract every segment (picklable, so it can run in a parse worker)."""
    matcher = matcher_for(entry.path)
    if matcher is None:
        return [], None
    return matcher.extract_segments(entry.path, data)


def _extract_segments_in_pool(
    entry: FileEntry,
    data: bytes,
    parse_pool: ProcessPoolExecutor | None,
    gate: _ParseGate,
) -> tuple[list[Segment], str | None] | None:
    """Extract in a parse worker (or in-thread without a pool); ``None`` once cancelled."""
    if parse_pool is not None and not gate.degraded.is_set():
        try:
            with gate.lock:
                if gate.closed.is_set():
                    return None
                future = parse_pool.submit(_extract_segments_task, entry, data)
            return future.result()
        except BrokenProcessPool:
            if gate.closed.is_set():
                return None
            gate.degrade()
    if gate.closed.is_set():
        return None
    return _extract_segments_task(entry, data)


_HIT_COPIES = 3  # reserved multiple of a cached hit's decoded-size bound; see _index_task


def _index_task(
    entry: FileEntry,
    queries: Sequence[SearchQuery],
    index: ContentIndex,
    parse_pool: ProcessPoolExecutor | None,
    gate: _ParseGate,
) -> list[Match]:
    """Index-aware content task. A hit matches cached segments and reads nothing;
    a miss reads under the budget, extracts, stores on success, then matches.
    Failed extractions are matched (partial results, as today) but never cached."""
    matcher = matcher_for(entry.path)
    if matcher is None:
        return []
    pending = index.probe(entry)
    if pending is not None:
        # Reserve before the text is inflated: the bound comes from the cached lengths,
        # so the inflate is budgeted too. Text, its casefold copy and the segment slices
        # are each about one decoded copy, hence _HIT_COPIES.
        reserved = _read_budget.reserve(_HIT_COPIES * pending.decoded_bound)
        try:
            doc = pending.load()
            if doc is not None:
                # The bound is about 4x the text for ASCII; give back the surplus now that
                # the real decoded size is known. The finally releases only what is left.
                target = _HIT_COPIES * doc.text_bytes
                if target < reserved:
                    _read_budget.release(reserved - target)
                    reserved = target
                if not doc.might_match(queries):
                    return []
                cached = doc.segments()
                if cached is not None:
                    return matcher.match_segments(entry, queries, cached)
        finally:
            _read_budget.release(reserved)
    reserved = _read_budget.reserve(entry.size_bytes)
    try:
        data = _read_bytes(entry)
        if data is None:
            return []
        extracted = _extract_segments_in_pool(entry, data, parse_pool, gate)
    finally:
        _read_budget.release(reserved)
    if extracted is None:  # cancelled mid-search
        return []
    segments, error = extracted
    if error is None:
        index.put(entry, segments)
    else:
        logger.warning("Could not read %s: %s", entry.path, error)
    return matcher.match_segments(entry, queries, segments)


def _iter_all_files(
    roots: Sequence[Path],
    *,
    max_size_bytes: int,
    extensions: frozenset[str] | None,
    scan_workers: int | None,
) -> Iterator[FileEntry]:
    """Chain :func:`iter_files` across every root into one lazy stream.

    ``scan_workers=None`` resolves per root (see :func:`_scan_workers_for`).
    """
    for root in roots:
        yield from iter_files(
            root,
            max_size_bytes=max_size_bytes,
            extensions=extensions,
            scan_workers=(
                scan_workers if scan_workers is not None else _scan_workers_for(root)
            ),
        )


_DRIVE_FIXED = 3  # GetDriveTypeW: a local hard disk (remote = 4, removable = 2, ...)


def _drive_type(drive_root: str) -> int:
    """Windows ``GetDriveTypeW`` for a drive root such as ``C:\\``; 0 (unknown) on error."""
    try:
        import ctypes  # Windows-only; only reached when sys.platform == "win32"

        return int(ctypes.windll.kernel32.GetDriveTypeW(drive_root))
    except (AttributeError, OSError, ValueError):
        return 0


def _scan_workers_for(root: Path) -> int:
    """Default directory-scan threads for one root (used when the caller passed none).

    Local fixed disks are served best by a few threads: directory listings there
    are CPU/cache bound, and 24 threads measured ~2.4x slower than 1. Network
    (UNC and mapped remote drives) and unknown drives keep the high default, which
    hides per-directory round-trip latency. Non-Windows keeps the default.
    """
    if sys.platform != "win32":
        return DEFAULT_SCAN_WORKERS
    drive = ntpath.splitdrive(ntpath.abspath(os.fspath(root)))[0]
    if len(drive) != 2 or drive[1] != ":":  # UNC (\\server\share) or \\?\ path: remote
        return DEFAULT_SCAN_WORKERS
    if _drive_type(drive + "\\") == _DRIVE_FIXED:
        return LOCAL_SCAN_WORKERS
    return DEFAULT_SCAN_WORKERS
