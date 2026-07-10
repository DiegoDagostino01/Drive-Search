# Graph Report - .  (2026-07-10)

## Corpus Check
- Corpus is ~30,635 words - fits in a single context window. You may not need a graph.

## Summary
- 686 nodes · 1590 edges · 26 communities (23 shown, 3 thin omitted)
- Extraction: 88% EXTRACTED · 12% INFERRED · 0% AMBIGUOUS · INFERRED: 194 edges (avg confidence: 0.64)
- Token cost: 26,000 input · 3,800 output

## Community Hubs (Navigation)
- Content Matchers & Tests
- Filename Matching & Queries
- CLI & Result Export
- Search Orchestration & Progress
- GUI Main Window
- Ranking & Read Budget
- Directory Scanning
- Match Strictness & Help
- Legacy OLE Matchers
- Identifier Matching Helpers
- GUI Worker & Menus
- Modern Matchers & Paths
- Matcher Base & Text Search
- GUI App Bootstrap
- Power Keep-Awake
- ViewModel Tests
- Dev Process Skills & Guidance
- File-Type Filter & ViewModel
- Matcher Registry & DOCX
- Config & OLE Extraction
- Duration & ETA Formatting
- ViewModel Search Execution
- XLS Matcher (xlrd)
- Matcher Segment Iteration
- GUI Package Init
- Drive Search Package

## God Nodes (most connected - your core abstractions)
1. `parse_query()` - 106 edges
2. `FilenameMatcher` - 52 edges
3. `MainWindow` - 47 edges
4. `FileEntry` - 43 edges
5. `run_search()` - 42 edges
6. `Match` - 42 edges
7. `extended_path()` - 31 edges
8. `SearchRequest` - 30 edges
9. `FilenameMatcherTests` - 29 edges
10. `ContentMatcher` - 27 edges

## Surprising Connections (you probably didn't know these)
- `Content Search` --references--> `ContentMatcher`  [INFERRED]
  README.md → drive_search/matchers/base.py
- `Precise Match Locations` --references--> `Match`  [INFERRED]
  README.md → drive_search/models.py
- `Command-Line Interface` --references--> `main()`  [INFERRED]
  README.md → drive_search/cli.py
- `File-Type Category Filter` --references--> `extensions_for_categories()`  [INFERRED]
  README.md → drive_search/config.py
- `Match Strictness Levels` --references--> `strictness_by_label()`  [INFERRED]
  README.md → drive_search/config.py

## Import Cycles
- 1-file cycle: `drive_search/matchers/pptx.py -> drive_search/matchers/pptx.py`

## Hyperedges (group relationships)
- **Search Pipeline (scan -> match -> rank -> export)** — drive_search_scanner_iter_files, drive_search_main_run_search, drive_search_ranker_rank, drive_search_exporter_to_excel [INFERRED 0.85]
- **Legacy OLE Format Matchers (.doc/.xls/.ppt)** — drive_search_matchers_ole_extract_ole_text, drive_search_matchers_doc_docmatcher, drive_search_matchers_xls_xlsmatcher, drive_search_matchers_ppt_pptmatcher [INFERRED 0.80]
- **GUI / ViewModel / Worker Stack** — drive_search_gui_main_window_mainwindow, drive_search_gui_viewmodel_searchviewmodel, drive_search_gui_worker_searchworker [INFERRED 0.85]

## Communities (26 total, 3 thin omitted)

### Community 0 - "Content Matchers & Tests"
Cohesion: 0.06
Nodes (41): DocxMatcher, Path, Segment, Yield paragraph and table-cell text with descriptive locations., PdfMatcher, Path, Segment, Yield each page's text with a ``page N`` location (1-based). (+33 more)

### Community 1 - "Filename Matching & Queries"
Cohesion: 0.09
Nodes (17): Return the named strictness level, or the default for an unknown label., strictness_by_label(), FilenameMatcher, Match query needles against the file name and its parent folders.      A needl, FileEntry, parse_query(), Path, Split a raw query string into AND terms and quoted exact phrases.      Example (+9 more)

### Community 2 - "CLI & Result Export"
Cohesion: 0.06
Nodes (48): ArgumentParser, Console, _build_parser(), _configure_logging(), main(), _parse_extensions(), Command-line interface for drive_search., CLI entry point. Returns a process exit code. (+40 more)

### Community 3 - "Search Orchestration & Progress"
Cohesion: 0.05
Nodes (21): _iter_all_files(), _make_live_stream(), CancelCallback, MatchCallback, Path, ProgressCallback, Run the full pipeline over one or more roots and return ranked results.      P, Chain :func:`iter_files` across every root into one lazy stream. (+13 more)

### Community 4 - "GUI Main Window"
Cohesion: 0.07
Nodes (15): MainWindow, Build the "Match" (search strictness) dropdown.          It controls how much, Return the label of the chosen strictness level., Build the "File types" dropdown.          The top level offers "All file types, Reconcile each group's "Select all" tick and the "All" item with the         pe, Return the ticked extensions, or ``[]`` when "All" is selected., Open a second, independent search window that runs in parallel.          The c, A non-native folder picker that allows selecting several folders.          The (+7 more)

