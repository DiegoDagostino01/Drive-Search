"""Smoke tests for the GUI window bootstrap (offscreen platform).

These construct the real :class:`~drive_search.gui.app.MainWindow` (the other
GUI tests deliberately avoid importing PySide6) and run headless via
``QT_QPA_PLATFORM=offscreen``, so the suite still passes on machines without a
display. The whole module is skipped when PySide6 is not installed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QMessageBox

from drive_search.gui.app import (
    _ensure_visible_platform,
    _place_on_primary_screen,
)
from drive_search.gui.main_window import _LIVE_ROW_CAP, MainWindow, _IndexStatsJob
from drive_search.gui.viewmodel import SearchViewModel
from drive_search.index import IndexStats
from drive_search.models import Match, SearchProgress


class MainWindowPlacementTests(unittest.TestCase):
    """Window bootstrap regressions (primarily the off-screen bug)."""

    def setUp(self) -> None:
        self.app = QApplication.instance() or QApplication([])
        self.window = MainWindow()
        self.window.show()

    def tearDown(self) -> None:
        self.window.close()

    def _overlap_on_primary(self) -> tuple[int, int]:
        """Return the size of the window's intersection with the primary screen."""
        area = self.app.primaryScreen().availableGeometry()
        frame = self.window.geometry()
        overlap = frame.intersected(area)
        return overlap.width(), overlap.height()

    def test_window_closes_cleanly(self) -> None:
        self.assertTrue(self.window.isVisible())  # setUp showed the window
        self.assertIn(self.window, MainWindow._windows)
        self.assertTrue(self.window.close())
        self.assertNotIn(self.window, MainWindow._windows)

    def test_off_screen_window_is_moved_back_onto_primary(self) -> None:
        """A restored position on a disconnected monitor must be re-centered."""
        self.window.move(-5000, -5000)
        _place_on_primary_screen(self.window)
        width, height = self._overlap_on_primary()
        self.assertGreaterEqual(width, 100)
        self.assertGreaterEqual(height, 40)

    def test_primary_placement_keeps_window_on_screen(self) -> None:
        """After placement the window top-left must lie inside the primary area."""
        self.window.move(5000, 5000)
        _place_on_primary_screen(self.window)
        area = self.app.primaryScreen().availableGeometry()
        pos = self.window.pos()
        self.assertGreaterEqual(pos.x(), area.x())
        self.assertGreaterEqual(pos.y(), area.y())
        width, height = self._overlap_on_primary()
        self.assertGreaterEqual(width, 100)
        self.assertGreaterEqual(height, 40)


class HeadlessPlatformGuardTests(unittest.TestCase):
    """A lingering headless ``QT_QPA_PLATFORM`` must not hide the window.

    ``QT_QPA_PLATFORM=offscreen`` (used for the headless suite above, but
    occasionally persisted at the Windows user scope) makes an interactive
    launch render off-screen: the process logs "starting" yet no window ever
    appears, and Qt prints ``propagateSizeHints`` / font-directory warnings.
    """

    _GUARDED_VARS = ("QT_QPA_PLATFORM", "DRIVE_SEARCH_HEADLESS")

    def _guard(
        self, platform: str | None, headless: str | None = None
    ) -> tuple[str | None, str | None]:
        """Run the guard with a controlled environment.

        Returns ``(dropped platform, resulting QT_QPA_PLATFORM)`` and restores
        the real environment afterwards.
        """
        saved = {key: os.environ.pop(key, None) for key in self._GUARDED_VARS}
        try:
            if platform is not None:
                os.environ["QT_QPA_PLATFORM"] = platform
            if headless is not None:
                os.environ["DRIVE_SEARCH_HEADLESS"] = headless
            dropped = _ensure_visible_platform()
            return dropped, os.environ.get("QT_QPA_PLATFORM")
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value

    def test_offscreen_platform_is_dropped(self) -> None:
        dropped, remaining = self._guard("offscreen")
        self.assertEqual(dropped, "offscreen")
        self.assertIsNone(remaining)

    def test_minimal_platform_is_dropped(self) -> None:
        dropped, remaining = self._guard("minimal")
        self.assertEqual(dropped, "minimal")
        self.assertIsNone(remaining)

    def test_native_platform_is_kept(self) -> None:
        dropped, remaining = self._guard("windows")
        self.assertIsNone(dropped)
        self.assertEqual(remaining, "windows")

    def test_unset_platform_is_untouched(self) -> None:
        dropped, remaining = self._guard(None)
        self.assertIsNone(dropped)
        self.assertIsNone(remaining)

    def test_headless_opt_in_keeps_offscreen(self) -> None:
        dropped, remaining = self._guard("offscreen", headless="1")
        self.assertIsNone(dropped)
        self.assertEqual(remaining, "offscreen")


