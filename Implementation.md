# Implementation plan

Improvements to Drive Search, in the order they should be made. Each
job can be done and committed on its own unless it names a dependency.

**Size:** S = one or two places, M = several files, L = new subsystem.

| # | Job | Size | Depends on | Release | Done |
| --- | --- | --- | --- | --- | --- |
| 0 | Commit the Rust rewrite (tag `v2.0.0` still to do) | S | | 2.0 | [ ] |
| 1 | Show why each file matched | S | 0 | 2.0 | [x] |
| 2 | Right-click menu on results | S | 0 | 2.0 | [x] |
| 3 | Remember folders and settings | M | 0 | 2.0 | [x] |
| 4 | Sort by column | M | 0 | 2.0 | [x] |
| 5 | List what was not searched | M | 0 | 2.0 | [x] |
| 6 | Say when the index is not used | S | 0 | 2.0 | [x] |
| 7 | Do not download online-only files | M | 5 | 2.0 | [x] |
| 8 | Review the 5 MB content limit (now 20 MB) | S | 0 | 2.0 | [x] |
| 9 | Instant file name search | L | 5 | 3.0 | [ ] |
| 10 | Outlook `.msg` files | M | 0 | Later | [ ] |
| 11 | OCR for scanned PDFs | L | 5 | Later | [ ] |
| 12 | Automated tests (CI) | S | 0 | 2.0 | [x] |
| 13 | Replace outdated AI instructions | S | 0 | 2.0 | [x] |

If file name searches of very large drives are the main use, do job 9 straight
after job 5.

## Rules for every job

- Keep to the rules in `ARCHITECTURE.md`, above all **never miss silently**:
  anything not searched is counted and shown.
- Only `src/bin/drive-search-gui.rs` and `ui/` know about Slint. Search logic stays
  in the library, so the command line gets it too.
- Never write to searched folders.
- New logic gets a test that fails without it. `cargo test` must pass.
- Update `README.md`, the Help window and `VERSION_HISTORY.md` when users will
  notice the change.

---

## 0. Commit the Rust rewrite

**Why:** `src/`, `ui/`, `Cargo.toml`, `Cargo.lock`, `build.rs`, `.cargo/` and
`AUDIT.md` are untracked. They exist only on this PC.

**Do**
- Check that `target/` is ignored, then commit the new files together with the
  removal of the Python code.
- Tag the commit `v2.0.0` and push it.

**Done when:** `git status` is clean, and a fresh clone builds and passes its tests.

---

# Make results useful (2.0)

## 1. Show why each file matched

**Why:** every `Match` already has a `snippet` and an `evidence` list, but the
window never shows them. They are only visible in an export.

**Do**
- Add a preview pane below the table in `ui/main.slint`.
- Handle the table's `current-row-changed` callback: look up the row in
  `State::results` and show the full path and the evidence lines.
- Clear the pane when a search starts and when the final results replace the live
  ones, because the row then holds a different file.

**Done when**
- Selecting a row with the mouse or the arrow keys shows its evidence.
- Long text wraps or scrolls, and the pane is readable by a screen reader.

**Leave out:** highlighting the matched word. Slint's plain `Text` has one style.

## 2. Right-click menu on results

**Why:** opening the file is the only action. People often want its folder.

**Do**
- Add **Open**, **Show in folder** and **Copy path**, using Slint's
  `ContextMenuArea`. Select the row that was right-clicked first
  (`row-pointer-event` reports it).
- Show in folder: use the Windows shell (`SHOpenFolderAndSelectItems`) rather than
  building an `explorer /select,` command line, which breaks on commas in paths.
- Add Ctrl+C for Copy path on the selected row.

**Done when**
- All three work on a local path, a `\\server\share` path and a name containing
  commas and spaces.
- A file deleted since the search gives a clear message.

## 3. Remember folders and settings

**Why:** every launch starts with no folders and default options.

**Do**
- Save folders, options, ticked file types and the last 20 searches to
  `%LOCALAPPDATA%\drive_search\settings.json`. Save when a search starts.
