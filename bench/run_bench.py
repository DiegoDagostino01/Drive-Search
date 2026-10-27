"""Benchmark harness for drive_search.run_search (Phase 0).

Examples:
  python bench/run_bench.py --make-corpus "%TEMP%\\drive_search_bench_corpus" --files 3000
  python bench/run_bench.py --root "%TEMP%\\drive_search_bench_corpus" --content --processes 12
"""
from __future__ import annotations

import argparse
import cProfile
import datetime as dt
import json
import multiprocessing
import os
import pstats
import random
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Pre-parse --engine-path so the chosen drive_search copy is the one imported below.
_engine_path = argparse.ArgumentParser(add_help=False)
_engine_path.add_argument("--engine-path")
sys.path.insert(0, _engine_path.parse_known_args()[0].engine_path or str(REPO_ROOT))

import drive_search  # noqa: E402
from drive_search import config as engine_config  # noqa: E402
from drive_search.config import DEFAULT_SCAN_WORKERS, DEFAULT_WORKERS  # noqa: E402
from drive_search.main import run_search  # noqa: E402
from drive_search.models import parse_queries  # noqa: E402

# Engines before T2.5 have no content-process default; fall back to thread mode.
ENGINE_CONTENT_PROCESSES = getattr(engine_config, "DEFAULT_CONTENT_PROCESSES", 0)

DEFAULT_CORPUS = Path(tempfile.gettempdir()) / "drive_search_bench_corpus"
MANIFEST = ".bench_manifest.json"
PART = "39-0097-5QTP"
PART_FOLDER = "39-0097-5010"
N_VALVE_PUMP = 20
WORDS = [
    "alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "gamma", "hotel",
    "motor", "frame", "bracket", "housing", "cable", "sensor", "gear", "shaft",
    "spec", "review", "release", "drawing", "test", "report", "data", "batch",
]
LOREM = (
    "the quick brown fox reviews assembly tolerance and torque limits "
    "for the housing bracket under standard load"
).split()


def _text(rng: random.Random, n_words: int) -> str:
    return " ".join(rng.choice(LOREM) for _ in range(n_words))


def _valve_pump_text() -> str:
    # valve x65 early (past the 50-occurrence per-query cap), pump only near the end.
    head = [f"valve inspection step {k}" for k in range(65)]
    return "\n".join(head + ["filler line"] * 5 + ["pump calibration complete"]) + "\n"


