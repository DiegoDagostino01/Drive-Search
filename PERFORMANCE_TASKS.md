# Performance Task List

Efficiency roadmap for `drive-search`. Executed by the `perf-orchestrator` agent,
which delegates each task to the owning sub-agent listed below.

**Rules for every task**

- Follow [ARCHITECTURE.md](ARCHITECTURE.md): PySide6 only under `drive_search/gui/`;
  engine modules stay plain Python.
- Keep public signatures of `run_search()`, `SearchViewModel`, and the CLI stable
  unless the task says otherwise.
- `python -m unittest discover -s tests` must pass after every task.
- Measure against the Phase 0 baseline; a "speed-up" without numbers is not done.
- Update `VERSION_HISTORY.md` only for user-visible behaviour changes.

**Status legend:** `[ ]` todo · `[~]` in progress · `[x]` done · `[-]` dropped

---

## Phase 0 — Measure first

Owner: `perf-benchmarker`

- [x] **T0.1 Benchmark harness.** Add `bench/run_bench.py` that builds (or points at)
  a fixed corpus and times `run_search()` per stage: scan, filename match, content
  read, rank. Report wall time, files/sec, and peak RSS.
  - Accept: script runs with `python bench/run_bench.py --root <path>`; prints a
    table; no new runtime dependency for the engine.
- [x] **T0.2 Baseline.** Record results for filename-only, content (threads), and
  content (`processes=N`) on a local corpus and, if available, one UNC share.
  Save `cProfile` top-20 per mode.
  - Accept: numbers appended to the **Benchmark Log** section below.

## Phase 1 — Correctness bugs that also cost speed

Owner: `engine-correctness-fixer`

- [x] **T1.1 Per-needle occurrence cap.** `ContentMatcher.search_all`
  ([base.py](drive_search/matchers/base.py)) caps per *query*; a frequent term A can
  exhaust the cap before term B is ever seen, dropping valid AND matches.
  - Accept: cap per `(query, needle)`; early exit only when every needle is capped;
    new test proving a late-occurring second needle is still found.
- [x] **T1.2 Right-size the cap.** Ranking only uses ≤5 content hits
  (`SCORE_CONTENT_CAP = 50`, 10 per hit; evidence shows 5). Replaced
  `MAX_OCCURRENCES_PER_FILE` with `MAX_OCCURRENCES_PER_NEEDLE = 5`.
  - Accept: ranker tests unchanged and passing; fewer `Match` objects per file.
- [-] **T1.3 Stop triple-scanning XLSX / DOCX.** *(Dropped: row and label/value segments are tested
  features; per-needle cap (T1.2) bounds the duplicate cost. Parser speed handled in Phase 4.)* [xlsx.py](drive_search/matchers/xlsx.py)
  yields cell + row + label/value for the same text; [docx.py](drive_search/matchers/docx.py)
  yields cell + row. Emit one searchable segment per row and resolve the cell
  location from the hit offset.
  - Accept: same locations reported for single-cell hits; cross-cell phrase hits
    still found; no duplicate matches for one occurrence.
