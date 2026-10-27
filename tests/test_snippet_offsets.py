"""F18: snippet offsets must address the original text even when casefolding changes length.

``ß`` folds to ``ss`` and ``İ`` folds to ``i̇`` (two code points). Indices found in the
casefolded text used to be applied to the original text, so the snippet drifted away
from the needle once enough of those characters came before it.
"""
from __future__ import annotations

import sys
import unittest
from collections.abc import Iterator
from pathlib import Path

from drive_search.config import SNIPPET_RADIUS
from drive_search.matchers.base import (
    ContentMatcher,
    Segment,
    _fold_offsets,
    _original_span,
    build_snippet,
)
from drive_search.models import FileEntry, parse_query

_ENTRY = FileEntry(path=Path("doc.txt"), size_bytes=1, mtime=0.0)


class _SegmentMatcher(ContentMatcher):
    extensions = frozenset({".txt"})

    def __init__(self, segments: list[Segment]) -> None:
        self._segments = segments

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        yield from self._segments


def _match(text: str, raw: str, *, case_sensitive: bool = False):
    query = parse_query(raw, case_sensitive=case_sensitive)
    return _SegmentMatcher([(text, "line 1")]).match_segments(_ENTRY, [query], [(text, "line 1")])


class SnippetOffsetDriftTests(unittest.TestCase):
    def test_sharp_s_before_needle_snippet_contains_needle(self) -> None:
        # 150 extra characters of folding drift: the old snippet window missed NEEDLE.
        text = "ß" * 150 + " NEEDLE " + "x" * 300
        self.assertGreater(150, SNIPPET_RADIUS)
        matches = _match(text, "needle")
        self.assertEqual(len(matches), 1)
        self.assertIn("NEEDLE", matches[0].snippet)
        self.assertEqual(matches[0].location, "line 1")

    def test_dotted_capital_i_before_needle_snippet_contains_needle(self) -> None:
        text = "İ" * 150 + " valve " + "y" * 300
        matches = _match(text, "valve")
        self.assertEqual(len(matches), 1)
        self.assertIn("valve", matches[0].snippet)

    def test_capital_i_dot_needle_case_insensitive(self) -> None:
        text = "İ" * 150 + " Istanbul " + "z" * 300
        matches = _match(text, "istanbul")
        self.assertEqual(len(matches), 1)
        self.assertIn("Istanbul", matches[0].snippet)

    def test_every_occurrence_snippet_contains_its_needle(self) -> None:
        # 3 occurrences: stays under MAX_OCCURRENCES_PER_NEEDLE (5).
        text = "ß" * 90 + " pump PUMP " + "İ" * 90 + " Pump "
        matches = _match(text, "pump")
        self.assertEqual(len(matches), 3)
        for match in matches:
            self.assertRegex(match.snippet, r"(?i)pump")

    def test_expanding_needle_snippet_is_original_text(self) -> None:
        # ``ß`` in the needle folds to ``ss``; the matched original text is "Straße".
        text = "ß" * 120 + " Straße " + "w" * 300
        matches = _match(text, "STRASSE")
        self.assertEqual(len(matches), 1)
        self.assertIn("Straße", matches[0].snippet)

    def test_case_sensitive_query_is_unchanged(self) -> None:
        text = "ß" * 150 + " NEEDLE " + "x" * 300
        matches = _match(text, "NEEDLE", case_sensitive=True)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].snippet, build_snippet(text, 151, len("NEEDLE")))

    def test_ascii_path_snippet_unchanged(self) -> None:
        text = "a" * 150 + " NEEDLE " + "b" * 300
        matches = _match(text, "needle")
        self.assertEqual(matches[0].snippet, build_snippet(text, 151, len("needle")))


class OffsetMappingTests(unittest.TestCase):
    def test_fold_offsets_cumulative(self) -> None:
        self.assertEqual(_fold_offsets("aßb"), [0, 1, 3, 4])
        self.assertEqual(_fold_offsets("İa"), [0, 2, 3])
        self.assertEqual(_fold_offsets(""), [0])

    def test_span_inside_expansion_covers_whole_original_character(self) -> None:
        offsets = _fold_offsets("aßb")  # folded "assb"
        self.assertEqual(_original_span(offsets, 1, 3), (1, 2))  # "ss" -> "ß"
        self.assertEqual(_original_span(offsets, 1, 2), (1, 2))  # first "s" -> "ß"
        self.assertEqual(_original_span(offsets, 2, 3), (1, 2))  # second "s" -> "ß"
        self.assertEqual(_original_span(offsets, 3, 4), (2, 3))  # "b" -> "b"

    def test_span_starting_inside_dotted_capital_i_expansion(self) -> None:
        offsets = _fold_offsets("İa")  # folded "i\u0307a"
        self.assertEqual(_original_span(offsets, 0, 1), (0, 1))  # "i" -> "İ"
        self.assertEqual(_original_span(offsets, 1, 2), (0, 1))  # combining dot -> "İ"
        self.assertEqual(_original_span(offsets, 2, 3), (1, 2))  # "a" -> "a"

    def test_casefold_is_per_character(self) -> None:
        # The offset table assumes str.casefold() is the concatenation of per-character
        # casefolds (no context-sensitive rules). Check every code point at once.
        everything = "".join(chr(cp) for cp in range(sys.maxunicode + 1) if not 0xD800 <= cp < 0xE000)
        self.assertEqual(everything.casefold(), "".join(ch.casefold() for ch in everything))
        final_sigma = "ΟΔΟΣ ΟΔΟΣ"
        self.assertEqual(final_sigma.casefold(), "".join(ch.casefold() for ch in final_sigma))


if __name__ == "__main__":
    unittest.main()
