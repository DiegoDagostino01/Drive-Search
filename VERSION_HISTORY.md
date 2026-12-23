# Version History

Release-facing changes for **Drive Search**, newest first.

---

## V2.00.00 — 2026-12-23

Rewritten in Rust. The app is now a single program that needs no Python. The
reasons for the changes below are in `AUDIT.md`.

### Fixed
- Files over 50 MB are found by name. They used to be ignored completely.
- Part numbers inside files match whatever their separators, and **Match: Exact**
  applies inside files too. Both used to work for names only.
- Word headers, footers, footnotes, comments, text boxes, content controls and
  tracked insertions are searched, as are PowerPoint groups and speaker notes.
- Phrases are found across line breaks and table cells.
- UTF-16 and older Windows text files are read correctly, as are numbers and dates
  in `.xls` files.
- Backslashes and apostrophes can be searched for.
- Export no longer fails on unusual characters in a document.
- The index can be used when searching the whole of `C:\`.
- Files whose details cannot be read while folders are listed are counted. They
  used to be skipped without saying.

### Added
- After every search the app says what it could not search: unreadable files, PDFs
  without text, files over the size limit, online-only files and folders without
  access.
- **Not searched…** opens a list of those files and folders, and why (the first
  1,000 of each kind). Excel exports get a second sheet, `Not searched`; CSV is
  unchanged. On the command line, `--verbose` prints the list. A list that was cut
  says so.
- The summary says when the index could not be used, and why.
- A preview under the table shows the selected file's full path and why it
  matched.
- Right-click a result (or press Shift+F10) for **Open**, **Show in folder** and
  **Copy path**. Ctrl+C also copies the path.
- Click a column heading to sort. Only the best 1,000 results of each search are
  kept, so sorting by Modified sorts those.
- Folders, options and ticked file types are remembered. **Recent** lists the last
  20 searches and can clear them. All are stored in
  `%LOCALAPPDATA%\drive_search\settings.json`.
- The size limit for searching inside files can be set in the window.
- `.docm`, `.dotx`, `.dotm`, `.xlsm`, `.xltx`, `.xltm`, `.pptm`, `.ppsx` and
  `.potx` files are searched inside.
- `;` separates searches on the command line as well.
- Folders can be given to the desktop app as arguments, for example in a shortcut.

### Changed
- The limit for searching inside files is 20 MB instead of 5 MB. On a project
  folder with 3,536 documents, 80 were too large instead of 225, and the search
  took about twice as long (roughly 3-4 minutes instead of 1.5-2).
- Online-only files (OneDrive and similar) are no longer opened, because opening
  downloads them. They are found by name, searched through the index if it already
  has their text, and counted if not. **Read online-only files** in the window, or
  `--read-online`, reads them.
- Scores differ slightly: a spreadsheet cell counts once instead of three times.
- The command line lists each result's full path instead of drawing a table.
- `--processes` has no effect. `--max-size` has no default.
- The index has a new format and is rebuilt on first use. **Clear index** also
  deletes the old one.

---
## V1.01.00 — 2026-10-27

### Added
- **Content index for faster repeat searches.** Tick **Use content index** (or
  pass `--index` on the command line) and the text extracted from each document
  is saved in your Windows profile (`%LOCALAPPDATA%\drive_search`). Later
  searches of the same folders skip re-reading unchanged files: on a 7,700-file
  project folder on `T:\`, a repeat search took about 10-14 s instead of
  90-100 s. Results are identical with or without the index. Files are re-read
  automatically when their size or modified time changes. The index holds a
  local copy of document text; clear it from the **Index…** menu or with
  `--clear-index`. It is off by default.

### Fixed
- **Content searches no longer miss files where one word is very common.**
  Previously, if the first search word appeared 50+ times early in a document,
  later words were never looked for and the file was dropped (for example,
  `valve pump` missed a procedure mentioning "valve" on every line and "pump"
  once at the end).
- Repeating a word in a search (`valve valve`, or `Pump pump` in a
  case-insensitive search) no longer double-counts it in the score.
- Result snippets show the right text when a document contains characters
  such as `ß` or `İ` before the match (previously the snippet could be shifted
  and miss the matched word).
- Closing the window during a search now waits until the search has stopped
  instead of closing while it is still running.
- Result evidence now shows a hit for every search word, not just the first.
- **Stop responds immediately** during content searches instead of waiting for
  in-progress file reads.
- Searching overlapping folders (e.g. `T:\` and `T:\Projects`) reads each file
  once.
- The estimated time remaining is accurate when the reading phase begins.

### Changed
- **Filename searches of large network folders are about 20% faster**
  (benchmark: 90 s to 70 s for ~938,000 files under `T:\Projects`), with
  identical results. Folder-name matches are now worked out once per folder
  instead of once per file, and the folder walk does less work per file.
- Filename searches of local drives use 2 folder-walk threads instead of 24
  (network drives keep 24); on a 200,000-file local folder this was about 25%
  faster. `--scan-workers` still overrides it.
- **Content search on network drives is about 4x faster in the desktop app**
  (benchmark: 265 s to 55-70 s on a 7,700-file project folder on `T:\`). Content
  searches now parse documents in one background process per CPU core (up to
  16) instead of a single shared Python thread pool. Use `--processes 0` on the
  command line to keep the previous thread-only behaviour. Stopping a search
  also stops these background processes.
- **Content search is about 4x faster** on Word, Excel and PowerPoint files
  (benchmark: 21.8 s to 4.4 s on 3,000 mixed files), with identical results.
- Excel `.xlsx` files are now read with `python-calamine`, and `.docx`/`.pptx`
  with a hardened XML reader that ignores external entities and rejects
  oversized ("zip bomb") documents. New dependencies: `python-calamine`, `lxml`.
  `python-docx` and `python-pptx` are now only needed for development
  (`pip install -e .[dev]`).
- Content matches appear live while the drive is still being scanned, and
  memory use no longer grows with the size of the drive.
- The results table handles large result lists more smoothly.

---

## V1.00.03 — 2026-09-24

### Fixed
- **The app window is visible again when Qt is forced headless.** If the
  environment variable `QT_QPA_PLATFORM=offscreen` is set — it is useful for
  running the test suite without a display, but can linger at the Windows
  *user* scope — Qt rendered every widget off-screen: the process started and
  logged `Drive Search starting`, yet no window ever appeared, and the console
  printed `This plugin does not support propagateSizeHints()` together with a
  `QFontDatabase: Cannot find font directory …` warning. An interactive launch
  now detects a headless platform, drops it, and starts on the native Windows
  platform instead; the Qt platform actually in use is written to the log at
  startup. Set `DRIVE_SEARCH_HEADLESS=1` to keep a headless platform for
  automated smoke tests. The stale `QT_QPA_PLATFORM` user variable was also
  removed from the development machine.

---

## V1.00.02 — 2026-09-24

### Fixed
- The **desktop app window no longer opens hidden on another monitor**. When
  launched, the window is now always centered on the **primary screen**.
  Previously the platform could hand the window a remembered position (for
  example on a secondary monitor that has since been unplugged or switched
  off), so the app appeared to start — the process ran and logged — but no
  window was visible anywhere. The window is placed explicitly on the primary
  screen at startup, which also covers cases where every remembered position is
  completely off-screen.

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
