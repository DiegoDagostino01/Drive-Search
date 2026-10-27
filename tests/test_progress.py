"""Tests for search progress reporting from the engine (no PySide6)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _fixtures import make_text_tree

from drive_search.main import run_search
from drive_search.matchers.filename import FilenameMatcher
from drive_search.models import parse_query


class ProgressReportingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_scanning_progress_is_monotonic(self) -> None:
        events = []
        run_search(
            parse_query("reprime"),
            root=self.root,
            content=False,
            show_progress=False,
            on_progress=events.append,
        )
        self.assertTrue(events)
        self.assertTrue(all(event.phase == "scanning" for event in events))
        processed = [event.processed for event in events]
        self.assertEqual(processed, sorted(processed))
        self.assertGreater(processed[-1], 0)

    def test_reading_phase_reports_known_total(self) -> None:
        events = []
        run_search(
            parse_query("reprime"),
            root=self.root,
            content=True,
            show_progress=False,
            on_progress=events.append,
        )
        reading = [event for event in events if event.phase == "reading"]
        self.assertTrue(reading)
        total = reading[-1].total
        self.assertIsNotNone(total)
        self.assertGreater(total, 0)
        self.assertEqual(reading[-1].processed, total)  # finishes at 100%

    def test_callback_does_not_change_results(self) -> None:
        baseline = run_search(
            parse_query("reprime"), root=self.root, content=True, show_progress=False
        )
        with_callback = run_search(
            parse_query("reprime"),
            root=self.root,
            content=True,
            show_progress=False,
            on_progress=lambda event: None,
        )
        # Compare result *sets*: both runs walk the tree in (order-of-entry)
        # filesystem order, which is not guaranteed to be identical between two
        # separate scans on the same directory.
        self.assertEqual(
            sorted(m.path for m in baseline), sorted(m.path for m in with_callback)
        )

    def test_cancellation_stops_before_processing(self) -> None:
        results = run_search(
            parse_query("reprime"),
            root=self.root,
            content=False,
            show_progress=False,
            should_cancel=lambda: True,
        )
        self.assertEqual(results, [])

    def test_cancellation_returns_partial_without_error(self) -> None:
        calls = {"n": 0}

        def cancel() -> bool:
            calls["n"] += 1
            return calls["n"] > 3  # let a few iterations through, then stop

        full = run_search(
            parse_query("reprime"), root=self.root, content=False, show_progress=False
        )
        partial = run_search(
            parse_query("reprime"),
            root=self.root,
            content=False,
            show_progress=False,
            should_cancel=cancel,
        )
        self.assertLessEqual(len(partial), len(full))

    def test_progress_reports_current_path(self) -> None:
        currents: list[str | None] = []
        run_search(
            parse_query("reprime"),
            root=self.root,
            content=False,
            show_progress=False,
            on_progress=lambda event: currents.append(event.current),
        )
        self.assertTrue(any(currents))

    def test_on_match_streams_found_results(self) -> None:
        streamed: list = []
        final = run_search(
            parse_query("reprime"),
            root=self.root,
            content=True,
            show_progress=False,
            on_match=lambda batch: streamed.extend(batch),
        )
        streamed_paths = {match.path for match in streamed}
        final_paths = {match.path for match in final}
        self.assertTrue(streamed_paths)
        self.assertTrue(final_paths.issubset(streamed_paths))


class SearchResilienceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_one_bad_file_does_not_abort_search(self) -> None:
        # Inject a failure for a single file; the scan must skip it and finish.
        original = FilenameMatcher.search_all

        def flaky(self, entry, queries):  # type: ignore[no-untyped-def]
            if entry.path.name == "notes.txt":
                raise RuntimeError("simulated bad file")
            return original(self, entry, queries)

        with patch.object(FilenameMatcher, "search_all", flaky):
            results = run_search(
                parse_query("reprime"),
                root=self.root,
                content=True,
                show_progress=False,
            )

        names = {match.path.name for match in results}
        self.assertTrue(names)  # search completed despite the bad file
        self.assertNotIn("notes.txt", names)  # the failing file was skipped
        self.assertIn("reprime.md", names)  # other files still searched


class MultiRootSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root_a = base / "a"
        self.root_b = base / "b"
        self.root_a.mkdir()
        self.root_b.mkdir()
        (self.root_a / "alpha_reprime.txt").write_text("x", encoding="utf-8")
        (self.root_b / "beta_reprime.txt").write_text("x", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_searches_every_root(self) -> None:
        results = run_search(
            parse_query("reprime"),
            roots=[self.root_a, self.root_b],
            content=False,
            show_progress=False,
        )
        names = {match.path.name for match in results}
        self.assertIn("alpha_reprime.txt", names)
        self.assertIn("beta_reprime.txt", names)

    def test_single_root_keyword_still_works(self) -> None:
        results = run_search(
            parse_query("reprime"),
            root=self.root_a,
            content=False,
            show_progress=False,
        )
        names = {match.path.name for match in results}
        self.assertIn("alpha_reprime.txt", names)
        self.assertNotIn("beta_reprime.txt", names)


class LiveStreamCoverageTests(unittest.TestCase):
    """The live ``on_match`` stream must obey the same AND coverage as ranking.

    A multi-word query (or one with a broad extra token like a single letter)
    must not flood the live view with files that satisfy only one term and are
    then dropped from the ranked results.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, name: str, text: str = "x") -> None:
        (self.root / name).write_text(text, encoding="utf-8")

    def test_partial_single_term_hits_are_not_streamed(self) -> None:
        self._write("alpha_beta.txt")   # covers both terms
        self._write("alpha_gamma.txt")  # covers only "alpha"
        self._write("delta_beta.txt")   # covers only "beta"

        streamed: list = []
        final = run_search(
            parse_query("alpha beta"),
            root=self.root,
            content=False,
            show_progress=False,
            on_match=lambda batch: streamed.extend(batch),
        )
        streamed_names = {m.path.name for m in streamed}
        final_names = {m.path.name for m in final}
        self.assertEqual(streamed_names, {"alpha_beta.txt"})
        self.assertEqual(final_names, {"alpha_beta.txt"})

    def test_single_letter_term_does_not_flood_live_view(self) -> None:
        # Reproduces the reported "39-0097-5QTP Issue G" flood: the lone letter
        # "g" matches many names, but only the file covering every term survives.
        self._write("39-0097-5QTP Issue G Report.pdf")
        self._write("Program Management.lnk")   # has "g" only
        self._write("Weekly Leads Meeting.pptx")  # has "g" only

        streamed: list = []
        run_search(
            parse_query("39-0097-5QTP Issue G"),
            root=self.root,
            content=False,
            show_progress=False,
            on_match=lambda batch: streamed.extend(batch),
        )
        self.assertEqual(
            {m.path.name for m in streamed}, {"39-0097-5QTP Issue G Report.pdf"}
        )

    def test_coverage_across_filename_and_content_streams_once(self) -> None:
        # "reprime" is only in the name, "pump" only in the content: the file is
        # streamed exactly once, after content reading completes its coverage.
        self._write("reprime_report.txt", "the pump runs here")
        self._write("reprime_only.txt", "nothing relevant")   # only "reprime"
        self._write("pump_notes.txt", "the pump runs here")   # only "pump"

        streamed: list = []
        final = run_search(
            parse_query("reprime pump"),
            root=self.root,
            content=True,
            show_progress=False,
            on_match=lambda batch: streamed.extend(batch),
        )
        streamed_names = [m.path.name for m in streamed]
        self.assertEqual(streamed_names.count("reprime_report.txt"), 1)
        self.assertEqual(set(streamed_names), {"reprime_report.txt"})
        self.assertEqual({m.path.name for m in final}, {"reprime_report.txt"})


if __name__ == "__main__":
    unittest.main()