- [x] **T1.4 Dedupe overlapping roots.** *(Reassigned to `pipeline-concurrency-engineer`: same file as Phase 2.)* In `run_search`, drop roots that are
  descendants of another root (case-insensitive, normalised).
  - Accept: test with `T:\` + `T:\Projects` scans each file once.

## Phase 2 — Pipeline structure

Owner: `pipeline-concurrency-engineer` · Depends on: Phase 0

- [x] **T2.1 Bounded in-flight content work.** [main.py](drive_search/main.py) submits
  every content future during the scan and drains only afterwards. Bound
  in-flight futures (semaphore / `wait(FIRST_COMPLETED)`) and drain as you go.
  - Accept: peak memory flat w.r.t. drive size; content matches stream live
    during scanning; cancellation still returns partial results.
- [x] **T2.2 Throttle progress at the source.** Emit `SearchProgress` every N files
  or T ms inside the engine instead of per file.
  - Accept: `tests/test_progress.py` passes; final progress event still emitted.
- [-] **T2.3 Split I/O from parsing.** *(Reverted by F11: ABBA ×2 on T:\Projects\787 gave 8.1% gain, below the 10% gate. Pool workers read + parse again; the index miss path still reads in the parent.)* *(Implemented; network gain NOT proven: pre-T2.3 process mode 53 s vs 53–58 s after on T:\Projects\787 (different sessions, not interleaved); local corpus +25% slower. The "2.15× vs HEAD" A/B also includes T2.1 etc. — see F11.)* *(Approved by user after UNC benchmark.)* *(Re-opened after UNC benchmark, gated on T2.5: only if T2.5 leaves a large gap to the 57–61 MB/s raw-read ceiling. Local corpus was unrepresentative — tiny generated PDFs.)* Threads read bytes (GIL released); a
  process pool sized to CPU count parses. Keep the existing `processes=` option
  working.
  - Accept: benchmark shows improvement on Excel/Word-heavy corpus; read budget
    still enforced.
- [x] **T2.4 Move `tqdm` out of the engine.** Progress bars belong in `cli.py`.
  - Accept: `main.py` no longer imports `tqdm`; CLI output unchanged.
- [x] **T2.5 Process pool by default for content search (GUI + CLI).** UNC benchmark on
  `T:\Projects\787` (2.1 GB of content): threads 7.9–11.6 MB/s at ~1.4 cores busy (GIL-bound);
  `processes=12` 39 MB/s; raw read ceiling 57–61 MB/s. The GUI never passes `processes`.
  Default `processes = os.cpu_count()` for content searches in viewmodel and CLI; add
  `multiprocessing.freeze_support()` to the GUI entry point; lower `DEFAULT_WORKERS` (96 → 32;
  32 threads beat 96 on the share). Keep `--processes 0` as an opt-out for thread mode.
  - Accept: UNC content MB/s ≥ 3× thread mode; Stop still prompt; no orphan worker
    processes after the GUI window closes; offscreen GUI tests pass.

## Phase 3 — Matching CPU cost

Owner: `matching-optimizer` · Depends on: T1.1 · T3.4–T3.6 re-prioritised: whole-T:\ filename scan runs at ~17k files/s with cpu_util 0.11 (~1.3 cores, GIL-bound) over 5.15M+ files

- [x] **T3.1 Casefold each segment once** per case-sensitivity, not per needle. *(Matcher loop −75% in micro-benchmark; equivalence-tested against an oracle.)*
- [-] **T3.2 Single-pass multi-needle search.** *(Skipped: no exact-equivalent single-pass approach found.)* *(Optional: only if each needle is still matched
  independently — an alternation regex drops overlapping needles like `shut` inside `"shut off"`.)*
  One compiled alternation regex (or
  Aho-Corasick) per query instead of one `find` loop per needle.
- [-] **T3.3 File-level AND prefilter.** *(Dropped: unsafe — AND coverage combines filename,
  folder and content hits, so a content-only all-needles check would drop valid files.)* Check all needles are present before
  building snippets/locations.
- [x] **T3.4 Folder matching once per directory.** *(Per-matcher LRU of parent outcomes; 1.45–1.77× in micro-benchmark; HEAD-oracle equivalence tests.)* Cache parent-path match results
  in `FilenameMatcher` (or pass directory context from the scanner) instead of
  re-casefolding `str(path.parent)` per file.
- [x] **T3.5 Lazy `Path` construction in the scanner.** Build `Path` only for
  accepted files.
- [x] **T3.6 Batch per-directory output** *(Batches of ≤512 entries; buffer bounded by entries at HEAD's `max(2000, scan_workers*256)`. Phase 3 combined on T:\Projects filename-only: 90.2 → 70.2 s median (B/A 0.78, ABBA ×2), CPU per file −9–11%, results identical.)* in the parallel walker queue.
  - Accept (all T3.x): identical result sets on the benchmark corpus; measurable
    CPU reduction in the profile; existing filename/content tests pass.

## Phase 4 — Faster parsers

Owner: `parser-migrator` · Depends on: none (T1.3 dropped)

- [x] **T4.1 `python-calamine` for XLSX/XLS** *(XLSX only; `.xls` stays on xlrd. Error cells recovered from sheet XML; counted zip-bomb budget + 1000:1 ratio guard.)* (Rust-backed). Replaces openpyxl/xlrd
  in matchers only.
- [x] **T4.2 Streamed DOCX/PPTX XML.** *(Hardened lxml parser: no entities/DTD/network; 256 MiB per-part cap. python-docx/python-pptx moved to `dev` extra.)* `zipfile` + `lxml.iterparse` over
  `<w:t>` / `<a:t>` instead of building python-docx / python-pptx object models.
- [-] **T4.3 PDF extraction flags.** *(Dropped: best variant +5.8%, below 10% gate; PyMuPDF 1.28.0.)* Benchmark `get_text` flags in PyMuPDF.
  - Accept (all T4.x): same locations format; corrupt-file tests still return `[]`
    without raising; dependency changes reflected in `pyproject.toml` and
    `requirements.txt`.

## Phase 5 — Persistent index

Owner: `index-architect` · Depends on: Phases 1–3

- [x] **T5.1 Content cache.** *(Schema v2: joined-text prefilter; warm 7–9× faster than no-index same-session on T:\Projects\787; DB 98.5 MB for 2.1 GB of documents.)* New `drive_search/index.py` (no Qt): SQLite + FTS5
  keyed by `(path, size, mtime)` storing extracted segments; unchanged files are
  never re-parsed.
- [-] **T5.2 Directory listing cache** *(Deferred: listing T:\Projects\787 takes 0.54 s of a ~55 s content search.)* with safe invalidation (folder mtime is
  unreliable on SMB for content changes — document the trade-off).
- [x] **T5.3 Controls.** *(CLI `--index/--rebuild-index/--clear-index/--index-path/--index-max-size`; GUI "Use content index" checkbox + "Index…" menu with stats and Clear. Size cap is config-only in the GUI.)* CLI flags and GUI options: use index, rebuild, size cap.
  - Accept: second identical search on unchanged corpus is ≥5× faster; stale
    entries detected on size/mtime change; index file path is user-local and
    never inside the searched tree.

## Phase 6 — GUI

Owner: `gui-model-engineer` · Depends on: none (file-disjoint from T2.1)

- [x] **T6.1 Model/view results table.** Replace `QTableWidget` in
  [main_window.py](drive_search/gui/main_window.py) with `QAbstractTableModel` +
  `QTableView`; batch inserts via `beginInsertRows`.
  - Accept: live updates smooth at ≥10k rows; double-click open, export,
    and help dialog unchanged; offscreen Qt tests pass. (Sorting was never enabled
    in the original table; not added.)

### Wave 1 follow-ups (low severity, from review)

- [x] F1 `main.py` `_await_done`: return early when `pending` is empty (unreachable today).
- [x] F2 `tests/test_pipeline.py` cancel test asserts `doc000.txt`; scandir order is
  not guaranteed off NTFS — assert subset instead.
- [-] F3 `matchers/base.py`: case-insensitive needle dedupe *(skipped: ranker AND coverage keys
  on raw needles, so deduping `Pump`/`pump` would drop files; trailing blank line removed)*.
- [x] F4 `gui/main_window.py` `_on_search`: reset `self._reading_base = 0`.
- [x] F5 Process exit still joins in-flight parse workers after a cancel (cancel itself
  returns promptly). *(Resolved by T2.5: workers are terminated on cancel.)*
- [x] F6 Watch: threads mode B/A was 1.20 after Wave 1 — *resolved: Wave 2 A/B B/A = 0.20, ranges disjoint.*

### Wave 2 follow-ups

- [x] F7 `matchers/base.py`: per-segment `all(...)` replaced by a remaining-keys counter, capped
  needles pruned, `in` precheck before `_find_all` (match loop 7–8× faster in micro-benchmark).
- [-] F8 *(Deferred: XLSX is <18% of bytes on the share; profile first if XLSX-heavy trees get slow.)* `matchers/xlsx.py`: per-cell Python loop (`_iter_segments` + `_cell_text`) is now the
  top hotspot; and the zip pre-check decompresses every member once before calamine.
  Investigate pre-checking via a single counted pass only over members calamine reads.
- [x] F9 Ranking: `Pump pump` (case variants) double-counts one occurrence — needs ranker
  coverage on normalised needles (ranker + live stream change).
- [-] F10 *(Accepted as is.)* XLSX workbook bytes now held in memory per read (bounded by the 5 MB content cap
  and the read budget) — acceptable; revisit if the content cap is raised.

### T2.3/T2.5 follow-ups

- [x] F5 Worker processes are now terminated on cancel (T2.5).
- [x] F11 *(Done: T2.3 on 65.2 s vs off 70.9 s median, B/A 1.09 → T2.3 reverted.)* Interleaved A/B of T2.3 on vs off on the same tree (add a private toggle, e.g.
  `_PARENT_READS`), `T:\Projects\787`, ABBA ×2. Revert T2.3 if gain < 10%.
- [-] F12 *(Deferred: no further pipeline work planned; do this first if it is.)* Default process mode reaches ~60% of the 57–61 MB/s raw ceiling; profile a child
  process (PDF/PPTX/DOCX = 82% of bytes on the share) before further pipeline work.
- [x] F13 `gui/main_window.py` `closeEvent`: if the worker is still running after 5 s the
  window closes anyway — consider `event.ignore()` or detaching the worker.
- [x] F14 `tests/test_gui_window.py` contains a no-op `assertTrue(True)`.

### Phase 5 follow-ups

- [x] F15 Index hit path inflates up to 64 MiB of text in `lookup()` before reserving it on the
  read budget — reserve first (worst case today: workers × 64 MiB transiently).
- [x] F16 `main_window.py` `_IndexStatsSignals` is a parentless QObject — parent it to the window.
- [-] F17 *(Deferred: warm index is already 7–9× faster than no-index; revisit on user reports.)* Warm index searches spend 5–13 s single-threaded in lookup + prefilter (decompress +
  casefold of joined text). Options: store a pre-casefolded text blob, or run hits in the pool.
- [x] F18 Snippet offsets drift when casefold changes length (`ß`, `İ`) — pre-existing.

### Phase 3 follow-ups

- [x] F19 *(Done: `GetDriveTypeW` per root; fixed drives default to `LOCAL_SCAN_WORKERS = 2`, remote/UNC/unknown keep 24; explicit `--scan-workers` wins. Scan files/s at 1/2/4/24 workers: generated 200k flat 100k/79k/67k/62k; `C:\Windows` 204k 8.7k/10.6k/10.8k/10.9k.)* Local disk: 24 scan workers are ~2.4× slower than 1 (47k vs 113k files/s on 200k
  local files); on the share 24 workers are ~7× faster. Consider fewer scan workers for local
  drives (e.g. detect fixed vs network drive via `GetDriveTypeW`).
- [-] F20 *(Deferred with T5.2: only if whole-drive filename searches turn out to be common.)* Whole-T:\ filename-only is still ~13k files/s (≈10+ min for 5M+ files). Next lever is
  a filename/listing index (T5.2) if whole-drive filename searches are common.

## Phase 7 — Rust decision gate (optional)

Owner: `perf-orchestrator` (decision) · Depends on: Phases 0–5

- [x] **T7.1 Go / no-go.** *(NO-GO, 2026-10-27. Content search on the share runs at ~32 MB/s (62–71 s
  for 2.1 GB, ~55% of the raw-read ceiling); the gap is child-process document parsing (F12),
  which a Rust scanner/filename matcher would not touch; parent CPU is ~7 s after F11. Local scanning
  is limited by directory listing, not Python matching (`C:\Windows` 8.7–10.9k files/s at any
  worker count). Whole-drive filename speed needs a listing index (F20), not Rust. Revisit only if
  a profile shows the matcher > 50% of CPU on a local drive.)* Re-run benchmarks. Only if scanning or matching is still
  CPU-bound on local disks, scope a PyO3 + maturin extension for scanner +
  filename matcher (`jwalk`, `aho-corasick`). A full Rust rewrite is out of scope
  unless explicitly approved by the user.

---

## Benchmark Log

Harness: `python bench/run_bench.py --root "$env:TEMP\drive_search_bench_corpus" [--content] [--processes N] --repeat 3`.
Corpus: 3000 generated files (+1 manifest), seed default, 12-core machine.

Measurement caveats:
- "scan" includes inline filename matching (they run in the same loop).
- "Peak (MB)" is `tracemalloc` Python heap, not OS RSS (`psutil` not installed).
  Process-mode rows count the parent only, so they are **not comparable** to thread rows.
- cProfile only sees the main thread; for worker-heavy modes use `tottime`, not `cumtime`.
- Cap probe: 20 `cap_probe_XX.txt` files with `valve` x65 then `pump` once;
  query `valve pump` should find 20/20. Baseline finds 0/20 (T1.1 bug).

| Date | Task | Mode | Corpus | Files | Wall (s) | Files/s | Peak (MB) | Notes |
|------|------|------|--------|-------|----------|---------|---------------|-------|
| 2026-10-26 | T0.2 baseline | filename-only | drive_search_bench_corpus | 3001 | 0.16 | 19315 | 1 | query valve pump; 0 results (cap probe filename-neutral, filename no longer satisfies AND); scan 0.2 / read 0.0 / rank 0.0 s; median of 3; peak tracemalloc heap only; UNC: not measured |
| 2026-10-26 | T0.2 baseline | content threads workers=96 | drive_search_bench_corpus | 3001 | 22.10 | 136 | 63 | query valve pump; 1 result; planted valve/pump found 0/20 (cap bug probe, filename-neutral); scan 1.1 / read 21.0 / rank 0.0 s; median of 3; peak tracemalloc heap only; UNC: not measured |
| 2026-10-26 | T0.2 baseline | content processes=12 | drive_search_bench_corpus | 3001 | 11.33 | 265 | 8 | query valve pump; 1 result; planted valve/pump found 0/20 (cap bug probe, filename-neutral); scan 1.9 / read 8.6 / rank 0.7 s; median of 3; peak tracemalloc parent only, child procs excluded; UNC: not measured |
| 2026-10-26 | T0.2 baseline | filename-only | drive_search_bench_corpus | 3001 | 0.17 | 17716 | 1 | query 39-0097-5QTP; 159 results; scan 0.2 / read 0.0 / rank 0.0 s; median of 3; peak tracemalloc heap only; UNC: not measured |
| 2026-10-26 | T0.2 baseline | content threads workers=96 | drive_search_bench_corpus | 3001 | 21.77 | 138 | 70 | query 39-0097-5QTP; 240 results; 2725 content files; scan 1.1 / read 20.6 / rank 0.0 s; median of 3; peak tracemalloc heap only; UNC: not measured |
| 2026-10-26 | T0.2 baseline | content processes=12 | drive_search_bench_corpus | 3001 | 10.48 | 286 | 8 | query 39-0097-5QTP; 240 results; scan 1.9 / read 7.9 / rank 0.7 s; median of 3; peak tracemalloc parent only, child procs excluded; UNC: not measured |
| 2026-10-26 | Wave 1 (T1.1,T1.2,T1.4,T2.1,T2.2,T2.4,T6.1) | filename-only | drive_search_bench_corpus | 3001 | 0.22 | 13815 | 0 | query valve pump; 0 results (baseline 0); planted valve/pump found 0/20 (0 results); scan 0.2 / read 0.0 / rank 0.0 s; median of 3; peak 0.5 MB exact, tracemalloc heap only; UNC: not measured |
| 2026-10-26 | Wave 1 (T1.1,T1.2,T1.4,T2.1,T2.2,T2.4,T6.1) | content threads workers=96 | drive_search_bench_corpus | 3001 | 20.77 | 145 | 59 | query valve pump; 21 results (baseline 1); planted valve/pump found 20/20 (baseline 0/20); 2725 content files; scan 18.3 / read 2.5 / rank 0.0 s; median of 3; peak 58.9 MB exact, tracemalloc heap only; UNC: not measured |
| 2026-10-26 | Wave 1 (T1.1,T1.2,T1.4,T2.1,T2.2,T2.4,T6.1) | content processes=12 | drive_search_bench_corpus | 3001 | 16.88 | 178 | 1 | query valve pump; 21 results (baseline 1); planted valve/pump found 20/20 (baseline 0/20); scan 15.8 / read 0.2 / rank 0.9 s (reads now overlap scan, split not comparable to baseline); median of 3; peak 1.5 MB exact, tracemalloc parent only, child procs excluded; UNC: not measured |
| 2026-10-26 | Wave 1 (T1.1,T1.2,T1.4,T2.1,T2.2,T2.4,T6.1) | filename-only | drive_search_bench_corpus | 3001 | 0.25 | 11893 | 1 | query 39-0097-5QTP; 159 results (parity with baseline 159); scan 0.3 / read 0.0 / rank 0.0 s; median of 3; peak 0.6 MB exact, tracemalloc heap only; UNC: not measured |
| 2026-10-26 | Wave 1 (T1.1,T1.2,T1.4,T2.1,T2.2,T2.4,T6.1) | content threads workers=96 | drive_search_bench_corpus | 3001 | 25.92 | 116 | 61 | query 39-0097-5QTP; 240 results (parity with baseline 240); 2725 content files; scan 22.0 / read 3.3 / rank 0.0 s (reads now overlap scan, split not comparable to baseline); median of 3; peak 61.0 MB exact, tracemalloc heap only; UNC: not measured |
| 2026-10-26 | Wave 1 (T1.1,T1.2,T1.4,T2.1,T2.2,T2.4,T6.1) | content processes=12 | drive_search_bench_corpus | 3001 | 11.51 | 261 | 1 | query 39-0097-5QTP; 240 results (parity with baseline 240); scan 10.7 / read 0.1 / rank 0.7 s (reads now overlap scan, split not comparable to baseline); median of 3; peak 1.5 MB exact, tracemalloc parent only, child procs excluded; UNC: not measured |
| 2026-10-26 | Wave 1 A/B vs HEAD | content processes=12 | drive_search_bench_corpus | 3001 | 13.79 | 218 | 7.9 | query valve pump; A = HEAD (`git archive` export); median of 3 interleaved rounds, range 10.10–14.07 s; planted valve/pump found 0/20; peak tracemalloc parent only; B/A see verdict below |
| 2026-10-26 | Wave 1 A/B vs HEAD | content processes=12 | drive_search_bench_corpus | 3001 | 10.09 | 297 | 1.5 | query valve pump; B = working tree (Wave 1); median of 3 interleaved rounds, range 9.61–14.29 s; planted valve/pump found 20/20; peak tracemalloc parent only; B/A 0.73, within noise (both bimodal ~10 s / ~14 s) |
| 2026-10-26 | Wave 1 A/B vs HEAD | content processes=12 | drive_search_bench_corpus | 3001 | 10.38 | 289 | 7.9 | query 39-0097-5QTP; A = HEAD; median of 3 interleaved rounds, range 9.74–12.75 s; peak tracemalloc parent only |
| 2026-10-26 | Wave 1 A/B vs HEAD | content processes=12 | drive_search_bench_corpus | 3001 | 10.06 | 298 | 1.5 | query 39-0097-5QTP; B = working tree; median of 3 interleaved rounds, range 9.66–12.72 s; B/A 0.97, within noise; peak tracemalloc parent only |
| 2026-10-26 | Wave 1 A/B vs HEAD | content threads workers=96 | drive_search_bench_corpus | 3001 | 20.14 | 149 | 67.4 | query 39-0097-5QTP; A = HEAD; median of 3 interleaved rounds, range 18.84–36.03 s (one 36.0 s outlier); peak tracemalloc heap only |
| 2026-10-26 | Wave 1 A/B vs HEAD | content threads workers=96 | drive_search_bench_corpus | 3001 | 24.14 | 124 | 59.8 | query 39-0097-5QTP; B = working tree; median of 3 interleaved rounds, range 20.80–24.76 s; B/A 1.20 on median but B range lies inside A range, within noise, not confirmed; peak tracemalloc heap only |
| 2026-10-27 | Wave 2 (T3.1,T4.1,T4.2) | filename-only | drive_search_bench_corpus | 3001 | 0.21 | 14328 | 1 | query valve pump; 0 results (baseline 0); filename-only, no content; scan 0.2 / read 0.0 / rank 0.0 s; median of 3; peak tracemalloc, Python heap only, child procs excluded; UNC: not measured |
| 2026-10-27 | Wave 2 (T3.1,T4.1,T4.2) | filename-only | drive_search_bench_corpus | 3001 | 0.25 | 12156 | 1 | query 39-0097-5QTP; 159 results (parity with baseline 159); scan 0.2 / read 0.0 / rank 0.0 s; median of 3; peak tracemalloc, Python heap only, child procs excluded; UNC: not measured |
| 2026-10-27 | Wave 2 (T3.1,T4.1,T4.2) | content threads workers=96 | drive_search_bench_corpus | 3001 | 5.41 | 555 | 5 | query valve pump; planted valve/pump expected 20/20 (baseline 0/20); scan 4.7 / read 0.7 / rank 0.0 s; median of 3; peak tracemalloc, Python heap only, child procs excluded; UNC: not measured |
| 2026-10-27 | Wave 2 (T3.1,T4.1,T4.2) | content threads workers=96 | drive_search_bench_corpus | 3001 | 5.23 | 574 | 5 | query 39-0097-5QTP; baseline 240 results; scan 4.6 / read 0.6 / rank 0.0 s; median of 3; peak tracemalloc, Python heap only, child procs excluded; UNC: not measured |
| 2026-10-27 | Wave 2 (T3.1,T4.1,T4.2) | content processes=12 | drive_search_bench_corpus | 3001 | 4.95 | 606 | 1 | query valve pump; planted valve/pump expected 20/20 (baseline 0/20); scan 4.4 / read 0.0 / rank 0.5 s; median of 3; peak tracemalloc, Python heap only, child procs excluded; UNC: not measured |
| 2026-10-27 | Wave 2 (T3.1,T4.1,T4.2) | content processes=12 | drive_search_bench_corpus | 3001 | 5.09 | 589 | 1 | query 39-0097-5QTP; baseline 240 results; scan 4.6 / read 0.0 / rank 0.5 s; median of 3; peak tracemalloc, Python heap only, child procs excluded; UNC: not measured |
| 2026-10-27 | Wave 2 A/B vs HEAD | content threads workers=96 | drive_search_bench_corpus | 3001 | 22.08 | 136 | n/c | query 39-0097-5QTP; A = HEAD (`git archive` re-export to ds_head); ABBA x6 interleaved, `--repeat 1`, median of 12, range 20.09–24.40 s; 240 results every run; peak not captured |
| 2026-10-27 | Wave 2 A/B vs HEAD | content threads workers=96 | drive_search_bench_corpus | 3001 | 4.43 | 677 | n/c | query 39-0097-5QTP; B = working tree; ABBA x6 interleaved, median of 12, range 3.53–6.62 s; B/A 0.20, ranges disjoint; 240 results every run; peak not captured |
| 2026-10-27 | Wave 2 A/B vs HEAD | content processes=12 | drive_search_bench_corpus | 3001 | 10.95 | 274 | n/c | query 39-0097-5QTP; A = HEAD (`git archive` re-export to ds_head); ABBA x6 interleaved, median of 12, range 9.61–14.49 s; 240 results every run; peak not captured |
| 2026-10-27 | Wave 2 A/B vs HEAD | content processes=12 | drive_search_bench_corpus | 3001 | 5.58 | 538 | n/c | query 39-0097-5QTP; B = working tree; ABBA x6 interleaved, median of 12, range 5.20–11.21 s (one 11.21 s outlier, other 11 runs 5.20–6.02 s); B/A 0.51; 240 results every run; peak not captured |
| 2026-10-27 | T0.2 UNC probe | filename-only | UNC T:\Projects\787 | 7711 | 0.73 | 10511 | n/c | Step1 size probe (first touch this session, treated as cold); scan 0.7 / read 0.0 / rank 0.0 s; cpu 1.5 s, cpu_util 0.174; content 0.0 MB; scan_workers=24; time_limit=120; cancelled=False; read-only T:\, peak not measured |
| 2026-10-27 | T0.2 UNC 787 | filename-only | UNC T:\Projects\787 | 7711 | 0.54 | 14364 | n/c | Step2a warm, runs 0.45/0.54/0.55 s; scan_workers=24; median of 3; cpu 1.9 s, cpu_util 0.310; cancelled=False; peak not measured |
| 2026-10-27 | T0.2 UNC 787 scan sweep | filename-only | UNC T:\Projects\787 | 7711 | 3.73 | 2068 | n/c | Step2b scan_workers=1; 1 run; cpu 1.2 s, cpu_util 0.026; peak not measured |
| 2026-10-27 | T0.2 UNC 787 scan sweep | filename-only | UNC T:\Projects\787 | 7711 | 0.60 | 12852 | n/c | Step2b scan_workers=8; 1 run; cpu 1.5 s, cpu_util 0.206; peak not measured |
| 2026-10-27 | T0.2 UNC 787 scan sweep | filename-only | UNC T:\Projects\787 | 7711 | 0.54 | 14219 | n/c | Step2b scan_workers=24; 1 run; cpu 1.8 s, cpu_util 0.269; peak not measured |
| 2026-10-27 | T0.2 UNC 787 scan sweep | filename-only | UNC T:\Projects\787 | 7711 | 0.56 | 13851 | n/c | Step2b scan_workers=64; 1 run; cpu 2.1 s, cpu_util 0.313; peak not measured |
| 2026-10-27 | T0.2 UNC 787 content | content threads workers=96 | UNC T:\Projects\787 | 7711 | 264.53 | 29 | n/c | Step2c query 39-0097-5QTP; 3279 content files, 2090.9 MB read, 7.90 MB/s; scan 83.8 / read 180.7 / rank 0.1 s; runs 256.1 s and 273.0 s; cpu 387.0 s, cpu_util 0.122; 0 results; time_limit=600; cancelled=False; peak not measured |
| 2026-10-27 | T0.2 UNC whole share | filename-only | UNC T:\ | 5154685 | 300.31 | 17164 | n/c | Step3 capped at 300 s (cancelled=True, lower bound); scan_workers=24; cpu 398.5 s, cpu_util 0.111; 11 filename results; total share size unknown; peak not measured |
| 2026-10-27 | T0.2 raw read ceiling | raw read threads=96 | UNC T:\Projects\787 | 3288 | 37.33 | 89 | n/c | run1 raw 96 threads (order 1); raw read, no parsing; walk 0.5 s, read 36.9 s; files_ok 3288/3288, errors 0; MB/s(read) 56.73, MB/s(walk+read) 56.03; cpu 14.5 s, cpu_util 0.032; threads=96; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T0.2 UNC 787 content | content processes=12 | UNC T:\Projects\787 | 7711 | 53.17 | 145 | n/c | run2 process pool processes=12 (order 2); scan 51.6 / read 1.2 / rank 0.4 s; cpu 7.3 s, cpu_util 0.011; content 0.0 MB, 0.00 MB/s; scan_workers=24 workers=n/a; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T0.2 raw read ceiling | raw read threads=32 | UNC T:\Projects\787 | 3288 | 34.66 | 96 | n/c | run3 raw 32 threads (order 3); raw read, no parsing; walk 0.2 s, read 34.4 s; files_ok 3288/3288, errors 0; MB/s(read) 60.76, MB/s(walk+read) 60.35; cpu 8.9 s, cpu_util 0.021; threads=32; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T0.2 UNC 787 content | content threads workers=32 | UNC T:\Projects\787 | 7711 | 180.95 | 43 | n/c | run4 content threads workers=32 (order 4); scan 119.3 / read 61.6 / rank 0.0 s; cpu 251.5 s, cpu_util 0.116; content 2090.9 MB, 11.56 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 57.84 | 133 | n/c | R1 default settings, `--repeat 2`, median of runs 59.14 and 56.53 s; scan 54.8 / read 2.5 / rank 0.5 s; cpu 26.5 s, cpu_util 0.038; content 2090.9 MB, 36.15 MB/s (about 60% of 57–61 MB/s raw ceiling); 0 results; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T2.3+T2.5 | content threads workers=32 | UNC T:\Projects\787 | 7711 | 188.01 | 41 | n/c | R2 thread mode (`--processes 0`), 1 run; scan 97.8 / read 90.2 / rank 0.0 s; cpu 294.1 s, cpu_util 0.130; content 2090.9 MB, 11.12 MB/s (about 18% of ceiling); 0 results; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1; peak not measured. Default process mode 3.25x faster than threads (meets T2.5 threshold of 3x) |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=32 (B, working tree) | UNC T:\Projects\787 | 7711 | 54.74 | 141 | n/c | R3 A/B ABBA order B, A, A, B, run 1 of B; scan 51.5 / read 2.8 / rank 0.5 s; cpu 23.4 s; content 2090.9 MB, 38.19 MB/s; 0 results; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=96 (A, HEAD pre-T2.3) | UNC T:\Projects\787 | 7711 | 105.92 | 73 | n/c | R3 A/B, A = HEAD export at ds_head, `--processes 12`, run 1 of A; scan 3.0 / read 102.2 / rank 0.7 s; cpu 5.1 s; content bytes n/c; io_workers=96 is HEAD's unused `DEFAULT_WORKERS` label, not a parent I/O pool; 0 results; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=96 (A, HEAD pre-T2.3) | UNC T:\Projects\787 | 7711 | 124.31 | 62 | n/c | R3 A/B, A = HEAD export, run 2 of A; scan 3.8 / read 119.6 / rank 0.9 s; cpu 5.6 s; content bytes n/c; 0 results; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=32 (B, working tree) | UNC T:\Projects\787 | 7711 | 52.27 | 148 | n/c | R3 A/B, run 2 of B; scan 49.9 / read 1.9 / rank 0.4 s; cpu 23.6 s; content 2090.9 MB, 40.00 MB/s; 0 results; time_limit=300.0; cancelled=False; peak not measured. A/B summary: B median 53.5 s (52.27–54.74), A median 115.1 s (105.92–124.31), B/A 0.46, ranges disjoint (about 2.15x faster). Verdict: T2.3 parent-side reads confirmed as a win on the network share |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=16 | UNC T:\Projects\787 | 7711 | 54.10 | 143 | n/c | R4 workers sensitivity, 1 run; scan 51.1 / read 2.4 / rank 0.6 s; cpu 25.1 s; content 2090.9 MB, 38.65 MB/s; 0 results; time_limit=300.0; cancelled=False; peak not measured |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=64 | UNC T:\Projects\787 | 7711 | 58.08 | 133 | n/c | R4 workers sensitivity, 1 run; scan 54.8 / read 2.8 / rank 0.5 s; cpu 24.7 s; content 2090.9 MB, 36.00 MB/s; 0 results; time_limit=300.0; cancelled=False; peak not measured. Workers 16 / 32 / 64 are within run-to-run noise (single runs; default 32 kept) |
| 2026-10-27 | T2.3+T2.5 | content processes=12 io_workers=32 | local | 3001 | 6.39 | 469 | n/c | R5 local sanity, default settings, `--repeat 3` median (runs 6.03, 6.80, 6.39 s); scan 5.9 / read 0.0 / rank 0.4 s; cpu 7.2 s; content 27.6 MB, 4.31 MB/s; 240 results (parity with baseline 240); time_limit=none; cancelled=False; peak not measured. Versus Wave 2 processes=12 (5.09 s): about +25% local cost from parent-side reads on a small local corpus |
| 2026-10-27 | T5.1 index | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 75.34 | 102 | n/c | T5.1 cold; scan 72.8 / read 2.0 / rank 0.5 s; cpu 91.2 s, cpu_util 0.101; content 2090.9 MB, 27.75 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 36.66 | 210 | n/c | T5.1 warm; runs 36.21, 37.42, 36.66 s; scan 36.3 / read 0.2 / rank 0.2 s; cpu 37.9 s, cpu_util 0.086; content 11.1 MB, 0.30 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 3/3 median; peak not measured |
| 2026-10-27 | T5.1 index | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 34.95 | 221 | n/c | T5.1 warm reprime (query `reprime`, 123 results); scan 34.7 / read 0.1 / rank 0.2 s; cpu 36.2 s, cpu_util 0.086; content 11.1 MB, 0.32 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 49.93 | 154 | n/c | T5.1 no index (reference, same query); scan 47.3 / read 2.2 / rank 0.4 s; cpu 19.6 s, cpu_util 0.033; content 2090.9 MB, 41.88 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 51.71 | 149 | n/c | T5.1 no index reprime (reference); scan 49.4 / read 1.9 / rank 0.5 s; cpu 23.1 s, cpu_util 0.037; content 2090.9 MB, 40.43 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 36.66 | 210 | n/c | T5.1 summary: warm 36.66 s vs no-index 49.93 s = 1.36x (reprime 34.95 vs 51.71 s = 1.48x); parity 0 = 0 for `39-0097-5QTP`, 123 = 123 for `reprime`; index 3251 rows for 3279 content files, 28 uncached (inferred: failed extraction, re-read each warm run, 11.1 MB); DB 103,256,064 bytes (98.5 MB), WAL 0 B, stored_bytes 95.8 MB = 4.6% of 2,090.9 MB source; T5.3 acceptance (>=5x) FAIL; warm time is 36 s scan, content read 0.2 s; scan cost in index-hit path not profiled |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 116.09 | 66 | n/c | R1 cold v2 (schema v2 rebuilt DB); scan 113.6 / read 1.8 / rank 0.7 s; cpu 119.1 s, cpu_util 0.085; content 2090.9 MB, 18.01 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 12.46 | 619 | n/c | R2 warm v2, repeat 3; scan 12.1 / read 0.1 / rank 0.3 s; cpu 13.5 s, cpu_util 0.091; content 11.1 MB, 0.89 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 3/3 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 10.33 | 746 | n/c | R3 warm v2 reprime; scan 10.0 / read 0.1 / rank 0.3 s; cpu 12.6 s, cpu_util 0.102; content 11.1 MB, 1.08 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 14.23 | 542 | n/c | R4 warm v2 pump (many hits); scan 13.8 / read 0.1 / rank 0.4 s; cpu 17.1 s, cpu_util 0.100; content 11.1 MB, 0.78 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 91.38 | 84 | n/c | R5 no index reprime (parity reference); scan 85.2 / read 5.2 / rank 0.9 s; cpu 31.4 s, cpu_util 0.029; content 2090.9 MB, 22.88 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 98.32 | 78 | n/c | R6 no index pump (parity reference); scan 92.8 / read 4.7 / rank 0.8 s; cpu 33.0 s, cpu_util 0.028; content 2090.9 MB, 21.27 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 100.54 | 77 | n/c | R7 no index 39-0097 (same-session reference); scan 96.3 / read 3.6 / rank 0.6 s; cpu 36.7 s, cpu_util 0.030; content 2090.9 MB, 20.80 MB/s; scan_workers=24 workers=32; time_limit=300.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | T5.1 index v2 | content processes=12 io_workers=32 | UNC T:\Projects\787 | 7711 | 12.46 | 619 | n/c | T5.1 v2 summary: warm 39-0097 12.46 s = 8.1x same-session no-index (100.54 s), 4.0x vs prior no-index 49.93 s; warm reprime 10.33 s = 8.8x same-session (91.38 s), 5.0x vs prior 51.71 s; warm pump 14.23 s = 6.9x same-session (98.32 s); parity 0=0 (39-0097, 0 results in both), 123=123 (reprime), 3004=3004 (pump); index files 3251 rows, 28 uncached; DB 103,256,064 bytes (98.5 MB); T5.3 >=5x same-session PASS; cross-session no-index drifted 50 s to 91-100 s (scan), so prior-session ratios are indicative only |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937700 | 73.49 | 12760 | n/c | P3 R1.1 A=HEAD b213286 filename-only; scan 73.5 / read 0.0 / rank 0.0 s; cpu 180.2 s, cpu_util 0.204; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 64.15 | 14618 | n/c | P3 R1.2 B=working tree filename-only; scan 64.1 / read 0.0 / rank 0.0 s; cpu 191.9 s, cpu_util 0.249; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 66.59 | 14083 | n/c | P3 R1.3 B=working tree filename-only; scan 66.6 / read 0.0 / rank 0.0 s; cpu 203.8 s, cpu_util 0.255; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 75.42 | 12432 | n/c | P3 R1.4 A=HEAD b213286 filename-only; scan 75.4 / read 0.0 / rank 0.0 s; cpu 205.1 s, cpu_util 0.227; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 105.46 | 8892 | n/c | P3 R2.1 A=HEAD b213286 filename-only; scan 105.4 / read 0.0 / rank 0.0 s; cpu 252.4 s, cpu_util 0.199; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 94.21 | 9953 | n/c | P3 R2.2 B=working tree filename-only; scan 94.2 / read 0.0 / rank 0.0 s; cpu 244.6 s, cpu_util 0.216; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 73.72 | 12719 | n/c | P3 R2.3 B=working tree filename-only; scan 73.7 / read 0.0 / rank 0.0 s; cpu 207.1 s, cpu_util 0.234; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 104.98 | 8932 | n/c | P3 R2.4 A=HEAD b213286 filename-only; scan 105.0 / read 0.0 / rank 0.0 s; cpu 245.0 s, cpu_util 0.194; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects\787 | 7711 | 0.83 | 9261 | n/c | P3 R3 A=HEAD b213286 filename-only; scan 0.8 / read 0.0 / rank 0.0 s; cpu 2.7 s, cpu_util 0.271; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 3/3 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects\787 | 7711 | 0.64 | 12047 | n/c | P3 R3 B=working tree filename-only; scan 0.6 / read 0.0 / rank 0.0 s; cpu 2.5 s, cpu_util 0.315; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 3/3 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects\787 | 7711 | 0.62 | 12349 | n/c | P3 R3 B=working tree filename-only; scan 0.6 / read 0.0 / rank 0.0 s; cpu 1.9 s, cpu_util 0.258; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 3/3 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects\787 | 7711 | 0.69 | 11103 | n/c | P3 R3 A=HEAD b213286 filename-only; scan 0.7 / read 0.0 / rank 0.0 s; cpu 2.1 s, cpu_util 0.260; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 3/3 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 102.72 | 9129 | n/c | P3 R4.1 A=HEAD b213286 filename-only, two-term query; scan 102.5 / read 0.0 / rank 0.2 s; cpu 256.6 s, cpu_util 0.208; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 76.63 | 12237 | n/c | P3 R4.2 B=working tree filename-only, two-term query; scan 76.5 / read 0.0 / rank 0.2 s; cpu 212.2 s, cpu_util 0.231; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 66.28 | 14147 | n/c | P3 R4.3 B=working tree filename-only, two-term query; scan 66.1 / read 0.0 / rank 0.2 s; cpu 188.3 s, cpu_util 0.237; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | Phase 3 (T3.4–T3.6) | filename-only | UNC T:\Projects | 937701 | 80.64 | 11628 | n/c | P3 R4.4 A=HEAD b213286 filename-only, two-term query; scan 80.3 / read 0.0 / rank 0.3 s; cpu 192.7 s, cpu_util 0.199; content bytes n/c; scan_workers=24 workers=n/a; time_limit=120.0; cancelled=False; runs 1/1 median; peak not measured |
| 2026-10-27 | F11 A/B T2.3 on | content processes=12 | T:\Projects\787 | 3279 content | 65.19 | — | n/m | ABBA ×2, runs 60.33/58.26/71.27/70.04 s |
| 2026-10-27 | F11 A/B T2.3 off | content processes=12 | T:\Projects\787 | 3279 content | 70.93 | — | n/m | runs 61.61/65.72/76.13/77.37 s; gain 8.1% < 10% gate → T2.3 reverted |
| 2026-10-27 | F11 post-revert | content processes=12 | T:\Projects\787 | 3279 content | 67.67 | — | n/m | runs 67.67/61.72/71.09 s; within the off band |

### Baseline profile hotspots (T0.2, query `39-0097-5QTP`)

| Mode | Top hotspots (by tottime where worker-bound) |
|------|----------------------------------------------|
| filename-only | Dominated by scanner queue/lock waits (`_walk_parallel`, `queue.get`, `lock.acquire`) and `tqdm.__iter__` overhead; `FilenameMatcher.search_all` only 0.02 s tottime. |
| content threads | `xlsx._iter_segments` (largest tottime, 0.82 s), python-docx `table.text` / `_walk_phys_parts` / `paragraph.text`, python-pptx `ShapeTree.__iter__`, openpyxl `_cells_by_row`, `str.join`. Read phase = 97% of wall. |
| content processes=12 | Parent waits on workers (`connection.wait`, `WaitForMultipleObjects`); `ProcessPool.submit` 6 s cum; rank 0.7 s (pickling `Match` back). 2.1x faster than threads. |
