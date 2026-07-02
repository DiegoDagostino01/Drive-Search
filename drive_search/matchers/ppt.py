"""Legacy ``.ppt`` matcher: best-effort text from the OLE PowerPoint stream."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from ..config import PPT_EXTENSIONS
from ..paths import extended_path
from ._ole import ole_stream_text
from .base import ContentMatcher, Segment


class PptMatcher(ContentMatcher):
    """Yield best-effort text scraped from a legacy PowerPoint ``.ppt`` file.

    Binary ``.ppt`` files keep slide text in the OLE ``PowerPoint Document``
    stream; we extract the readable runs (see :mod:`drive_search.matchers._ole`).
    Enough to find a term, though not a full render.
    """

    extensions = PPT_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        with open(extended_path(path), "rb") as handle:
            data = handle.read()
        text = ole_stream_text(data, "PowerPoint Document")
        if text:
            yield text, "slide text"
