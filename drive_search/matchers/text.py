"""Plain-text family matcher: ``.txt .md .csv .log .json .xml .py`` (line by line)."""
from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

from ..config import TEXT_EXTENSIONS
from .base import ContentMatcher, Segment


class TextMatcher(ContentMatcher):
    """Split the decoded text into lines, reporting ``line N`` locations."""

    extensions = TEXT_EXTENSIONS

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        # Streamed; newline=None gives universal newlines as open("r") does.
        with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace") as text:
            for lineno, line in enumerate(text, start=1):
                yield line.rstrip("\n"), f"line {lineno}"
