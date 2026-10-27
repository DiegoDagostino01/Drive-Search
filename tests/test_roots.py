"""Overlapping roots are scanned once (T1.4)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from drive_search import main
from drive_search.main import run_search
from drive_search.models import parse_query


class RootDedupeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.sub = self.base / "sub"
        self.sub.mkdir()
        self.target = self.sub / "notes.txt"
        self.target.write_text("reprime here", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_nested_root_is_read_once(self) -> None:
        reads: list[Path] = []
        original = main._content_match

        def counting(entry, queries):  # type: ignore[no-untyped-def]
            reads.append(entry.path)
            return original(entry, queries)

        with mock.patch.object(main, "_content_match", counting):
            results = run_search(
                parse_query("reprime"),
                roots=[self.base, self.sub],
                content=True,
                show_progress=False,
            )
        self.assertEqual(reads.count(self.target), 1)
        self.assertEqual([m.path for m in results].count(self.target), 1)

    def test_dedupe_drops_nested_and_repeated_roots(self) -> None:
        other = self.base / "other"
        self.assertEqual(
            main._dedupe_roots([other, self.sub, other, self.base]), [self.base]
        )
        self.assertEqual(main._dedupe_roots([self.sub, other]), [self.sub, other])

    def test_dedupe_is_component_wise_not_string_prefix(self) -> None:
        foo = self.base / "foo"
        foobar = self.base / "foobar"
        self.assertEqual(main._dedupe_roots([foo, foobar]), [foo, foobar])
        self.assertEqual(main._dedupe_roots([foobar, foo]), [foobar, foo])

    def test_dedupe_ignores_trailing_separator(self) -> None:
        self.assertEqual(
            main._dedupe_roots([Path(f"{self.sub}{os.sep}"), self.sub]), [self.sub]
        )


@unittest.skipUnless(os.name == "nt", "drive letters and UNC paths are Windows-only")
class WindowsDedupeTests(unittest.TestCase):
    def test_unc_share_swallows_its_subfolder(self) -> None:
        share = Path(r"\\server\share")
        self.assertEqual(
            main._dedupe_roots([Path(r"\\server\share\sub"), share]), [share]
        )

    def test_drive_root_swallows_folder_on_it(self) -> None:
        drive = Path("C:\\")
        self.assertEqual(main._dedupe_roots([Path("C:\\x"), drive]), [drive])

    def test_drive_folder_does_not_swallow_sibling_prefix(self) -> None:
        self.assertEqual(
            main._dedupe_roots([Path("C:\\foo"), Path("C:\\foobar")]),
            [Path("C:\\foo"), Path("C:\\foobar")],
        )

    def test_case_only_difference_is_one_root(self) -> None:
        self.assertEqual(
            main._dedupe_roots([Path("C:\\Data"), Path("c:\\data")]), [Path("C:\\Data")]
        )


if __name__ == "__main__":
    unittest.main()
