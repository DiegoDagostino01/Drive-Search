# Version History

Release-facing changes for **Drive Search**, newest first.

---

## V1.00.01 — 2026-07-09

### Added
- **Match strictness** control, so you can choose how precisely search terms
  must match. Pick a level from the new **Match** dropdown in the window (or
  `--strictness` on the command line):
  - **Exact** — every term must match a *whole word*, exactly as typed, so
    `G` matches a standalone `G` but not the `g` inside `meeting` (part numbers
    still ignore separators, so `39-0097-5QTP` also finds `39 0097 5QTP`).
  - **Strict** — matches anywhere; a partial part number needs at least 90%
    (minimum 10 characters).
  - **Balanced** (default) — at least 75% (minimum 8 characters); the original
    behaviour, so existing searches are unchanged.
  - **Relaxed** — as little as 60% (minimum 5 characters).
- **Help** button that opens a short in-app guide explaining how to choose
  folders, write a search (AND words, `"quotes"`, `;` for several searches at
  once), use the options, read the ranked results, and export.

### Fixed
- Live results shown *while a search is still running* now obey the same
  all-terms rule as the final ranked list. Previously a multi-word search — or
  one with a broad single-letter term such as the `G` in `39-0097-5QTP Issue G`
  — flooded the results with unrelated files (any file containing that letter)
  until the scan finished, which could also hide the real match. Files now
  appear live only once they satisfy the whole search.

---

## V1.00.00 — Initial release

### Added
- Recursive search of local and mapped network drives (e.g. `C:\`, `Z:\`,
  `\\server\share`) by **file name** and, optionally, **file contents**.
- Content search across text, PDF, Word, Excel and PowerPoint files, including
  the legacy `.doc`, `.xls` and `.ppt` formats.
- Relevance **ranking**: one row per file, scored on file-name, parent-folder
  and content matches, with a boost for recently modified files.
- Separator-insensitive part-number matching, so `558-2-30196` also finds
  `558 2 30196`, `558_2_30196` and `5582030196`.
- **Desktop app** (PySide6): multiple search folders, live results as they are
  found, a progress bar with elapsed and estimated time, **Stop**, open a file
  by double-clicking, and **Export…** to Excel or CSV.
- **File types** filter to limit a search to chosen kinds of files (Documents,
  Spreadsheets, CAD and 3D models, Drawings, and more).
- Several independent searches in one pass using `;` (e.g.
  `reprime; valve; "shut off"`), with a **Query** column showing which search
  each result came from.
- **New search window** (Ctrl+N) to run more than one search at the same time,
  each on its own background thread.
- The PC is kept awake during a search so it will not sleep — and mapped network
  drives will not drop out — part-way through a long scan.
- **Command-line interface** (`drive-search`) with content search, extension
  filtering, worker/process tuning, result limits, and CSV/Excel export.
