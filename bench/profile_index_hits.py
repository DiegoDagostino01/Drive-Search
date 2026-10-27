"""Decompose the warm content-index hit path for one root.

Read-only on the root (scandir/stat only). The index is read via its open
connection and never written in decompose mode (``lookup()`` still flushes
``last_used`` every 512 hits). Prints stage totals, a
per-extension table, top-10 offenders (extension, segment count, seconds; no
paths) and cProfile stats for the hit path and the main thread.

Example:
  python bench/profile_index_hits.py --root "T:\\Projects\\787" --index-path "%TEMP%\\unc_bench\\idx787.sqlite3"
"""
from __future__ import annotations

import argparse
import cProfile
import io
import pstats
import sys
import time
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from drive_search import main as engine_main  # noqa: E402
from drive_search.config import (  # noqa: E402
    CONTENT_EXTENSIONS,
    DEFAULT_MAX_CONTENT_BYTES,
    DEFAULT_SCAN_WORKERS,
)
from drive_search.index import ContentIndex  # noqa: E402
from drive_search.main import run_search  # noqa: E402
from drive_search.matchers import matcher_for  # noqa: E402
from drive_search.models import parse_queries  # noqa: E402
from drive_search.scanner import iter_files  # noqa: E402

STAGES = ("lookup", "prefilter", "materialise", "match")
CLOCK = time.perf_counter


def decompose(root: Path, index: ContentIndex, queries) -> None:
    """Time each stage of the index-aware hit path in the same order as engine _index_task."""
    stage: dict[str, float] = defaultdict(float)
    per_ext: dict[str, dict] = defaultdict(
        lambda: {"files": 0, "segments": 0, "text_mb": 0.0, **{s: 0.0 for s in STAGES}}
    )
    counts = {"candidates": 0, "hits": 0, "misses": 0, "prefilter_skips": 0, "matches": 0}

    files = iter_files(
        root,
        extensions=CONTENT_EXTENSIONS,
        max_size_bytes=DEFAULT_MAX_CONTENT_BYTES,
        scan_workers=DEFAULT_SCAN_WORKERS,
    )
    t_all = CLOCK()
    while True:
        t = CLOCK()
        entry = next(files, None)
        stage["scan"] += CLOCK() - t
        if entry is None:
            break
        matcher = matcher_for(entry.path)
        if matcher is None or entry.size_bytes > DEFAULT_MAX_CONTENT_BYTES:
            continue
        counts["candidates"] += 1
        ext = entry.path.suffix.casefold() or "(none)"
        timings = {}

        t = CLOCK()
        doc = index.lookup(entry)  # validates key + decodes text blob only
        timings["lookup"] = CLOCK() - t
        if doc is None:
            counts["misses"] += 1
            _add(stage, per_ext, ext, timings, 0, 0.0)
            continue
        counts["hits"] += 1

        t = CLOCK()
        candidate = doc.might_match(queries)
        timings["prefilter"] = CLOCK() - t
        if not candidate:
            counts["prefilter_skips"] += 1
            _add(stage, per_ext, ext, timings, 0, len(doc.text) / 1e6)
            continue

        t = CLOCK()
        segments = doc.segments()  # lazy lengths/locations decode, candidates only
        timings["materialise"] = CLOCK() - t
        if segments is None:
            counts["misses"] += 1
            _add(stage, per_ext, ext, timings, 0, 0.0)
            continue

        t = CLOCK()
        found = matcher.match_segments(entry, queries, segments)
        timings["match"] = CLOCK() - t
        counts["matches"] += len(found)
        _add(stage, per_ext, ext, timings, len(segments), len(doc.text) / 1e6)

    wall = CLOCK() - t_all
    hit_total = sum(stage[s] for s in STAGES)
    print(f"\n## Sequential decomposition (single thread, {wall:.2f} s wall incl. scan)")
    print(f"candidates={counts['candidates']} hits={counts['hits']} misses={counts['misses']} "
          f"prefilter_skips={counts['prefilter_skips']} matches={counts['matches']}")
    print("\n| stage | seconds | share of hit-path time |")
    print("|---|---:|---:|")
    print(f"| scan (iter_files) | {stage['scan']:.2f} | - |")
    for name in STAGES:
        share = stage[name] / hit_total * 100 if hit_total else 0.0
        print(f"| {name} | {stage[name]:.2f} | {share:.1f}% |")
    print(f"| hit-path total | {hit_total:.2f} | 100% |")

    print("\n| ext | files | segments | text MB | lookup s | prefilter s | materialise s | match s |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for ext, e in sorted(per_ext.items(), key=lambda kv: -sum(kv[1][s] for s in STAGES)):
        print(f"| {ext} | {e['files']} | {e['segments']} | {e['text_mb']:.1f} | "
              + " | ".join(f"{e[s]:.2f}" for s in STAGES) + " |")


def _add(stage, per_ext, ext, timings, n_segments, text_mb) -> None:
    e = per_ext[ext]
    e["files"] += 1
    e["segments"] += n_segments
    e["text_mb"] += text_mb
    for name, value in timings.items():
        stage[name] += value
        e[name] += value


def _stats_text(prof: cProfile.Profile, limit: int) -> str:
    buf = io.StringIO()
    pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(limit)
    return buf.getvalue()


def profile_hit_path(root: Path, index: ContentIndex, queries, time_limit: float) -> None:
    # Only one cProfile may be active per interpreter, so the main thread is not profiled.
    worker_prof = cProfile.Profile()
    original = engine_main._index_task

    def profiled_hit(*args):
        # workers=1 means a single pool thread runs every hit; profile it per call.
        worker_prof.enable()
        try:
            return original(*args)
        finally:
            worker_prof.disable()

    engine_main._index_task = profiled_hit
    t0 = CLOCK()
    try:
        results = run_search(
            queries=queries,
            roots=[root],
            content=True,
            processes=0,
            workers=1,
            index=index,
            show_progress=False,
            should_cancel=lambda: CLOCK() - t0 > time_limit,
        )
    finally:
        engine_main._index_task = original
    wall = CLOCK() - t0
    print(f"\n## cProfile warm run_search (processes=0, workers=1): wall {wall:.2f} s (cProfile overhead included), results={len(results)}")
    print("\n### Hit path (pool thread, _index_task and callees), top 25 by tottime")
    print(_stats_text(worker_prof, 25))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default="T:\\Projects\\787")
    parser.add_argument("--index-path", required=True)
    parser.add_argument("--query", default="39-0097-5QTP")
    parser.add_argument("--mode", choices=("decompose", "profile", "both"), default="both")
    parser.add_argument("--time-limit", type=float, default=240.0, help="cap for the profiled run, seconds")
    args = parser.parse_args()

    root = Path(args.root)
    queries = parse_queries(args.query)
    index = ContentIndex(Path(args.index_path))
    try:
        if args.mode in ("decompose", "both"):
            decompose(root, index, queries)
        if args.mode in ("profile", "both"):
            profile_hit_path(root, index, queries, args.time_limit)
    finally:
        index.close()


if __name__ == "__main__":
    main()
