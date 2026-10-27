"""Tests for the GUI viewmodel.

These are deliberately framework-independent (no PySide6 import): the viewmodel
holds all GUI-facing logic so it can be verified without a display. The Qt window
is smoke-checked separately under ``QT_QPA_PLATFORM=offscreen``.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _fixtures import make_text_tree

from drive_search.config import DEFAULT_CONTENT_PROCESSES, extensions_for_categories
from drive_search.gui import viewmodel as viewmodel_module
from drive_search.gui.viewmodel import (
    SearchRequest,
    SearchViewModel,
    eta_text,
    format_duration,
    shorten_path,
)


class SearchViewModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))
        self.viewmodel = SearchViewModel()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_no_folders_is_rejected(self) -> None:
        outcome = self.viewmodel.run(SearchRequest(directories=[], query="reprime"))
        self.assertFalse(outcome.ok)
        self.assertIsNotNone(outcome.error)

    def test_all_missing_folders_rejected(self) -> None:
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root / "does-not-exist")], query="reprime"
            )
        )
        self.assertFalse(outcome.ok)

    def test_invalid_folder_is_skipped(self) -> None:
        # A stale/missing folder in the list must not block the valid ones.
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root), str(self.root / "does-not-exist")],
                query="reprime",
            )
        )
        self.assertTrue(outcome.ok)
        self.assertTrue(outcome.results)

    def test_empty_query_is_rejected(self) -> None:
        outcome = self.viewmodel.run(
            SearchRequest(directories=[str(self.root)], query="   ")
        )
        self.assertFalse(outcome.ok)

    def test_filename_search_finds_hit(self) -> None:
        outcome = self.viewmodel.run(
            SearchRequest(directories=[str(self.root)], query="reprime")
        )
        self.assertTrue(outcome.ok)
        self.assertIn("reprime.md", {match.path.name for match in outcome.results})

    def test_multiple_folders_are_searched(self) -> None:
        with tempfile.TemporaryDirectory() as other_dir:
            other = Path(other_dir)
            (other / "second_reprime.txt").write_text("x", encoding="utf-8")
            outcome = self.viewmodel.run(
                SearchRequest(
                    directories=[str(self.root), str(other)], query="reprime"
                )
            )
        names = {match.path.name for match in outcome.results}
        self.assertIn("reprime.md", names)  # from the first folder
        self.assertIn("second_reprime.txt", names)  # from the second folder

    def test_content_search_finds_more_than_filename(self) -> None:
        filename_only = self.viewmodel.run(
            SearchRequest(directories=[str(self.root)], query="reprime")
        )
        with_content = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)], query="reprime", search_contents=True
            )
        )
        self.assertGreater(len(with_content.results), len(filename_only.results))

    def test_export_writes_file(self) -> None:
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)], query="reprime", search_contents=True
            )
        )
        with tempfile.TemporaryDirectory() as export_dir:
            out = Path(export_dir) / "out.xlsx"
            self.viewmodel.export(outcome, out)
            self.assertTrue(out.exists())

    def test_run_forwards_progress(self) -> None:
        events: list = []
        self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)], query="reprime", search_contents=True
            ),
            on_progress=events.append,
        )
        self.assertTrue(events)

    def test_run_marks_cancelled(self) -> None:
        outcome = self.viewmodel.run(
            SearchRequest(directories=[str(self.root)], query="reprime"),
            should_cancel=lambda: True,
        )
        self.assertTrue(outcome.cancelled)
        self.assertTrue(outcome.ok)  # stopping is not an error

    def test_file_types_restrict_to_documents(self) -> None:
        # A CAD file whose name matches the query must be excluded when the user
        # asks only for Documents.
        (self.root / "reprime_model.catpart").write_text("x", encoding="utf-8")
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)],
                query="reprime",
                file_types=["Documents"],
            )
        )
        names = {match.path.name for match in outcome.results}
        self.assertIn("reprime.md", names)
        self.assertNotIn("reprime_model.catpart", names)

    def test_file_types_can_target_cad(self) -> None:
        (self.root / "reprime_model.catpart").write_text("x", encoding="utf-8")
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)],
                query="reprime",
                file_types=["CAD and 3D models"],
            )
        )
        names = {match.path.name for match in outcome.results}
        self.assertIn("reprime_model.catpart", names)
        self.assertNotIn("reprime.md", names)

    def test_empty_file_types_searches_everything(self) -> None:
        (self.root / "reprime_model.catpart").write_text("x", encoding="utf-8")
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)], query="reprime", file_types=[]
            )
        )
        names = {match.path.name for match in outcome.results}
        self.assertIn("reprime.md", names)
        self.assertIn("reprime_model.catpart", names)

    def test_file_extensions_restrict_results(self) -> None:
        # Explicit extensions restrict the search just like categories do.
        (self.root / "reprime_model.catpart").write_text("x", encoding="utf-8")
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)],
                query="reprime",
                file_extensions=[".md"],
            )
        )
        names = {match.path.name for match in outcome.results}
        self.assertIn("reprime.md", names)
        self.assertNotIn("reprime_model.catpart", names)

    def test_multi_query_one_pass_tags_each_query(self) -> None:
        # Two independent searches ("reprime" and "valve") in a single scan.
        (self.root / "valve_report.txt").write_text("valve data", encoding="utf-8")
        outcome = self.viewmodel.run(
            SearchRequest(
                directories=[str(self.root)],
                query="reprime; valve",
                search_contents=True,
            )
        )
        self.assertTrue(outcome.ok)
        tagged = {(m.path.name, m.query) for m in outcome.results}
        self.assertTrue(any(q == "reprime" for _, q in tagged))
        self.assertIn(("valve_report.txt", "valve"), tagged)


class ProcessRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _processes_passed(self, **request_kwargs) -> int:  # type: ignore[no-untyped-def]
        with mock.patch.object(viewmodel_module, "run_search", return_value=[]) as run:
            SearchViewModel().run(
                SearchRequest(directories=[str(self.root)], query="reprime", **request_kwargs)
            )
        return run.call_args.kwargs["processes"]

    def test_content_search_defaults_to_processes(self) -> None:
        self.assertEqual(
            self._processes_passed(search_contents=True), DEFAULT_CONTENT_PROCESSES
        )

    def test_explicit_zero_forces_threads(self) -> None:
        self.assertEqual(self._processes_passed(search_contents=True, processes=0), 0)

    def test_filename_search_uses_no_processes(self) -> None:
        self.assertEqual(self._processes_passed(search_contents=False), 0)


class FileTypeCategoryTests(unittest.TestCase):
    def test_no_categories_means_no_filter(self) -> None:
        self.assertIsNone(extensions_for_categories([]))
        self.assertIsNone(extensions_for_categories(None))

    def test_category_union(self) -> None:
        extensions = extensions_for_categories(["Documents", "Spreadsheets"])
        assert extensions is not None
        self.assertIn(".pdf", extensions)
        self.assertIn(".xlsx", extensions)
        self.assertNotIn(".catpart", extensions)

    def test_unknown_category_contributes_nothing(self) -> None:
        self.assertIsNone(extensions_for_categories(["Not a category"]))


class EtaFormattingTests(unittest.TestCase):
    def test_format_seconds(self) -> None:
        self.assertEqual(format_duration(45), "45s")

    def test_format_minutes(self) -> None:
        self.assertEqual(format_duration(125), "2m 05s")

    def test_format_hours(self) -> None:
        self.assertEqual(format_duration(3725), "1h 02m")

    def test_eta_estimating_when_early(self) -> None:
        self.assertIn("estimating", eta_text(1, 100, elapsed=0.1))

    def test_eta_reports_time_remaining(self) -> None:
        text = eta_text(10, 100, elapsed=5.0)  # 10/100 in 5s -> ~45s left
        self.assertIn("about", text)
        self.assertIn("left", text)

    def test_eta_empty_without_total(self) -> None:
        self.assertEqual(eta_text(5, 0, elapsed=10.0), "")


class ShortenPathTests(unittest.TestCase):
    def test_short_path_unchanged(self) -> None:
        self.assertEqual(shorten_path(r"C:\a\b"), r"C:\a\b")

    def test_long_path_is_tail(self) -> None:
        result = shorten_path(r"C:\a\b\c\d\e\f.txt", max_parts=3)
        self.assertTrue(result.startswith("\u2026"))
        self.assertIn("f.txt", result)
        self.assertNotIn(r"\a\b", result)


class ContentIndexViewModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "tree"
        self.root.mkdir()
        make_text_tree(self.root)
        self.vm = viewmodel_module.SearchViewModel(index_path=self.dir / "idx.sqlite3")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _request(self, **kwargs) -> viewmodel_module.SearchRequest:
        base = dict(directories=[str(self.root)], query="reprime", search_contents=True)
        base.update(kwargs)
        return viewmodel_module.SearchRequest(**base)

    def test_use_index_passes_index_and_closes_it(self) -> None:
        with mock.patch.object(viewmodel_module, "run_search", return_value=[]) as run:
            outcome = self.vm.run(self._request(use_index=True))
        self.assertTrue(outcome.ok)
        index = run.call_args.kwargs["index"]
        self.assertIsNotNone(index)
        self.assertEqual(index.path, self.dir / "idx.sqlite3")

    def test_index_off_by_default(self) -> None:
        with mock.patch.object(viewmodel_module, "run_search", return_value=[]) as run:
            self.vm.run(self._request())
        self.assertIsNone(run.call_args.kwargs["index"])

    def test_index_ignored_for_filename_search(self) -> None:
        with mock.patch.object(viewmodel_module, "run_search", return_value=[]) as run:
            self.vm.run(self._request(use_index=True, search_contents=False))
        self.assertIsNone(run.call_args.kwargs["index"])

    def test_clear_and_stats(self) -> None:
        with mock.patch.object(viewmodel_module, "run_search", return_value=[]):
            self.vm.run(self._request(use_index=True))
        stats = self.vm.index_stats()
        self.assertEqual(stats.files, 0)
        self.assertIsNone(self.vm.clear_index())

    def test_index_stats_creates_no_file(self) -> None:
        fresh = viewmodel_module.SearchViewModel(index_path=self.dir / "fresh.sqlite3")
        self.assertEqual(fresh.index_stats().files, 0)
        self.assertFalse((self.dir / "fresh.sqlite3").exists())

    def test_clear_index_returns_error_message(self) -> None:
        message = "The index is in use by another search."
        with mock.patch.object(viewmodel_module.ContentIndex, "clear", return_value=message):
            self.assertEqual(self.vm.clear_index(), message)


class IndexLocationViewModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "tree"
        self.root.mkdir()
        make_text_tree(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, index_path: Path, use_index: bool = True):  # type: ignore[no-untyped-def]
        vm = SearchViewModel(index_path=index_path)
        request = SearchRequest(
            directories=[str(self.root)],
            query="reprime",
            search_contents=True,
            use_index=use_index,
        )
        with mock.patch.object(viewmodel_module, "run_search", return_value=[]) as run:
            return vm.run(request), run

    def test_index_inside_search_root_is_rejected(self) -> None:
        outcome, run = self._run(self.root / "idx.sqlite3")
        self.assertFalse(outcome.ok)
        self.assertIn("searched folder", outcome.error)
        run.assert_not_called()

    def test_index_outside_search_roots_is_allowed(self) -> None:
        outcome, run = self._run(self.dir / "idx.sqlite3")
        self.assertTrue(outcome.ok)
        run.assert_called_once()

    def test_index_location_ignored_when_index_off(self) -> None:
        outcome, run = self._run(self.root / "idx.sqlite3", use_index=False)
        self.assertTrue(outcome.ok)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
