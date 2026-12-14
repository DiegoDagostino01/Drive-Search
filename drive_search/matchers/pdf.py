"""PDF matcher using PyMuPDF: text extracted per page."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf

from ..config import PDF_EXTENSIONS
from .base import ContentMatcher, Segment

# MuPDF prints non-fatal C-level warnings (e.g. a broken ICC profile) to stderr;
# text still extracts, so silence that console noise. Guarded: cosmetic only.
try:
    pymupdf.TOOLS.mupdf_display_errors(False)
except Exception:  # noqa: BLE001
    pass


class PdfMatcher(ContentMatcher):
    """Yield each page's text with a ``page N`` location (1-based)."""

    extensions = PDF_EXTENSIONS

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        # Parse from memory so MuPDF never holds an OS file handle (no lock on failure).
        with pymupdf.open(stream=data, filetype="pdf") as document:
            for page_index in range(document.page_count):
                page = document.load_page(page_index)
                yield page.get_text("text"), f"page {page_index + 1}"