- Write to a temporary file and rename it, so a crash cannot leave half a file.
- Load it at start-up. Folders given as arguments replace the saved ones.
- A missing or damaged file means defaults and a log line, never an error.
- Offer recent searches in the search box, with a way to clear them.

**Decide:** with several windows open, the last search started wins.

**Done when**
- Closing and reopening restores everything.
- Tests cover a save and load, a damaged file, and a file from an older version
  with fields missing.

## 4. Sort by column

**Why:** the newest revision is often the one wanted, but only score order exists.

**Do**
- Handle the table's `sort-ascending` and `sort-descending` callbacks.
- Sort `State::results` and rebuild the rows from it. Row numbers are used to open
  files, so the two must never be in different orders.
- Sort on real values (dates, numbers), not on the text shown.
- Keep each file's original rank in the Rank column, so sorting by Rank restores
  the first order.
- Column numbers shift by one when the Query column is shown.

**Watch out:** the window keeps only the best 1,000 results. Sorting by Modified
then gives the newest *of those*, not the newest of all. Say so in the status line
when results were cut, or raise `TOP` if the table stays quick with more rows.

**Done when**
- Opening, previewing and exporting after a sort all use the right file.
- A test covers sorting by date and by score, including equal values.

## 5. List what was not searched

**Why:** the status line can say "673 files could not be read" without saying
which. Unreadable files are only in the log. PDFs without text and files over the
size limit are not named anywhere.

**Do**
- In `src/engine.rs`, record a path and a reason for each gap next to `Counts`.
  Folders that cannot be listed come from `src/scanner.rs`.
- Keep the first 1,000 entries of each kind, so a huge drive cannot fill memory.
  The counts stay exact.
- Make the "Not searched" text open a list grouped by reason, with **Copy** and
  **Show in folder**.
- Add the list to the Excel export as a second sheet. Leave CSV as it is.

**Done when**
- `every_gap_is_counted` also checks the paths and reasons.
- "Access is denied" can be told apart from a damaged file.

---

# Close the remaining silent gaps (2.0)

## 6. Say when the index is not used

**Why:** if the index cannot be opened, the search carries on without it and only
the log says so. The user just sees a slow search.

**Do**
- Pass the reason from the search thread to the window and add it to the summary,
  for example "The index was not used: it is in use by another Drive Search."

**Done when:** a search with a damaged index file finishes and shows the reason.
The command line already prints this warning, so it needs no change.

## 7. Do not download online-only files

**Why:** OneDrive and similar tools leave placeholders for files kept online.
Reading one downloads it. `src/scanner.rs` does not look for them, so a content
search could download a whole library. This comes from reading the code and has
not been tested.

**Do**
- First confirm the problem on a small OneDrive folder.
- In `src/scanner.rs`, read the file attributes that come with the folder listing
  and mark files with `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS`,
  `FILE_ATTRIBUTE_RECALL_ON_OPEN` or `FILE_ATTRIBUTE_OFFLINE`.
- In `src/engine.rs`, match marked files by name, use indexed text if it is still
  valid, and otherwise count them as a new gap: "online-only files".
- Add an opt-in to read them anyway, off by default.

**Watch out:** some archive systems on network drives also set `OFFLINE`. The gap
message makes that visible.

**Done when:** a content search leaves online-only files online, finds them by
name and reports how many were not read.

## 8. Review the 5 MB content limit

**Why:** drawings and reports are often larger, so by default they are found by
name only.

