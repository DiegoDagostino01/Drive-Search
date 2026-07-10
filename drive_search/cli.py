"""Command-line interface for drive_search."""
from __future__ import annotations

import argparse
import logging
import multiprocessing
import sys
from pathlib import Path

from .config import (
    DEFAULT_MATCH_STRICTNESS,
    DEFAULT_SCAN_WORKERS,
    DEFAULT_WORKERS,
    LOGGER_NAME,
    MATCH_STRICTNESS_LEVELS,
    strictness_by_label,
)
from .exporter import print_console, to_csv, to_excel
from .main import run_search
from .models import parse_query
from .paths import is_directory, path_exists

logger = logging.getLogger(LOGGER_NAME)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drive-search",
        description="Recursively search a drive/folder by filename and file content.",
    )
    parser.add_argument(
        "query",
        help='Search text. Quote an exact phrase, e.g. "reprime sequence".',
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
        default=DEFAULT_SCAN_WORKERS,
        help=(
            "Directory-scanning threads to overlap network latency "
            f"(default: {DEFAULT_SCAN_WORKERS}; 1 = serial)."
        ),
    )
    parser.add_argument(
        "--processes",
        type=int,
        default=0,
        help=(
            "Parse content in N worker processes instead of threads to bypass "
            "the GIL (best for CPU-bound Excel/Word parsing on local disks; use "
            "roughly the CPU-core count). 0 = use threads (default)."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write results to a .csv or .xlsx file (chosen by extension).",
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

    query = parse_query(args.query, case_sensitive=args.case_sensitive)
    if not query.needles:
        logger.error("Empty query.")
        return 2

    extensions = _parse_extensions(args.ext)
    max_size_bytes = int(args.max_size * 1024 * 1024)
    max_content_bytes = int(args.max_content_size * 1024 * 1024)
    workers = max(1, args.workers)
    scan_workers = max(1, args.scan_workers)
    processes = max(0, args.processes)
    top = args.top if args.top and args.top > 0 else None

    logger.info("Searching %s for %r (content=%s)", roots, args.query, args.content)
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
    )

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