def make_corpus(out: Path, n_files: int, seed: int) -> None:
    import docx
    import fitz
    import openpyxl
    from pptx import Presentation
    from pptx.util import Inches

    out = out.resolve()
    if out == REPO_ROOT or REPO_ROOT in out.parents:
        sys.exit(f"Refusing to write the corpus inside the repo: {out}")
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)

    folders: list[Path] = []
    for _ in range(max(50, n_files // 15)):
        parts = [f"{rng.choice(WORDS)}_{rng.randint(1, 99)}" for _ in range(rng.randint(3, 6))]
        roll = rng.random()
        if roll < 0.10:
            parts[rng.randrange(len(parts))] = PART_FOLDER
        elif roll < 0.12:
            parts[-1] = f"{PART}_set"
        folders.append(Path(*parts))

    counts = {"part_in_name": 0, "part_in_folder": 0, "part_in_content": 0, "reprime_in_content": 0}
    kinds: dict[str, int] = {}
    planted: list[str] = []

    for i in range(n_files):
        folder = rng.choice(folders)
        if i < N_VALVE_PUMP:
            kind, ext, stem, extra = "text", ".txt", f"cap_probe_{i:02d}", []
        else:
            roll = rng.random()
            kind = ("text" if roll < 0.40 else "pdf" if roll < 0.55 else "docx" if roll < 0.70
                    else "xlsx" if roll < 0.85 else "pptx" if roll < 0.90 else "other")
            ext = {
                "text": rng.choices([".txt", ".csv", ".log"], [60, 25, 15])[0],
                "pdf": ".pdf", "docx": ".docx", "xlsx": ".xlsx", "pptx": ".pptx",
                "other": rng.choice([".prt", ".dwg", ".png"]),
            }[kind]
            stem = f"{rng.choice(WORDS)}_{i:05d}"
            if rng.random() < 0.01:
                stem += f"_{PART}"
                counts["part_in_name"] += 1
            extra = []
            if rng.random() < 0.03:
                extra.append(PART)
                counts["part_in_content"] += 1
            if rng.random() < 0.03:
                extra.append("reprime")
                counts["reprime_in_content"] += 1
        if any(PART in part for part in folder.parts):
            counts["part_in_folder"] += 1

        path = out / folder / f"{stem}{ext}"
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == "text":
            if i < N_VALVE_PUMP:
                body = _valve_pump_text()
                planted.append(path.relative_to(out).as_posix())
            else:
                body = "\n".join(_text(rng, 12) for _ in range(rng.randint(3, 40)))
                body += "\n" + " ".join(extra) + "\n"
            path.write_text(body, encoding="utf-8")
        elif kind == "pdf":
            doc = fitz.open()
            for _ in range(rng.randint(1, 5)):
                page = doc.new_page()
                page.insert_textbox(fitz.Rect(72, 72, 540, 770), _text(rng, 60), fontsize=9)
            if extra:
                doc[0].insert_textbox(fitz.Rect(72, 780, 540, 820), " ".join(extra), fontsize=9)
            doc.save(path)
            doc.close()
        elif kind == "docx":
            d = docx.Document()
            for _ in range(rng.randint(5, 30)):
                d.add_paragraph(_text(rng, 15))
            if extra:
                d.add_paragraph(" ".join(extra))
            table = d.add_table(rows=3, cols=3)
            for row in table.rows:
                for cell in row.cells:
                    cell.text = rng.choice(WORDS)
            d.save(path)
        elif kind == "xlsx":
            wb = openpyxl.Workbook()
            wb.remove(wb.active)
            for s in range(rng.randint(2, 4)):
                ws = wb.create_sheet(f"Sheet{s + 1}")
                for _ in range(rng.randint(20, 100)):
                    ws.append([rng.choice(WORDS), rng.randint(1, 999), _text(rng, 4)])
                if s == 0 and extra:
                    ws.append(["note", " ".join(extra)])
            wb.save(path)
        elif kind == "pptx":
            prs = Presentation()
            for _ in range(2):
                slide = prs.slides.add_slide(prs.slide_layouts[6])
                box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
                box.text_frame.text = _text(rng, 20) + " " + " ".join(extra)
            prs.save(path)
        else:  # non-content files: exercise filename-only paths
            path.write_bytes(rng.randbytes(rng.randint(1024, 20480)))
        kinds[kind] = kinds.get(kind, 0) + 1

    manifest = {"seed": seed, "files": n_files, "kinds": kinds,
                "counts": counts, "valve_pump_planted": planted}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"corpus: {out}\nkinds: {kinds}\ncounts: {counts}\nplanted valve/pump: {len(planted)}")


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def load_planted(roots: list[Path]) -> set[str]:
    planted: set[str] = set()
    for root in roots:
        manifest = root / MANIFEST
        if manifest.exists():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            planted.update(_norm(root / rel) for rel in data["valve_pump_planted"])
    return planted


class _ContentTally:
    """Counts content reads started in thread mode (fed by the monkeypatch below)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.files = 0
        self.bytes = 0

    def add(self, size: int) -> None:
        with self._lock:
            self.files += 1
            self.bytes += size


TALLY = _ContentTally()


def _install_content_tally(process_mode: bool) -> bool:
    """Hook the parent-side read so content bytes are counted. Returns False if unhookable."""
    import drive_search.main as engine_main

    if process_mode:
        # Hook _read_bytes, not _content_match: the pool pickles _content_match by name.
        if not hasattr(engine_main, "_read_bytes"):
            return False  # pre-T2.3 engine: children read the file, parent never sees bytes
        original_read = engine_main._read_bytes

        def counted_read(entry):
            data = original_read(entry)
            if data is not None:
                TALLY.add(len(data))
            return data

        engine_main._read_bytes = counted_read
        return True

    original = engine_main._content_match

    def counted(entry, queries):
        TALLY.add(entry.size_bytes)
        return original(entry, queries)

    engine_main._content_match = counted
    return True


def run_once(roots, queries, content, processes, kwargs, time_limit=None) -> dict:
    events: list[tuple[float, str, int, int | None]] = []
    cancelled = False
    t0 = time.perf_counter()

    def on_progress(p) -> None:
        events.append((time.perf_counter(), p.phase, p.processed, p.total))

    def should_cancel() -> bool:
        nonlocal cancelled
        if time_limit is not None and time.perf_counter() - t0 >= time_limit:
            cancelled = True
        return cancelled

    TALLY.reset()
    cpu0 = time.process_time()
    results = run_search(queries=queries, roots=roots, content=content, processes=processes,
                         show_progress=False, on_progress=on_progress,
                         should_cancel=should_cancel, **kwargs)
    t_end = time.perf_counter()
    cpu = time.process_time() - cpu0
    wall = t_end - t0

    reading = [e for e in events if e[1] == "reading"]
    scanning_final = [e for e in events if e[1] == "scanning" and e[3] is not None]
    scan_end = reading[0][0] if reading else (scanning_final[-1][0] if scanning_final else t_end)
    read_end = reading[-1][0] if reading else scan_end
    thread_content = content and not processes
    return {
        "wall": wall,
        "cpu": cpu,
        "cpu_util": cpu / (wall * (os.cpu_count() or 1)) if wall else 0.0,
        "scan": scan_end - t0,
        "read": read_end - scan_end,
        "rank": t_end - read_end,
        "files": scanning_final[-1][2] if scanning_final else 0,
        "content_files": TALLY.files if thread_content else (reading[0][3] if reading else 0),
        "content_bytes": TALLY.bytes if content else 0,
        "cancelled": cancelled,
        "results": len(results),
        "paths": {_norm(m.path) for m in results},
    }


def peak_memory(fn) -> tuple[float, str]:
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        proc = psutil.Process()
        peak = [proc.memory_info().rss]
        stop = threading.Event()

        def sample() -> None:
            while not stop.is_set():
                peak[0] = max(peak[0], proc.memory_info().rss)
                stop.wait(0.05)

        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        try:
            fn()
        finally:
            stop.set()
            sampler.join()
        return peak[0] / 2**20, "psutil RSS"
    tracemalloc.start()
    try:
        fn()
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak_bytes / 2**20, "tracemalloc, Python heap only"


def main() -> None:
    ap = argparse.ArgumentParser(description="Benchmark drive_search.run_search.")
    ap.add_argument("--make-corpus", metavar="DIR", help="generate a deterministic corpus in DIR")
    ap.add_argument("--files", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--root", action="append", help="repeatable; default: the corpus dir")
    ap.add_argument("--query", default=PART)
    ap.add_argument("--content", action="store_true")
    ap.add_argument("--processes", type=int, default=None,
                    help="parse pool size; 0 = threads; default: engine default for content, 0 otherwise")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--scan-workers", type=int)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--profile", metavar="OUT.prof")
    ap.add_argument("--label", default="", help="notes column text")
    ap.add_argument("--task", default="bench", help="Task column text")
    ap.add_argument("--engine-path", metavar="DIR", help="import drive_search from DIR instead of the repo")
    ap.add_argument("--time-limit", type=float, metavar="SECONDS", help="cancel each run after SECONDS")
    ap.add_argument("--skip-peak", action="store_true", help="skip the extra memory-measurement run")
    ap.add_argument("--corpus-label", help="Corpus column text (default: root folder name)")
    ap.add_argument("--index-path", metavar="DB", help="use a content index at DB (shared across repeats)")
    args = ap.parse_args()
    print(f"engine: {drive_search.__file__}")

    if args.make_corpus:
        make_corpus(Path(args.make_corpus), args.files, args.seed)
        return

    roots = [Path(r) for r in (args.root or [str(DEFAULT_CORPUS)])]
    queries = parse_queries(args.query)
    kwargs = {}
    if args.workers is not None:
        kwargs["workers"] = args.workers
    if args.scan_workers is not None:
        kwargs["scan_workers"] = args.scan_workers
    index = None
    if args.index_path:
        from drive_search.index import ContentIndex
        index = ContentIndex(Path(args.index_path))
        kwargs["index"] = index

    processes = args.processes if args.processes is not None else (
        ENGINE_CONTENT_PROCESSES if args.content else 0)

    def run():
        return run_once(roots, queries, args.content, processes, kwargs, args.time_limit)

    bytes_hooked = _install_content_tally(bool(processes)) if args.content else False
    runs: list[dict] = []
    for _ in range(args.repeat):
        runs.append(run())
        if runs[-1]["cancelled"]:
            break  # cancelled reads may still drain; don't start another pass on top of them
    if index is not None:
        index.close()
    keys = ("wall", "scan", "read", "rank", "cpu", "cpu_util", "content_bytes")
    med = {k: statistics.median(r[k] for r in runs) for k in keys}
    first = runs[0]
    fps = first["files"] / med["wall"] if med["wall"] else 0.0
    mbps = med["content_bytes"] / 2**20 / med["wall"] if med["wall"] else 0.0
    cancelled_any = any(r["cancelled"] for r in runs)
    workers = args.workers or DEFAULT_WORKERS
    scan_workers = args.scan_workers or DEFAULT_SCAN_WORKERS
    if args.skip_peak:
        peak_mb, peak_src = None, "not measured"
    else:
        peak_mb, peak_src = peak_memory(run)

    if not args.content:
        mode = "filename-only"
    elif processes:
        mode = f"content processes={processes} io_workers={workers}"
    else:
        mode = f"content threads workers={workers}"
    corpus = args.corpus_label or (roots[0].name if len(roots) == 1 else f"{len(roots)} roots")

    print(f"\nmode={mode} scan_workers={scan_workers} query={args.query!r} roots={[str(r) for r in roots]}")
    print(f"time_limit={args.time_limit} cpu_count={os.cpu_count()}")
    print(f"{'run':<5}{'files':>8}{'wall s':>9}{'files/s':>9}{'cpu s':>8}{'cpu_util':>10}"
          f"{'content':>9}{'MB':>9}{'MB/s':>8}{'cancel':>8}")
    for i, r in enumerate(runs, 1):
        rmb = r["content_bytes"] / 2**20
        rfps = r["files"] / r["wall"] if r["wall"] else 0.0
        rmbps = rmb / r["wall"] if r["wall"] else 0.0
        print(f"{i:<5}{r['files']:>8}{r['wall']:>9.2f}{rfps:>9.1f}{r['cpu']:>8.2f}{r['cpu_util']:>10.3f}"
              f"{r['content_files']:>9}{rmb:>9.1f}{rmbps:>8.2f}{str(r['cancelled']):>8}")
    print(f"\n{'stage':<8}{'median s':>10}")
    for k in ("scan", "read", "rank", "wall", "cpu"):
        print(f"{k:<8}{med[k]:>10.3f}")
    print(f"cpu_util={med['cpu_util']:.3f}  content MB={med['content_bytes'] / 2**20:.1f}  MB/s={mbps:.2f}"
          f"{'' if bytes_hooked else '  (bytes n/c: engine has no parent-side read)'}")
    print(f"files/s={fps:.1f}  peak={'n/c' if peak_mb is None else f'{peak_mb:.1f} MB'} ({peak_src})")
    print(f"files scanned={first['files']} content files={first['content_files']} "
          f"results={first['results']} runs={len(runs)}/{args.repeat} cancelled={cancelled_any}")

    if args.content and "valve" in args.query.lower() and "pump" in args.query.lower():
        planted = load_planted(roots)
        if planted:
            found = len(planted & first["paths"])
            print(f"planted valve/pump files found: {found}/{len(planted)}")

    bytes_note = (f"content {med['content_bytes'] / 2**20:.1f} MB, {mbps:.2f} MB/s" if bytes_hooked
                  else "content bytes n/c")
    notes = (f"{args.label}; scan {med['scan']:.1f} / read {med['read']:.1f} / rank {med['rank']:.1f} s; "
             f"cpu {med['cpu']:.1f} s, cpu_util {med['cpu_util']:.3f}; "
             f"{bytes_note}; "
             f"scan_workers={scan_workers} workers={workers if args.content else 'n/a'}; "
             f"time_limit={args.time_limit}; cancelled={cancelled_any}; "
             f"runs {len(runs)}/{args.repeat} median; peak {peak_src}")
    peak_cell = "n/c" if peak_mb is None else f"{peak_mb:.0f}"
    print("\n| Date | Task | Mode | Corpus | Files | Wall (s) | Files/s | Peak RSS (MB) | Notes |")
    print("|------|------|------|--------|-------|----------|---------|---------------|-------|")
    print(f"| {dt.date.today().isoformat()} | {args.task} | {mode} | {corpus} | {first['files']} | "
          f"{med['wall']:.2f} | {fps:.0f} | {peak_cell} | {notes} |")

    if args.profile:
        prof = cProfile.Profile()
        prof.enable()
        run()
        prof.disable()
        prof.dump_stats(args.profile)
        print(f"\nprofile written: {args.profile}")
        pstats.Stats(prof).sort_stats("cumulative").print_stats(20)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