**Do**
- Run the same content search on a typical `T:\` project folder with
  `--max-content-size` 5, 20 and 50, without the index. Run each twice, as Windows
  caches files. Note time, peak memory and the number of files too large.
- Raise `DEFAULT_MAX_CONTENT_MB` to the largest value with an acceptable time.
- Keep the choices in `SIZE_LIMITS_MB` in step, as its first entry is the default.

**Done when:** the measurements are in the commit message, and the README and Help
give the new default.

---

# Release 3.0: speed

## 9. Instant file name search

**Why:** a logged name search spent 3m 50s walking 16.8 million files. The index
holds file contents only, so repeating that search is no faster.

**Do**
1. **Prototype first.** Save the names, sizes and dates of one large drive, and
   measure the size on disk and the time to search it. Stop here if it is not
   clearly faster than a walk.
2. Store one record per folder: its files (name, size, modified) and subfolders.
   Keep it apart from the content index, so clearing one keeps the other.
3. On a search, show matches from the saved list at once, marked "from the list
   saved 2 hours ago".
4. Walk the folders as today, then add new files, drop deleted ones and save the
   updated list.
5. Replace a folder's record only after it was listed completely. A lost network
   connection must not look like deleted files.
6. Use it for content searches only to show name matches early.

**Decide before starting**
- Is it on by default? It stores file names, not contents, in the user's profile.
- May the user skip the walk? If so, the summary must say that newer files may be
  missing.

**Watch out**
- A folder's modified date does not show changes to the files inside it or in its
  subfolders, so it cannot be used to skip a folder safely.
- `Index::write` reads its whole usage table on every flush. Do not copy that
  design for millions of rows.

**Done when**
- First results for a drive already saved appear within about a second.
- After the walk, results are identical to a search without the saved list.
- Tests cover added, deleted, changed and unreadable folders, and cancelling.

---

# Later: more kinds of file

## 10. Outlook `.msg` files

**Why:** project folders often hold saved emails. Check that yours do first.

**Do**
- Follow "Adding a file format" in `ARCHITECTURE.md`. The `cfb` crate, already
  used for `.doc`, opens `.msg` files.
- Read the subject, sender, recipients, plain-text body and attachment names.
- Text may be UTF-16 or an older 8-bit encoding. Handle both.
- `.msg` is already in the file type list (`src/filetypes.rs`); no change there.

**Leave out at first:** text inside attachments, and emails that only have an RTF or
HTML body. Count those as having no searchable text.

**Done when:** tests cover both encodings, a damaged file and an email without a
plain-text body.

## 11. OCR for scanned PDFs

**Why:** scanned PDFs are found by name only.

**Do**
1. **Measure first.** Use job 5 to see how many PDFs on `T:\` have no text. The
   largest content search in the log had only 17 files without text.
2. If it is worth it, use what Windows includes: `Windows.Data.Pdf` to draw pages and
   `Windows.Media.Ocr` to read them. Nothing extra to install, and documents stay
   on the PC.
3. Make it a separate option, off by default, and only for PDFs without text.
4. Require the index, so each page is read once. Mark text as "page 3 (OCR)".
5. Limit pages per file, and allow for the reader's two-minute stall limit.

**Watch out:** OCR confuses `0`/`O` and `1`/`I`, which matters for part numbers. It
also needs a Windows language pack; report it if missing.

**Done when:** a scanned test page is found by its text, and Stop still works at once.

---

# Housekeeping

## 12. Automated tests (CI)

**Do**
- Add `.github/workflows/test.yml`: on every push and pull request, run
  `cargo test --locked` on a Windows runner.
- Use the `x86_64-pc-windows-gnullvm` toolchain, as that is what is shipped.

**Done when:** a deliberately broken test makes the check fail.

## 13. Replace outdated AI instructions

**Why:** `.github/copilot-instructions.md` and most of `.github/skills/` describe
another app (Test Data Analyser). `.github/agents/` and `PERFORMANCE_TASKS.md`
describe the deleted Python code. AI tools follow them and will be misled.

**Do**
- Rewrite `copilot-instructions.md` in under 30 lines: what the app is, a pointer to
  `ARCHITECTURE.md`, and the build and test commands.
- Delete the agents, the skills that do not apply and `PERFORMANCE_TASKS.md`. Git
  keeps the history.

**Done when:** nothing in `.github/` mentions PySide6, pandas, plotting or
`run_search` in Python.

---

# Not planned

| Idea | Why not |
| --- | --- |
| AI or meaning-based search | Part numbers and exact phrases need exact matching |
| A full-text search engine | The current index is quick enough so far; revisit if repeat content searches become too slow |
| Adjustable scoring | Sorting by column (job 4) covers the need |
