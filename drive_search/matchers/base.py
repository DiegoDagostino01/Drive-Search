"""Matcher contracts and shared text-search helpers.

``Matcher`` is the abstract interface. ``ContentMatcher`` is a base class that
implements the full search/snippet/scoring loop so concrete matchers only have to
extract ``(text, location)`` segments from their file format.
"""
from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from pathlib import Path

from ..config import (
    LOGGER_NAME,
    MAX_OCCURRENCES_PER_FILE,
    SCORE_CONTENT_PER_OCCURRENCE,
    SNIPPET_RADIUS,
)
from ..models import FileEntry, Match, SearchQuery

logger = logging.getLogger(LOGGER_NAME)

#: A chunk of extracted text paired with a human-readable location label.
Segment = tuple[str, str]

_IDENTIFIER_SEPARATOR_RE = re.compile(r"[^A-Za-z0-9]+")


def normalize_identifier(text: str, *, case_sensitive: bool = False) -> str:
    """Return an engineering identifier with separators removed."""
    compact = _IDENTIFIER_SEPARATOR_RE.sub("", text)
    return compact if case_sensitive else compact.casefold()


def looks_like_identifier(text: str) -> bool:
    """Return True when ``text`` is likely to be an engineering identifier."""
    stripped = text.strip()
    if not stripped:
        return False

    compact = _IDENTIFIER_SEPARATOR_RE.sub("", stripped)
    if len(compact) < 4:
        return False

    has_digit = any(ch.isdigit() for ch in compact)
    if not has_digit:
        return False

    has_alpha = any(ch.isalpha() for ch in compact)
    has_separator = compact != stripped

    if has_alpha:
        return True

    if has_separator and len(compact) >= 5:
        return True

    if compact.isdigit() and len(compact) >= 4:
        return True

    return False


def contains(haystack: str, needle: str, *, case_sensitive: bool) -> bool:
    """True if ``needle`` occurs in ``haystack``, with engineering-ID fallback."""
    if not needle:
        return False
    if case_sensitive:
        if needle in haystack:
            return True
    else:
        if needle.casefold() in haystack.casefold():
            return True

    if looks_like_identifier(needle):
        return normalize_identifier(needle, case_sensitive=case_sensitive) in normalize_identifier(
            haystack, case_sensitive=case_sensitive
        )

    return False


def find_indices(haystack: str, needle: str, *, case_sensitive: bool) -> list[int]:
    """Return all non-overlapping start indices of ``needle`` within ``haystack``."""
    if not needle:
        return []
    hay = haystack if case_sensitive else haystack.casefold()
    ndl = needle if case_sensitive else needle.casefold()
    indices: list[int] = []
    start = 0
    while True:
        idx = hay.find(ndl, start)
        if idx == -1:
            break
        indices.append(idx)
        start = idx + len(ndl)
    return indices


def build_snippet(
    text: str, start: int, length: int, *, radius: int = SNIPPET_RADIUS
) -> str:
    """Return ~``2 * radius`` characters of context around ``[start, start+length)``."""
    lo = max(0, start - radius)
    hi = min(len(text), start + length + radius)
    snippet = " ".join(text[lo:hi].split())  # collapse whitespace/newlines
    prefix = "\u2026" if lo > 0 else ""
    suffix = "\u2026" if hi < len(text) else ""
    return f"{prefix}{snippet}{suffix}"


class Matcher(ABC):
    """Abstract matcher: decides support and produces matches for a file."""

    @abstractmethod
    def supports(self, path: Path) -> bool:
        """Whether this matcher can handle ``path``."""

    @abstractmethod
    def search_all(
        self, entry: FileEntry, queries: Sequence[SearchQuery]
    ) -> list[Match]:
        """Return matches for ``entry`` across every query in ``queries``.

        The file is read at most once; each match is tagged (via ``Match.query``)
        with the query it satisfied. Never raises: logs and returns ``[]``.
        """

    def search(self, entry: FileEntry, query: SearchQuery) -> list[Match]:
        """Convenience wrapper to match a single ``query``."""
        return self.search_all(entry, [query])


class ContentMatcher(Matcher):
    """Base for content matchers.

    Subclasses set ``extensions`` and implement :meth:`_iter_segments`. This base
    handles statting the file, scanning each segment for every query needle,
    building snippets, capping occurrences, and converting parser errors on
    corrupt/locked files into a logged warning plus an empty result.
    """

    extensions: frozenset[str] = frozenset()

    def supports(self, path: Path) -> bool:
        return path.suffix.casefold() in self.extensions

    @abstractmethod
    def _iter_segments(self, path: Path) -> Iterator[Segment]:
        """Yield ``(text, location)`` chunks; may raise (``search`` guards it)."""

    def search_all(
        self, entry: FileEntry, queries: Sequence[SearchQuery]
    ) -> list[Match]:
        modified = entry.modified
        size = entry.size_bytes
        matches: list[Match] = []
        counts = [0] * len(queries)

        try:
            for text, location in self._iter_segments(entry.path):
                if not text:
                    continue
                for index, query in enumerate(queries):
                    if counts[index] >= MAX_OCCURRENCES_PER_FILE:
                        continue
                    for needle in query.needles:
                        for idx in find_indices(
                            text, needle, case_sensitive=query.case_sensitive
                        ):
                            matches.append(
                                Match(
                                    path=entry.path,
                                    match_type="content",
                                    score=SCORE_CONTENT_PER_OCCURRENCE,
                                    snippet=build_snippet(text, idx, len(needle)),
                                    location=location,
                                    modified=modified,
                                    size_bytes=size,
                                    needle=needle,
                                    query=query.raw,
                                )
                            )
                            counts[index] += 1
                            if counts[index] >= MAX_OCCURRENCES_PER_FILE:
                                break
                        if counts[index] >= MAX_OCCURRENCES_PER_FILE:
                            break
                if all(count >= MAX_OCCURRENCES_PER_FILE for count in counts):
                    return matches
        except Exception as exc:  # noqa: BLE001 - third-party parsers raise broadly
            # Corrupt, locked, or otherwise unreadable file: log and keep going.
            logger.warning("Could not read %s: %s", entry.path, exc)
            return matches

        return matches
