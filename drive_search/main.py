"""Search orchestration: scan -> match (filename inline, content threaded) -> rank."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import (
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    as_completed,
)
from pathlib import Path

from tqdm import tqdm

from .config import (
    DEFAULT_MAX_CONTENT_BYTES,
    DEFAULT_MAX_SIZE_BYTES,
    DEFAULT_SCAN_WORKERS,
    DEFAULT_WORKERS,
    LOGGER_NAME,
    MatchStrictness,
)
from .matchers import FilenameMatcher, matcher_for
from .models import FileEntry, Match, SearchProgress, SearchQuery
from .ranker import rank_multi
from .scanner import iter_files

logger = logging.getLogger(LOGGER_NAME)

#: Called with a :class:`~drive_search.models.SearchProgress` as the search runs.
ProgressCallback = Callable[[SearchProgress], None]
#: Polled once per file; return ``True`` to stop the search early.
CancelCallback = Callable[[], bool]
#: Called with newly found matches (unranked) as they are discovered.
MatchCallback = Callable[[list[Match]], None]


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
            on_match(newly)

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
    scan_workers: int = DEFAULT_SCAN_WORKERS,
    processes: int = 0,
    top: int | None = None,
    show_progress: bool = True,
    on_progress: ProgressCallback | None = None,
    should_cancel: CancelCallback | None = None,
    on_match: MatchCallback | None = None,
    queries: Sequence[SearchQuery] | None = None,
    strictness: MatchStrictness | None = None,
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
    takes precedence over ``workers`` when both are given.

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
    files = _iter_all_files(
        search_roots,
        max_size_bytes=max_size_bytes,
        extensions=extensions,
        scan_workers=scan_workers,
    )

    if not content:
        scanned = 0
        for entry in tqdm(files, desc="Scanning", unit="file", disable=not show_progress):
            if should_cancel is not None and should_cancel():
                break
            try:
                found = filename_matcher.search_all(entry, query_list)
                matches.extend(found)
                stream_match(found)
            except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                logger.warning("Skipping %s: %s", entry.path, exc)
            scanned += 1
            if on_progress is not None:
                on_progress(SearchProgress("scanning", scanned, None, str(entry.path)))
        if on_progress is not None:
            on_progress(SearchProgress("scanning", scanned, scanned))
        return rank_multi(matches, query_list, top=top)

    if processes and processes > 0:
        pool: ThreadPoolExecutor | ProcessPoolExecutor = ProcessPoolExecutor(
            max_workers=processes
        )
    else:
        pool = ThreadPoolExecutor(max_workers=workers)
    with pool as executor:
        futures: dict[Future[list[Match]], Path] = {}
        scanned = 0
        for entry in tqdm(files, desc="Scanning", unit="file", disable=not show_progress):
            if should_cancel is not None and should_cancel():
                break
            try:
                found = filename_matcher.search_all(entry, query_list)
                matches.extend(found)
                stream_match(found)
                if (
                    entry.size_bytes <= max_content_bytes
                    and matcher_for(entry.path) is not None
                ):
                    futures[
                        executor.submit(_content_match, entry, query_list)
                    ] = entry.path
            except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                logger.warning("Skipping %s: %s", entry.path, exc)
            scanned += 1
            if on_progress is not None:
                on_progress(SearchProgress("scanning", scanned, None, str(entry.path)))

        if on_progress is not None:
            on_progress(SearchProgress("scanning", scanned, scanned))

        if should_cancel is not None and should_cancel():
            executor.shutdown(wait=False, cancel_futures=True)
            return rank_multi(matches, query_list, top=top)

        total = len(futures)
        if on_progress is not None:
            on_progress(SearchProgress("reading", 0, total))
        completed = 0
        for future in tqdm(
            as_completed(futures),
            total=total,
            desc="Reading",
            unit="file",
            disable=not show_progress,
        ):
            if should_cancel is not None and should_cancel():
                executor.shutdown(wait=False, cancel_futures=True)
                break
            path = futures[future]
            try:
                found = future.result()
                matches.extend(found)
                stream_match(found)
            except Exception as exc:  # noqa: BLE001 - matchers already guard; stay safe
                logger.warning("Content match failed for %s: %s", path, exc)
            completed += 1
            if on_progress is not None:
                on_progress(SearchProgress("reading", completed, total, str(path)))

    return rank_multi(matches, query_list, top=top)


#: Ceiling on the total bytes being read for content matching at once, across all
#: content-worker threads in a process. A content read buffers the file in memory
#: (PDFs especially), so at a high ``workers`` count many simultaneous large reads
#: could exhaust RAM and crash the app. This budget bounds that: the many small
#: files still read fully in parallel, while large reads queue so peak memory
#: stays on the order of a few hundred MB regardless of the worker count. (Parser
#: overhead means the true peak is a small multiple of this.) It is per-process,
#: so the opt-in process pool bounds each of its workers independently.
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


def _content_match(entry: FileEntry, queries: Sequence[SearchQuery]) -> list[Match]:
    """Content-match one file; top-level (picklable) so it runs in a thread *or*
    a spawned worker process (see ``run_search(processes=...)``).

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
    reserved = _read_budget.reserve(entry.size_bytes)
    try:
        return matcher.search_all(entry, queries)
    finally:
        _read_budget.release(reserved)


def _iter_all_files(
    roots: Sequence[Path],
    *,
    max_size_bytes: int,
    extensions: frozenset[str] | None,
    scan_workers: int,
) -> Iterator[FileEntry]:
    """Chain :func:`iter_files` across every root into one lazy stream."""
    for root in roots:
        yield from iter_files(
            root,
            max_size_bytes=max_size_bytes,
            extensions=extensions,
            scan_workers=scan_workers,
        )