def _match(name: str) -> Match:
    return Match(
        path=Path("C:/data") / name,
        match_type="filename",
        score=10.0,
        snippet="",
        location="",
        modified=datetime(2024, 1, 2, 3, 4),
        size_bytes=1,
    )


class ResultsTableWindowTests(unittest.TestCase):
    """The results view is a QTableView backed by ResultsTableModel."""

    def setUp(self) -> None:
        QApplication.instance() or QApplication([])
        self.window = MainWindow()

    def tearDown(self) -> None:
        self.window.close()

    def test_final_results_replace_live_rows(self) -> None:
        self.window._on_matched([_match("live.pdf")])
        self.window.display_results([_match("a.pdf"), _match("b.pdf")])
        self.assertEqual(self.window._results.rowCount(), 2)
        self.assertEqual(self.window.table.model().rowCount(), 2)

    def test_live_matches_are_deduplicated_by_path(self) -> None:
        self.window._on_matched([_match("a.pdf"), _match("a.pdf")])
        self.window._on_matched([_match("a.pdf"), _match("b.pdf")])
        self.assertEqual(self.window._results.rowCount(), 2)

    def test_live_rows_are_capped(self) -> None:
        batch = [_match(f"f{i}.pdf") for i in range(_LIVE_ROW_CAP + 50)]
        self.window._on_matched(batch)
        self.assertEqual(self.window._results.rowCount(), _LIVE_ROW_CAP)

    def test_double_click_opens_file_for_clicked_row(self) -> None:
        self.window.display_results([_match("a.pdf"), _match("target.pdf")])
        index = self.window._results.index(1, 0)
        with mock.patch("drive_search.gui.main_window.QDesktopServices") as services:
            self.window.table.doubleClicked.emit(index)
        opened = services.openUrl.call_args.args[0]
        self.assertEqual(Path(opened.toLocalFile()), Path("C:/data") / "target.pdf")


class ReadingEtaTests(unittest.TestCase):
    """ETA must be measured from the first reading event, not the phase start."""

    def setUp(self) -> None:
        QApplication.instance() or QApplication([])
        self.window = MainWindow()
        self.clock = 100.0
        patcher = mock.patch("drive_search.gui.main_window.time")
        self.addCleanup(patcher.stop)
        patcher.start().monotonic.side_effect = lambda: self.clock

    def tearDown(self) -> None:
        self.window.close()

    def test_eta_uses_delta_since_first_reading_event(self) -> None:
        self.window._search_start = 100.0
        self.window._on_progress(SearchProgress("reading", 2700, 2725))
        self.assertNotIn("left", self.window.status_label.text())

        self.clock = 110.0
        self.window._on_progress(SearchProgress("reading", 2710, 2725))
        # 10 files in 10 s -> 1 file/s -> 15 remaining -> 15 s (not ~0 s).
        self.assertIn("about 15s left", self.window.status_label.text())
        self.assertEqual(self.window.progress_bar.value(), 2710)

    def test_new_search_resets_reading_base(self) -> None:
        self.window._reading_base = 2500  # left over from a previous search
        self.window.folder_list.addItem("C:/data")
        self.window.query_edit.setText("reprime")
        with mock.patch("drive_search.gui.main_window.SearchWorker"):
            with mock.patch("drive_search.gui.main_window.KEEP_AWAKE"):
                self.window._on_search()
        self.assertEqual(self.window._reading_base, 0)


