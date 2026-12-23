# Drive Search

Search local folders, mapped drives and network shares (`C:\`, `T:\`,
`\\server\share`) by **file name** and, optionally, **file content**. Results are
ranked and can be exported to Excel or CSV.

There are two programs, and neither needs anything installed to run:

- `drive-search-gui.exe`: the desktop app. Press **Help** in it for a guide.
- `drive-search.exe`: the same search on the command line.

## Build

Needs only [Rust](https://rustup.rs). Visual Studio and administrator rights are
not required:

```powershell
rustup default stable-x86_64-pc-windows-gnullvm
cargo build --release      # programs appear in target\release
cargo test
```

The usual `x86_64-pc-windows-msvc` toolchain should also work if Visual Studio's
C++ tools are installed, but has not been tried.

## Command line

```powershell
drive-search reprime --root C:\Projects
drive-search '39-0097-5010' --root T:\Projects --content --ext pdf,docx --output results.xlsx
drive-search 'valve "shut off"; pump' --content     # two searches; note the outer quotes
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--root` | current folder | Folder to search; repeat for several |
| `--content` | off | Search inside files too |
| `--ext` | all | Only these extensions, e.g. `pdf,docx` |
| `--strictness` | `Balanced` | `Exact`, `Strict`, `Balanced` or `Relaxed` |
| `--case-sensitive` | off | |
| `--max-content-size` | 20 | Do not look inside files above this many MB |
| `--max-size` | none | Ignore files above this many MB altogether |
| `--read-online` | off | Download and read online-only files |
| `--output` | | Write a `.csv` or `.xlsx` file |
| `--top` | 100 | Results kept per search; `0` keeps all |
| `--index` | off | Reuse text saved by earlier searches |
| `--verbose` | off | Also list every file and folder not searched, and why (the first 1,000 of each kind) |

`drive-search --help` lists the rest. The exit code is 0 on success, even with no
results, and 2 on an error.

## What is searched

- **Names:** every file, plus the names of the folders it is in.
- **Contents:** `.txt .md .csv .log .json .xml .py`, PDF, Word (`.docx .docm
  .dotx .dotm .doc`), Excel (`.xlsx .xlsm .xltx .xltm .xls`) and PowerPoint
  (`.pptx .pptm .ppsx .potx .ppt`). Files over 20 MB are found by name only,
  unless you raise the limit.
- **Online-only files** (OneDrive and similar) are not opened, because opening
  downloads them. They are found by name, and their contents are searched if the
  index already holds the text. **Read online-only files** in the window, or
  `--read-online`, reads them.
- **Skipped:** `.git`, `node_modules`, `__pycache__`, `.venv`, `venv`, `AppData`,
  the recycle bin, system volume information, links, and Office lock files
  (`~$...`).

After each search the app says how many files and folders it could not search and
why, and if the index could not be used. **Not searched…** lists them (the first
1,000 of each kind). Excel exports have the same list on a second sheet, `Not
searched`; CSV files hold the results only. A list that was cut says so.

Scanned PDFs contain no text (there is no OCR), and `.doc`/`.ppt` text is
extracted on a best-effort basis.

## How matching works

- All words of a search must be found, in any mix of name, folder and contents.
- `"Quotes"` make a phrase. A phrase may run over a line break or table cells.
- `;` separates independent searches that share one pass over the files.
- Part numbers match whatever their separators: `558-2-30196` finds
  `558 2 30196`, `558_2_30196` and `558230196`. Inside files this applies from six
  letters and digits upwards.
- *Exact* accepts whole words only. The other levels match anywhere and also find
  names holding just the first part of a longer part number.

| Found | Points |
| --- | --- |
| File name equals the word / contains it | 100 / 50 |
| Only a folder name contains it | 25 |
| In the contents | 10 each, up to 50 |
| Name and contents agree / folder and contents agree | +10 / +8 (+23 for all three) |
| Changed in the last 30 days | +5 |

## Data kept on this PC

Everything is under `%LOCALAPPDATA%\drive_search`:

- A log.
- `settings.json`, from the desktop app: your folders, options, ticked file types
  and last 20 searches. **Recent > Clear recent searches** removes the searches.
- The index, if you use it. It holds a readable copy of document text. Delete it
  with **Index… > Clear index** or `drive-search --clear-index`.

Searched folders are never written to.

## Licences

The app is MIT-licensed. Its interface uses [Slint](https://slint.dev) under the
Slint Royalty-free License, which requires the "Made with Slint" badge in the Help
window to stay.
