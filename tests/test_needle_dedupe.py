"""F9: repeated needles are deduplicated once at parse time.

``Pump pump`` used to scan the same occurrences twice (one needle per spelling) and
double-count them in the ranking. After the parse-time dedupe it must rank exactly
like ``pump``, and the matcher, ranker and live stream must all see one needle.
"""
from __future__ import annotations

import unittest
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path

from drive_search.main import _make_live_stream
from drive_search.matchers.base import ContentMatcher, Segment
from drive_search.matchers.filename import FilenameMatcher
from drive_search.models import FileEntry, Match, SearchQuery, parse_query
from drive_search.ranker import rank, rank_multi

_NOW = datetime(2026, 1, 1)


class _SegmentMatcher(ContentMatcher):
    extensions = frozenset({".txt"})

    def __init__(self, segments: Sequence[Segment]) -> None:
        self._segments = list(segments)

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        yield from self._segments

    def search_all(self, entry, queries, data: bytes | None = b""):  # type: ignore[override]
        # Segments are in-memory: never read the (non-existent) path from disk.
        return super().search_all(entry, queries, data=data)


_SEGMENTS: list[Segment] = [
    ("Pump PUMP pump; the pump is on", "line 1"),
    ("reprime pump then pump again", "line 2"),
    ("valve only", "line 3"),
]
_CONTENT_ENTRY = FileEntry(path=Path("ops/manual.txt"), size_bytes=10, mtime=0.0)
_FILE_ENTRY = FileEntry(path=Path("ops/pump_manual.txt"), size_bytes=10, mtime=0.0)


def _scores(matches: list[Match]) -> list[tuple[Path, str, float]]:
    return [(m.path, m.match_type, m.score) for m in matches]


class ParseTimeDedupeTests(unittest.TestCase):
    def test_case_variant_term_is_dropped_keeping_first_spelling(self) -> None:
        query = parse_query("Pump pump")
        self.assertEqual(query.terms, ["Pump"])
        self.assertEqual(query.needles, ["Pump"])

    def test_first_spelling_wins_regardless_of_later_case(self) -> None:
        self.assertEqual(parse_query("pump PUMP Pump").terms, ["pump"])

    def test_case_sensitive_keeps_distinct_spellings(self) -> None:
        query = parse_query("Pump pump", case_sensitive=True)
        self.assertEqual(query.terms, ["Pump", "pump"])

    def test_case_sensitive_drops_exact_duplicates_only(self) -> None:
        query = parse_query("pump pump Pump", case_sensitive=True)
        self.assertEqual(query.terms, ["pump", "Pump"])

    def test_phrase_case_variants_are_deduplicated(self) -> None:
        query = parse_query('"Shut Off" "shut off" valve')
        self.assertEqual(query.phrases, ["Shut Off"])
        self.assertEqual(query.terms, ["valve"])

    def test_distinct_needles_are_untouched(self) -> None:
        query = parse_query('valve "shut off" pump')
        self.assertEqual(query.needles, ["shut off", "valve", "pump"])


class RankingEquivalenceTests(unittest.TestCase):
    def test_content_scores_match_single_term_query(self) -> None:
        # Two occurrences (10 each). Under the old double count this would be 40;
        # the content cap is 50, so the segment must stay small enough to detect it.
        matcher = _SegmentMatcher([("Pump pump", "line 1")])
        dup = rank(
            matcher.search_all(_CONTENT_ENTRY, [parse_query("Pump pump")]),
            parse_query("Pump pump"),
            now=_NOW,
        )
        single = rank(
            matcher.search_all(_CONTENT_ENTRY, [parse_query("pump")]),
            parse_query("pump"),
            now=_NOW,
        )
        self.assertEqual(_scores(dup), _scores(single))
        self.assertEqual(len(dup), 1)
        self.assertEqual(dup[0].score, 20.0)

    def test_filename_scores_match_single_term_query(self) -> None:
        matcher = FilenameMatcher()
        dup_q = parse_query("Pump pump")
        single_q = parse_query("pump")
        dup = rank(matcher.search_all(_FILE_ENTRY, [dup_q]), dup_q, now=_NOW)
        single = rank(matcher.search_all(_FILE_ENTRY, [single_q]), single_q, now=_NOW)
        self.assertEqual(_scores(dup), _scores(single))
        self.assertEqual(len(dup), 1)

    def test_rank_multi_scores_match_single_term_query(self) -> None:
        matcher = _SegmentMatcher(_SEGMENTS)
        dup_q, single_q = parse_query("Pump pump"), parse_query("pump")
        matches = matcher.search_all(_CONTENT_ENTRY, [dup_q, single_q])
        results = rank_multi(matches, [dup_q, single_q], now=_NOW)
        by_query = {r.query: r.score for r in results}
        self.assertEqual(by_query[dup_q.raw], by_query[single_q.raw])

    def test_and_coverage_requires_only_the_surviving_needle(self) -> None:
        matcher = _SegmentMatcher(_SEGMENTS)
        query = parse_query("Pump pump valve")
        matches = matcher.search_all(_CONTENT_ENTRY, [query])
        self.assertEqual({m.needle for m in matches}, {"Pump", "valve"})
        self.assertEqual(len(rank(matches, query, now=_NOW)), 1)


class LiveStreamCoverageTests(unittest.TestCase):
    def test_live_stream_emits_once_covered_by_deduplicated_needle(self) -> None:
        matcher = _SegmentMatcher(_SEGMENTS)
        query = parse_query("Pump pump")
        emitted: list[Match] = []
        stream = _make_live_stream([query], lambda found: emitted.extend(found))
        stream(matcher.search_all(_CONTENT_ENTRY, [query]))
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0].needle, "Pump")


if __name__ == "__main__":
    unittest.main()
