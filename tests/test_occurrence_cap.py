"""Regression tests: the content occurrence cap must be per needle, not per query.

A frequent early term must not exhaust the budget and hide a later term.
"""
from __future__ import annotations

import tempfile
import unittest
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from drive_search.config import (
    MAX_OCCURRENCES_PER_NEEDLE,
    SCORE_CONTENT_CAP,
)
from drive_search.main import run_search
from drive_search.matchers.base import ContentMatcher, Segment
from drive_search.matchers.text import TextMatcher
from drive_search.models import FileEntry, parse_query
from drive_search.ranker import rank


def _write_valve_pump(root: Path) -> Path:
    lines = [f"valve inspection step {n}" for n in range(65)]
    lines.append("pump calibration complete")
    path = root / "procedure.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class OccurrenceCapPerNeedleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_late_needle_found_after_frequent_early_needle(self) -> None:
        path = _write_valve_pump(self.dir)
        matches = TextMatcher().search_all(
            FileEntry.from_path(path), [parse_query("valve pump")]
        )
        self.assertIn("pump", {m.needle for m in matches})

    def test_end_to_end_file_found_when_later_needle_is_late(self) -> None:
        path = _write_valve_pump(self.dir)
        results = run_search(
            parse_query("valve pump"),
            root=self.dir,
            content=True,
        )
        self.assertIn(path, {m.path for m in results})

    def test_single_needle_repeated_is_capped_per_needle(self) -> None:
        path = self.dir / "repeat.txt"
        path.write_text("reprime " * 100 + "\n", encoding="utf-8")
        matches = TextMatcher().search_all(FileEntry.from_path(path), [parse_query("reprime")])
        self.assertEqual(len(matches), MAX_OCCURRENCES_PER_NEEDLE)

    def test_multi_needle_file_reaches_content_cap_when_hits_suffice(self) -> None:
        path = self.dir / "both.txt"
        path.write_text("valve pump " * 8 + "\n", encoding="utf-8")
        query = parse_query("valve pump")
        matches = TextMatcher().search_all(FileEntry.from_path(path), [query])
        self.assertGreaterEqual(len(matches), 5)
        ranked = rank(matches, query, now=datetime(2100, 1, 1))
        self.assertEqual(ranked[0].score, SCORE_CONTENT_CAP)

    def test_repeated_needle_counts_each_occurrence_once(self) -> None:
        path = self.dir / "single.txt"
        path.write_text("valve\n", encoding="utf-8")
        matches = TextMatcher().search_all(FileEntry.from_path(path), [parse_query("valve valve")])
        self.assertEqual(len(matches), 1)

    def test_case_sensitive_query_rejects_other_case(self) -> None:
        path = self.dir / "case.txt"
        path.write_text("Valve\n", encoding="utf-8")
        entry = FileEntry.from_path(path)
        self.assertEqual(len(TextMatcher().search_all(entry, [parse_query("valve")])), 1)
        self.assertEqual(
            TextMatcher().search_all(entry, [parse_query("valve", case_sensitive=True)]),
            [],
        )

    def test_parser_error_keeps_matches_collected_so_far(self) -> None:
        path = self.dir / "partial.txt"
        path.write_text("valve\n", encoding="utf-8")
        matches = _FailsAfterFirstSegment().search_all(
            FileEntry.from_path(path), [parse_query("valve")]
        )
        self.assertEqual(len(matches), 1)


class _FailsAfterFirstSegment(ContentMatcher):
    extensions = frozenset({".txt"})

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        yield "valve here", "line 1"
        raise OSError("locked")


if __name__ == "__main__":
    unittest.main()
