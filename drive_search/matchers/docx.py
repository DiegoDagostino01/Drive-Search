"""DOCX matcher using python-docx: body paragraphs and table cells."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import docx  # python-docx

from ..config import DOCX_EXTENSIONS
from ..paths import extended_path
from .base import ContentMatcher, Segment


class DocxMatcher(ContentMatcher):
    """Yield paragraph and table-cell text with descriptive locations."""

    extensions = DOCX_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        document = docx.Document(extended_path(path))
        for index, paragraph in enumerate(document.paragraphs, start=1):
            if paragraph.text:
                yield paragraph.text, f"paragraph {index}"
        for t_index, table in enumerate(document.tables, start=1):
            for r_index, row in enumerate(table.rows, start=1):
                row_values: list[str] = []
                for c_index, cell in enumerate(row.cells, start=1):
                    text = cell.text.strip()
                    if text:
                        row_values.append(text)
                        yield text, f"table {t_index} row {r_index} col {c_index}"
                if len(row_values) >= 2:
                    yield " | ".join(row_values), f"table {t_index} row {r_index}"
