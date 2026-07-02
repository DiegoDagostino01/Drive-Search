"""Legacy ``.xls`` matcher using xlrd: one segment per non-empty cell."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import xlrd

from ..config import XLS_EXTENSIONS
from ..paths import extended_path
from .base import ContentMatcher, Segment


class _NullLog:
    """Swallow xlrd's diagnostic chatter (keeps the console/log clean)."""

    def write(self, *_: object) -> None:  # noqa: D401 - file-like stub
        pass

    def flush(self) -> None:
        pass


_NULL_LOG = _NullLog()


class XlsMatcher(ContentMatcher):
    """Yield each non-empty cell of a legacy ``.xls`` workbook.

    Location mirrors the modern XLSX matcher (``sheet 'Data' cell B12``). Reads
    the bytes itself so deep (>260 char) network paths work, the same way the PDF
    matcher does.
    """

    extensions = XLS_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        with open(extended_path(path), "rb") as handle:
            data = handle.read()
        book = xlrd.open_workbook(file_contents=data, logfile=_NULL_LOG)
        try:
            for sheet in book.sheets():
                name = sheet.name
                for row in range(sheet.nrows):
                    row_values: list[str] = []
                    for col in range(sheet.ncols):
                        value = sheet.cell_value(row, col)
                        if value == "" or value is None:
                            continue
                        text = str(value).strip()
                        if text:
                            row_values.append(text)
                            yield text, f"sheet '{name}' cell {xlrd.cellname(row, col)}"
                    if len(row_values) >= 2:
                        row_text = " | ".join(row_values)
                        yield row_text, f"sheet '{name}' row {row + 1}"

                        label = row_values[0]
                        value = " | ".join(row_values[1:])
                        yield f"{label} = {value}", f"sheet '{name}' row {row + 1} label/value"
        finally:
            book.release_resources()
