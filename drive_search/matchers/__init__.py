"""Matcher registry and lookup helpers."""
from __future__ import annotations

from pathlib import Path

from .base import ContentMatcher, Matcher
from .doc import DocMatcher
from .docx import DocxMatcher
from .filename import FilenameMatcher
from .pdf import PdfMatcher
from .ppt import PptMatcher
from .pptx import PptxMatcher
from .text import TextMatcher
from .xls import XlsMatcher
from .xlsx import XlsxMatcher

__all__ = [
    "Matcher",
    "ContentMatcher",
    "FilenameMatcher",
    "TextMatcher",
    "PdfMatcher",
    "DocxMatcher",
    "XlsxMatcher",
    "PptxMatcher",
    "DocMatcher",
    "XlsMatcher",
    "PptMatcher",
    "get_content_matchers",
    "matcher_for",
]

# Matchers are stateless, so module-level singletons are safe to share across
# threads (they only read the file passed to ``search``).
_CONTENT_MATCHERS: tuple[ContentMatcher, ...] = (
    TextMatcher(),
    PdfMatcher(),
    DocxMatcher(),
    XlsxMatcher(),
    PptxMatcher(),
    DocMatcher(),
    XlsMatcher(),
    PptMatcher(),
)


def get_content_matchers() -> tuple[ContentMatcher, ...]:
    """Return the shared, ordered tuple of content matchers."""
    return _CONTENT_MATCHERS


def matcher_for(path: Path) -> ContentMatcher | None:
    """Return the first content matcher that supports ``path``, or ``None``."""
    for matcher in _CONTENT_MATCHERS:
        if matcher.supports(path):
            return matcher
    return None
