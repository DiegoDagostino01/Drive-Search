"""Parity tests: new calamine / zipfile+lxml parsers vs the previous library parsers.

The ``old_*`` functions below are verbatim copies of the matchers that used
openpyxl, python-docx and python-pptx before the migration. They are kept here
as references only; production code does not import them. Every fixture must
produce an identical ``(text, location)`` sequence from old and new parsers,
except for the documented XLSX numeric normalisation tested separately.
"""
from __future__ import annotations

import datetime as dt
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import docx
import openpyxl
from docx.oxml import OxmlElement
from pptx import Presentation
from pptx.util import Inches

from drive_search.config import LOGGER_NAME
from drive_search.matchers import _ooxml
from drive_search.matchers.docx import DocxMatcher
from drive_search.matchers.pptx import PptxMatcher
from drive_search.matchers.xlsx import XlsxMatcher, _chunks
from drive_search.models import FileEntry, parse_query


# --- Reference implementations (previous library-based matchers) -----------------

def old_xlsx(path: Path) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    workbook = openpyxl.load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            title = sheet.title
            for row_index, row in enumerate(sheet.iter_rows(), start=1):
                row_values: list[str] = []
                for cell in row:
                    value = cell.value
                    if value is None:
                        continue
                    text = str(value).strip()
                    if text:
                        row_values.append(text)
                        out.append((text, f"sheet '{title}' cell {cell.coordinate}"))
                if len(row_values) >= 2:
                    out.append((" | ".join(row_values), f"sheet '{title}' row {row_index}"))
                    label = row_values[0]
                    value = " | ".join(row_values[1:])
                    out.append((f"{label} = {value}", f"sheet '{title}' row {row_index} label/value"))
    finally:
        workbook.close()
    return out


def old_docx(path: Path) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    document = docx.Document(str(path))
    for index, paragraph in enumerate(document.paragraphs, start=1):
        if paragraph.text:
            out.append((paragraph.text, f"paragraph {index}"))
    for t_index, table in enumerate(document.tables, start=1):
        for r_index, row in enumerate(table.rows, start=1):
            row_values: list[str] = []
            for c_index, cell in enumerate(row.cells, start=1):
                text = cell.text.strip()
                if text:
                    row_values.append(text)
                    out.append((text, f"table {t_index} row {r_index} col {c_index}"))
            if len(row_values) >= 2:
                out.append((" | ".join(row_values), f"table {t_index} row {r_index}"))
    return out


def old_pptx(path: Path) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    presentation = Presentation(str(path))
    for index, slide in enumerate(presentation.slides, start=1):
        location = f"slide {index}"
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text:
                out.append((shape.text_frame.text, location))
            if shape.has_table:
                for row_index, row in enumerate(shape.table.rows, start=1):
                    row_values: list[str] = []
                    for cell in row.cells:
                        text = cell.text.strip()
                        if text:
                            row_values.append(text)
                            out.append((text, location))
                    if len(row_values) >= 2:
                        out.append((" | ".join(row_values), f"{location} table row {row_index}"))
    return out


# --- Fixture builders -------------------------------------------------------------

def build_xlsx(path: Path) -> Path:
    wb = openpyxl.Workbook()
    data = wb.active
    data.title = "Data"
    data.append(["Name", "Value", "Note"])
    data.append(["Pump", 42, "  padded  "])
    data.append(["Ratio", 0.5, None])
    data.append(["Count", 7, "x"])
    data["A5"] = "Pump"
    data["B5"] = True
    data["A6"] = dt.date(2024, 1, 5)
    data["B6"] = dt.datetime(2024, 1, 5, 13, 30)
    data["A7"] = dt.datetime(2024, 1, 5)  # midnight datetime
    data["B7"] = dt.time(9, 30)
    data["A7"].number_format = "yyyy-mm-dd"
    data["B7"].number_format = "h:mm"

    gaps = wb.create_sheet("Gaps")  # leading blank rows and columns
    gaps["C4"] = "far"
    gaps["E6"] = "corner"
    gaps["E6"].number_format = "0.00"
    gaps["D6"] = 3
    gaps["D6"].number_format = "0"

    wb.create_sheet("Empty")
    hidden = wb.create_sheet("Hidden")
    hidden["A1"] = "secret reprime"
    hidden.sheet_state = "hidden"

    wb.save(path)
    wb.close()
    return path


