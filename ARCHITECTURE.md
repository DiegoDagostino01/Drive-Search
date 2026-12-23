# Architecture

One Rust library (the engine) with two thin front ends. For a visual tour, open
[the architecture showcase](<Drive_Search_Architecture_Showcase 1.html>) in a browser.

```mermaid
flowchart TD
    CLI[main.rs<br/>command line] --> Engine
    GUI[bin/drive-search-gui.rs + ui/main.slint<br/>desktop app] --> Engine
    CLI & GUI --> Export[export.rs]
    GUI --> Settings[settings.rs]
    Engine[engine.rs<br/>pipeline] --> Scanner[scanner.rs]
    Scanner -->|GapLog| Engine
    Engine --> Matching[matching.rs]
    Engine --> Extract[extract.rs]
    Engine --> Index[index.rs]
    Engine --> Rank[rank.rs]
    Matching --> Query[query.rs]
    Index --> Extract
```

| File | Responsibility |
| --- | --- |
| `src/query.rs` | Parses the search text; compiles each word into one pattern for names and one for contents |
| `src/scanner.rs` | Lists folders on several threads; reports what it cannot list to `engine::GapLog` |
| `src/matching.rs` | Matches names, folders and extracted text; builds snippets |
| `src/extract.rs` | Turns file bytes into located text, per format |
| `src/rank.rs` | Scores one file; sorts results |
| `src/index.rs` | Optional cache of extracted text |
| `src/engine.rs` | Ties these together: threads, cancelling, progress, limits |
| `src/export.rs` | CSV and Excel output |
| `src/settings.rs` | What the desktop app remembers between runs (`settings.json`) |
| `src/filetypes.rs` | Extension groups for the desktop app's "File types" filter |
| `src/logging.rs` | Log to stderr (command line) or a file (desktop app) |

Only the desktop binary knows about Slint. Both front ends call
`engine::run_search` and receive `Event`s while it runs and an `Outcome` at the end.

## How a search runs

1. Scan threads list folders and send one batch per folder through a bounded queue.
2. The search thread matches names. Files that need reading go to a pool of reader
   threads, four per reader at most, which keeps memory bounded.
3. A reader takes the text from the index or the file, and matches it.
4. The search thread scores each file **once**, when everything about it is known.
   Live results are therefore the final results, just not yet sorted.

## Rules worth keeping

- **Never miss silently.** Anything that is not searched must be recorded in
  `engine::GapLog`, which counts every gap and lists the first 1,000 of each kind.
  The counts reach both front ends in `engine::Counts`, and the list in
  `Outcome::gaps`.
- **Files are untrusted.** Parsers run inside `catch_unwind` on a 64 MB stack.
  Limit what is really unpacked, not what a header claims, and limit recursion.
- **Cancelling never waits for a file.** Reads in progress finish in the background.
- **Dialogs are asynchronous** in the desktop app; the reason is noted in the code.
- Raise `extract::VERSION` when extraction gives different text for the same file.
  It is part of the index file's name, so old text is no longer used.

## Adding a file format

Add a variant to `extract::Format`, its extensions to `Format::of`, and a function
that sends `Segment`s, called from `extract::extract`. If the file is a zip archive,
add it to `Format::is_zipped`, which sizes the memory estimate. If the extension is
missing from the desktop app's filter, add it to `filetypes::GROUPS`.

## Building without Visual Studio

`.cargo/config.toml` selects the linker that comes with Rust. `build.rs` supplies
the four system libraries that toolchain lacks. Both only affect
`x86_64-pc-windows-gnullvm`.
