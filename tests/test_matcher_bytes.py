"""Content matchers: text line splitting, single read per file, corrupt bytes."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _fixtures import make_docx, make_pdf, make_pptx, make_xlsx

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
        for matcher in matchers:
            for data in garbage:
                with self.subTest(matcher=type(matcher).__name__, data=data):
                    path.write_bytes(data)
                    self.assertEqual(matcher.search_all(FileEntry.from_path(path), [_QUERY]), [])


if __name__ == "__main__":
    unittest.main()
