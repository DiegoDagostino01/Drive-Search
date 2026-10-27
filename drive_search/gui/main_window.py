"""Main window for the Drive Search GUI (thin: collect input, render results)."""
from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import (
    QModelIndex,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableView,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    DEFAULT_MATCH_STRICTNESS,
    FILE_TYPE_CATEGORIES,
    MATCH_STRICTNESS_LEVELS,
)
from ..index import IndexStats
from ..models import Match, SearchProgress
from ..power import KEEP_AWAKE
from .help_dialog import HelpDialog
from .results_model import PATH_COLUMN, QUERY_COLUMN, ResultsTableModel
from .viewmodel import (
    SearchOutcome,
    SearchRequest,
    SearchViewModel,
    eta_text,
    format_duration,
)
from .worker import SearchWorker

logger = logging.getLogger(__name__)

#: Cap on rows shown live while a search is still running (final view is top-N).
_LIVE_ROW_CAP = 1000


def _format_bytes(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


class _IndexStatsSignals(QObject):
    """Carries a background index-stats result back to the UI thread."""

    loaded = Signal(int, object)  # (request token, IndexStats or None on failure)


class _IndexStatsJob(QRunnable):
    """Reads index statistics off the UI thread."""

    def __init__(
        self, viewmodel: SearchViewModel, token: int, signals: _IndexStatsSignals
    ) -> None:
        super().__init__()
        self._viewmodel = viewmodel
        self._token = token
        self._signals = signals

    def run(self) -> None:
        try:
            stats = self._viewmodel.index_stats()
        except Exception:
            logger.exception("Reading index statistics failed")
            stats = None
        try:
            self._signals.loaded.emit(self._token, stats)
        except RuntimeError:  # window and its signals object were deleted mid-read
            pass


class _CheckableMenu(QMenu):
    """A menu that stays open while checkable items are toggled (multi-select).

    The default ``QMenu`` closes after a single click; for a list of file-type
    filters the user usually wants to tick several, so a click on a checkable
    item toggles it in place and keeps the menu open.
    """

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        action = self.activeAction()
        if action is not None and action.isEnabled() and action.isCheckable():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


class MainWindow(QMainWindow):
    """A small window to search a folder by filename and (optionally) content."""

    #: Strong references to every open window so independently-created search
    #: windows are not garbage-collected while they run. Entries are removed on
    #: close (see :meth:`closeEvent`).
    _windows: "set[MainWindow]" = set()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Drive Search")
        self.resize(940, 580)
        MainWindow._windows.add(self)
        self._viewmodel = SearchViewModel()
        self._worker: SearchWorker | None = None
        self._awake_held = False
        self._close_pending = False  # set while closeEvent waits for the worker
        self._outcome = SearchOutcome()
        self._reading_start: float | None = None
        self._reading_base = 0
        self._search_start: float | None = None
        self._phase = "scanning"
        self._processed = 0
        self._total = 0
        self._readable_total = 0
        self._scanned = 0
        self._current = ""
        self._current_display = ""
        self._stopping = False
        self._seen_paths: set[Path] = set()
        self._busy = False
        self._stats_token = 0
        self._stats_signals = _IndexStatsSignals(self)  # reused across refreshes
        self._stats_signals.loaded.connect(self._on_index_stats_loaded)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._refresh_status)
        self._build_ui()

    # -- UI construction ----------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Folders:"))
        folder_row.addStretch(1)
        self.help_button = QPushButton("Help")
        self.help_button.setToolTip("Show a short guide to how Drive Search works.")
        self.help_button.clicked.connect(self._on_help)
        folder_row.addWidget(self.help_button)
        folder_row.addSpacing(16)
        self.new_window_button = QPushButton("New search window")
        self.new_window_button.setToolTip(
            "Open another search window to run a second search at the same "
            "time (Ctrl+N)."
        )
        self.new_window_button.setShortcut("Ctrl+N")
        self.new_window_button.clicked.connect(self._on_new_window)
        folder_row.addWidget(self.new_window_button)
        folder_row.addSpacing(16)
        self.add_folder_button = QPushButton("Add folders\u2026")
        self.add_folder_button.clicked.connect(self._on_add_folder)
        folder_row.addWidget(self.add_folder_button)
        self.remove_folder_button = QPushButton("Remove")
        self.remove_folder_button.clicked.connect(self._on_remove_folder)
        folder_row.addWidget(self.remove_folder_button)
        self.clear_folders_button = QPushButton("Clear All")
        self.clear_folders_button.setToolTip("Remove every folder from the list.")
        self.clear_folders_button.clicked.connect(self._on_clear_folders)
        folder_row.addWidget(self.clear_folders_button)
        layout.addLayout(folder_row)

        self.folder_list = QListWidget()
        self.folder_list.setSelectionMode(
            QListWidget.SelectionMode.ExtendedSelection
        )
        self.folder_list.setMaximumHeight(110)
        self.folder_list.setToolTip(
            "Folders to search. Use \u201cAdd folder\u2026\u201d to add more than one."
        )
        layout.addWidget(self.folder_list)

        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Search for:"))
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText(
            'text or file name \u2014 use ; for several searches at once, '
            '"quotes" for an exact phrase'
        )
        self.query_edit.setToolTip(
            "Separate independent searches with a semicolon (;) to scan once and "
            "match them all, e.g.  reprime; valve; \"shut off\".  Within a single "
            "search, words are AND-matched and \"quotes\" mark an exact phrase."
        )
        self.query_edit.returnPressed.connect(self._on_search)
        search_row.addWidget(self.query_edit, 1)
        layout.addLayout(search_row)

        options_row = QHBoxLayout()
        self.content_check = QCheckBox("Search inside file contents")
        self.index_check = QCheckBox("Use content index (faster repeat searches)")
        self.index_check.setToolTip(
            "Stores extracted text locally in your user profile so unchanged files "
            "aren't re-read; only files you search are indexed."
        )
        self.index_check.setEnabled(False)  # only meaningful with content search
        self.content_check.toggled.connect(self._sync_index_check)
        self.case_check = QCheckBox("Case sensitive")
        options_row.addWidget(self.content_check)
        options_row.addWidget(self.index_check)
        options_row.addWidget(self.case_check)
        self._build_strictness_control()
        options_row.addWidget(self.strictness_label)
        options_row.addWidget(self.strictness_combo)
        self._build_file_type_control()
        options_row.addWidget(self.file_type_button)
        self._build_index_control()
        options_row.addWidget(self.index_button)
        options_row.addStretch(1)
        self.search_button = QPushButton("Search")
        self.search_button.setDefault(True)
        self.search_button.clicked.connect(self._on_search)
        options_row.addWidget(self.search_button)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._on_stop)
        options_row.addWidget(self.stop_button)
        self.export_button = QPushButton("Export\u2026")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._on_export)
        options_row.addWidget(self.export_button)
        layout.addLayout(options_row)

        self._results = ResultsTableModel(self)
        self.table = QTableView()
        self.table.setModel(self._results)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(PATH_COLUMN, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self._on_open_row)
        layout.addWidget(self.table, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.current_label = QLabel("")
        self.current_label.setStyleSheet("color: #888888;")
        # A long path must not widen the window: ignore the label's content width
        # and elide the text to fit instead (see _elide_current_path).
        self.current_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.current_label.setVisible(False)
        layout.addWidget(self.current_label)

        self.status_label = QLabel("Add folders and enter a search term to begin.")
        layout.addWidget(self.status_label)

    def _build_strictness_control(self) -> None:
        """Build the "Match" (search strictness) dropdown.

        It controls how much of an engineering identifier must be present before
        a *partial* filename/folder match is surfaced — from “Exact” (whole
        terms only) to “Relaxed” (as little as 60% / 5 characters).
        """
        self.strictness_label = QLabel("Match:")
        self.strictness_combo = QComboBox()
        for level in MATCH_STRICTNESS_LEVELS:
            self.strictness_combo.addItem(level.label, level.label)
            self.strictness_combo.setItemData(
                self.strictness_combo.count() - 1,
                level.description,
                Qt.ItemDataRole.ToolTipRole,
            )
        default_index = self.strictness_combo.findData(DEFAULT_MATCH_STRICTNESS)
        if default_index >= 0:
            self.strictness_combo.setCurrentIndex(default_index)
        tip = (
            "How strict matches must be. \u201cExact\u201d matches only whole "
            "words exactly as typed (so \u201cG\u201d matches a standalone "
            "\u201cG\u201d, not the \u201cg\u201d inside \u201cmeeting\u201d); "
            "looser levels match anywhere in a name and can surface the leading "
            "part of a longer part number you searched for."
        )
        self.strictness_label.setToolTip(tip)
        self.strictness_combo.setToolTip(tip)

    def _selected_strictness(self) -> str:
        """Return the label of the chosen strictness level."""
        data = self.strictness_combo.currentData()
        return data if isinstance(data, str) else DEFAULT_MATCH_STRICTNESS

    def _build_file_type_control(self) -> None:
        """Build the "File types" dropdown.

        The top level offers "All file types" plus one submenu per category; each
        submenu lists the exact extensions (``.pdf``, ``.docx`` …) as checkable
        items, with a "Select all" to toggle the whole group. The search is
        limited to the ticked extensions.
        """
        self.file_type_button = QPushButton("File types: All")
        self.file_type_button.setToolTip(
            "Limit the search to specific file types. Open a group (e.g. "
            "Documents) and tick the exact extensions you want \u2014 or leave "
            "\u201cAll\u201d to search every file."
        )
        menu = _CheckableMenu(self.file_type_button)
        self._all_file_types_action = menu.addAction("All file types")
        self._all_file_types_action.setCheckable(True)
        self._all_file_types_action.setChecked(True)
        self._all_file_types_action.triggered.connect(
            self._on_all_file_types_toggled
        )
        menu.addSeparator()

        self._ext_actions: dict[str, QAction] = {}
        self._group_actions: dict[str, QAction] = {}
        self._group_exts: dict[str, list[str]] = {}
        self._file_type_submenus: list[_CheckableMenu] = []
        placed: set[str] = set()
        for name, exts in FILE_TYPE_CATEGORIES.items():
            group_exts = sorted(ext for ext in exts if ext not in placed)
            if not group_exts:
                continue
            placed.update(group_exts)
            self._group_exts[name] = group_exts

            submenu = _CheckableMenu(name.replace("&", "&&"), menu)
            self._file_type_submenus.append(submenu)
            group_action = submenu.addAction("Select all")
            group_action.setCheckable(True)
            group_action.triggered.connect(
                lambda checked, n=name: self._on_file_type_group_toggled(n, checked)
            )
            self._group_actions[name] = group_action
            submenu.addSeparator()
            for ext in group_exts:
                ext_action = submenu.addAction(ext)
                ext_action.setCheckable(True)
                ext_action.triggered.connect(self._on_file_type_extension_toggled)
                self._ext_actions[ext] = ext_action
            menu.addMenu(submenu)

        self.file_type_button.setMenu(menu)

    def _on_all_file_types_toggled(self, checked: bool) -> None:
        if checked:
            for action in self._ext_actions.values():
                action.setChecked(False)
            for action in self._group_actions.values():
                action.setChecked(False)
        elif not any(a.isChecked() for a in self._ext_actions.values()):
            # "All" can only be turned off by ticking a specific type.
            self._all_file_types_action.setChecked(True)
        self._update_file_type_button()

    def _on_file_type_group_toggled(self, category: str, checked: bool) -> None:
        for ext in self._group_exts.get(category, ()):
            self._ext_actions[ext].setChecked(checked)
        self._sync_file_type_state()

    def _on_file_type_extension_toggled(self) -> None:
        self._sync_file_type_state()

    def _sync_file_type_state(self) -> None:
        """Reconcile each group's "Select all" tick and the "All" item with the
        per-extension selection, then refresh the button text."""
        for name, exts in self._group_exts.items():
            all_on = all(self._ext_actions[ext].isChecked() for ext in exts)
            self._group_actions[name].setChecked(all_on)
        any_selected = any(a.isChecked() for a in self._ext_actions.values())
        self._all_file_types_action.setChecked(not any_selected)
        self._update_file_type_button()

    def _selected_extensions(self) -> list[str]:
        """Return the ticked extensions, or ``[]`` when "All" is selected."""
        if self._all_file_types_action.isChecked():
            return []
        return [
            ext for ext, action in self._ext_actions.items() if action.isChecked()
        ]

    def _update_file_type_button(self) -> None:
        selected = self._selected_extensions()
        if not selected:
            text = "File types: All"
        elif len(selected) == 1:
            text = f"File types: {selected[0]}"
        else:
            text = f"File types: {len(selected)} types"
        self.file_type_button.setText(text.replace("&", "&&"))

    def _build_index_control(self) -> None:
        """Build the "Index…" menu: a stats line plus a guarded "Clear index" action."""
        self.index_button = QPushButton("Index\u2026")
        self.index_button.setToolTip("Show or clear the local content index.")
        menu = QMenu(self.index_button)
        self._index_stats_action = menu.addAction("")
        self._index_stats_action.setEnabled(False)
        menu.aboutToShow.connect(self._refresh_index_stats)
        menu.addSeparator()
        self._clear_index_action = menu.addAction("Clear index\u2026")
        self._clear_index_action.triggered.connect(self._on_clear_index)
        self.index_button.setMenu(menu)

    def _refresh_index_stats(self) -> None:
        self._stats_token += 1
        self._index_stats_action.setText("Loading\u2026")
        QThreadPool.globalInstance().start(
            _IndexStatsJob(self._viewmodel, self._stats_token, self._stats_signals)
        )

    def _on_index_stats_loaded(self, token: int, stats: IndexStats | None) -> None:
        # Drop results from an earlier menu open that finished after a newer one.
        if token == self._stats_token:
            self._show_index_stats(stats)

    def _show_index_stats(self, stats: IndexStats | None) -> None:
        if stats is None:
            self._index_stats_action.setText("Index statistics unavailable")
            return
        state = "" if stats.enabled else " (unavailable)"
        self._index_stats_action.setText(
            f"{stats.files:,} files indexed, {_format_bytes(stats.stored_bytes)} "
            f"of {_format_bytes(stats.max_bytes)} used{state}"
        )

    def _on_clear_index(self) -> None:
        answer = QMessageBox.question(
            self,
            "Drive Search",
            "Delete the content index? Cached text is removed from your user profile "
            "and re-read on the next indexed search.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        error = self._viewmodel.clear_index()
        if error is not None:
            QMessageBox.warning(self, "Clear index", error)
            return
        self._refresh_index_stats()

    # -- Slots --------------------------------------------------------------
    def _on_help(self) -> None:
        """Open a non-modal guide explaining how the app works."""
        dialog = HelpDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_new_window(self) -> None:
        """Open a second, independent search window that runs in parallel.

        The current folder list is copied across so the new window is ready to
        search the same locations with a different query or file-type filter.
        """
        window = MainWindow()
        for folder in self._selected_folders():
            window.folder_list.addItem(folder)
        # Offset slightly so the new window does not sit exactly on this one.
        geometry = self.geometry()
        window.move(geometry.x() + 40, geometry.y() + 40)
        window.show()
        window.raise_()
        window.activateWindow()

    def _on_add_folder(self) -> None:
        dialog = self._make_folder_dialog()
        if dialog.exec():
            for raw in dialog.selectedFiles():
                folder = str(Path(raw)) if raw else ""
                if folder and not self._folder_listed(folder):
                    self.folder_list.addItem(folder)

    def _make_folder_dialog(self) -> QFileDialog:
        """A non-native folder picker that allows selecting several folders.

        The native Windows dialog can only pick one folder at a time, so use the
        Qt dialog and switch its internal views to extended selection.
        """
        start = str(Path.home())
        if self.folder_list.count():
            start = self.folder_list.item(self.folder_list.count() - 1).text()
        dialog = QFileDialog(self, "Add folders to search", start)
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly, True)
        for view in (
            dialog.findChild(QListView, "listView"),
            dialog.findChild(QTreeView),
        ):
            if isinstance(view, QAbstractItemView):
                view.setSelectionMode(
                    QAbstractItemView.SelectionMode.ExtendedSelection
                )
        return dialog

    def _on_remove_folder(self) -> None:
        for item in self.folder_list.selectedItems():
            self.folder_list.takeItem(self.folder_list.row(item))

    def _on_clear_folders(self) -> None:
        self.folder_list.clear()

    def _folder_listed(self, path: str) -> bool:
        return any(
            self.folder_list.item(i).text() == path
            for i in range(self.folder_list.count())
        )

    def _selected_folders(self) -> list[str]:
        return [
            self.folder_list.item(i).text()
            for i in range(self.folder_list.count())
        ]

    def _on_search(self) -> None:
        busy = self._worker is not None and self._worker.isRunning()
        if self._close_pending or busy:
            return  # no new search while a close is waiting for the worker
        request = SearchRequest(
            directories=self._selected_folders(),
            query=self.query_edit.text(),
            search_contents=self.content_check.isChecked(),
            case_sensitive=self.case_check.isChecked(),
            file_extensions=self._selected_extensions(),
            strictness=self._selected_strictness(),
            use_index=self.index_check.isChecked(),
        )
        self._set_busy(True)
        self.stop_button.setEnabled(True)
        self._reading_start = None
        self._reading_base = 0
        self._search_start = time.monotonic()
        self._phase = "scanning"
        self._processed = 0
        self._total = 0
        self._readable_total = 0
        self._scanned = 0
        self._current = ""
        self._stopping = False
        self._seen_paths = set()
        self._results.clear()
        multi_query = (
            len([part for part in self.query_edit.text().split(";") if part.strip()])
            > 1
        )
        self.table.setColumnHidden(QUERY_COLUMN, not multi_query)
        self.export_button.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)  # indeterminate (busy) while scanning
        self.current_label.setVisible(True)
        self._set_current_path("")
        self._refresh_status()
        self._tick_timer.start()
        self._acquire_wake_lock()
        self._worker = SearchWorker(self._viewmodel, request, self)
        self._worker.completed.connect(self._on_completed)
        self._worker.progressed.connect(self._on_progress)
        self._worker.matched.connect(self._on_matched)
        self._worker.start()

    def _on_completed(self, outcome: SearchOutcome) -> None:
        self._tick_timer.stop()
        self._set_busy(False)
        self.stop_button.setEnabled(False)
        self._worker = None
        self._release_wake_lock()
        self.progress_bar.setVisible(False)
        self.current_label.setVisible(False)
        self._set_current_path("")
        elapsed = (
            format_duration(time.monotonic() - self._search_start)
            if self._search_start is not None
            else ""
        )
        self._reading_start = None
        self._search_start = None

        if not outcome.ok:
            self._outcome = SearchOutcome()
            self.display_results([])
            self.export_button.setEnabled(False)
            self.status_label.setText("No results.")
            QMessageBox.warning(self, "Drive Search", outcome.error or "Search failed.")
            return

        self._outcome = outcome
        self.display_results(outcome.results)
        self.export_button.setEnabled(bool(outcome.results))
        count = len(outcome.results)
        plural = "" if count == 1 else "s"
        files_plural = "" if self._scanned == 1 else "s"
        inside = (
            f", searched inside {self._readable_total:,}"
            if self._readable_total > 0
            else ""
        )
        hint = "  Double-click a row to open the file." if count else ""
        if outcome.cancelled:
            self.status_label.setText(
                f"Stopped after {elapsed}.  Scanned {self._scanned:,} "
                f"file{files_plural}{inside}, {count:,} result{plural} so far.{hint}"
            )
        else:
            self.status_label.setText(
                f"Scanned {self._scanned:,} file{files_plural}{inside} in "
                f"{elapsed}.  {count:,} result{plural} found.{hint}"
            )

    def _on_stop(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._stopping = True
            self._worker.stop()
            self.stop_button.setEnabled(False)
            self._refresh_status()

    def _on_progress(self, progress: SearchProgress) -> None:
        self._phase = progress.phase
        self._processed = progress.processed
        if progress.phase == "scanning":
            self._scanned = progress.processed
        if progress.total is not None:
            self._total = progress.total
        if progress.phase == "reading" and progress.total is not None:
            self._readable_total = progress.total
        if progress.current:
            self._current = progress.current

        if progress.phase == "scanning":
            if self.progress_bar.maximum() != 0:
                self.progress_bar.setRange(0, 0)  # busy while the total is unknown
        elif self._total > 0:
            if self._reading_start is None:
                # Reading runs during the scan, so the first event may already be past zero.
                self._reading_start = time.monotonic()
                self._reading_base = progress.processed
            if self.progress_bar.maximum() != self._total:
                self.progress_bar.setRange(0, self._total)
            self.progress_bar.setValue(progress.processed)

        self._refresh_status()

    def _refresh_status(self) -> None:
        if self._search_start is None:
            return
        elapsed = format_duration(time.monotonic() - self._search_start)
        if self._stopping:
            self.status_label.setText(f"Stopping\u2026  \u00b7  {elapsed} elapsed")
        elif self._phase == "reading" and self._total > 0:
            eta = self._eta_text(self._processed, self._total)
            self.status_label.setText(
                f"Searching inside {self._processed:,}/{self._total:,} readable files"
                f"{eta}  \u00b7  {elapsed} elapsed"
            )
        else:
            self.status_label.setText(
                f"Scanning\u2026 {self._processed:,} files  \u00b7  {elapsed} elapsed"
            )
        if self._current:
            self._set_current_path(self._current)

    def _set_current_path(self, text: str) -> None:
        """Show ``text`` in the live label, elided so it never widens the window.

        The left side is elided so the most useful part — the file name at the end
        of the path — stays visible.
        """
        self._current_display = text
        self._elide_current_path()

    def _elide_current_path(self) -> None:
        metrics = self.current_label.fontMetrics()
        available = max(0, self.current_label.width() - 2)
        self.current_label.setText(
            metrics.elidedText(
                self._current_display, Qt.TextElideMode.ElideLeft, available
            )
        )

    def _eta_text(self, processed: int, total: int) -> str:
        if self._reading_start is None:
            return ""
        done = processed - self._reading_base
        if done <= 0:
            return ""
        elapsed = time.monotonic() - self._reading_start
        return eta_text(done, total - self._reading_base, elapsed)

    def _on_export(self) -> None:
        if not self._outcome.results:
            return
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export results",
            "results.xlsx",
            "Excel Workbook (*.xlsx);;CSV File (*.csv)",
        )
        if not path_str:
            return
        try:
            self._viewmodel.export(self._outcome, Path(path_str))
        except OSError:
            QMessageBox.warning(
                self, "Drive Search", "Could not write the export file."
            )
            return
        self.status_label.setText(f"Exported {len(self._outcome.results)} result(s).")

    def _on_open_row(self, index: QModelIndex) -> None:
        match = self._results.match_at(index.row())
        if match is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(match.path)))

    # -- Rendering ----------------------------------------------------------
    def display_results(self, results: list[Match]) -> None:
        """Render the final ranked results, replacing any live rows."""
        self._results.set_matches(results)

    def _on_matched(self, batch: list[Match]) -> None:
        """Append newly found files live, de-duplicated by path."""
        existing = self._results.rowCount()
        if existing >= _LIVE_ROW_CAP:
            return
        fresh: list[Match] = []
        for match in batch:
            if match.path in self._seen_paths:
                continue
            self._seen_paths.add(match.path)
            fresh.append(match)
        fresh = fresh[: max(0, _LIVE_ROW_CAP - existing)]
        self._results.append_matches(fresh)

    # -- Helpers ------------------------------------------------------------
    def _acquire_wake_lock(self) -> None:
        """Ask Windows to stay awake while this window's search runs."""
        if not self._awake_held:
            KEEP_AWAKE.acquire()
            self._awake_held = True

    def _release_wake_lock(self) -> None:
        if self._awake_held:
            KEEP_AWAKE.release()
            self._awake_held = False

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.search_button.setEnabled(not busy)
        self.add_folder_button.setEnabled(not busy)
        self.remove_folder_button.setEnabled(not busy)
        self.clear_folders_button.setEnabled(not busy)
        self.folder_list.setEnabled(not busy)
        self.query_edit.setEnabled(not busy)
        self.file_type_button.setEnabled(not busy)
        self.index_button.setEnabled(not busy)
        self._sync_index_check()

    def _sync_index_check(self) -> None:
        self.index_check.setEnabled(self.content_check.isChecked() and not self._busy)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if hasattr(self, "current_label"):
            self._elide_current_path()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        # Stop an in-flight search and wait briefly. If the worker is still running
        # (destroying a running QThread crashes), keep the window open and close
        # once it finishes.
        if self._worker is not None and self._worker.isRunning():
            if self._close_pending:  # already waiting; don't block the UI again
                event.ignore()
                return
            self._worker.stop()
            if not self._worker.wait(5000):
                logger.warning(
                    "Search worker still running 5 s after stop; closing when it finishes"
                )
                self._close_pending = True
                self._worker.finished.connect(self.close)
                event.ignore()
                return
        self._release_wake_lock()
        MainWindow._windows.discard(self)
        super().closeEvent(event)