class CloseEventWorkerTests(unittest.TestCase):
    """Closing waits up to 5 s for the worker and warns instead of hanging."""

    def setUp(self) -> None:
        QApplication.instance() or QApplication([])
        self.window = MainWindow()

    def tearDown(self) -> None:
        self.window.close()

    def test_close_warns_when_worker_does_not_stop(self) -> None:
        worker = mock.Mock()
        worker.isRunning.return_value = True
        worker.wait.return_value = False
        self.window._worker = worker
        with self.assertLogs("drive_search.gui.main_window", level="WARNING"):
            self.window.close()
        worker.stop.assert_called_once()
        worker.wait.assert_called_once_with(5000)
        self.window._worker = None  # let tearDown close the window

    def test_close_is_ignored_until_worker_finishes(self) -> None:
        worker = mock.Mock()
        worker.isRunning.return_value = True
        worker.wait.return_value = False
        self.window._worker = worker
        with self.assertLogs("drive_search.gui.main_window", level="WARNING"):
            self.assertFalse(self.window.close())
        self.assertFalse(self.window.close())  # repeat: no second wait or connect
        worker.wait.assert_called_once_with(5000)
        worker.finished.connect.assert_called_once()
        self.assertIn(self.window, MainWindow._windows)

        # Worker finishes: _on_completed clears _worker, then the queued close runs.
        worker.isRunning.return_value = False
        self.window._worker = None
        worker.finished.connect.call_args.args[0]()
        self.assertNotIn(self.window, MainWindow._windows)

    def test_search_is_blocked_while_close_is_pending(self) -> None:
        self.window._close_pending = True
        self.window.folder_list.addItem("C:/data")
        self.window.query_edit.setText("reprime")
        with mock.patch("drive_search.gui.main_window.SearchWorker") as worker:
            self.window._on_search()
        worker.assert_not_called()


