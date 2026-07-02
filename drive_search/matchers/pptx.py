"""PPTX matcher using python-pptx: text frames and tables, per slide."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from pptx import Presentation

from ..config import PPTX_EXTENSIONS
from ..paths import extended_path
from .base import ContentMatcher, Segment


class PptxMatcher(ContentMatcher):
    """Yield shape and table text with a ``slide N`` location (1-based)."""

    extensions = PPTX_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        presentation = Presentation(extended_path(path))
        for index, slide in enumerate(presentation.slides, start=1):
            location = f"slide {index}"
            for shape in slide.shapes:
                if shape.has_text_frame and shape.text_frame.text:
                    yield shape.text_frame.text, location
                if shape.has_table:
                    for row_index, row in enumerate(shape.table.rows, start=1):
                        row_values: list[str] = []
                        for cell in row.cells:
                            text = cell.text.strip()
                            if text:
                                row_values.append(text)
                                yield text, location
                        if len(row_values) >= 2:
                            yield " | ".join(row_values), f"{location} table row {row_index}"
