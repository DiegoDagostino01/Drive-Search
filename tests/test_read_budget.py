"""The content-read memory budget throttles large reads without changing results."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _fixtures import make_text_tree

from drive_search import main
from drive_search.index import ContentIndex
from drive_search.main import run_search
from drive_search.models import parse_query


class ReadBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_tiny_budget_serializes_reads_without_losing_matches(self) -> None:
        baseline = run_search(
            parse_query("reprime"), root=self.root, content=True, show_progress=False
        )
        # A 1-byte budget forces every read through the "let a too-big file pass
        # alone" path, fully serializing content reads: proves the gate never
        # deadlocks and never drops results.
        with mock.patch.object(main, "_read_budget", main._ByteBudget(1)):
            constrained = run_search(
                parse_query("reprime"),
                root=self.root,
                content=True,
                show_progress=False,
            )
        self.assertTrue(constrained)
        self.assertEqual(
            sorted(str(m.path) for m in baseline),
            sorted(str(m.path) for m in constrained),
        )

    def test_tiny_budget_warm_hits_match_baseline_without_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index = ContentIndex(Path(tmp) / "index.sqlite3")
            try:
                cold = run_search(
                    parse_query("reprime"), root=self.root, content=True, show_progress=False, index=index
                )
                self.assertGreater(index.stats().files, 0)
                # Warm run: every content file is a hit, so the 1-byte budget gates only the
                # reserve-then-inflate path; it must neither deadlock nor change results.
                with mock.patch.object(main, "_read_budget", main._ByteBudget(1)), mock.patch.object(
                    main, "_read_bytes", wraps=main._read_bytes
                ) as reads:
                    warm = run_search(
                        parse_query("reprime"), root=self.root, content=True, show_progress=False, index=index
                    )
                reads.assert_not_called()
            finally:
                index.close()
        self.assertTrue(warm)
        self.assertEqual(
            sorted(str(m.path) for m in cold),
            sorted(str(m.path) for m in warm),
        )

    def test_byte_budget_reserve_and_release_balance(self) -> None:
        budget = main._ByteBudget(100)
        got = budget.reserve(40)
        self.assertEqual(40, got)
        budget.release(got)
        # An over-budget request is capped to the budget and still succeeds alone.
        big = budget.reserve(10_000)
        self.assertEqual(100, big)
        budget.release(big)


if __name__ == "__main__":
    unittest.main()
