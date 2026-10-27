"""Tests for the filesystem scanner."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _fixtures import make_text_tree

import drive_search.scanner as scanner
from drive_search.scanner import iter_files


class ScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_skips_junk_dirs_and_traverses_nested(self) -> None:
        names = {entry.path.name for entry in iter_files(self.root)}
        self.assertIn("notes.txt", names)
        self.assertIn("deep.txt", names)  # nested 'docs' dir traversed
        self.assertNotIn("ignored.txt", names)  # node_modules skipped

    def test_skips_office_owner_lock_files(self) -> None:
        # Word/Excel/PowerPoint create ~$ owner files while a document is open;
        # they are not real documents and must never be scanned or matched.
        (self.root / "~$report.docx").write_text("x", encoding="utf-8")
        (self.root / "~$budget.xlsx").write_text("x", encoding="utf-8")
        names = {entry.path.name for entry in iter_files(self.root)}
        self.assertNotIn("~$report.docx", names)
        self.assertNotIn("~$budget.xlsx", names)
        self.assertIn("notes.txt", names)  # real files still found

    def test_extension_filter(self) -> None:
        suffixes = {
            entry.path.suffix
            for entry in iter_files(self.root, extensions=frozenset({".txt"}))
        }
        self.assertEqual(suffixes, {".txt"})

    def test_extension_filter_matches_creo_versioned_files(self) -> None:
        # Creo/Pro-E saves version-numbered files (bracket.prt.3); they must be
        # matched by their base type, while unrelated numbered files are not.
        (self.root / "bracket.prt.3").write_text("x", encoding="utf-8")
        (self.root / "housing.asm.12").write_text("x", encoding="utf-8")
        (self.root / "notes.txt.1").write_text("x", encoding="utf-8")
        names = {
            entry.path.name
            for entry in iter_files(
                self.root, extensions=frozenset({".prt", ".asm"})
            )
        }
        self.assertIn("bracket.prt.3", names)
        self.assertIn("housing.asm.12", names)
        self.assertNotIn("notes.txt.1", names)  # base .txt not requested

    def test_size_limit(self) -> None:
        big = self.root / "big.txt"
        big.write_text("x" * 5000, encoding="utf-8")
        names = {entry.path.name for entry in iter_files(self.root, max_size_bytes=1000)}
        self.assertNotIn("big.txt", names)

    def test_yields_size_and_mtime(self) -> None:
        entries = list(iter_files(self.root))
        self.assertTrue(entries)
        self.assertTrue(all(entry.size_bytes >= 0 for entry in entries))
        self.assertTrue(all(entry.mtime > 0 for entry in entries))

    def test_slow_directory_scan_is_logged(self) -> None:
        # Force the threshold negative so every listing counts as "slow"; this
        # lets us assert the diagnostic fires without depending on real latency.
        with patch.object(scanner, "SLOW_IO_WARN_SECONDS", -1.0):
            with self.assertLogs("drive_search", level="WARNING") as captured:
                list(iter_files(self.root, scan_workers=1))
        self.assertIn("Slow directory listing", "\n".join(captured.output))

    def test_parallel_finds_same_files_as_serial(self) -> None:
        serial = {entry.path for entry in iter_files(self.root, scan_workers=1)}
        parallel = {entry.path for entry in iter_files(self.root, scan_workers=8)}
        self.assertTrue(serial)
        self.assertEqual(serial, parallel)

    def test_parallel_overlaps_directory_latency(self) -> None:
        wide = self.root / "wide"
        wide.mkdir()
        for index in range(16):
            sub = wide / f"d{index}"
            sub.mkdir()
            (sub / "f.txt").write_text("x", encoding="utf-8")

        real_scan_dir = scanner._scan_dir

        def slow_scan_dir(*args: object, **kwargs: object):
            time.sleep(0.05)
            return real_scan_dir(*args, **kwargs)

        with patch.object(scanner, "_scan_dir", side_effect=slow_scan_dir):
            start = time.perf_counter()
            list(iter_files(wide, scan_workers=1))
            serial = time.perf_counter() - start

            start = time.perf_counter()
            list(iter_files(wide, scan_workers=8))
            parallel = time.perf_counter() - start

        self.assertLess(parallel, serial * 0.6)

    def test_early_break_shuts_down_cleanly(self) -> None:
        walker = iter_files(self.root, scan_workers=4)
        first = next(walker)
        walker.close()  # abandon early -> must tear down threads without hanging
        self.assertIsNotNone(first)


if __name__ == "__main__":
    unittest.main()
