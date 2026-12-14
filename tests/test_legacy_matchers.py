"""Tests for the legacy Office matchers (.doc / .xls / .ppt).

Real legacy binaries are hard to generate in-process, so these tests cover the
risky parts directly: the OLE text-scraping heuristic, the xls cell iteration
(via a fake workbook), the registry wiring, and graceful handling of corrupt or
mis-named files (logged + empty, never raises) — mirroring the modern matchers.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import drive_search.matchers.xls as xls_module
from drive_search.matchers import matcher_for
from drive_search.matchers._ole import extract_ole_text
from drive_search.matchers.doc import DocMatcher
from drive_search.matchers.ppt import PptMatcher
from drive_search.matchers.xls import XlsMatcher
from drive_search.models import FileEntry, parse_query

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class ExtractOleTextTests(unittest.TestCase):
    def test_finds_ascii_and_utf16_runs(self) -> None:
        raw = (
            b"\x00\x01\x02\x03"
            + "Reprime sequence".encode("utf-16-le")
            + b"\xff\x00\xfe"
            + b"shut off valve"
            + b"\x00\x04"
        )
        text = extract_ole_text(raw)
        self.assertIn("Reprime sequence", text)
        self.assertIn("shut off valve", text)

    def test_drops_short_binary_noise(self) -> None:
        # No run of >= 4 printable characters -> nothing extracted.
        self.assertEqual(extract_ole_text(b"\x00\x01ab\x02\x03\xff"), "")


class XlsMatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cell_location_from_fake_workbook(self) -> None:
        class FakeSheet:
            name = "Data"
            nrows = 12
            ncols = 2

            def cell_value(self, row: int, col: int) -> str:
                return "reprime" if (row, col) == (11, 1) else ""

        class FakeBook:
            def sheets(self):
                return [FakeSheet()]

            def release_resources(self) -> None:
                pass

        path = self.dir / "book.xls"
        path.write_bytes(b"dummy")
        with patch.object(xls_module.xlrd, "open_workbook", return_value=FakeBook()):
            matches = XlsMatcher().search_all(
                FileEntry.from_path(path), [parse_query("reprime")]
            )
        self.assertTrue(matches)
        self.assertEqual(matches[0].match_type, "content")
        self.assertEqual(matches[0].location, "sheet 'Data' cell B12")

    def test_row_context_from_fake_workbook(self) -> None:
        class FakeSheet:
            name = "Data"
            nrows = 12
            ncols = 2

            def cell_value(self, row: int, col: int) -> str:
                values = {
                    (11, 0): "Delivery Pressure",
                    (11, 1): "62 psig",
                }
                return values.get((row, col), "")

        class FakeBook:
            def sheets(self):
                return [FakeSheet()]

            def release_resources(self) -> None:
                pass

        path = self.dir / "book.xls"
        path.write_bytes(b"dummy")
        with patch.object(xls_module.xlrd, "open_workbook", return_value=FakeBook()):
            matches = XlsMatcher().search_all(
                FileEntry.from_path(path), [parse_query('"Delivery Pressure" 62')]
            )

        self.assertTrue(matches)
        self.assertTrue(any("row 12" in match.location for match in matches))

    def test_corrupt_xls_is_skipped(self) -> None:
        bad = self.dir / "bad.xls"
        bad.write_bytes(b"not really an xls")
        self.assertEqual(
            XlsMatcher().search_all(FileEntry.from_path(bad), [parse_query("reprime")]), []
        )


class LegacyOleMatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_non_ole_doc_is_skipped(self) -> None:
        bad = self.dir / "bad.doc"
        bad.write_bytes(b"not really a doc")
        self.assertEqual(
            DocMatcher().search_all(FileEntry.from_path(bad), [parse_query("reprime")]), []
        )

    def test_non_ole_ppt_is_skipped(self) -> None:
        bad = self.dir / "bad.ppt"
        bad.write_bytes(b"not really a ppt")
        self.assertEqual(
            PptMatcher().search_all(FileEntry.from_path(bad), [parse_query("reprime")]), []
        )

    def test_ole_without_expected_stream_is_skipped(self) -> None:
        # Looks like an OLE file (magic) but has no WordDocument stream.
        bad = self.dir / "weird.doc"
        bad.write_bytes(_OLE_MAGIC + b"\x00" * 64)
        self.assertEqual(
            DocMatcher().search_all(FileEntry.from_path(bad), [parse_query("reprime")]), []
        )


class RegistryTests(unittest.TestCase):
    def test_matcher_for_legacy_formats(self) -> None:
        self.assertIsInstance(matcher_for(Path("a.doc")), DocMatcher)
        self.assertIsInstance(matcher_for(Path("a.xls")), XlsMatcher)
        self.assertIsInstance(matcher_for(Path("a.ppt")), PptMatcher)


if __name__ == "__main__":
    unittest.main()
