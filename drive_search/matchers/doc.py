"""Legacy ``.doc`` matcher: best-effort text from the OLE WordDocument stream."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from ..config import DOC_EXTENSIONS
from ..paths import extended_path
from ._ole import ole_stream_text
from .base import ContentMatcher, Segment


class DocMatcher(ContentMatcher):
    """Yield best-effort text scraped from a legacy Word ``.doc`` file.

    Word binary ``.doc`` files keep their text in the OLE ``WordDocument`` stream;
    we extract the readable runs (see :mod:`drive_search.matchers._ole`). This is
    enough to find a term in typical documents, though it is not a full render.
    """

    extensions = DOC_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        with open(extended_path(path), "rb") as handle:
            data = handle.read()
        text = ole_stream_text(data, "WordDocument")
        if text:
            yield text, "document body"
