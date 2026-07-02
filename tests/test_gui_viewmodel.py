"""Tests for the GUI viewmodel.

These are deliberately framework-independent (no PySide6 import): the viewmodel
holds all GUI-facing logic so it can be verified without a display. The Qt window
is smoke-checked separately under ``QT_QPA_PLATFORM=offscreen``.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from _fixtures import make_text_tree

from drive_search.config import extensions_for_categories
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


if __name__ == "__main__":
    unittest.main()
