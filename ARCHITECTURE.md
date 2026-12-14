# Architecture

## Overview

`drive-search` is a Python 3.11+ application that searches local, mapped, and
UNC folders by filename and supported file contents. The command-line interface
and optional PySide6 desktop interface share one search engine and the same
plain Python data models.

The central operation is `drive_search.main.run_search()`. It coordinates lazy
filesystem traversal, filename and content matching, ranking, progress updates,
cancellation, and live result callbacks. User interfaces validate and translate
input, call this operation, and render or export its returned `Match` objects.

## Entry Points

| Command | Entry point | Purpose |
| --- | --- | --- |
| `drive-search` | `drive_search.cli:main` | Parse CLI arguments, run a search, and print or export results. |
| `python -m drive_search` | `drive_search.__main__` | Module form of the CLI. |
| `drive-search-gui` | `drive_search.gui.app:main` | Start the PySide6 desktop application. |
| `python -m drive_search.gui` | `drive_search.gui.__main__` | Module form of the desktop application. |
| `python run_gui.py` | `run_gui.py` | Source-tree GUI launcher. |

## Dependency Direction

```mermaid
flowchart TD
    CLI[CLI<br/>cli.py] --> Engine[Search orchestration<br/>main.py]
    CLI --> Export[Output adapters<br/>exporter.py]

    Window[Qt presentation<br/>gui/main_window.py] --> Worker[Qt background bridge<br/>gui/worker.py]
    Window --> ViewModel[Qt-free GUI coordinator<br/>gui/viewmodel.py]
    Worker --> ViewModel
    ViewModel --> Engine
    ViewModel --> Export

    Engine --> Scanner[Filesystem traversal<br/>scanner.py]
    Engine --> Registry[Matcher registry<br/>matchers/__init__.py]
    Engine --> Ranker[Ranking<br/>ranker.py]

    Scanner --> Models[Shared models and query parsing<br/>models.py]
    Registry --> Matchers[Filename and content matchers<br/>matchers/*.py]
    Matchers --> Models
    Ranker --> Models
    Export --> Models

    Models --> Paths[Windows-safe paths<br/>paths.py]
    Engine --> Config[Configuration<br/>config.py]
    Scanner --> Config
    Matchers --> Config
```

Dependencies point inward toward plain Python engine modules. PySide6 is
confined to `drive_search/gui/` and remains optional; the engine and CLI do not
import it. `SearchViewModel` deliberately contains no Qt types, allowing its
validation and coordination logic to run in ordinary unit tests.

## Module Map

| Module | Responsibility |
| --- | --- |
| `drive_search/models.py` | Defines `FileEntry`, `Match`, `SearchProgress`, and `SearchQuery`; parses single and semicolon-separated queries. |
| `drive_search/config.py` | Holds traversal limits, extension categories, scoring values, and match-strictness levels. |
| `drive_search/paths.py` | Provides Windows long-path conversion and filesystem checks for local and UNC paths. |
| `drive_search/scanner.py` | Lazily yields filtered `FileEntry` objects using serial or concurrent directory traversal. |
| `drive_search/matchers/base.py` | Defines the `ContentMatcher` base class and shared text and engineering-identifier matching helpers. |
| `drive_search/matchers/filename.py` | Matches query needles against filenames and parent folders. |
| `drive_search/matchers/*.py` | Extracts searchable segments from text, PDF, modern Office, and legacy OLE Office files. |
| `drive_search/matchers/__init__.py` | Owns the stateless content-matcher registry, keyed by file suffix. |
| `drive_search/main.py` | Runs the end-to-end search pipeline and exposes callback-based progress, cancellation, and live matches. |
| `drive_search/ranker.py` | Enforces per-query AND coverage, combines match evidence, scores files, and sorts results. |
| `drive_search/exporter.py` | Renders console output and writes formula-injection-safe CSV or Excel files. |
| `drive_search/cli.py` | Adapts command-line arguments and exit codes to the shared engine. |
| `drive_search/gui/viewmodel.py` | Validates GUI input, builds engine arguments, and returns plain `SearchOutcome` data. |
| `drive_search/gui/worker.py` | Runs the viewmodel on a `QThread`, throttles updates, and emits Qt signals. |
| `drive_search/gui/main_window.py` | Collects input, controls searches, and renders live and final results. |
| `drive_search/gui/app.py` | Configures logging and starts the Qt application. |
| `drive_search/power.py` | Provides the reference-counted Windows keep-awake lock used during GUI searches. |

## Search Flow

```mermaid
sequenceDiagram
    participant UI as CLI or GUI
    participant Engine as run_search
    participant Scan as scanner.iter_files
    participant Name as FilenameMatcher
    participant Content as ContentMatcher
    participant Rank as rank_multi

    UI->>Engine: parsed query, roots, filters, limits
    Engine->>Scan: stream candidate files
    loop each FileEntry
        Scan-->>Engine: path, size, modification time
        Engine->>Name: match all queries
        Engine-->>UI: optional live matches and progress
        opt content search and supported size/type
            Engine->>Content: submit extraction and matching
        end
    end
    Content-->>Engine: content matches
    Engine-->>UI: optional live matches and progress
    Engine->>Rank: aggregate, enforce AND coverage, score, sort
    Rank-->>UI: ranked Match list
```

1. The adapter parses user input into one or more `SearchQuery` objects.
2. `iter_files()` traverses every root lazily, filtering skipped directories,
   extensions, lock files, and oversized files. It captures size and modified
   time once to avoid repeated network-drive metadata calls.
3. Filename matching runs inline as files arrive. Supported content files are
   submitted to a thread pool by default, or an explicitly requested process
   pool for CPU-heavy parsing.
4. Content matchers expose document text as located segments such as a line,
   page, slide, paragraph, or worksheet cell.
5. `rank_multi()` keeps files that satisfy every term or phrase in a query,
   combines their evidence, and returns score-descending results.
6. The CLI prints or exports the final list. The GUI also receives throttled
   progress and live-match callbacks while the worker thread keeps Qt responsive.

## Concurrency And Resilience

- Directory scanning uses a bounded producer/consumer queue. One worker gives a
  deterministic depth-first walk; multiple workers overlap network latency.
- Content extraction uses threads by default. The optional process count takes
  precedence when process-based parsing is requested.
- A shared byte budget bounds concurrent content reads to reduce peak memory.
- Cancellation is cooperative and checked during scanning and content result
  collection. Completed matches are ranked and returned after cancellation.
- Permission failures, disappearing files, corrupt documents, and invalid file
  timestamps are isolated so one file cannot abort a search.
- Windows extended-length paths are used for deep local and UNC trees.

## Extension Points

To support a new content format, add a stateless `ContentMatcher` implementation
under `drive_search/matchers/`, declare its extensions, and add one instance to
the `_BY_SUFFIX` registry. The orchestration, ranking, CLI, and GUI require no
format-specific changes.

User-interface features should continue to call `SearchViewModel` or
`run_search()` rather than importing scanner or matcher internals. New shared
search options belong in the plain engine API first, followed by thin CLI and
GUI adapters.

## Verification

The test suite mirrors the module boundaries: scanner, query parsing, filename
and content matchers, ranking, export security, path handling, orchestration,
power management, and the Qt-free GUI viewmodel each have focused tests.

```powershell
python -m unittest discover -s tests
```