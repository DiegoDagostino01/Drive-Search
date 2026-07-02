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
        self.assertEqual(
            [m.path for m in baseline], [m.path for m in with_callback]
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


if __name__ == "__main__":
    unittest.main()
