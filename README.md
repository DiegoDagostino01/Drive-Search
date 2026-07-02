# drive-search

Recursively search a local or mapped network drive (e.g. `C:\`, `Z:\`,
`\\server\share`) by **filename** and **file content**, rank the hits by
relevance, and export them to the console, CSV, or Excel.

Searches these formats: `.txt .md .csv .log .json .xml .py .pdf .docx .xlsx
.pptx`. Filename matching applies to every file.

## Install

Requires **Python 3.11+**.

```powershell
# from the project root
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

Or install just the runtime dependencies:

```powershell
pip install -r requirements.txt
```

## Usage

```powershell
# filename-only search of a folder
drive-search "reprime" --root "C:\Users\Diego\Documents"

# filename + content, limited to a few formats, exported to Excel
drive-search "reprime" `
  --root "Z:\Projects" `
  --ext pdf,docx,xlsx `
  --content `
  --max-size 50 `
  --workers 8 `
  --output results.xlsx `
  --top 100
```

You can also run it as a module: `python -m drive_search "reprime" --content`.

### Options

| Flag | Default | Description |
| --- | --- | --- |
| `query` | – | Text to search for. Quote an exact phrase: `"reprime sequence"`. Multiple words are AND-matched. |
| `--root` | current dir | Root folder to search; repeat `--root` to search several. |
| `--ext` | all | Comma-separated extensions to restrict the search, e.g. `pdf,docx`. |
| `--content` | off | Search file contents, not just filenames. |
| `--case-sensitive` | off | Case-sensitive matching. |
| `--max-size` | `50` | Skip files larger than this many MB. |
| `--workers` | CPU-based | Worker threads for content matching. |
| `--output` | – | Write a `.csv` or `.xlsx` file (chosen by extension). |
| `--top` | `100` | Keep only the top N results (`0` = all). |
| `--verbose` | off | DEBUG logging to stderr. |

## Desktop GUI

A small PySide6 window is included for point-and-click searching: add one or more
folders (or **Clear All** to empty the list), type what to look for, optionally
tick **Search inside file contents**, and press **Search**. Separate several
independent searches with a semicolon (e.g. `reprime; valve; "shut off"`) to scan
once and match them all — a **Query** column then shows which search each result
came from. Use the **File types**
dropdown to limit a search to specific file types: open a group (Documents,
Spreadsheets, Presentations, Emails, CAD and 3D models, Drawings, Images, Project
and notes, Data and analysis, Archives) and tick the exact extensions you want
(e.g. `.pdf`, `.docx`), or use a group's **Select all** — leave it on **All** to
search every file. This keeps CAD/Pro-E/3D model and drawing files out
of the results when you only want documents (and makes the scan faster). A progress
bar reports live scanning/reading progress, the file
currently being processed, the elapsed time, and an estimated time remaining
while file contents are searched; press **Stop** to halt a long search and keep
whatever was found so far. While a search is running the PC is kept awake so it
won't sleep mid‑scan (the system stays on; the screen may still turn off), which
also avoids mapped network drives dropping out part‑way through. Matches appear in the table live as they are found and
settle into ranked order when the search finishes; double-click a row
to open the file, or use **Export…** to save the results to Excel/CSV.

To run several searches at once, press **New search window** (Ctrl+N): the current
folders are copied across, and each window is independent — its own folders, query,
results, and **Export** — running on its own background thread, so a slow content
search in one window never blocks another.

```powershell
pip install -e ".[gui]"     # adds PySide6
python run_gui.py           # or:  drive-search-gui  /  python -m drive_search.gui
```

The GUI is a thin layer over the same engine — searches run on a background
thread so the window stays responsive on large or network drives. PySide6 is an
**optional** dependency; the CLI works without it.

> **Windows note:** this project lives under a deep OneDrive path, so installing
> PySide6 into `.venv` can fail with a long-path error. Enable long paths once
> (admin PowerShell), then re-run the install:
>
> ```powershell
> New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" `
>   -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force
> ```
>
> Alternatively, create the virtual environment at a shorter path (e.g.
> `python -m venv $env:LOCALAPPDATA\dsv`) and install `-e ".[gui]"` there.

## How ranking works

Each file gets one ranked row. Its score combines:

| Signal | Points |
| --- | --- |
| Filename exact match (stem equals the term) | +100 |
| Filename partial match | +50 |
| Term in a parent **folder** name (not the file's own name) | +25 |
| Content match | +10 per occurrence (capped at +50) |
| Modified within the last 30 days | +5 |

Results are sorted by score (descending), then by modified time. A term found
only in a parent **folder** name still matches (lower-scored, shown with match
type `folder`), so searching a part number like `39-0097-5010` finds **every**
file inside a folder named for it — not just the rare file that repeats the
number in its own name. With a
multi-word query, a file is included only when **every** term/phrase is found in
its filename, folder path, and/or content (AND logic). Content rows report a precise location:
`page 3`, `sheet 'Data' cell B12`, `line 42`, `paragraph 5`, or `slide 2`.

In the desktop GUI you can run several independent searches in one pass by
separating them with `;` (e.g. `reprime; valve`): each file is read just once and
every search is ranked on its own, so you don't need a separate window per term.

## Performance

- `os.scandir`-based traversal that skips junk folders (`.git`,
  `node_modules`, `__pycache__`, `$Recycle.Bin`, `System Volume Information`,
  `AppData`, `.venv`, `venv`), Microsoft Office owner/lock files (`~$…`), and
  files above `--max-size`.
- Directory traversal runs on a pool of scanning threads (default 16) so the
  per-folder latency of network/UNC drives overlaps; tune with `--scan-workers`
  (`1` = serial). Files are still streamed lazily as they are found.
- Size/modified time are captured once during traversal and reused by the
  matchers, so filename search performs **no extra `stat` syscalls** — it runs
  about as fast as the raw directory walk (a big win on network drives).
- Deep paths beyond the Windows 260-character `MAX_PATH` limit are handled
  automatically (via `\\?\` extended-length paths), so files in long folder
  trees on network drives are both found and opened correctly.
- Content parsing runs on a `ThreadPoolExecutor`, which overlaps the heavy
  I/O of large/network files with directory traversal. Tune with `--workers`.
- A progress bar (via `tqdm`) shows scan and read throughput.

## Security

Snippets, filenames, and locations come from untrusted files. On CSV/Excel
export, any cell value starting with `=`, `+`, `-`, `@`, or a control character
is prefixed with `'` to prevent **spreadsheet formula injection** when the output
is opened in Excel. Corrupt or locked files are logged and skipped, never
executed. The tool only reads the paths you point it at and never evaluates file
contents.

## Testing

The suite is written with stdlib `unittest`, so it runs under either runner:

```powershell
python -m unittest discover -s tests      # stdlib
pytest                                      # if installed (pip install -e ".[dev]")
```

Tests generate real sample `.pdf/.docx/.xlsx/.pptx` files in a temp directory and
assert on location accuracy, ranking math, export structure, and the
formula-injection mitigation.

## Limitations & future work

- **No OCR**: scanned/image-only PDFs yield no text. (Future enhancement.)
- **Local/UNC paths only**: cloud drives (OneDrive/SharePoint sync APIs) are out
  of scope; point the tool at the synced local folder instead.
- **CLI only** for V1.
- Very large zipped Office files rely on the `--max-size` cap and openpyxl's
  read-only streaming as a guard against decompression blow-up.
