"""A scrollable Help dialog explaining how the Drive Search GUI works."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from .theme import EATON_BLUE

_HELP_HTML = f"""
<h2 style="color:{EATON_BLUE}; margin-bottom:2px;">Drive Search</h2>
<p style="color:#666666; margin-top:0;">
  Find files anywhere on a local or mapped network drive by their
  <b>name</b> and, optionally, their <b>contents</b> &mdash; then rank and
  export the results.
</p>

<h3 style="color:{EATON_BLUE};">1. Choose where to look</h3>
<p>
  Press <b>Add folders&hellip;</b> to pick one or more folders (hold
  <i>Ctrl</i> or <i>Shift</i> to select several at once). Selected folders and
  everything inside them are searched. Use <b>Remove</b> to drop the highlighted
  folders, or <b>Clear All</b> to start over.
</p>

<h3 style="color:{EATON_BLUE};">2. Type what to look for</h3>
<ul>
  <li><b>Several words</b> (e.g. <code>reprime pump</code>) must <i>all</i>
      appear &mdash; the more that match, the higher the result ranks.</li>
  <li><b>"Quotes"</b> match an exact phrase, e.g.
      <code>"shut off valve"</code>.</li>
  <li>A <b>semicolon</b> runs several independent searches in one pass, e.g.
      <code>reprime; valve; "shut off"</code>. A <b>Query</b> column then shows
      which search each result came from.</li>
  <li>Part numbers and engineering IDs match regardless of separators, so
      <code>558-2-30196</code> also finds <code>558 2 30196</code>,
      <code>558_2_30196</code> or <code>5582030196</code>.</li>
</ul>

<h3 style="color:{EATON_BLUE};">3. Fine-tune the search</h3>
<ul>
  <li><b>Search inside file contents</b> &mdash; also reads the text inside
      documents (text, PDF, Word, Excel and PowerPoint, including the legacy
      <code>.doc</code>, <code>.xls</code> and <code>.ppt</code> formats).
      Filenames are always searched; contents only when this is ticked.</li>
  <li><b>Case sensitive</b> &mdash; treat upper- and lower-case as different.
      Off by default.</li>
  <li><b>Match</b> (strictness) &mdash; controls how precisely your search
      terms must appear:
      <ul>
        <li><b>Exact</b> &ndash; each term must match a <i>whole word</i>,
            exactly as typed, so <code>G</code> matches a standalone
            <code>G</code> but not the <code>g</code> inside <code>meeting</code>
            (part numbers still ignore separators).</li>
        <li><b>Strict</b> &ndash; matches anywhere; a partial part number needs
            at least 90% (min 10 characters).</li>
        <li><b>Balanced</b> (default) &ndash; at least 75% (min 8 characters).</li>
        <li><b>Relaxed</b> &ndash; as little as 60% (min 5 characters).</li>
      </ul>
      The looser levels also flag files whose name contains the <i>leading
      part</i> of a longer part number you searched for (searching
      <code>ID285TH1</code> can still surface an existing <code>ID285</code>).</li>
  <li><b>File types</b> &mdash; limit the search to certain kinds of files. Open
      a group (Documents, Spreadsheets, CAD and 3D models&hellip;) and tick the
      exact extensions you want, or leave it on <b>All</b> to search everything.
      Narrowing the types also makes the scan faster.</li>
</ul>
<p>
  <b>Use content index</b> (available with <i>Search inside file contents</i>)
  keeps a local copy of the text extracted from the files you search, so repeat
  searches skip files that have not changed. This copy is stored in your Windows
  user profile, not on the shared drive. To delete it, open <b>Index&hellip;</b>
  and choose <b>Clear index</b>.
</p>

<h3 style="color:{EATON_BLUE};">4. Run the search</h3>
<p>
  Press <b>Search</b> (or <i>Enter</i>). A progress bar shows live scanning and
  reading progress, the file currently being processed, the time elapsed and an
  estimate of the time remaining. Press <b>Stop</b> to end a long search and keep
  whatever has been found so far. Your PC is kept awake while a search runs so it
  won't sleep &mdash; and mapped network drives won't drop out &mdash; part-way
  through (the screen may still turn off).
</p>

<h3 style="color:{EATON_BLUE};">5. Read the results</h3>
<p>
  Matches appear in the table as they are found and settle into ranked order when
  the search finishes. Each file's score combines a filename match (strongest), a
  match in a parent <b>folder</b> name, each content hit, and a small boost for
  recently modified files. <b>Double-click any row to open the file</b>; the
  <b>Path</b> column shows its full location.
</p>

<h3 style="color:{EATON_BLUE};">6. Save the results</h3>
<p>
  Press <b>Export&hellip;</b> to write the results to an Excel
  (<code>.xlsx</code>) or CSV (<code>.csv</code>) file, chosen by the extension
  you type.
</p>

<h3 style="color:{EATON_BLUE};">7. Search several things at once</h3>
<p>
  <b>New search window</b> (<i>Ctrl+N</i>) opens a second, independent window
  &mdash; its own folders, query and results &mdash; running on its own
  background thread, so a slow search in one window never blocks another. The
  current folders are copied across for you.
</p>

<p style="color:#999999; margin-top:16px;">Version {__version__}</p>
"""


class HelpDialog(QDialog):
    """A read-only, scrollable guide to the Drive Search GUI's features."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Drive Search \u2014 Help")
        self.resize(700, 640)

        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setHtml(_HELP_HTML)
        layout.addWidget(browser)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
