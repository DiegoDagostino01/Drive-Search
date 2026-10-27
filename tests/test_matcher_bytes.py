"""Content matchers parse from in-memory bytes and read each file exactly once."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _fixtures import make_docx, make_pdf, make_pptx, make_xlsx

from drive_search.matchers import doc as doc_module
from drive_search.matchers import ppt as ppt_module
from drive_search.matchers import xls as xls_module
from drive_search.matchers.doc import DocMatcher
from drive_search.matchers.docx import DocxMatcher
from drive_search.matchers.pdf import PdfMatcher
from drive_search.matchers.ppt import PptMatcher
from drive_search.matchers.pptx import PptxMatcher
from drive_search.matchers.text import TextMatcher
from drive_search.matchers.xls import XlsMatcher
from drive_search.matchers.xlsx import XlsxMatcher
from drive_search.models import FileEntry, parse_query
from drive_search.paths import extended_path

_REAL_OPEN = open
_QUERY = parse_query("reprime")

# Line-splitting edge cases: universal newlines (\r, \r\n) end lines, but
# str.splitlines()-only separators (\v, \f, \x1c, \x85, \u2028) must not.
_TEXT_CASES = [
    b"",
    b"reprime\n",
    b"a\r\nreprime\r\nc",
    b"a\rreprime\rc\r",
    b"x\r\r\nreprime\n\n",
    b"\xef\xbb\xbfreprime\n",
    b"bad \xff byte reprime\n",
    b"a\x0bb\x0cc\x1cd reprime\n",
    b"\xc2\x85 reprime\xe2\x80\xa8x\n",
]


def _open_text_segments(path: Path) -> list[tuple[str, str]]:
    """Reference: the pre-change streaming implementation (``open`` in text mode)."""
    with _REAL_OPEN(extended_path(path), "r", encoding="utf-8", errors="replace") as handle:
        return [(line.rstrip("\n"), f"line {n}") for n, line in enumerate(handle, start=1)]


class _TempDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TextLineSplitTests(_TempDirTest):
    def test_segments_match_open_text_mode(self) -> None:
        for index, data in enumerate(_TEXT_CASES):
            with self.subTest(case=index, data=data):
                path = self.dir / f"case{index}.txt"
                path.write_bytes(data)
                self.assertEqual(
                    list(TextMatcher()._iter_segments(path, data)),
                    _open_text_segments(path),
                )

    def test_bom_crlf_lone_cr_and_invalid_utf8_match_open_text_mode(self) -> None:
        data = b"\xef\xbb\xbfone\r\ntwo\rthree \xff\xfe reprime\r\rfive\n\xe2\x82"
        path = self.dir / "mixed.txt"
        path.write_bytes(data)
        segments = list(TextMatcher()._iter_segments(path, data))
        self.assertEqual(segments, _open_text_segments(path))
        self.assertEqual(segments[0], ("\ufeffone", "line 1"))
        self.assertEqual(len(segments), 6)


class BytesParityTests(_TempDirTest):
    def _assert_same_matches(self, matcher, path: Path) -> None:
        entry = FileEntry.from_path(path)
        from_disk = matcher.search_all(entry, [_QUERY])
        self.assertTrue(from_disk, "fixture should produce at least one match")
        self.assertEqual(
            matcher.search_all(entry, [_QUERY], data=path.read_bytes()), from_disk
        )

    def test_text(self) -> None:
        path = self.dir / "notes.txt"
        path.write_bytes(b"first\r\nplease reprime the pump\r\nlast\n")
        self._assert_same_matches(TextMatcher(), path)

    def test_pdf(self) -> None:
        self._assert_same_matches(PdfMatcher(), make_pdf(self.dir / "manual.pdf"))

    def test_docx(self) -> None:
        self._assert_same_matches(DocxMatcher(), make_docx(self.dir / "guide.docx"))

    def test_xlsx(self) -> None:
        self._assert_same_matches(XlsxMatcher(), make_xlsx(self.dir / "book.xlsx"))

    def test_pptx(self) -> None:
        self._assert_same_matches(PptxMatcher(), make_pptx(self.dir / "deck.pptx"))

    def test_data_argument_replaces_disk_contents(self) -> None:
        path = self.dir / "stale.txt"
        path.write_bytes(b"nothing here\n")
        entry = FileEntry.from_path(path)
        matches = TextMatcher().search_all(entry, [_QUERY], data=b"reprime from memory\n")
        self.assertEqual([m.location for m in matches], ["line 1"])


class LegacyBytesTests(_TempDirTest):
    def test_xls_passes_bytes_to_xlrd(self) -> None:
        path = self.dir / "book.xls"
        path.write_bytes(b"ignored on disk")
        book = mock.Mock()
        book.sheets.return_value = []
        with mock.patch.object(xls_module.xlrd, "open_workbook", return_value=book) as opener:
            XlsMatcher().search_all(FileEntry.from_path(path), [_QUERY], data=b"PAYLOAD")
        self.assertEqual(opener.call_args.kwargs["file_contents"], b"PAYLOAD")

    def test_doc_parses_given_bytes(self) -> None:
        path = self.dir / "a.doc"
        path.write_bytes(b"ignored on disk")
        with mock.patch.object(doc_module, "ole_stream_text", return_value="reprime here") as ole:
            matches = DocMatcher().search_all(FileEntry.from_path(path), [_QUERY], data=b"PAYLOAD")
        ole.assert_called_once_with(b"PAYLOAD", "WordDocument")
        self.assertEqual(matches[0].location, "document body")

    def test_ppt_parses_given_bytes(self) -> None:
        path = self.dir / "a.ppt"
        path.write_bytes(b"ignored on disk")
        with mock.patch.object(ppt_module, "ole_stream_text", return_value="reprime here") as ole:
            matches = PptMatcher().search_all(FileEntry.from_path(path), [_QUERY], data=b"PAYLOAD")
        ole.assert_called_once_with(b"PAYLOAD", "PowerPoint Document")
        self.assertEqual(matches[0].location, "slide text")


class SingleReadTests(_TempDirTest):
    def test_search_all_opens_file_once(self) -> None:
        cases = [
            (TextMatcher(), "notes.txt", b"please reprime\n"),
            (PdfMatcher(), "manual.pdf", None),
            (DocxMatcher(), "guide.docx", None),
            (XlsxMatcher(), "book.xlsx", None),
            (PptxMatcher(), "deck.pptx", None),
        ]
        makers = {
            "manual.pdf": make_pdf,
            "guide.docx": make_docx,
            "book.xlsx": make_xlsx,
            "deck.pptx": make_pptx,
        }
        for matcher, name, text in cases:
            with self.subTest(matcher=type(matcher).__name__):
                path = self.dir / name
                if text is not None:
                    path.write_bytes(text)
                else:
                    makers[name](path)
                entry = FileEntry.from_path(path)
                with mock.patch("builtins.open", side_effect=_REAL_OPEN) as spy:
                    matcher.search_all(entry, [_QUERY])
                self.assertEqual(spy.call_count, 1)
                self.assertEqual(spy.call_args.args[0], extended_path(path))


class CorruptBytesTests(_TempDirTest):
    def test_corrupt_bytes_return_empty(self) -> None:
        garbage = (b"not a real document", b"PK\x03\x04 nope")
        matchers = [
            PdfMatcher(),
            DocxMatcher(),
            XlsxMatcher(),
            PptxMatcher(),
            XlsMatcher(),
            DocMatcher(),
            PptMatcher(),
        ]
        path = self.dir / "bad.bin"
        path.write_bytes(b"x")
        entry = FileEntry.from_path(path)
        for matcher in matchers:
            for data in garbage:
                with self.subTest(matcher=type(matcher).__name__, data=data):
                    self.assertEqual(matcher.search_all(entry, [_QUERY], data=data), [])


if __name__ == "__main__":
    unittest.main()
