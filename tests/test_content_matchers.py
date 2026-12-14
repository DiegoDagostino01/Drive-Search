"""Tests for content matchers: text, PDF, DOCX, XLSX, PPTX.

Each matcher is checked for (a) correct location reporting on a real sample file
and (b) graceful handling of a corrupt/locked file (logged + empty, never raises).
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from _fixtures import make_docx, make_pdf, make_pptx, make_text_tree, make_xlsx

from drive_search.matchers.docx import DocxMatcher
from drive_search.matchers.pdf import PdfMatcher
from drive_search.matchers.pptx import PptxMatcher
from drive_search.matchers.text import TextMatcher
from drive_search.matchers.xlsx import XlsxMatcher
from drive_search.models import FileEntry, parse_query

_entry = FileEntry.from_path


class _TempDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TextMatcherTests(_TempDirTest):
    def test_line_location(self) -> None:
        root = make_text_tree(self.dir)
        matches = TextMatcher().search_all(_entry(root / "notes.txt"), [parse_query("reprime")])
        self.assertTrue(matches)
        self.assertEqual(matches[0].match_type, "content")
        self.assertEqual(matches[0].location, "line 2")
        self.assertIn("reprime", matches[0].snippet)

    def test_case_insensitive_default(self) -> None:
        path = self.dir / "x.txt"
        path.write_text("REPRIME here\n", encoding="utf-8")
        self.assertTrue(TextMatcher().search_all(_entry(path), [parse_query("reprime")]))

    def test_case_sensitive_no_match(self) -> None:
        path = self.dir / "x.txt"
        path.write_text("REPRIME here\n", encoding="utf-8")
        self.assertEqual(
            TextMatcher().search_all(
                _entry(path), [parse_query("reprime", case_sensitive=True)]
            ),
            [],
        )


class PdfMatcherTests(_TempDirTest):
    def test_page_location(self) -> None:
        pdf = make_pdf(self.dir / "manual.pdf")
        matches = PdfMatcher().search_all(_entry(pdf), [parse_query("reprime")])
        self.assertTrue(matches)
        self.assertEqual(matches[0].location, "page 2")
        self.assertIn("reprime", matches[0].snippet.lower())

    def test_corrupt_pdf_is_skipped(self) -> None:
        bad = self.dir / "bad.pdf"
        bad.write_text("not a real pdf", encoding="utf-8")
        self.assertEqual(PdfMatcher().search_all(_entry(bad), [parse_query("reprime")]), [])


class DocxMatcherTests(_TempDirTest):
    def test_paragraph_location(self) -> None:
        docx_path = make_docx(self.dir / "guide.docx")
        matches = DocxMatcher().search_all(_entry(docx_path), [parse_query("reprime")])
        self.assertTrue(matches)
        self.assertTrue(matches[0].location.startswith("paragraph"))
        self.assertIn("reprime", matches[0].snippet)

    def test_table_row_context(self) -> None:
        import docx

        path = self.dir / "report.docx"
        document = docx.Document()
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Delivery Pressure"
        table.cell(0, 1).text = "62 psig"
        document.save(path)

        matches = DocxMatcher().search_all(
            _entry(path), [parse_query('"Delivery Pressure" 62')]
        )

        self.assertTrue(matches)
        self.assertTrue(any("table 1 row 1" == match.location for match in matches))

    def test_corrupt_docx_is_skipped(self) -> None:
        bad = self.dir / "bad.docx"
        bad.write_bytes(b"PK\x03\x04 not really a docx")
        self.assertEqual(DocxMatcher().search_all(_entry(bad), [parse_query("reprime")]), [])


class XlsxMatcherTests(_TempDirTest):
    def test_cell_location(self) -> None:
        xlsx_path = make_xlsx(self.dir / "book.xlsx")
        matches = XlsxMatcher().search_all(_entry(xlsx_path), [parse_query("reprime")])
        self.assertTrue(matches)
        self.assertEqual(matches[0].location, "sheet 'Data' cell B12")

    def test_row_context(self) -> None:
        from openpyxl import Workbook

        path = self.dir / "acceptance.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet["A12"] = "Delivery Pressure"
        sheet["B12"] = "62 psig"
        workbook.save(path)

        matches = XlsxMatcher().search_all(
            _entry(path), [parse_query('"Delivery Pressure" 62')]
        )

        self.assertTrue(matches)
        self.assertTrue(any("row 12" in match.location for match in matches))

    def test_label_value_context(self) -> None:
        from openpyxl import Workbook

        path = self.dir / "acceptance.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet["A12"] = "Delivery Pressure"
        sheet["B12"] = "62 psig"
        workbook.save(path)

        matches = XlsxMatcher().search_all(
            _entry(path), [parse_query('"Delivery Pressure" "62 psig"')]
        )

        self.assertTrue(matches)
        self.assertTrue(any("label/value" in match.location for match in matches))

    def test_corrupt_xlsx_is_skipped(self) -> None:
        bad = self.dir / "bad.xlsx"
        bad.write_bytes(b"PK\x03\x04 nope")
        self.assertEqual(XlsxMatcher().search_all(_entry(bad), [parse_query("reprime")]), [])


class PptxMatcherTests(_TempDirTest):
    def test_slide_location(self) -> None:
        pptx_path = make_pptx(self.dir / "deck.pptx")
        matches = PptxMatcher().search_all(_entry(pptx_path), [parse_query("reprime")])
        self.assertTrue(matches)
        self.assertEqual(matches[0].location, "slide 1")
        self.assertIn("reprime", matches[0].snippet)

    def test_table_row_context(self) -> None:
        from pptx import Presentation
        from pptx.util import Inches

        path = self.dir / "deck.pptx"
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        table = slide.shapes.add_table(
            1, 2, Inches(1), Inches(1), Inches(6), Inches(1)
        ).table
        table.cell(0, 0).text = "Delivery Pressure"
        table.cell(0, 1).text = "62 psig"
        presentation.save(path)

        matches = PptxMatcher().search_all(
            _entry(path), [parse_query('"Delivery Pressure" 62')]
        )

        self.assertTrue(matches)
        self.assertTrue(any("table row 1" in match.location for match in matches))

    def test_corrupt_pptx_is_skipped(self) -> None:
        bad = self.dir / "bad.pptx"
        bad.write_bytes(b"PK\x03\x04 nope")
        self.assertEqual(PptxMatcher().search_all(_entry(bad), [parse_query("reprime")]), [])


class SearchAllTests(_TempDirTest):
    def test_reads_once_and_tags_each_query(self) -> None:
        # notes.txt contains "reprime the pump"; one read serves both queries,
        # each match tagged with the query it satisfied.
        root = make_text_tree(self.dir)
        matches = TextMatcher().search_all(
            _entry(root / "notes.txt"),
            [parse_query("reprime"), parse_query("pump")],
        )
        self.assertEqual({m.query for m in matches}, {"reprime", "pump"})


if __name__ == "__main__":
    unittest.main()