### Community 5 - "Ranking & Read Budget"
Cohesion: 0.08
Nodes (26): _ByteBudget, _content_match(), Search orchestration: scan -> match (filename inline, content threaded) -> rank., A memory budget shared by the content-read workers.      :meth:`reserve` block, Content-match one file; top-level (picklable) so it runs in a thread *or*     a, Return matches for ``entry`` across every query in ``queries``.          The f, All search needles (phrases first, then terms)., Case-fold ``text`` unless the query is case-sensitive. (+18 more)

### Community 6 - "Directory Scanning"
Cohesion: 0.10
Nodes (20): _accepted(), iter_files(), Path, Filesystem traversal: lazily yields candidate files.  Traversal is parallelise, Deterministic depth-first walk (used when ``scan_workers <= 1``)., Concurrent walk: a pool of threads scans directories to overlap latency., Lower-cased file suffix including the dot, or '' if none., Whether ``name`` matches one of the wanted ``extensions``.      Beyond a plain (+12 more)

### Community 7 - "Match Strictness & Help"
Cohesion: 0.09
Nodes (18): MatchStrictness, A named search-strictness level.      ``whole_word`` (the strictest ``Exact``, HelpDialog, A read-only, scrollable guide to the Drive Search GUI's features., Open a non-modal guide explaining how the app works., Configure how much of an engineering identifier must be present for a         *, parse_queries(), Split ``raw`` into independent queries on ``;`` and parse each one.      Each (+10 more)

### Community 8 - "Legacy OLE Matchers"
Cohesion: 0.14
Nodes (13): DocMatcher, Yield best-effort text scraped from a legacy Word ``.doc`` file.      Word bin, extract_ole_text(), Scrape readable text runs (8-bit and UTF-16LE) out of OLE stream bytes., PptMatcher, Yield best-effort text scraped from a legacy PowerPoint ``.ppt`` file.      Bi, Yield each non-empty cell of a legacy ``.xls`` workbook.      Location mirrors, XlsMatcher (+5 more)

### Community 9 - "Identifier Matching Helpers"
Cohesion: 0.13
Nodes (22): contains(), looks_like_identifier(), normalize_identifier(), Return an engineering identifier with separators removed., Return True when ``text`` is likely to be an engineering identifier., True if ``needle`` occurs in ``haystack``, with engineering-ID fallback., _could_contain_identifier(), _exact_stem_match() (+14 more)

### Community 10 - "GUI Worker & Menus"
Cohesion: 0.11
Nodes (15): _CheckableMenu, Main window for the Drive Search GUI (thin: collect input, render results)., A menu that stays open while checkable items are toggled (multi-select)., Result of a search: ``results`` plus error/cancellation status., SearchOutcome, Background worker that runs a search off the UI thread., Runs one search on a worker thread and emits progress plus the result.      Ke, Request cancellation; the search returns the results found so far. (+7 more)

### Community 11 - "Modern Matchers & Paths"
Cohesion: 0.13
Nodes (11): PDF matcher using PyMuPDF (``fitz``): text extracted per page., Plain-text family matcher: ``.txt .md .csv .log .json .xml .py`` (line by line)., Path, Segment, XLSX matcher using openpyxl in read-only mode: one segment per non-empty cell., extended_path(), OS path helpers, notably Windows long-path (>260 character) support., r"""Return a path string that is safe for long Windows paths.      Windows fil (+3 more)

### Community 12 - "Matcher Base & Text Search"
Cohesion: 0.12
Nodes (14): ABC, build_snippet(), find_indices(), Matcher, Path, Segment, Matcher contracts and shared text-search helpers.  ``Matcher`` is the abstract, Return ~``2 * radius`` characters of context around ``[start, start+length)``. (+6 more)

### Community 13 - "GUI App Bootstrap"
Cohesion: 0.13
Nodes (14): _install_excepthook(), main(), Path, PySide6 application bootstrap for the Drive Search GUI.  Run with ``python -m, Configure rotating-file + console logging; return the log-file path.      Logs, Log any unhandled exception (with traceback) and point the user at the log., Launch the Drive Search window and run the Qt event loop., _setup_logging() (+6 more)

### Community 14 - "Power Keep-Awake"
Cohesion: 0.15
Nodes (7): Ask Windows to stay awake while this window's search runs., KeepAwake, Keep the machine awake during long operations (Windows).  A search over a larg, Reference-counted "don't sleep" lock.      Each :meth:`acquire` must be balanc, Keep PC Awake During Search, KeepAwakeTests, Tests for the keep-awake (don't-sleep) lock — reference counting & safety.

### Community 15 - "ViewModel Tests"
Cohesion: 0.19
Nodes (3): User-entered search parameters collected by the UI., SearchRequest, SearchViewModelTests

### Community 16 - "Dev Process Skills & Guidance"
Cohesion: 0.16
Nodes (18): Layered Dependency Direction, Thin Widgets / Framework-Independent ViewModels, Copilot Instructions (Test Data Analyser), CI/CD & Test Automation, Code Review Bug Hunting, Debugging & Error Recovery, Deprecation & Migration, Engineering App Documentation (+10 more)

### Community 17 - "File-Type Filter & ViewModel"
Cohesion: 0.18
Nodes (9): extensions_for_categories(), Return the union of extensions for the named :data:`FILE_TYPE_CATEGORIES`., Framework-independent coordinator between the GUI and the search engine.  Cont, Return a compact tail of a path (its last ``max_parts`` components).      Keep, shorten_path(), File-Type Category Filter, FileTypeCategoryTests, Tests for the GUI viewmodel.  These are deliberately framework-independent (no (+1 more)

### Community 18 - "Matcher Registry & DOCX"
Cohesion: 0.19
Nodes (12): ContentMatcher, Base for content matchers.      Subclasses set ``extensions`` and implement :m, DOCX matcher using python-docx: body paragraphs and table cells., get_content_matchers(), matcher_for(), Path, Matcher registry and lookup helpers., Return the shared, ordered tuple of content matchers. (+4 more)

### Community 19 - "Config & OLE Extraction"
Cohesion: 0.20
Nodes (9): Central configuration: traversal rules, supported extensions, limits, scoring., Path, Segment, Legacy ``.doc`` matcher: best-effort text from the OLE WordDocument stream., ole_stream_text(), Best-effort text extraction from legacy OLE (compound binary) Office files.  W, Return best-effort text from one OLE stream.      Returns ``None`` when ``data, Legacy ``.ppt`` matcher: best-effort text from the OLE PowerPoint stream. (+1 more)

### Community 20 - "Duration & ETA Formatting"
Cohesion: 0.27
Nodes (5): eta_text(), format_duration(), Render a short, human-friendly duration like ``45s`` or ``2m 05s``., Return an ``about X left`` ETA string, or a placeholder when too early., EtaFormattingTests

### Community 21 - "ViewModel Search Execution"
Cohesion: 0.25
Nodes (6): CancelCallback, MatchCallback, Path, ProgressCallback, Validates input and runs searches, returning plain ``SearchOutcome`` data., SearchViewModel

### Community 22 - "XLS Matcher (xlrd)"
Cohesion: 0.29
Nodes (4): _NullLog, Legacy ``.xls`` matcher using xlrd: one segment per non-empty cell., Swallow xlrd's diagnostic chatter (keeps the console/log clean)., xlrd

## Knowledge Gaps
- **11 isolated node(s):** `drive-search`, `Filename Matching`, `Windows Long-Path Handling`, `Keep PC Awake During Search`, `File-Type Category Filter` (+6 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **3 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `parse_query()` connect `Filename Matching & Queries` to `Content Matchers & Tests`, `CLI & Result Export`, `Search Orchestration & Progress`, `Ranking & Read Budget`, `Match Strictness & Help`, `Legacy OLE Matchers`?**
  _High betweenness centrality (0.174) - this node is a cross-community bridge._
- **Why does `Match` connect `CLI & Result Export` to `Search Orchestration & Progress`, `GUI Main Window`, `Ranking & Read Budget`, `Identifier Matching Helpers`, `GUI Worker & Menus`, `Matcher Base & Text Search`, `File-Type Filter & ViewModel`?**
  _High betweenness centrality (0.132) - this node is a cross-community bridge._
- **Why does `MainWindow` connect `GUI Main Window` to `Match Strictness & Help`, `GUI Worker & Menus`, `GUI App Bootstrap`, `Power Keep-Awake`, `ViewModel Tests`, `ViewModel Search Execution`?**
  _High betweenness centrality (0.122) - this node is a cross-community bridge._
- **Are the 10 inferred relationships involving `FilenameMatcher` (e.g. with `Matcher` and `Filename Matching`) actually correct?**
  _`FilenameMatcher` has 10 INFERRED edges - model-reasoned connections that need verification._
- **Are the 5 inferred relationships involving `MainWindow` (e.g. with `HelpDialog` and `SearchOutcome`) actually correct?**
  _`MainWindow` has 5 INFERRED edges - model-reasoned connections that need verification._
- **Are the 15 inferred relationships involving `FileEntry` (e.g. with `_ByteBudget` and `DocxMatcherTests`) actually correct?**
  _`FileEntry` has 15 INFERRED edges - model-reasoned connections that need verification._
- **What connects `drive_search — recursive filename + content search for local/UNC drives.  A mo`, `Enable ``python -m drive_search``.`, `Command-line interface for drive_search.` to the rest of the system?**
  _160 weakly-connected nodes found - possible documentation gaps or missing edges._