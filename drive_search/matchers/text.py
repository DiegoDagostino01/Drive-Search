"""Plain-text family matcher: ``.txt .md .csv .log .json .xml .py`` (line by line)."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from ..config import TEXT_EXTENSIONS
from ..paths import extended_path
from .base import ContentMatcher, Segment


class TextMatcher(ContentMatcher):
    """Stream the file line by line, reporting ``line N`` locations."""

    extensions = TEXT_EXTENSIONS

    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        with open(
            extended_path(path), "r", encoding="utf-8", errors="replace"
        ) as handle:
            for lineno, line in enumerate(handle, start=1):
                yield line.rstrip("\n"), f"line {lineno}"
