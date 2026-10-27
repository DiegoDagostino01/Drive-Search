"""Equivalence: the casefold-once content loop must return the exact pre-change Match list.

``_reference_search_all`` is a copy of the pre-optimisation loop in
``ContentMatcher.search_all`` (casefolding per call), kept here as the oracle. The one
deliberate difference is the snippet: when casefolding changes a segment's length
(``ß``, ``İ``) the oracle maps folded offsets back to the original text (F18).
"""
from __future__ import annotations

import random
import unittest
from collections.abc import Iterator, Sequence
from pathlib import Path

from drive_search.config import MAX_OCCURRENCES_PER_NEEDLE, SCORE_CONTENT_PER_OCCURRENCE
from drive_search.matchers.base import ContentMatcher, Segment, build_snippet
from drive_search.models import FileEntry, Match, SearchQuery, parse_query


def _reference_find_indices(haystack: str, needle: str, *, case_sensitive: bool) -> list[int]:
    if not needle:
        return []
    hay = haystack if case_sensitive else haystack.casefold()
    ndl = needle if case_sensitive else needle.casefold()
    indices: list[int] = []
    start = 0
    while True:
        idx = hay.find(ndl, start)
        if idx == -1:
            break
        indices.append(idx)
        start = idx + len(ndl)
    return indices


def _reference_snippet(
    text: str, idx: int, needle: str, *, case_sensitive: bool
) -> str:
    """Snippet oracle for a match at ``idx`` (an index into the folded text when folding).

    Casefolding that keeps the length (the usual case) addresses ``text`` directly.
    When the folded length differs, the folded span is mapped back to ``text`` with a
    naive character-by-character walk, independent of ``_fold_offsets``/``bisect``.
    """
    if case_sensitive or len(text.casefold()) == len(text):
        return build_snippet(text, idx, len(needle))
    end = idx + len(needle.casefold())
    lo = hi = -1
    pos = 0
    for i, ch in enumerate(text):
        nxt = pos + len(ch.casefold())
        if lo < 0 and nxt > idx:
            lo = i
        if nxt >= end:
            hi = i + 1
            break
        pos = nxt
    return build_snippet(text, lo, hi - lo)


def _reference_search_all(
    segments: Sequence[Segment], entry: FileEntry, queries: Sequence[SearchQuery]
) -> list[Match]:
    modified = entry.modified
    size = entry.size_bytes
    matches: list[Match] = []
    counts: dict[tuple[int, str], int] = {}
    unique_needles = [
        (index, needle)
        for index, query in enumerate(queries)
        for needle in dict.fromkeys(query.needles)
    ]
    for text, location in segments:
        if not text:
            continue
        for index, needle in unique_needles:
            key = (index, needle)
            if counts.get(key, 0) >= MAX_OCCURRENCES_PER_NEEDLE:
                continue
            query = queries[index]
            for idx in _reference_find_indices(text, needle, case_sensitive=query.case_sensitive):
                if counts.get(key, 0) >= MAX_OCCURRENCES_PER_NEEDLE:
                    break
                matches.append(
                    Match(
                        path=entry.path,
                        match_type="content",
                        score=SCORE_CONTENT_PER_OCCURRENCE,
                        snippet=_reference_snippet(
                            text, idx, needle, case_sensitive=query.case_sensitive
                        ),
                        location=location,
                        modified=modified,
                        size_bytes=size,
                        needle=needle,
                        query=query.raw,
                    )
                )
                counts[key] = counts.get(key, 0) + 1
    return matches


class _SegmentMatcher(ContentMatcher):
    extensions = frozenset({".txt"})

    def __init__(self, segments: Sequence[Segment]) -> None:
        self._segments = list(segments)

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        yield from self._segments


_ENTRY = FileEntry(path=Path("doc.txt"), size_bytes=123, mtime=0.0)


