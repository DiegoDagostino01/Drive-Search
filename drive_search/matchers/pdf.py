"""PDF matcher using PyMuPDF (``fitz``): text extracted per page."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import fitz  # PyMuPDF

from ..config import PDF_EXTENSIONS
from .base import ContentMatcher, Segment

# MuPDF prints non-fatal C-level warnings/errors (e.g. a broken embedded ICC
# colour profile: "cmsOpenProfileFromMem failed") straight to stderr, which
# clutters the console/log during a large content search. Text still extracts
# correctly, so silence that display. Guarded because the API name has varied
# across PyMuPDF releases.
try:
    fitz.TOOLS.mupdf_display_errors(False)
except Exception:  # noqa: BLE001 - cosmetic only; never block searching on this
    pass


class PdfMatcher(ContentMatcher):
    """Yield each page's text with a ``page N`` location (1-based)."""

    extensions = PDF_EXTENSIONS

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        # Parse from memory so MuPDF never holds an OS file handle (no lock on failure).
        with fitz.open(stream=data, filetype="pdf") as document:
            for page_index in range(document.page_count):
                page = document.load_page(page_index)
                yield page.get_text("text"), f"page {page_index + 1}"
