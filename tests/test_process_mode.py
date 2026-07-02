"""Content search in process-pool mode (``run_search(processes=...)``).

Exercises the opt-in process pool end to end: it confirms the worker payloads
(``FileEntry`` and queries in, ``list[Match]`` back) survive pickling across the
Windows 'spawn' process boundary and that results match the default thread path.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from _fixtures import make_text_tree

from drive_search.main import run_search
from drive_search.models import parse_query


class ProcessPoolModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_process_mode_matches_thread_mode(self) -> None:
        query = parse_query("reprime")
        threaded = run_search(
            query, root=self.root, content=True, show_progress=False
        )
        processed = run_search(
            query, root=self.root, content=True, show_progress=False, processes=1
        )
        self.assertTrue(processed)  # sanity: the pool actually returned matches
        self.assertEqual(
            sorted(str(match.path) for match in threaded),
            sorted(str(match.path) for match in processed),
        )

    def test_zero_processes_uses_threads(self) -> None:
        # processes=0 must behave exactly like the default (threaded) path.
        query = parse_query("reprime")
        default = run_search(query, root=self.root, content=True, show_progress=False)
        explicit = run_search(
            query, root=self.root, content=True, show_progress=False, processes=0
        )
        self.assertEqual(
            sorted(str(match.path) for match in default),
            sorted(str(match.path) for match in explicit),
        )


if __name__ == "__main__":
    unittest.main()
