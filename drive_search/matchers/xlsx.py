"""XLSX matcher using openpyxl in read-only mode: one segment per non-empty cell."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import openpyxl

from ..config import XLSX_EXTENSIONS
from ..paths import extended_path
from .base import ContentMatcher, Segment


class XlsxMatcher(ContentMatcher):
    """Yield each non-empty cell's value with a ``sheet 'X' cell B12`` location.

    Uses ``read_only=True`` (streamed) and ``data_only=True`` (cached values rather
    than formulas) for speed and to avoid loading whole workbooks into memory.
    """

    extensions = XLSX_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        workbook = openpyxl.load_workbook(
            filename=extended_path(path), read_only=True, data_only=True
        )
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
                            yield text, f"sheet '{title}' cell {cell.coordinate}"
                    if len(row_values) >= 2:
                        row_text = " | ".join(row_values)
                        yield row_text, f"sheet '{title}' row {row_index}"

                        label = row_values[0]
                        value = " | ".join(row_values[1:])
                        yield f"{label} = {value}", f"sheet '{title}' row {row_index} label/value"
        finally:
            workbook.close()