def build_docx(path: Path) -> Path:
    doc = docx.Document()
    doc.add_paragraph("first paragraph")
    doc.add_paragraph("")
    doc.add_paragraph("  spaced  ")
    table = doc.add_table(rows=4, cols=3)
    table.cell(0, 0).text = "A1"
    table.cell(0, 1).text = "B1"
    table.cell(0, 2).text = "C1"
    table.cell(1, 0).merge(table.cell(2, 0))  # vertical merge
    table.cell(1, 0).text = "merged"
    table.cell(1, 1).text = "b2"
    table.cell(2, 1).text = "b3"
    table.cell(3, 1).merge(table.cell(3, 2))  # horizontal span
    table.cell(3, 1).text = "span"
    doc.add_paragraph("after table")
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def build_pptx(path: Path) -> Path:
    prs = Presentation()
    blank = prs.slide_layouts[6]
    title_only = prs.slide_layouts[5]

    s1 = prs.slides.add_slide(title_only)
    s1.shapes.title.text = "Title text"
    box = s1.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    box.text_frame.text = "line one\nline two"
    table_shape = s1.shapes.add_table(2, 3, Inches(1), Inches(3), Inches(6), Inches(1))
    t = table_shape.table
    t.cell(0, 0).text = "k1"
    t.cell(0, 1).text = "v1"
    t.cell(1, 0).text = ""
    t.cell(1, 1).text = "only"

    s2 = prs.slides.add_slide(blank)
    group = s2.shapes.add_group_shape()
    group.shapes.add_textbox(Inches(1), Inches(1), Inches(1), Inches(1)).text_frame.text = "inside group"
    s2.shapes.add_textbox(Inches(1), Inches(2), Inches(1), Inches(1)).text_frame.text = "top level"

    s3 = prs.slides.add_slide(blank)
    table2 = s3.shapes.add_table(1, 2, Inches(1), Inches(1), Inches(4), Inches(1)).table
    table2.cell(0, 0).text = "  a  "
    table2.cell(0, 1).text = "b"

    prs.save(path)
    return path


# --- Tests ------------------------------------------------------------------------

def _new_segments(matcher, path: Path) -> list[tuple[str, str]]:
    return list(matcher._iter_segments(path, path.read_bytes()))


class ParserParityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_xlsx_parity(self) -> None:
        path = build_xlsx(self.dir / "book.xlsx")
        old = old_xlsx(path)
        new = _new_segments(XlsxMatcher(), path)
        self.assertGreater(len(old), 0)
        self.assertEqual(new, old)

    def test_xlsx_integral_float_is_normalised_to_match_openpyxl_int(self) -> None:
        # Excel stores 42 as a number; calamine returns float 42.0, openpyxl returns int 42.
        # The new matcher normalises to "42" so output matches the old matcher.
        path = build_xlsx(self.dir / "int.xlsx")
        new_texts = [text for text, _ in _new_segments(XlsxMatcher(), path)]
        self.assertIn("42", new_texts)
        self.assertNotIn("42.0", new_texts)

    def test_docx_parity(self) -> None:
        path = build_docx(self.dir / "doc.docx")
        old = old_docx(path)
        new = _new_segments(DocxMatcher(), path)
        self.assertGreater(len(old), 0)
        self.assertEqual(new, old)

    def test_pptx_parity(self) -> None:
        path = build_pptx(self.dir / "deck.pptx")
        old = old_pptx(path)
        new = _new_segments(PptxMatcher(), path)
        self.assertGreater(len(old), 0)
        self.assertEqual(new, old)


