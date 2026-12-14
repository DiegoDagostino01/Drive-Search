"""Tests for the filename matcher (exact vs partial)."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from drive_search.config import (
    SCORE_FILENAME_EXACT,
    SCORE_FILENAME_PARTIAL,
    SCORE_PATH_PARTIAL,
    strictness_by_label,
)
from drive_search.matchers.base import contains
from drive_search.matchers.filename import FilenameMatcher
from drive_search.models import FileEntry, parse_query


class FilenameMatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _entry(self, name: str) -> FileEntry:
        path = self.dir / name
        path.write_text("content", encoding="utf-8")
        return FileEntry.from_path(path)

    def test_exact_stem_scores_full(self) -> None:
        match = FilenameMatcher().search_all(self._entry("reprime.txt"), [parse_query("reprime")])
        self.assertTrue(match)
        self.assertEqual(match[0].score, SCORE_FILENAME_EXACT)
        self.assertEqual(match[0].match_type, "filename")

    def test_partial_scores_half(self) -> None:
        match = FilenameMatcher().search_all(
            self._entry("reprime_log.txt"), [parse_query("reprime")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].score, SCORE_FILENAME_PARTIAL)

    def test_no_match(self) -> None:
        match = FilenameMatcher().search_all(self._entry("other.txt"), [parse_query("reprime")])
        self.assertEqual(match, [])

    def test_case_insensitive(self) -> None:
        match = FilenameMatcher().search_all(self._entry("REPRIME.txt"), [parse_query("reprime")])
        self.assertTrue(match)
        self.assertEqual(match[0].score, SCORE_FILENAME_EXACT)

    def test_prefix_fallback_flags_shorter_name(self) -> None:
        # Searching a longer ID than exists still flags the existing shorter one
        # when the prefix has at least 8 compact chars and 75% coverage. Scored
        # below a full partial hit, and the term is preserved on the match so
        # AND-coverage still counts it.
        match = FilenameMatcher().search_all(
            self._entry("ID285TH1.txt"), [parse_query("ID285TH12")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "filename")
        self.assertEqual(match[0].location, "name ~ ID285TH1")
        self.assertAlmostEqual(match[0].score, SCORE_FILENAME_PARTIAL * 8 / 9)
        self.assertLess(match[0].score, SCORE_FILENAME_PARTIAL)
        self.assertEqual(match[0].needle, "ID285TH12")

    def test_prefix_fallback_flags_parent_folder(self) -> None:
        folder = self.dir / "ID285TH1"
        folder.mkdir()
        path = folder / "report.pdf"
        path.write_text("x", encoding="utf-8")
        match = FilenameMatcher().search_all(
            FileEntry.from_path(path), [parse_query("ID285TH12")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "folder")
        self.assertEqual(match[0].location, "folder ~ ID285TH1")
        self.assertLess(match[0].score, SCORE_PATH_PARTIAL)

    def test_prefix_below_threshold_does_not_match(self) -> None:
        # Longest shared prefix (ABC = 3) is under both 8 compact chars and 75%.
        match = FilenameMatcher().search_all(
            self._entry("ABC.txt"), [parse_query("ABCDEFGH")]
        )
        self.assertEqual(match, [])

    def test_prefix_fallback_rejects_broad_product_family(self) -> None:
        match = FilenameMatcher().search_all(
            self._entry("39-00 legacy project.pdf"), [parse_query("39-0097-5QTP")]
        )
        self.assertEqual(match, [])

    def test_prefix_fallback_accepts_8_compact_chars_and_75_percent(self) -> None:
        match = FilenameMatcher().search_all(
            self._entry("39-0097-5Q candidate.pdf"), [parse_query("39-0097-5QTP")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "filename")
        self.assertEqual(match[0].location, "name ~ 39-0097-5Q")

    def test_full_match_preferred_over_prefix_fallback(self) -> None:
        # When the whole term is present, the normal (higher) partial hit is used,
        # not the prefix fallback.
        match = FilenameMatcher().search_all(
            self._entry("ID285TH1_report.txt"), [parse_query("ID285")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "filename")
        self.assertEqual(match[0].location, "filename")
        self.assertEqual(match[0].score, SCORE_FILENAME_PARTIAL)

    def test_separator_insensitive_matches_across_punctuation(self) -> None:
        # A hyphenated query finds a spaced file (same digits, different
        # separators). Loose-equal stem => scored as a full exact hit.
        match = FilenameMatcher().search_all(
            self._entry("558 2 30196.txt"), [parse_query("558-2-30196")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "filename")
        self.assertEqual(match[0].score, SCORE_FILENAME_EXACT)
        self.assertEqual(match[0].needle, "558-2-30196")

    def test_separator_insensitive_underscore_and_concatenated(self) -> None:
        entry = self._entry("558-2-30196.pdf")
        self.assertTrue(FilenameMatcher().search_all(entry, [parse_query("558_2_30196")]))
        self.assertTrue(FilenameMatcher().search_all(entry, [parse_query("558230196")]))

    def test_separator_insensitive_matches_unicode_dash(self) -> None:
        dash = "\N{EN DASH}"
        match = FilenameMatcher().search_all(
            self._entry(f"558{dash}2{dash}30196 drawing.pdf"),
            [parse_query("558-2-30196")],
        )
        self.assertTrue(match)

    def test_tool_id_matches_with_separators(self) -> None:
        match = FilenameMatcher().search_all(
            self._entry("ID-284-TH1 thermistor report.pdf"), [parse_query("ID284TH1")]
        )
        self.assertTrue(match)

    def test_normal_phrase_not_identifier_normalised(self) -> None:
        match = FilenameMatcher().search_all(
            self._entry("deliverypressure_report.pdf"),
            [parse_query('"delivery pressure"')],
        )
        self.assertEqual(match, [])

    def test_identifier_helper_matches_slash_separator(self) -> None:
        self.assertTrue(
            contains(
                "558/2/30196 drawing.pdf",
                "558-2-30196",
                case_sensitive=False,
            )
        )

    def test_separator_insensitive_requires_same_digits(self) -> None:
        # "5582030196" has an extra 0 -> a genuinely different number -> no match.
        match = FilenameMatcher().search_all(
            self._entry("558-2-30196.pdf"), [parse_query("5582030196")]
        )
        self.assertEqual(match, [])

    def test_separator_insensitive_folder_match(self) -> None:
        folder = self.dir / "558-2-30196"
        folder.mkdir()
        path = folder / "report.pdf"
        path.write_text("x", encoding="utf-8")
        match = FilenameMatcher().search_all(
            FileEntry.from_path(path), [parse_query("558230196")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "folder")
        self.assertEqual(match[0].location, "558-2-30196")

    def test_search_does_no_stat_syscall(self) -> None:
        # The scanner already provides size/mtime, so filename matching must not
        # touch the filesystem (critical for speed on network drives).
        entry = FileEntry(path=self.dir / "reprime.txt", size_bytes=5, mtime=0.0)
        with patch("os.stat") as stat_mock:
            FilenameMatcher().search_all(entry, [parse_query("reprime")])
        stat_mock.assert_not_called()

    def test_non_matching_file_does_not_scan_each_parent_folder(self) -> None:
        # Millions of filename misses are common during broad drive scans. The
        # matcher should check the whole parent path once, and only walk ancestor
        # folders when that cheap check says a folder match exists.
        path = self.dir / "a" / "b" / "c" / "d" / "e" / "other.txt"
        entry = FileEntry(path=path, size_bytes=5, mtime=0.0)
        with patch("drive_search.matchers.filename._matching_folder") as folder_mock:
            matches = FilenameMatcher().search_all(entry, [parse_query("reprime")])

        self.assertEqual(matches, [])
        folder_mock.assert_not_called()

    def test_bad_mtime_does_not_crash(self) -> None:
        # A corrupt / out-of-range timestamp must not abort the search.
        entry = FileEntry(
            path=self.dir / "reprime.txt", size_bytes=10, mtime=-11112567670.0
        )
        matches = FilenameMatcher().search_all(entry, [parse_query("reprime")])
        self.assertTrue(matches)
        self.assertIsInstance(matches[0].modified, datetime)

    def test_matches_when_term_is_in_a_parent_folder(self) -> None:
        # The part number is in the folder name, not the file's own name.
        folder = self.dir / "39-0097-5010 - Electrical Performance QTR" / "Issue C"
        folder.mkdir(parents=True)
        path = folder / "Electrical Report.pdf"
        path.write_text("x", encoding="utf-8")
        matches = FilenameMatcher().search_all(
            FileEntry.from_path(path), [parse_query("39-0097-5010")]
        )
        self.assertTrue(matches)
        self.assertEqual(matches[0].match_type, "folder")
        self.assertEqual(matches[0].score, SCORE_PATH_PARTIAL)
        self.assertEqual(
            matches[0].location, "39-0097-5010 - Electrical Performance QTR"
        )

    def test_filename_takes_precedence_over_folder(self) -> None:
        # When the term is in the file's own name, that single (stronger) hit wins.
        folder = self.dir / "39-0097-5010 QTR"
        folder.mkdir()
        path = folder / "39-0097-5010 report.pdf"
        path.write_text("x", encoding="utf-8")
        matches = FilenameMatcher().search_all(
            FileEntry.from_path(path), [parse_query("39-0097-5010")]
        )
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].match_type, "filename")


class StrictnessTests(unittest.TestCase):
    """The user-selectable search strictness tunes the prefix fallback."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _entry(self, name: str) -> FileEntry:
        path = self.dir / name
        path.write_text("content", encoding="utf-8")
        return FileEntry.from_path(path)

    def test_exact_disables_partial_prefix_fallback(self) -> None:
        entry = self._entry("ID285TH1.txt")
        query = parse_query("ID285TH12")
        # Balanced (default) surfaces the shorter existing prefix...
        self.assertTrue(FilenameMatcher().search_all(entry, [query]))
        # ...but Exact requires the whole term, so nothing matches.
        exact = FilenameMatcher(strictness_by_label("Exact"))
        self.assertEqual(exact.search_all(entry, [query]), [])

    def test_exact_still_matches_whole_terms(self) -> None:
        exact = FilenameMatcher(strictness_by_label("Exact"))
        match = exact.search_all(self._entry("reprime.txt"), [parse_query("reprime")])
        self.assertTrue(match)
        self.assertEqual(match[0].score, SCORE_FILENAME_EXACT)

    def test_strict_rejects_a_prefix_balanced_accepts(self) -> None:
        # "39-0097-5Q" is 8/10 compact chars (80%): Balanced accepts, Strict
        # (>= 10 chars / 90%) does not.
        entry = self._entry("39-0097-5Q candidate.pdf")
        query = parse_query("39-0097-5QTP")
        self.assertTrue(FilenameMatcher().search_all(entry, [query]))
        strict = FilenameMatcher(strictness_by_label("Strict"))
        self.assertEqual(strict.search_all(entry, [query]), [])

    def test_relaxed_accepts_a_prefix_balanced_rejects(self) -> None:
        # "ABCD1" is only 5/8 compact chars (62.5%): below Balanced's 8-char
        # floor, but within Relaxed's (>= 5 chars / 60%).
        entry = self._entry("ABCD1.txt")
        query = parse_query("ABCD1234")
        self.assertEqual(FilenameMatcher().search_all(entry, [query]), [])
        relaxed = FilenameMatcher(strictness_by_label("Relaxed")).search_all(entry, [query])
        self.assertTrue(relaxed)
        self.assertEqual(relaxed[0].location, "name ~ ABCD1")
        self.assertAlmostEqual(relaxed[0].score, SCORE_FILENAME_PARTIAL * 5 / 8)

    def test_unknown_label_falls_back_to_default(self) -> None:
        entry = self._entry("ID285TH1.txt")
        query = parse_query("ID285TH12")
        default = FilenameMatcher().search_all(entry, [query])
        fallback = FilenameMatcher(strictness_by_label("nonsense")).search_all(entry, [query])
        self.assertEqual(len(default), len(fallback))
        self.assertTrue(fallback)

    def test_exact_matches_whole_word_not_substring(self) -> None:
        # A lone "G" must match a standalone "G", not the "g" inside a word.
        exact = FilenameMatcher(strictness_by_label("Exact"))
        self.assertTrue(exact.search_all(self._entry("Report Issue G.pdf"), [parse_query("G")]))
        self.assertEqual(exact.search_all(self._entry("OJ PQ Rig.pdf"), [parse_query("G")]), [])
        self.assertEqual(
            exact.search_all(self._entry("meeting notes.pdf"), [parse_query("G")]), []
        )

    def test_balanced_still_matches_substring_inside_word(self) -> None:
        # Contrast with Exact: the default level matches "G" inside "Rig".
        self.assertTrue(
            FilenameMatcher().search_all(self._entry("OJ PQ Rig.pdf"), [parse_query("G")])
        )

    def test_exact_keeps_identifier_separator_insensitivity(self) -> None:
        # Whole-word Exact is still separator-insensitive for part numbers.
        exact = FilenameMatcher(strictness_by_label("Exact"))
        self.assertTrue(
            exact.search_all(self._entry("39 0097 5QTP.pdf"), [parse_query("39-0097-5QTP")])
        )
        self.assertTrue(
            exact.search_all(self._entry("3900975QTP.pdf"), [parse_query("39-0097-5QTP")])
        )

    def test_exact_rejects_identifier_inside_longer_token(self) -> None:
        # A part number embedded in a longer alphanumeric run is not a whole word.
        exact = FilenameMatcher(strictness_by_label("Exact"))
        self.assertEqual(
            exact.search_all(self._entry("X39-0097-5QTPZ.pdf"), [parse_query("39-0097-5QTP")]),
            [],
        )

    def test_exact_matches_whole_word_in_parent_folder(self) -> None:
        folder = self.dir / "Issue G"
        folder.mkdir()
        path = folder / "report.pdf"
        path.write_text("x", encoding="utf-8")
        match = FilenameMatcher(strictness_by_label("Exact")).search_all(
            FileEntry.from_path(path), [parse_query("G")]
        )
        self.assertTrue(match)
        self.assertEqual(match[0].match_type, "folder")
        self.assertEqual(match[0].location, "Issue G")


class FileEntryTests(unittest.TestCase):
    def test_valid_mtime_returns_datetime(self) -> None:
        entry = FileEntry(path=Path("x.txt"), size_bytes=1, mtime=1_000_000_000.0)
        self.assertIsInstance(entry.modified, datetime)

    def test_invalid_mtime_falls_back_to_epoch(self) -> None:
        entry = FileEntry(path=Path("x.txt"), size_bytes=1, mtime=-11112567670.0)
        self.assertEqual(entry.modified, datetime(1970, 1, 1))


if __name__ == "__main__":
    unittest.main()
