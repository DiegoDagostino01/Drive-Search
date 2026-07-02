"""Tests for query parsing (terms vs quoted phrases)."""
from __future__ import annotations

import unittest

from drive_search.models import parse_queries, parse_query


class ParseQueryTests(unittest.TestCase):
    def test_simple_terms(self) -> None:
        query = parse_query("reprime pump")
        self.assertEqual(query.terms, ["reprime", "pump"])
        self.assertEqual(query.phrases, [])

    def test_exact_phrase(self) -> None:
        query = parse_query('"reprime sequence"')
        self.assertEqual(query.phrases, ["reprime sequence"])
        self.assertEqual(query.terms, [])

    def test_mixed_terms_and_phrase(self) -> None:
        query = parse_query('valve "shut off"')
        self.assertEqual(query.terms, ["valve"])
        self.assertEqual(query.phrases, ["shut off"])

    def test_needles_lists_phrases_first(self) -> None:
        query = parse_query('a "b c"')
        self.assertEqual(query.needles, ["b c", "a"])

    def test_case_flag_preserved(self) -> None:
        query = parse_query("Reprime", case_sensitive=True)
        self.assertTrue(query.case_sensitive)

    def test_unbalanced_quotes_fallback(self) -> None:
        query = parse_query('alpha "beta')
        self.assertIn("alpha", query.terms)


class ParseQueriesTests(unittest.TestCase):
    def test_single_query_without_semicolon(self) -> None:
        queries = parse_queries("reprime pump")
        self.assertEqual(len(queries), 1)
        self.assertEqual(queries[0].terms, ["reprime", "pump"])

    def test_splits_on_semicolon(self) -> None:
        queries = parse_queries('reprime; valve "shut off"')
        self.assertEqual([q.raw for q in queries], ["reprime", 'valve "shut off"'])
        self.assertEqual(queries[1].phrases, ["shut off"])

    def test_blank_segments_dropped(self) -> None:
        queries = parse_queries("reprime; ; ;valve;")
        self.assertEqual([q.raw for q in queries], ["reprime", "valve"])

    def test_empty_returns_no_queries(self) -> None:
        self.assertEqual(parse_queries("   ;  ; "), [])

    def test_case_flag_propagates(self) -> None:
        queries = parse_queries("Reprime; Valve", case_sensitive=True)
        self.assertTrue(all(q.case_sensitive for q in queries))


if __name__ == "__main__":
    unittest.main()
