"""Tests for exporters: CSV/Excel structure and formula-injection hardening."""
from __future__ import annotations

import csv
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path

from openpyxl import load_workbook

from drive_search.exporter import print_console, to_csv, to_excel
from drive_search.models import Match


def _results() -> list[Match]:
    return [
        Match(
            path=Path(r"C:\docs\reprime.txt"),
            match_type="filename",
            score=100.0,
            snippet="reprime.txt",
            location="filename",
            modified=datetime(2024, 1, 1, 12, 0),
            size_bytes=2048,
        )
    ]


def _injection_result() -> list[Match]:
    # A snippet drawn from a malicious file that begins with a formula trigger.
    return [
        Match(
            path=Path(r"C:\docs\evil.csv"),
            match_type="content",
            score=10.0,
            snippet="=cmd|' /c calc'!A1",
            location="line 1",
            modified=datetime(2024, 1, 1, 12, 0),
            size_bytes=100,
        )
    ]


class CsvExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_headers_and_values(self) -> None:
        out = self.dir / "r.csv"
        to_csv(_results(), out)
        with out.open(encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(
            rows[0],
            [
                "Rank",
                "Filename",
                "Path",
                "Match Type",
                "Score",
                "Snippet",
                "Location",
                "Modified",
                "Size (KB)",
                "Query",
                "Evidence",
            ],
        )
        self.assertEqual(rows[1][1], "reprime.txt")
        self.assertEqual(rows[1][8], "2.0")  # 2048 bytes -> 2.0 KB

    def test_formula_injection_neutralised(self) -> None:
        out = self.dir / "evil.csv"
        to_csv(_injection_result(), out)
        with out.open(encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertTrue(rows[1][5].startswith("'="))  # Snippet column


class ExcelExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_structure(self) -> None:
        out = self.dir / "r.xlsx"
        to_excel(_results(), out)
        worksheet = load_workbook(out).active
        self.assertEqual(worksheet["A1"].value, "Rank")
        self.assertEqual(worksheet.freeze_panes, "A2")
        self.assertIsNotNone(worksheet.auto_filter.ref)
        self.assertIsNotNone(worksheet.cell(row=2, column=3).hyperlink)  # Path

    def test_formula_injection_neutralised(self) -> None:
        out = self.dir / "evil.xlsx"
        to_excel(_injection_result(), out)
        worksheet = load_workbook(out).active
        self.assertTrue(str(worksheet.cell(row=2, column=6).value).startswith("'="))


class ConsoleTests(unittest.TestCase):
    def test_prints_filename(self) -> None:
        buffer = StringIO()
        with redirect_stdout(buffer):
            print_console(_results())
        self.assertIn("reprime.txt", buffer.getvalue())

    def test_empty_results_message(self) -> None:
        buffer = StringIO()
        with redirect_stdout(buffer):
            print_console([])
        self.assertIn("No matches", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
