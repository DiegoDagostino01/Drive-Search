"""Matcher registry: content matcher lookup by file suffix."""
from __future__ import annotations

from pathlib import Path

from .base import ContentMatcher
from .doc import DocMatcher
from .docx import DocxMatcher
from .filename import FilenameMatcher
from .pdf import PdfMatcher
from .ppt import PptMatcher
from .pptx import PptxMatcher
from .text import TextMatcher
from .xls import XlsMatcher
from .xlsx import XlsxMatcher

__all__ = ["ContentMatcher", "FilenameMatcher", "matcher_for"]

# Matchers are stateless, so shared singletons are safe across threads.
_BY_SUFFIX: dict[str, ContentMatcher] = {
    ext: matcher
    for matcher in (
        TextMatcher(),
        PdfMatcher(),
        DocxMatcher(),
        XlsxMatcher(),
        PptxMatcher(),
        DocMatcher(),
        XlsMatcher(),
        PptMatcher(),
    )
    for ext in matcher.extensions
}


def matcher_for(path: Path) -> ContentMatcher | None:
    """Return the content matcher for ``path``'s suffix, or ``None``."""
    return _BY_SUFFIX.get(path.suffix.casefold())
