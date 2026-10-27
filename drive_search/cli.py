"""Command-line interface for drive_search."""
from __future__ import annotations

import argparse
import logging
import multiprocessing
import sys
from collections.abc import Callable
from pathlib import Path

from tqdm import tqdm

from .config import (
    DEFAULT_CONTENT_PROCESSES,
    DEFAULT_INDEX_MAX_BYTES,
    DEFAULT_MATCH_STRICTNESS,
    DEFAULT_SCAN_WORKERS,
    DEFAULT_WORKERS,
    LOCAL_SCAN_WORKERS,
    LOGGER_NAME,
    MATCH_STRICTNESS_LEVELS,
    strictness_by_label,
)
from .exporter import print_console, to_csv, to_excel
from .index import ContentIndex, default_index_path, index_inside_roots
from .main import run_search
from .models import SearchProgress, parse_query
from .paths import is_directory, path_exists

logger = logging.getLogger(LOGGER_NAME)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drive-search",
        description="Recursively search a drive/folder by filename and file content.",
    )
    parser.add_argument(
        "query",
        nargs="?",
        help='Search text. Quote an exact phrase, e.g. "reprime sequence". Optional with --clear-index.',
    )
    parser.add_argument(
        "--root",
        type=Path,
        action="append",
        default=None,
        help=(
            "Folder to search; repeat --root to search several "
            "(default: current directory)."
        ),
    )
    parser.add_argument(
        "--ext",
        default=None,
        help="Comma-separated extensions to limit the search, e.g. pdf,docx,xlsx.",
    )
    parser.add_argument(
        "--content",
        action="store_true",
        help="Search file contents, not just filenames.",
    )
    parser.add_argument(
        "--case-sensitive",
        action="store_true",
        help="Make matching case-sensitive (default: insensitive).",
    )
    parser.add_argument(
        "--strictness",
        choices=[level.label for level in MATCH_STRICTNESS_LEVELS],
        default=DEFAULT_MATCH_STRICTNESS,
        help=(
            "How strictly search terms must match: Exact (whole words only, as "
            "typed), Strict, Balanced (default), or Relaxed (partial part "
            "numbers down to 60%% / 5 characters)."
        ),
    )
    parser.add_argument(
        "--max-size",
        type=float,
        default=50.0,
        help="Skip files larger than this many MB (default: 50).",
    )
    parser.add_argument(
        "--max-content-size",
        type=float,
        default=5.0,
        help=(
            "During a --content search, skip reading files larger than this many "
            "MB (they can still match by filename). Default: 5."
        ),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Worker threads for content matching (default: {DEFAULT_WORKERS}).",
    )
    parser.add_argument(
        "--scan-workers",
        type=int,
        default=None,
        help=(
            "Directory-scanning threads to overlap network latency (default: "
            f"{LOCAL_SCAN_WORKERS} on a fixed local drive, {DEFAULT_SCAN_WORKERS} "
            "on network/unknown drives; 1 = serial)."
        ),
    )
    parser.add_argument(
        "--processes",
        type=int,
        default=DEFAULT_CONTENT_PROCESSES,
        help=(
            "Parse content in N worker processes to bypass the GIL "
            f"(default: {DEFAULT_CONTENT_PROCESSES}, the CPU-core count). "
            "0 = use threads instead (--workers)."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write results to a .csv or .xlsx file (chosen by extension).",
    )
    parser.add_argument(
        "--index",
        action="store_true",
        help="Reuse the persistent content index (content searches; unchanged files skip parsing).",
    )
    parser.add_argument(
        "--rebuild-index",
        action="store_true",
        help="Clear the content index before searching (implies --index).",
    )
    parser.add_argument(
        "--clear-index",
        action="store_true",
        help="Delete the content index and exit.",
    )
    parser.add_argument(
        "--index-path",
        type=Path,
        default=None,
        help="Content index file (default: %%LOCALAPPDATA%%\\drive_search\\content_index.sqlite3).",
    )
    parser.add_argument(
        "--index-max-size",
        type=float,
        default=DEFAULT_INDEX_MAX_BYTES / (1024 * 1024),
        help="Cap the content index at this many MB; least-recently-used entries are dropped (default: 2048).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=100,
        help="Keep only the top N results (default: 100; 0 = all).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG logging.",
    )
    return parser


def _parse_extensions(raw: str | None) -> frozenset[str] | None:
    if not raw:
        return None
    exts = {
        part if part.startswith(".") else f".{part}"
        for part in (token.strip().lower() for token in raw.split(","))
        if part
    }
    return frozenset(exts) or None


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def _progress_bars() -> tuple[Callable[[SearchProgress], None], Callable[[], None]]:
    """Return an ``on_progress`` callback drawing tqdm bars, and a function closing them.

    Scanning shows a bar with an unknown total until the final scan event sets it;
    reading shows a bar with a known total.
    """
    state: dict[str, tqdm | None] = {"bar": None, "phase": None}

    def close() -> None:
        if state["bar"] is not None:
            state["bar"].close()
            state["bar"] = None

    def on_progress(event: SearchProgress) -> None:
        if event.phase != state["phase"]:
            close()
            state["phase"] = event.phase
            state["bar"] = tqdm(
                desc=event.phase.capitalize(), unit="file", total=event.total
            )
        bar = state["bar"]
        if event.total is not None:
            bar.total = event.total
        bar.n = event.processed
        bar.refresh()

    return on_progress, close


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code."""
    multiprocessing.freeze_support()  # no-op unless run as a frozen (PyInstaller) exe
    args = _build_parser().parse_args(argv)
    _configure_logging(args.verbose)

    raw_roots = args.root if args.root else [Path.cwd()]
    roots: list[Path] = []
    for raw_root in raw_roots:
        candidate = raw_root.expanduser()
        if not path_exists(candidate):
            logger.error("Root path does not exist: %s", candidate)
            return 2
        if not is_directory(candidate):
            logger.error("Root path is not a directory: %s", candidate)
            return 2
        roots.append(candidate)

    query = parse_query(args.query, case_sensitive=args.case_sensitive) if args.query else None
    index_max_bytes = int(args.index_max_size * 1024 * 1024)

    if args.clear_index:
        index = ContentIndex(args.index_path, max_bytes=index_max_bytes)
        try:
            index.clear()
        finally:
            index.close()
        logger.info("Content index cleared: %s", index.path)
        return 0

    if query is None:
        logger.error("A query is required unless --clear-index is given.")
        return 2
    if not query.needles:
        logger.error("Empty query.")
        return 2

    extensions = _parse_extensions(args.ext)
    max_size_bytes = int(args.max_size * 1024 * 1024)
    max_content_bytes = int(args.max_content_size * 1024 * 1024)
    workers = max(1, args.workers)
    scan_workers = None if args.scan_workers is None else max(1, args.scan_workers)
    processes = max(0, args.processes)
    top = args.top if args.top and args.top > 0 else None

    index: ContentIndex | None = None
    if args.index or args.rebuild_index:
        inside = index_inside_roots(args.index_path or default_index_path(), roots)
        if inside is not None:
            logger.error(
                "The content index cannot be stored inside a searched folder (%s); use --index-path elsewhere.",
                inside,
            )
            return 2
        index = ContentIndex(args.index_path, max_bytes=index_max_bytes)
        if args.rebuild_index:
            index.clear()

    logger.info("Searching %s for %r (content=%s)", roots, args.query, args.content)
    on_progress, close_progress = _progress_bars()
    try:
        results = run_search(
            query,
            roots=roots,
            extensions=extensions,
            content=args.content,
            max_size_bytes=max_size_bytes,
            max_content_bytes=max_content_bytes,
            workers=workers,
            scan_workers=scan_workers,
            processes=processes,
            top=top,
            strictness=strictness_by_label(args.strictness),
            on_progress=on_progress,
            index=index,
        )
    finally:
        close_progress()
        if index is not None:
            index.close()

    print_console(results)

    if args.output is not None:
        suffix = args.output.suffix.lower()
        if suffix == ".csv":
            to_csv(results, args.output)
        elif suffix == ".xlsx":
            to_excel(results, args.output)
        else:
            logger.error("Unsupported output type '%s' (use .csv or .xlsx).", suffix)
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
