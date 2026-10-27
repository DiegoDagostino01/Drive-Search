"""Tests for ranking, aggregation, AND semantics, and scoring rules."""
from __future__ import annotations

import unittest
from datetime import datetime
from pathlib import Path

from drive_search.config import (
    SCORE_CONTENT_CAP,
    SCORE_CONTENT_PER_OCCURRENCE,
    SCORE_FILENAME_EXACT,
    SCORE_FILENAME_PARTIAL,
    SCORE_PATH_PARTIAL,
    SCORE_RECENCY_BOOST,
)
from drive_search.models import Match, parse_query
from drive_search.ranker import rank, rank_multi


def _match(
    path: str,
    match_type: str,
    needle: str,
    score: float,
    modified: datetime | None = None,
    query: str = "",
) -> Match:
    return Match(
        path=Path(path),
        match_type=match_type,
        score=score,
        snippet="snippet",
        location="loc",
        modified=modified or datetime(2020, 1, 1),
        size_bytes=10,
        needle=needle,
        query=query,
    )


class RankerTests(unittest.TestCase):
    def test_filename_outranks_content(self) -> None:
        query = parse_query("reprime")
        filename = _match("a.txt", "filename", "reprime", SCORE_FILENAME_EXACT)
        content = _match("b.txt", "content", "reprime", SCORE_CONTENT_PER_OCCURRENCE)
        results = rank([content, filename], query)
        self.assertEqual(results[0].path, Path("a.txt"))

    def test_content_score_is_capped(self) -> None:
        query = parse_query("reprime")
        hits = [
            _match("f.txt", "content", "reprime", SCORE_CONTENT_PER_OCCURRENCE)
            for _ in range(10)
        ]
        results = rank(hits, query)
        self.assertEqual(results[0].score, SCORE_CONTENT_CAP)

    def test_recency_boost_applied(self) -> None:
        query = parse_query("reprime")
        recent = _match(
            "r.txt",
            "content",
            "reprime",
            SCORE_CONTENT_PER_OCCURRENCE,
            modified=datetime.now(),
        )
        results = rank([recent], query)
        self.assertEqual(
            results[0].score, SCORE_CONTENT_PER_OCCURRENCE + SCORE_RECENCY_BOOST
        )

    def test_and_excludes_uncovered_term(self) -> None:
        query = parse_query("reprime pump")
        only_one = _match("x.txt", "content", "reprime", SCORE_CONTENT_PER_OCCURRENCE)
        self.assertEqual(rank([only_one], query), [])

    def test_and_covered_by_filename_and_content(self) -> None:
        query = parse_query("reprime pump")
        filename = _match("reprime.txt", "filename", "reprime", SCORE_FILENAME_PARTIAL)
        content = _match("reprime.txt", "content", "pump", SCORE_CONTENT_PER_OCCURRENCE)
        results = rank([filename, content], query)
        self.assertEqual(len(results), 1)

    def test_folder_match_covers_and_scores(self) -> None:
        # A folder hit alone satisfies AND coverage and is scored (lower).
        query = parse_query("39-0097-5010")
        folder_hit = _match("report.pdf", "folder", "39-0097-5010", SCORE_PATH_PARTIAL)
        results = rank([folder_hit], query)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].match_type, "folder")
        self.assertEqual(results[0].score, SCORE_PATH_PARTIAL)

    def test_top_n_truncates(self) -> None:
        query = parse_query("reprime")
        hits = [
            _match(
                f"{i}.txt",
                "content",
                "reprime",
                SCORE_CONTENT_PER_OCCURRENCE,
                modified=datetime(2020, 1, i + 1),
            )
            for i in range(5)
        ]
        results = rank(hits, query, top=2)
        self.assertEqual(len(results), 2)

    def test_sorted_by_score_descending(self) -> None:
        query = parse_query("reprime")
        weak = _match("weak.txt", "content", "reprime", SCORE_CONTENT_PER_OCCURRENCE)
        strong = _match("strong.txt", "filename", "reprime", SCORE_FILENAME_EXACT)
        results = rank([weak, strong], query)
        self.assertGreaterEqual(results[0].score, results[1].score)

    def test_filename_and_content_stack_above_filename_only(self) -> None:
        query = parse_query("reprime")
        filename_only = _match(
            "a.txt", "filename", "reprime", SCORE_FILENAME_PARTIAL
        )
        stacked_name = _match(
            "b.txt", "filename", "reprime", SCORE_FILENAME_PARTIAL
        )
        stacked_body = _match(
            "b.txt", "content", "reprime", SCORE_CONTENT_PER_OCCURRENCE
        )

        results = rank([filename_only, stacked_name, stacked_body], query)

        self.assertEqual(results[0].path, Path("b.txt"))

    def test_ranked_result_contains_evidence(self) -> None:
        query = parse_query("reprime")
        filename = _match("a.txt", "filename", "reprime", SCORE_FILENAME_PARTIAL)
        content = _match("a.txt", "content", "reprime", SCORE_CONTENT_PER_OCCURRENCE)

        results = rank([filename, content], query)

        self.assertTrue(results[0].evidence)
        self.assertTrue(any("filename matched" in item for item in results[0].evidence))
        self.assertTrue(any("content matched" in item for item in results[0].evidence))

    def test_evidence_represents_every_needle(self) -> None:
        query = parse_query("valve pump")
        hits = [
            _match("p.txt", "content", "valve", SCORE_CONTENT_PER_OCCURRENCE)
            for _ in range(65)
        ]
        hits.append(_match("p.txt", "content", "pump", SCORE_CONTENT_PER_OCCURRENCE))

        results = rank(hits, query)

        self.assertTrue(any("'pump'" in item for item in results[0].evidence))
        self.assertTrue(any("'valve'" in item for item in results[0].evidence))
        self.assertLessEqual(
            sum(item.startswith("content matched") for item in results[0].evidence), 5
        )


class RankMultiTests(unittest.TestCase):
    def test_groups_results_by_query(self) -> None:
        q1, q2 = parse_query("reprime"), parse_query("valve")
        a = _match("a.txt", "content", "reprime", 10.0, query="reprime")
        b = _match("b.txt", "content", "valve", 10.0, query="valve")
        results = rank_multi([a, b], [q1, q2])
        self.assertEqual(
            {(r.path.name, r.query) for r in results},
            {("a.txt", "reprime"), ("b.txt", "valve")},
        )

    def test_and_coverage_is_per_query(self) -> None:
        # x.txt covers "valve" fully but "reprime pump" only partially.
        q1, q2 = parse_query("reprime pump"), parse_query("valve")
        partial = _match("x.txt", "content", "reprime", 10.0, query="reprime pump")
        valve = _match("x.txt", "content", "valve", 10.0, query="valve")
        results = rank_multi([partial, valve], [q1, q2])
        self.assertEqual([(r.path.name, r.query) for r in results], [("x.txt", "valve")])

    def test_top_is_applied_per_query(self) -> None:
        q1, q2 = parse_query("reprime"), parse_query("valve")
        matches = []
        for i in range(3):
            day = datetime(2020, 1, i + 1)
            matches.append(_match(f"r{i}.txt", "content", "reprime", 10.0, day, "reprime"))
            matches.append(_match(f"v{i}.txt", "content", "valve", 10.0, day, "valve"))
        results = rank_multi(matches, [q1, q2], top=1)
        self.assertEqual(len(results), 2)  # one per query
        self.assertEqual({r.query for r in results}, {"reprime", "valve"})


if __name__ == "__main__":
    unittest.main()
