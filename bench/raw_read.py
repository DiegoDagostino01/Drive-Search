"""Raw read ceiling for a folder: walk it, then read every content-eligible file's bytes.

No parsing. Separates network/I/O throughput from parser (CPU/GIL) cost.
Only reads; prints extensions and counts, never file names or contents.

Example:
  python bench/raw_read.py --root "T:\\Projects\\787" --threads 96 --time-limit 300
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from drive_search.config import (  # noqa: E402
    CONTENT_EXTENSIONS,
    DEFAULT_MAX_CONTENT_BYTES,
    DEFAULT_SCAN_WORKERS,
    SKIP_DIRS,
)
from drive_search.paths import extended_path  # noqa: E402
from drive_search.scanner import iter_files  # noqa: E402

MB = 2**20


def read_one(path: Path) -> int:
    """Read the whole file and discard it. Returns bytes read, or -1 on error."""
    try:
        with open(extended_path(path), "rb") as fh:
            return len(fh.read())
    except OSError:
        return -1


def main() -> None:
    ap = argparse.ArgumentParser(description="Raw read throughput over a folder (no parsing).")
    ap.add_argument("--root", required=True)
    ap.add_argument("--threads", type=int, default=32)
    ap.add_argument("--time-limit", type=float, default=300.0, help="seconds for the read phase")
    ap.add_argument("--task", default="T0.2 raw read ceiling")
    ap.add_argument("--corpus-label", default=None)
    ap.add_argument("--label", default="")
    args = ap.parse_args()

    root = Path(args.root)
    print(f"python={sys.version.split()[0]} cpu_count={os.cpu_count()} threads={args.threads} "
          f"time_limit={args.time_limit}")

    # Walk phase: same rules as the content search (extension + size filter).
    cpu0 = time.process_time()
    t0 = time.perf_counter()
    entries = list(iter_files(
        root,
        skip_dirs=SKIP_DIRS,
        max_size_bytes=DEFAULT_MAX_CONTENT_BYTES,
        extensions=CONTENT_EXTENSIONS,
        scan_workers=DEFAULT_SCAN_WORKERS,
    ))
    walk_s = time.perf_counter() - t0

    total_bytes = sum(e.size_bytes for e in entries)
    print(f"walk: {len(entries)} content-eligible files, {total_bytes / MB:.1f} MB, {walk_s:.2f} s")

    by_ext: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for e in entries:
        ext = e.path.suffix.lower() or "(none)"
        by_ext[ext][0] += 1
        by_ext[ext][1] += e.size_bytes
    print("per-extension (count, MB):")
    for ext, (count, size) in sorted(by_ext.items(), key=lambda kv: -kv[1][1]):
        print(f"  {ext:<10}{count:>7}{size / MB:>10.1f}")

    # Read phase: bounded by --time-limit; pending reads are cancelled on timeout.
    read_t0 = time.perf_counter()
    ok_files = ok_bytes = errors = 0
    cancelled = False
    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        futures = [pool.submit(read_one, e.path) for e in entries]
        try:
            for fut in as_completed(futures, timeout=args.time_limit):
                n = fut.result()
                if n < 0:
                    errors += 1
                else:
                    ok_files += 1
                    ok_bytes += n
        except TimeoutError:
            cancelled = True
            for fut in futures:
                fut.cancel()  # running reads finish; pending ones are dropped
    read_s = time.perf_counter() - read_t0
    wall = walk_s + read_s
    cpu = time.process_time() - cpu0
    cpu_util = cpu / (wall * (os.cpu_count() or 1)) if wall else 0.0

    fps = ok_files / read_s if read_s else 0.0
    mbps = ok_bytes / MB / read_s if read_s else 0.0
    mbps_total = ok_bytes / MB / wall if wall else 0.0
    print(f"read: files_ok={ok_files}/{len(entries)} errors={errors} cancelled={cancelled}")
    print(f"read_s={read_s:.2f} files/s={fps:.1f} MB={ok_bytes / MB:.1f} MB/s(read)={mbps:.2f} "
          f"MB/s(walk+read)={mbps_total:.2f}")
    print(f"wall={wall:.2f} cpu={cpu:.2f} cpu_util={cpu_util:.3f}")

    corpus = args.corpus_label or root.name
    notes = (f"{args.label}; raw read, no parsing; walk {walk_s:.1f} s, read {read_s:.1f} s; "
             f"files_ok {ok_files}/{len(entries)}, errors {errors}; "
             f"MB/s(read) {mbps:.2f}, MB/s(walk+read) {mbps_total:.2f}; "
             f"cpu {cpu:.1f} s, cpu_util {cpu_util:.3f}; threads={args.threads}; "
             f"time_limit={args.time_limit}; cancelled={cancelled}; peak not measured")
    print("\n| Date | Task | Mode | Corpus | Files | Wall (s) | Files/s | Peak RSS (MB) | Notes |")
    print("|------|------|------|--------|-------|----------|---------|---------------|-------|")
    print(f"| {dt.date.today().isoformat()} | {args.task} | raw read threads={args.threads} | {corpus} | "
          f"{len(entries)} | {wall:.2f} | {fps:.0f} | n/c | {notes} |")


if __name__ == "__main__":
    main()