class SpawnChildImportTests(unittest.TestCase):
    """A spawned worker re-runs the entry script as __mp_main__; it must not load Qt."""

    _ROOT = Path(__file__).resolve().parents[1]
    _ENTRIES = ("run_gui.py", "drive_search/gui/__main__.py")
    _CHECK = (
        "import runpy, sys\n"
        "runpy.run_path(sys.argv[1], run_name='__mp_main__')\n"
        "sys.exit(1 if 'PySide6' in sys.modules else 0)\n"
    )

    def test_entry_modules_do_not_import_qt_as_mp_main(self) -> None:
        for entry in self._ENTRIES:
            with self.subTest(entry=entry):
                result = subprocess.run(
                    [sys.executable, "-c", self._CHECK, str(self._ROOT / entry)],
                    cwd=self._ROOT,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class ContentIndexControlTests(unittest.TestCase):
    """The content-index checkbox, Index menu, and busy gating (viewmodel mocked)."""

    def setUp(self) -> None:
        QApplication.instance() or QApplication([])
        self.window = MainWindow()
        # Never touch the user's real index file.
        self.window._viewmodel = mock.Mock(spec=SearchViewModel)
        self.window._viewmodel.index_stats.return_value = _stats(files=0, stored=0)
        self.window._viewmodel.clear_index.return_value = None

    def tearDown(self) -> None:
        self.window.close()

    def _open_index_menu(self) -> None:
        """Emit the Index menu's aboutToShow and wait for the background stats job."""
        self.window.index_button.menu().aboutToShow.emit()
        QThreadPool.globalInstance().waitForDone(5000)
        QApplication.processEvents()

    def test_index_checkbox_is_unticked_and_follows_content_search(self) -> None:
        self.assertFalse(self.window.index_check.isChecked())
        self.assertFalse(self.window.index_check.isEnabled())
        self.window.content_check.setChecked(True)
        self.assertTrue(self.window.index_check.isEnabled())
        self.window.content_check.setChecked(False)
        self.assertFalse(self.window.index_check.isEnabled())

    def test_search_request_carries_use_index(self) -> None:
        self.window.folder_list.addItem("C:/data")
        self.window.query_edit.setText("reprime")
        self.window.content_check.setChecked(True)
        self.window.index_check.setChecked(True)
        with mock.patch("drive_search.gui.main_window.SearchWorker") as worker:
            with mock.patch("drive_search.gui.main_window.KEEP_AWAKE"):
                self.window._on_search()
        request = worker.call_args.args[1]
        self.assertTrue(request.use_index)
        self.assertTrue(request.search_contents)

    def test_search_request_use_index_off_by_default(self) -> None:
        self.window.folder_list.addItem("C:/data")
        self.window.query_edit.setText("reprime")
        with mock.patch("drive_search.gui.main_window.SearchWorker") as worker:
            with mock.patch("drive_search.gui.main_window.KEEP_AWAKE"):
                self.window._on_search()
        self.assertFalse(worker.call_args.args[1].use_index)

    def test_clear_index_needs_confirmation(self) -> None:
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.No
        ):
            self.window._clear_index_action.trigger()
        self.window._viewmodel.clear_index.assert_not_called()

    def test_clear_index_calls_viewmodel_when_confirmed(self) -> None:
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            self.window._clear_index_action.trigger()
        self.window._viewmodel.clear_index.assert_called_once_with()

    def test_clear_index_failure_shows_warning(self) -> None:
        self.window._viewmodel.clear_index.return_value = "Index file is locked."
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ), mock.patch.object(QMessageBox, "warning") as warning:
            self.window._clear_index_action.trigger()
        warning.assert_called_once_with(
            self.window, "Clear index", "Index file is locked."
        )

    def test_clear_index_success_refreshes_stats(self) -> None:
        before = self.window._viewmodel.index_stats.call_count
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ), mock.patch.object(QMessageBox, "warning") as warning:
            self.window._clear_index_action.trigger()
        warning.assert_not_called()
        QThreadPool.globalInstance().waitForDone(5000)
        self.assertGreater(self.window._viewmodel.index_stats.call_count, before)

    def test_stats_text_shows_files_and_sizes(self) -> None:
        self.window._viewmodel.index_stats.return_value = _stats(
            files=1234, stored=5 * 1024 * 1024
        )
        self._open_index_menu()
        text = self.window._index_stats_action.text()
        self.assertIn("1,234 files indexed", text)
        self.assertIn("5.0 MB", text)
        self.assertIn("2.0 GB", text)

    def test_stats_load_in_background_after_loading_placeholder(self) -> None:
        threads: list[int] = []

        def read_stats() -> IndexStats:
            threads.append(threading.get_ident())
            return _stats(files=7, stored=0)

        self.window._viewmodel.index_stats.side_effect = read_stats
        self.window.index_button.menu().aboutToShow.emit()
        self.assertEqual(self.window._index_stats_action.text(), "Loading\u2026")
        QThreadPool.globalInstance().waitForDone(5000)
        QApplication.processEvents()
        self.assertNotEqual(threads[0], threading.get_ident())
        self.assertIn("7 files indexed", self.window._index_stats_action.text())

    def test_stale_stats_result_is_ignored(self) -> None:
        self._open_index_menu()
        self.window._on_index_stats_loaded(
            self.window._stats_token - 1, _stats(files=99, stored=0)
        )
        self.assertNotIn("99 files", self.window._index_stats_action.text())

    def test_stats_failure_shows_unavailable(self) -> None:
        self.window._viewmodel.index_stats.side_effect = RuntimeError("boom")
        with self.assertLogs("drive_search.gui.main_window", level="ERROR"):
            self._open_index_menu()
        self.assertEqual(
            self.window._index_stats_action.text(), "Index statistics unavailable"
        )

    def test_stats_result_after_window_close_is_harmless(self) -> None:
        self.window.index_button.menu().aboutToShow.emit()
        self.window.close()
        QThreadPool.globalInstance().waitForDone(5000)
        QApplication.processEvents()

    def test_stats_job_tolerates_deleted_signals(self) -> None:
        signals = mock.Mock()
        signals.loaded.emit.side_effect = RuntimeError("Signal source has been deleted")
        _IndexStatsJob(self.window._viewmodel, 1, signals).run()  # must not raise
        signals.loaded.emit.assert_called_once()

    def test_index_button_disabled_while_searching(self) -> None:
        self.window._set_busy(True)
        self.assertFalse(self.window.index_button.isEnabled())
        self.window._set_busy(False)
        self.assertTrue(self.window.index_button.isEnabled())

    def test_index_check_disabled_while_busy(self) -> None:
        self.window.content_check.setChecked(True)
        self.assertTrue(self.window.index_check.isEnabled())
        self.window._set_busy(True)
        self.assertFalse(self.window.index_check.isEnabled())
        self.window.content_check.setChecked(False)
        self.window.content_check.setChecked(True)
        self.assertFalse(self.window.index_check.isEnabled())
        self.window._set_busy(False)
        self.assertTrue(self.window.index_check.isEnabled())


def _stats(files: int, stored: int) -> IndexStats:
    return IndexStats(
        path=Path("content_index.sqlite3"),
        files=files,
        stored_bytes=stored,
        db_bytes=stored,
        max_bytes=2 * 1024**3,
        enabled=True,
    )


if __name__ == "__main__":
    unittest.main()