class OoxmlSizeCapTest(unittest.TestCase):
    """The decompressed-size cap must return [] from search_all, not raise."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _search(self, matcher, path: Path) -> list:
        entry = FileEntry.from_path(path)
        return matcher.search_all(entry, [parse_query("first")])

    def test_docx_part_over_cap_returns_empty(self) -> None:
        path = build_docx(self.dir / "big.docx")
        self.assertTrue(self._search(DocxMatcher(), path))  # sanity: matches without cap
        with mock.patch.object(_ooxml, "MAX_PART_BYTES", 16):
            self.assertEqual(self._search(DocxMatcher(), path), [])

    def test_pptx_part_over_cap_returns_empty(self) -> None:
        path = build_pptx(self.dir / "big.pptx")
        with mock.patch.object(_ooxml, "MAX_PART_BYTES", 16):
            self.assertEqual(self._search(PptxMatcher(), path), [])

    def test_pptx_many_parts_over_package_total_returns_empty(self) -> None:
        # Each slide is well under the per-part cap; only the running package total is exceeded.
        # The needle sits on the last slide, which the budget never reaches.
        path = build_padded_deck(self.dir / "many.pptx", slides=20, pad=4096)
        query = [parse_query("needle")]
        self.assertTrue(PptxMatcher().search_all(FileEntry.from_path(path), query))
        with mock.patch.object(_ooxml, "MAX_PACKAGE_BYTES", 16 * 1024):
            with self.assertLogs(LOGGER_NAME, level="WARNING"):
                self.assertEqual(PptxMatcher().search_all(FileEntry.from_path(path), query), [])


def build_padded_deck(path: Path, slides: int, pad: int) -> Path:
    """Deck of ``slides`` slides, each padded with an XML comment of ``pad`` bytes; last holds 'needle'."""
    prs = Presentation()
    for i in range(slides):
        text = "needle" if i == slides - 1 else f"filler {i}"
        box = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(Inches(1), Inches(1), Inches(1), Inches(1))
        box.text_frame.text = text
    prs.save(path)
    replacements: dict[str, bytes] = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.startswith("ppt/slides/slide") and name.endswith(".xml"):
                raw = z.read(name)
                replacements[name] = raw.replace(b"?>", b"?><!--" + b"a" * pad + b"-->", 1)
    return _rewrite(path, path.with_name("padded.pptx"), replacements)


# --- Hardening and error-cell fixtures ---------------------------------------------

_XLSX_PARTS = {
    "[Content_Types].xml": (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    ),
    "_rels/.rels": (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    ),
    "xl/workbook.xml": (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>'
    ),
    "xl/_rels/workbook.xml.rels": (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    ),
}

ERROR_SHEET = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    '<row r="1"><c r="A1" t="inlineStr"><is><t>Name</t></is></c>'
    '<c r="B1" t="e"><v>#N/A</v></c><c r="C1" t="e"><v>#DIV/0!</v></c></row>'
    '<row r="2"><c r="A2" t="inlineStr"><is><t>Ratio</t></is></c><c r="B2"><v>62</v></c></row>'
    '<row r="3"><c r="A3" t="inlineStr"><is><t>Text</t></is></c>'
    '<c r="B3" t="inlineStr"><is><t>62.0</t></is></c><c r="C3"><v>1e20</v></c></row>'
    '</sheetData></worksheet>'
)

_W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def build_xlsx_raw(path: Path, sheet_xml: str | bytes) -> Path:
    """Minimal one-sheet workbook with hand-written sheet XML (sheet written last)."""
    data = sheet_xml.encode() if isinstance(sheet_xml, str) else sheet_xml
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in _XLSX_PARTS.items():
            z.writestr(name, text)
        z.writestr("xl/worksheets/sheet1.xml", data)
    return path


NO_REF_SHEET = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    '<row r="1"><c t="inlineStr"><is><t>Name</t></is></c><c t="e"><v>#N/A</v></c></row>'
    '<row><c><v>5</v></c><c t="e"><v>#DIV/0!</v></c></row>'
    '</sheetData></worksheet>'
)

ALPHA_SHEET = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    '<row r="4"><c r="C4" t="e"><v>#REF!</v></c><c r="D4" t="inlineStr"><is><t>after</t></is></c></row>'
    '</sheetData></worksheet>'
)

_SHEET2_OVERRIDE = (
    '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
)


def build_xlsx_two_sheets(path: Path) -> Path:
    """Sheet order Alpha, Beta; rels listed in reverse, so ids must resolve by Id not position."""
    parts = dict(_XLSX_PARTS)
    parts["[Content_Types].xml"] = _XLSX_PARTS["[Content_Types].xml"].replace("</Types>", _SHEET2_OVERRIDE + "</Types>")
    parts["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Alpha" sheetId="1" r:id="rId2"/>'
        '<sheet name="Beta" sheetId="2" r:id="rId1"/></sheets></workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
        z.writestr("xl/worksheets/sheet1.xml", ERROR_SHEET)  # Beta
        z.writestr("xl/worksheets/sheet2.xml", ALPHA_SHEET)  # Alpha
    return path


def _rewrite(src: Path, dst: Path, replacements: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            payload = replacements.get(info.filename)
            zout.writestr(info.filename, payload if payload is not None else zin.read(info))
    return dst


def _docx_with_body(directory: Path, name: str, doctype: str, body: str) -> Path:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + doctype
        + f'<w:document {_W_NS}><w:body>{body}</w:body></w:document>'
    ).encode()
    return _rewrite(build_docx(directory / "base.docx"), directory / name, {"word/document.xml": xml})


def _segments_or_empty(matcher, path: Path) -> list[tuple[str, str]]:
    try:
        return _new_segments(matcher, path)
    except Exception:
        return []


def _search_all(matcher, path: Path) -> list:
    return matcher.search_all(FileEntry.from_path(path), [parse_query("first")])


class XlsxHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_error_cells_are_recovered_and_match_openpyxl(self) -> None:
        path = build_xlsx_raw(self.dir / "errors.xlsx", ERROR_SHEET)
        new = _new_segments(XlsxMatcher(), path)
        self.assertIn(("#N/A", "sheet 'Data' cell B1"), new)
        self.assertIn(("#DIV/0!", "sheet 'Data' cell C1"), new)
        self.assertEqual(new, old_xlsx(path))

    def test_text_62_0_is_kept_and_large_floats_are_not_rewritten(self) -> None:
        path = build_xlsx_raw(self.dir / "text.xlsx", ERROR_SHEET)
        by_location = {loc: text for text, loc in _new_segments(XlsxMatcher(), path)}
        self.assertEqual(by_location["sheet 'Data' cell B3"], "62.0")
        self.assertEqual(by_location["sheet 'Data' cell B2"], "62")
        self.assertEqual(by_location["sheet 'Data' cell C3"], "1e+20")

    def test_high_ratio_bomb_is_rejected(self) -> None:
        bomb = b'<?xml version="1.0"?><!--' + b"a" * (16 << 20) + b'--><worksheet/>'
        path = build_xlsx_raw(self.dir / "bomb.xlsx", bomb)
        with self.assertRaises(ValueError):
            _new_segments(XlsxMatcher(), path)
        self.assertEqual(_search_all(XlsxMatcher(), path), [])

    def test_lying_header_is_bounded_by_counted_bytes(self) -> None:
        payload = b'<?xml version="1.0"?><!--' + b"a" * (4 << 20) + b'--><worksheet/>'
        path = build_xlsx_raw(self.dir / "lie.xlsx", payload)
        data = bytearray(path.read_bytes())
        central = data.rfind(b"PK\x01\x02")  # last central-directory record = sheet1
        struct.pack_into("<I", data, central + 24, 1000)  # declared file_size
        path.write_bytes(bytes(data))
        with mock.patch.object(_ooxml, "MAX_PART_BYTES", 1 << 20):
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                _new_segments(XlsxMatcher(), path)
            self.assertEqual(_search_all(XlsxMatcher(), path), [])

    def test_corrupt_xlsx_returns_empty_through_search_all(self) -> None:
        path = self.dir / "corrupt.xlsx"
        path.write_bytes(b"PK not really a zip")
        self.assertEqual(_search_all(XlsxMatcher(), path), [])

    def test_two_sheets_reversed_rels_and_offset_error_match_openpyxl(self) -> None:
        path = build_xlsx_two_sheets(self.dir / "two.xlsx")
        new = _new_segments(XlsxMatcher(), path)
        self.assertIn(("#REF!", "sheet 'Alpha' cell C4"), new)
        self.assertIn(("#N/A", "sheet 'Beta' cell B1"), new)
        self.assertEqual(new, old_xlsx(path))

    def test_cells_and_rows_without_r_keep_running_position(self) -> None:
        path = build_xlsx_raw(self.dir / "noref.xlsx", NO_REF_SHEET)
        new = _new_segments(XlsxMatcher(), path)
        self.assertIn(("#N/A", "sheet 'Data' cell B1"), new)
        self.assertIn(("#DIV/0!", "sheet 'Data' cell B2"), new)

    def test_counted_budget_stops_honest_oversize_member(self) -> None:
        payload = b'<?xml version="1.0"?><!--' + b"a" * (2 << 20) + b'--><worksheet/>'
        path = build_xlsx_raw(self.dir / "honest.xlsx", payload)
        with mock.patch.object(_ooxml, "MAX_PART_BYTES", 1 << 20):
            with zipfile.ZipFile(path) as package:
                info = package.getinfo("xl/worksheets/sheet1.xml")
                with self.assertRaisesRegex(ValueError, "exceeds the decompressed size cap"):
                    list(_chunks(package, info, [0]))


class DocxHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_external_entity_is_not_expanded(self) -> None:
        secret = self.dir / "secret.txt"
        secret.write_text("TOPSECRET-XXE", encoding="utf-8")
        doctype = f'<!DOCTYPE w:document [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>'
        path = _docx_with_body(self.dir, "xxe.docx", doctype,
                               "<w:p><w:r><w:t>before &xxe; after</w:t></w:r></w:p>")
        texts = [text for text, _ in _segments_or_empty(DocxMatcher(), path)]
        self.assertFalse(any("TOPSECRET" in text for text in texts))

    def test_billion_laughs_is_not_expanded(self) -> None:
        entities = ['<!ENTITY lol0 "lol">']
        for i in range(1, 10):
            entities.append(f'<!ENTITY lol{i} "' + f"&lol{i - 1};" * 10 + '">')
        doctype = "<!DOCTYPE w:document [" + "".join(entities) + "]>"
        path = _docx_with_body(self.dir, "laughs.docx", doctype,
                               "<w:p><w:r><w:t>&lol9;</w:t></w:r></w:p>")
        segments = _segments_or_empty(DocxMatcher(), path)
        self.assertLess(sum(len(text) for text, _ in segments), 10_000)

    def test_orphan_vmerge_continuation_reads_as_empty(self) -> None:
        doc = docx.Document()
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 1).text = "B1"
        table.cell(1, 0).text = "A2"
        table.cell(1, 1).text = "B2"
        # Mark the first-row, first-column cell as a vMerge continuation with nothing above it.
        table._tbl.tr_lst[0].tc_lst[0].get_or_add_tcPr().append(OxmlElement("w:vMerge"))
        path = self.dir / "orphan.docx"
        doc.save(path)
        new = _new_segments(DocxMatcher(), path)
        self.assertIn(("B1", "table 1 row 1 col 2"), new)
        self.assertIn(("A2 | B2", "table 1 row 2"), new)

    def test_rich_run_content_matches_old_reference(self) -> None:
        body = (
            '<w:p><w:r><w:t>one</w:t><w:tab/><w:t>two</w:t><w:br/><w:t>three</w:t><w:cr/><w:t>four</w:t></w:r></w:p>'
            '<w:p><w:hyperlink w:anchor="bm"><w:r><w:t>linked</w:t></w:r></w:hyperlink></w:p>'
            '<w:p><w:ins w:id="1" w:author="a"><w:r><w:t>inserted</w:t></w:r></w:ins>'
            '<w:del w:id="2" w:author="a"><w:r><w:delText>gone</w:delText></w:r></w:del></w:p>'
            '<w:sdt><w:sdtContent><w:p><w:r><w:t>in sdt</w:t></w:r></w:p></w:sdtContent></w:sdt>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>T1</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>T2</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        )
        path = _docx_with_body(self.dir, "rich.docx", "", body)
        self.assertEqual(_new_segments(DocxMatcher(), path), old_docx(path))


class PptxHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_external_relationship_slide_is_skipped(self) -> None:
        original = build_pptx(self.dir / "deck.pptx")
        expected = old_pptx(original)
        with zipfile.ZipFile(original) as zin:
            rels = zin.read("ppt/_rels/presentation.xml.rels").decode("utf-8")
            pres = zin.read("ppt/presentation.xml").decode("utf-8")
        rels = rels.replace(
            "</Relationships>",
            '<Relationship Id="rIdExt" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            'Target="https://example.com/evil.pptx" TargetMode="External"/></Relationships>',
        )
        pres = pres.replace("</p:sldIdLst>", '<p:sldId id="999" r:id="rIdExt"/></p:sldIdLst>')
        patched = _rewrite(original, self.dir / "external.pptx", {
            "ppt/_rels/presentation.xml.rels": rels.encode("utf-8"),
            "ppt/presentation.xml": pres.encode("utf-8"),
        })
        self.assertEqual(_new_segments(PptxMatcher(), patched), expected)


if __name__ == "__main__":
    unittest.main()