class ContentMatchEquivalenceTests(unittest.TestCase):
    def _assert_equivalent(
        self, segments: Sequence[Segment], queries: Sequence[SearchQuery]
    ) -> None:
        expected = _reference_search_all(segments, _ENTRY, queries)
        actual = _SegmentMatcher(segments).search_all(_ENTRY, queries, data=b"")
        self.assertEqual(actual, expected)

    def test_mixed_case_default_query(self) -> None:
        segs = [("Valve VALVE valve ValVe", "line 1"), ("pump Pump PUMP", "line 2")]
        self._assert_equivalent(segs, [parse_query("valve pump")])

    def test_case_sensitive_query(self) -> None:
        segs = [("Valve valve VALVE", "line 1")]
        self._assert_equivalent(segs, [parse_query("valve", case_sensitive=True)])
        self._assert_equivalent(segs, [parse_query("Valve", case_sensitive=True)])

    def test_phrases_containing_terms_overlap(self) -> None:
        segs = [("valve shut off. Shut OFF now; shut", "line 1")]
        self._assert_equivalent(segs, [parse_query('valve "shut off" shut')])

    def test_repeated_needles(self) -> None:
        segs = [("valve valve Valve", "line 1")]
        self._assert_equivalent(segs, [parse_query("valve valve")])

    def test_many_occurrences_hit_cap(self) -> None:
        segs = [("reprime " * 50, f"line {n}") for n in range(4)]
        self._assert_equivalent(segs, [parse_query("reprime pump")])

    def test_unicode_casefold_length_changes(self) -> None:
        segs = [
            ("Straße strasse STRASSE", "line 1"),
            ("İstanbul i̇stanbul", "line 2"),
        ]
        for raw in ("straße", "strasse", "istanbul", "İ", "ß"):
            with self.subTest(raw=raw):
                self._assert_equivalent(segs, [parse_query(raw)])
                self._assert_equivalent(segs, [parse_query(raw, case_sensitive=True)])

    def test_empty_segments_and_no_text(self) -> None:
        segs = [("", "line 1"), ("valve", "line 2"), ("", "line 3")]
        self._assert_equivalent(segs, [parse_query("valve")])
        self._assert_equivalent([], [parse_query("valve")])

    def test_multiple_queries_with_shared_needles(self) -> None:
        segs = [("Valve pump Shut off", "line 1"), ("pump pump valve", "line 2")]
        queries = [
            parse_query("valve pump"),
            parse_query("pump", case_sensitive=True),
            parse_query('"shut off" pump'),
        ]
        self._assert_equivalent(segs, queries)

    def test_early_return_after_all_needles_capped(self) -> None:
        cap = MAX_OCCURRENCES_PER_NEEDLE
        first = ("valve " * (cap + 5) + "pump " * (cap + 5), "line 1")
        later = [("valve pump Valve PUMP " * 10, f"line {n}") for n in range(2, 5)]
        segs = [first, *later]
        queries = [parse_query("valve pump"), parse_query("pump", case_sensitive=True)]
        self._assert_equivalent(segs, queries)
        actual = _SegmentMatcher(segs).search_all(_ENTRY, queries, data=b"")
        self.assertEqual(len(actual), 2 * cap + cap)
        self.assertTrue(all(m.location == "line 1" for m in actual))

    def test_randomised_segments(self) -> None:
        rng = random.Random(20260426)
        alphabet = "aAsSßİiIpPvV  .-"
        words = ["valve", "pump", "shut off", "ß", "İ", "ss", "Valve", "PUMP"]
        for _ in range(200):
            segs = []
            for n in range(rng.randint(0, 6)):
                if rng.random() < 0.5:
                    text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
                else:
                    text = " ".join(rng.choice(words) for _ in range(rng.randint(0, 25)))
                segs.append((text, f"line {n}"))
            picked = rng.sample(words, k=rng.randint(1, 3))
            queries = [
                parse_query(" ".join(picked), case_sensitive=rng.random() < 0.3),
                parse_query(rng.choice(words), case_sensitive=rng.random() < 0.5),
            ]
            self._assert_equivalent(segs, queries)


class LargeWorkloadEquivalenceTests(unittest.TestCase):
    def test_50k_short_segments_mixed_case_matches_oracle(self) -> None:
        rng = random.Random(20260427)
        words = ["cell", "value", "temp", "Valve", "valve", "PUMP", "pump", "shut off", "1.25", "N/A"]
        segs: list[Segment] = [
            (" ".join(rng.choice(words) for _ in range(rng.randint(1, 4))), f"Sheet1!R{n}C{n % 16}")
            for n in range(50_000)
        ]
        for n in range(0, 50_000, 7_919):  # a few rare hits for a needle that never caps
            segs[n] = (f"ZK-9001 note {n}", segs[n][1])
        queries = [
            parse_query("valve pump"),
            parse_query("Valve", case_sensitive=True),
            parse_query('ZK-9001 "shut off"'),
        ]
        expected = _reference_search_all(segs, _ENTRY, queries)
        actual = _SegmentMatcher(segs).search_all(_ENTRY, queries, data=b"")
        self.assertEqual(actual, expected)
        self.assertTrue(any(m.needle == "ZK-9001" for m in actual))


if __name__ == "__main__":
    unittest.main()
