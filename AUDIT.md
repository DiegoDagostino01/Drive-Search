# Audit of Drive Search 1.1.0 (Python)

Scope: all of `drive_search/`, its tests, packaging and documentation, at commit
`d5bed17`. The findings come from reading the code. The Python app could not be
run on the audit machine, because its Python 3.12 installation is registered but
missing, so no finding was reproduced by running it.

"Fixed in 2.0" refers to the Rust rewrite in this repository.

## Verdict

The Python version was well structured, carefully tuned and safe against hostile
files. Its weakness was **silence**: in many cases it did not find something and
did not say so. For a search tool that is the most serious kind of bug, because
"no results" is read as "it does not exist".

## Files that were missed

| # | Finding | Where | In 2.0 |
| --- | --- | --- | --- |
| 1 | Files over 50 MB were dropped before their *name* was checked. The desktop app had no setting for it, so a large CAD, video or zip file could never be found by name. The README said names are matched for every file. | `scanner._scan_dir`, `DEFAULT_MAX_SIZE_BYTES` | Fixed: no limit unless `--max-size` is given |
| 2 | Part-number matching that ignores separators worked for names only. Searching contents for `39-0097-5010` missed `39 0097 5010`, although Help promised it. | `matchers/base._match_into` | Fixed |
| 3 | The **Match** setting had no effect on contents. With *Exact*, `G` still matched the g in "meeting" inside files. | `matchers/base._match_into` | Fixed |
| 4 | Word text in headers, footers, footnotes, comments, text boxes, content controls, nested tables and tracked insertions was not read. Controlled documents often keep their number in the header or in a content control. | `matchers/docx.py` | Fixed |
| 5 | PowerPoint text in grouped shapes and speaker notes was not read. | `matchers/pptx.py` | Fixed |
| 6 | Macro-enabled files and templates (`.docm`, `.xlsm`, `.pptm`, ...) were not searched inside, although the same parsers handle them. | `config.py` | Fixed |
| 7 | Text files in UTF-16 were unreadable, and `°`, `µ` or `é` in older Windows text files became `�`. | `matchers/text.py` | Fixed |
| 8 | In `.xls` files `42` was read as `42.0` and dates as serial numbers such as `45296.0`. | `matchers/xls.py` | Fixed |
| 9 | A phrase was missed when it ran over a line break, or across two table cells. | `matchers/base._match_into` | Fixed |
| 10 | Backslashes were removed from searches, an apostrophe (`Diego's`) stopped `"quotes"` from working, and `;` inside quotes split the search. | `models.parse_query` | Fixed |

## Gaps that were not reported

| # | Finding | In 2.0 |
| --- | --- | --- |
| 11 | Skipped content (files over 5 MB, unreadable or damaged files, scanned PDFs without text, folders that denied access) was at best logged. | Fixed: counted and shown after every search; the limit is now 20 MB and can be changed in the window |
| 12 | The desktop app kept the best 1,000 results and reported "1,000 results found". | Fixed: "best 1,000 of N" |

## Crashes and lost work

| # | Finding | Where | In 2.0 |
| --- | --- | --- | --- |
| 13 | Excel export failed if any snippet held a control character. The window only handled `OSError`, so this reached the crash handler. | `exporter.to_excel`, `main_window._on_export` | Fixed |
| 14 | The console table treated snippets as `rich` markup. Text such as `[/x]` in a file raised an error before `--output` was written, losing the search. | `exporter.print_console` | Fixed |
| 15 | An unsupported `--output` type was rejected only after the search had finished. | `cli.main` | Fixed: checked first |
| 16 | `--clear-index` reported success even when the index could not be deleted. | `cli.main` | Fixed |
| 17 | The index was refused when searching `C:\` or a user profile, because its default location lies inside. That folder is never scanned, so the check only did harm. | `index.index_inside_roots` | Fixed: check removed |

## Ranking

| # | Finding | In 2.0 |
| --- | --- | --- |
| 18 | One spreadsheet cell counted three times (cell, row, "label = value"), so spreadsheets outranked other files. Merged Word cells were also repeated. | Fixed: counted once |
| 19 | Entering the same search twice (`a; a`) listed every file twice with double the content score. | Fixed |
| 20 | Digits from neighbouring folder names were joined: `2558` matched `Rev 2\558 pumps`. | Fixed |
| 21 | Files with equal scores and dates came back in a different order on each run. | Fixed |

## Licensing

| # | Finding | In 2.0 |
| --- | --- | --- |
| 22 | The project is labelled MIT but depended on **PyMuPDF, which is AGPL or commercial**. Distributing the app, even inside a company, needs a licence review. | Replaced by `pdf_oxide` (MIT/Apache-2.0) |
| 23 | New in 2.0: the interface uses **Slint** under its royalty-free licence. That requires the "Made with Slint" badge, which is in the Help window and must stay there, and it does not cover embedded systems. | Have it confirmed before wide distribution |

## Security

Already sound, and kept: XML without external entities, limits on unpacked size,
spreadsheet formula escaping, and no writing to searched folders.

Still true, by design:

- The optional index stores document text **unencrypted** in the user's Windows
  profile. It is off by default and can be deleted from the window.
- Double-clicking a result opens it as Explorer would, including programs.
- The programs are not code-signed, so Windows may warn about them.
- Files are parsed inside the app rather than in separate processes. A parser
  crash is caught and counted, and a parser that hangs is abandoned after two
  minutes, but one that runs out of memory would close the app.

## Design and upkeep

- Much of `main.py` existed to work around Python's threading limits: process
  pools, crash fallback and worker termination. None of it is needed in 2.0.
- Every hit was kept in memory until the end. Version 2.0 scores each file as
  soon as it is read and keeps only the matches.
- Many tests checked internals (patched private functions, source text), so any
  restructuring broke them. The `.xls` reader was only tested with a fake.
- The README contradicted the app: "CLI only", 16 scan threads, no mention of
  `.doc`/`.xls`/`.ppt`. Its quoted-phrase example did not work in PowerShell.
- `.github/copilot-instructions.md` and most of `.github/skills/` described
  another project ("Test Data Analyser": plotting, pandas, sessions). The agents
  in `.github/agents/` and `PERFORMANCE_TASKS.md` described the Python code.
  **Fixed in 2.0:** the instructions were rewritten and the outdated files
  deleted.
- There was no automated build or test run (CI). **Fixed in 2.0:**
  `.github/workflows/test.yml` runs the tests on every push and pull request.

## Known limits of 2.0

- No OCR: scanned PDFs are found by name only. They are now counted.
- In a test on 1,128 deliberately difficult PDFs from the public pdf.js suite, the
  new PDF reader never crashed, but returned nothing for 6 files in which another
  library found text.
- `.doc` and `.ppt` text is still extracted on a best-effort basis (plain ASCII).
- Excel dates are searchable as `2024-01-05`, not in the format shown in the cell.
- Indexes made by version 1 are not reused. **Clear index** also deletes them.
