"""Tests for OS path helpers (Windows long-path support)."""
from __future__ import annotations

import os
import unittest

from drive_search.paths import extended_path


class ExtendedPathTests(unittest.TestCase):
    def test_already_prefixed_is_unchanged(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only behaviour")
        already = r"\\?\C:\some\file.txt"
        self.assertEqual(extended_path(already), already)

    def test_drive_path_gets_prefix(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only behaviour")
        self.assertEqual(extended_path(r"C:\a\b.txt"), r"\\?\C:\a\b.txt")

    def test_unc_path_gets_unc_prefix(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only behaviour")
        self.assertEqual(
            extended_path(r"\\server\share\f.txt"), r"\\?\UNC\server\share\f.txt"
        )

    def test_non_windows_is_identity(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX-only behaviour")
        self.assertEqual(extended_path("/a/b"), "/a/b")


if __name__ == "__main__":
    unittest.main()
