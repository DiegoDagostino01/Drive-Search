"""Tests for the filesystem scanner."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from _fixtures import make_text_tree

import drive_search.scanner as scanner
from drive_search.config import DEFAULT_MAX_SIZE_BYTES, SKIP_DIRS, SKIP_FILE_PREFIXES
from drive_search.models import FileEntry
from drive_search.paths import extended_path
from drive_search.scanner import iter_files


# Oracle: the serial walk exactly as it was at HEAD b213286 (Path per entry).
def _head_scan_dir(current: Path, skip_lower: set[str], max_size_bytes: int, extensions):
    subdirs: list[Path] = []
    files: list[FileEntry] = []
    try:
        with os.scandir(extended_path(current)) as entries:
            for entry in entries:
                child = current / entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name.casefold() not in skip_lower:
                            subdirs.append(child)
                    elif entry.is_file(follow_symlinks=False):
                        if entry.name.startswith(SKIP_FILE_PREFIXES):
                            continue
                        if extensions is not None and not scanner._accepted(
                            entry.name, extensions
                        ):
                            continue
                        stat = entry.stat(follow_symlinks=False)
                        if stat.st_size > max_size_bytes:
                            continue
                        files.append(
                            FileEntry(path=child, size_bytes=stat.st_size, mtime=stat.st_mtime)
                        )
                except OSError:
                    continue
    except OSError:
        pass
    return subdirs, files


def _head_iter_files(
    root: Path,
    *,
    skip_dirs: frozenset[str] = SKIP_DIRS,
    max_size_bytes: int = DEFAULT_MAX_SIZE_BYTES,
    extensions: frozenset[str] | None = None,
):
    skip_lower = {name.casefold() for name in skip_dirs}
    stack: list[Path] = [root]
    while stack:
        subdirs, files = _head_scan_dir(stack.pop(), skip_lower, max_size_bytes, extensions)
        stack.extend(subdirs)
        yield from files


def _signature(entries) -> Counter:
    return Counter((str(e.path), e.size_bytes, e.mtime) for e in entries)


def _build_equivalence_tree(root: Path) -> None:
    (root / "node_modules").mkdir()
    (root / "node_modules" / "skipped.txt").write_bytes(b"x")
    (root / "~$lock.docx").write_bytes(b"x")
    (root / "bracket.prt.3").write_bytes(b"x")
    (root / "housing.asm.12").write_bytes(b"x")
    (root / "notes.txt.1").write_bytes(b"x")
    (root / "big.txt").write_bytes(b"x" * 5000)
    (root / "empty").mkdir()
    for i in range(20):
        (root / f"top{i}.txt").write_bytes(b"y" * i)
    deep = root
    for level in range(25):
        deep = deep / f"lvl{level}"
        deep.mkdir()
        (deep / "deep.txt").write_bytes(b"x")
    wide = root / "wide"  # more files than one output batch
    wide.mkdir()
    for i in range(1200):
        (wide / f"f{i:04}.txt").write_bytes(b"z")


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

    def test_batched_walk_matches_head_oracle(self) -> None:
        tree = Path(self._tmp.name) / "equiv"
        tree.mkdir()
        _build_equivalence_tree(tree)
        cases = (
            {},
            {"max_size_bytes": 1000},
            {"extensions": frozenset({".txt", ".prt", ".asm"})},
        )
        for kwargs in cases:
            with self.subTest(**kwargs):
                expected = _signature(_head_iter_files(tree, **kwargs))
                self.assertGreater(sum(expected.values()), 1200)
                self.assertEqual(
                    _signature(iter_files(tree, scan_workers=1, **kwargs)), expected
                )
                for workers in (2, 8):
                    self.assertEqual(
                        _signature(iter_files(tree, scan_workers=workers, **kwargs)),
                        expected,
                    )

    def test_early_abandon_leaves_no_scan_threads(self) -> None:
        tree = Path(self._tmp.name) / "equiv"
        tree.mkdir()
        _build_equivalence_tree(tree)
        walker = iter_files(tree, scan_workers=8)
        for _ in range(5):
            next(walker)
        walker.close()
        deadline = time.monotonic() + 2.0
        alive: list[str] = []
        while time.monotonic() < deadline:
            alive = [t.name for t in threading.enumerate() if t.name.startswith("scan-")]
            if not alive:
                break
            time.sleep(0.05)
        self.assertEqual(alive, [])

    def test_entry_path_equals_root_joined_relative(self) -> None:
        base = Path(self._tmp.name) / "paths"
        (base / "sub").mkdir(parents=True)
        (base / "sub" / "f.txt").write_text("x", encoding="utf-8")
        roots = {
            "str": str(base),
            "Path": base,
            "trailing_sep": str(base) + os.sep,
            "forward_slashes": str(base).replace("\\", "/"),
        }
        for label, root in roots.items():
            for workers in (1, 4):
                with self.subTest(root=label, workers=workers):
                    entries = [
                        e for e in iter_files(Path(root), scan_workers=workers)
                        if e.path.name == "f.txt"
                    ]
                    self.assertEqual(len(entries), 1)
                    expected = Path(root) / "sub" / "f.txt"
                    self.assertEqual(str(entries[0].path), str(expected))
                    self.assertEqual(entries[0].path, expected)

    def test_entry_path_for_relative_dot_root(self) -> None:
        base = Path(self._tmp.name) / "paths"
        (base / "sub").mkdir(parents=True)
        (base / "sub" / "f.txt").write_text("x", encoding="utf-8")
        previous = os.getcwd()
        os.chdir(base)
        try:
            for root in (".", Path(".")):
                for workers in (1, 4):
                    with self.subTest(root=str(root), workers=workers):
                        entries = [
                            e for e in iter_files(Path(root), scan_workers=workers)
                            if e.path.name == "f.txt"
                        ]
                        self.assertEqual(len(entries), 1)
                        expected = Path(root) / "sub" / "f.txt"
                        self.assertEqual(str(entries[0].path), str(expected))
                        self.assertEqual(entries[0].path, expected)
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
