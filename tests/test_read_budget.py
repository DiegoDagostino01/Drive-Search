"""The content-read memory budget throttles large reads without changing results."""
from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from _fixtures import make_text_tree

from drive_search import main
from drive_search.config import DEFAULT_MAX_SIZE_BYTES
from drive_search.main import run_search
from drive_search.models import parse_query
from drive_search.scanner import iter_files


class _RecordingBudget(main._ByteBudget):
    def __init__(self, budget: int) -> None:
        super().__init__(budget)
        self.reserved: list[int] = []
        self.released: list[int] = []

    def reserve(self, amount: int) -> int:
        got = super().reserve(amount)
        self.reserved.append(got)
        return got

    def release(self, amount: int) -> None:
        self.released.append(amount)
        super().release(amount)


class ReadBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _notes_entry(self):  # type: ignore[no-untyped-def]
        entries = iter_files(
            self.root,
            max_size_bytes=DEFAULT_MAX_SIZE_BYTES,
            extensions=frozenset({".txt"}),
            scan_workers=1,
        )
        return next(e for e in entries if e.path.name == "notes.txt")

    def test_read_then_parse_reserves_once_and_parse_side_does_not_reserve(self) -> None:
        budget = _RecordingBudget(10**6)
        with mock.patch.object(main, "_read_budget", budget), \
                ThreadPoolExecutor(max_workers=1) as parse_pool:
            found = main._read_then_parse(
                self._notes_entry(), [parse_query("reprime")], parse_pool
            )
        self.assertTrue(found)
        self.assertEqual(len(budget.reserved), 1)
        self.assertEqual(budget.released, budget.reserved)

    def test_failed_parse_still_releases_budget(self) -> None:
        budget = _RecordingBudget(10**6)

        def boom(entry, queries, data=None):  # type: ignore[no-untyped-def]
            raise RuntimeError("parser exploded")

        with mock.patch.object(main, "_read_budget", budget), \
                mock.patch.object(main, "_content_match", boom), \
                ThreadPoolExecutor(max_workers=1) as parse_pool:
            with self.assertRaises(RuntimeError):
                main._read_then_parse(
                    self._notes_entry(), [parse_query("reprime")], parse_pool
                )
        self.assertEqual(budget.released, budget.reserved)

    def test_unreadable_file_releases_budget_and_returns_nothing(self) -> None:
        budget = _RecordingBudget(10**6)
        with mock.patch.object(main, "_read_budget", budget), \
                mock.patch.object(main, "_read_bytes", return_value=None), \
                ThreadPoolExecutor(max_workers=1) as parse_pool:
            found = main._read_then_parse(
                self._notes_entry(), [parse_query("reprime")], parse_pool
            )
        self.assertEqual(found, [])
        self.assertEqual(budget.released, budget.reserved)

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
