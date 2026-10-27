"""Matcher contracts and shared text-search helpers.

``Matcher`` is the abstract interface. ``ContentMatcher`` is a base class that
implements the full search/snippet/scoring loop so concrete matchers only have to
extract ``(text, location)`` segments from their file format.
"""
from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Sequence
from itertools import accumulate
from pathlib import Path

from ..config import (
    LOGGER_NAME,
    MAX_OCCURRENCES_PER_NEEDLE,
    SCORE_CONTENT_PER_OCCURRENCE,
    SNIPPET_RADIUS,
)
from ..models import FileEntry, Match, SearchQuery
from ..paths import extended_path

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


def _find_all(hay: str, ndl: str) -> list[int]:
    """Non-overlapping start indices of ``ndl`` in ``hay``; caller pre-folds both."""
    if not ndl:  # an empty needle would never advance the cursor
        return []
    indices: list[int] = []
    find = hay.find
    step = len(ndl)
    start = 0
    while (idx := find(ndl, start)) != -1:
        indices.append(idx)
        start = idx + step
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


def _fold_offsets(text: str) -> list[int]:
    """Cumulative casefolded length before each character of ``text``.

    ``offsets[i]`` is where character ``i`` starts inside ``text.casefold()``, and
    ``offsets[len(text)]`` is the total folded length. ``str.casefold`` maps each code
    point independently, so the per-character sum is exact. Only needed when the
    folded length differs from the original length (``ß`` -> ``ss``, ``İ`` -> ``i̇``).
    """
    return [0, *accumulate(len(ch.casefold()) for ch in text)]


def _original_span(offsets: list[int], f_start: int, f_end: int) -> tuple[int, int]:
    """Map a ``[f_start, f_end)`` span of the folded text to ``[lo, hi)`` in the original.

    ``lo`` is the character whose folded run contains ``f_start``. ``hi`` is the first
    character whose folded run starts at or after ``f_end``, so a span ending inside an
    expansion still covers the whole original character.
    """
    return bisect_right(offsets, f_start) - 1, bisect_left(offsets, f_end)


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
    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        """Yield ``(text, location)`` chunks parsed from ``data``; may raise.

        ``path`` is for locations and logging only; never reopen it.
        """

    def search_all(
        self,
        entry: FileEntry,
        queries: Sequence[SearchQuery],
        data: bytes | None = None,
    ) -> list[Match]:
        matches: list[Match] = []
        try:
            if data is None:
                with open(extended_path(entry.path), "rb") as handle:
                    data = handle.read()
            self._match_into(matches, entry, queries, self._iter_segments(entry.path, data))
        except Exception as exc:  # noqa: BLE001 - third-party parsers raise broadly
            # Corrupt, locked, or otherwise unreadable file: log and keep going.
            logger.warning("Could not read %s: %s", entry.path, exc)
        return matches

    def extract_segments(self, path: Path, data: bytes) -> tuple[list[Segment], str | None]:
        """Extract every segment (no early stop, for caching).

        Returns ``(segments, None)``, or the parsed-so-far segments plus the error text.
        """
        segments: list[Segment] = []
        try:
            segments.extend(self._iter_segments(path, data))
        except Exception as exc:  # noqa: BLE001 - third-party parsers raise broadly
            return segments, str(exc)
        return segments, None

    def match_segments(
        self, entry: FileEntry, queries: Sequence[SearchQuery], segments: Iterable[Segment]
    ) -> list[Match]:
        """Match pre-extracted ``segments``; same result as :meth:`search_all` on the same data."""
        matches: list[Match] = []
        self._match_into(matches, entry, queries, segments)
        return matches

    def _match_into(
        self,
        matches: list[Match],
        entry: FileEntry,
        queries: Sequence[SearchQuery],
        segments: Iterable[Segment],
    ) -> None:
        modified = entry.modified
        size = entry.size_bytes
        cap = MAX_OCCURRENCES_PER_NEEDLE
        # Budget is per (query index, needle) so a frequent term cannot starve others.
        # Needles are folded once per call; empty needles never match, so they are dropped.
        pairs = [(query, needle) for query in queries for needle in dict.fromkeys(query.needles)]
        counts = [0] * len(pairs)
        active = [
            (slot, needle, needle if query.case_sensitive else needle.casefold(),
             query.case_sensitive, query.raw)
            for slot, (query, needle) in enumerate(pairs)
            if needle and cap > 0
        ]
        remaining = len(active)  # keys not yet at the cap
        if remaining == 0:
            return

        for text, location in segments:
            if not text:
                continue
            folded_text: str | None = None  # built lazily, at most once per segment
            folded_drift: bool | None = None  # len(folded) != len(text); set on first hit
            offsets: list[int] | None = None  # built lazily, only on a length-changing fold
            capped = False
            for slot, needle, folded_needle, case_sensitive, raw in active:
                if case_sensitive:
                    if needle not in text:
                        continue
                    indices = _find_all(text, needle)
                    drift = False  # indices already address the original text
                else:
                    if folded_text is None:
                        folded_text = text.casefold()
                    if folded_needle not in folded_text:
                        continue
                    indices = _find_all(folded_text, folded_needle)
                    # Computed on the first hit only; segments without the needle never pay.
                    if folded_drift is None:
                        folded_drift = len(folded_text) != len(text)
                    drift = folded_drift
                for idx in indices:
                    if counts[slot] >= cap:
                        break
                    if drift:
                        # ``idx`` addresses the casefolded text; map it back to ``text``.
                        if offsets is None:
                            offsets = _fold_offsets(text)
                        lo, hi = _original_span(offsets, idx, idx + len(folded_needle))
                        snippet = build_snippet(text, lo, hi - lo)
                    else:
                        snippet = build_snippet(text, idx, len(needle))
                    matches.append(
                        Match(
                            path=entry.path,
                            match_type="content",
                            score=SCORE_CONTENT_PER_OCCURRENCE,
                            snippet=snippet,
                            location=location,
                            modified=modified,
                            size_bytes=size,
                            needle=needle,
                            query=raw,
                        )
                    )
                    counts[slot] += 1
                if counts[slot] >= cap:
                    remaining -= 1
                    capped = True
            if capped:
                active = [e for e in active if counts[e[0]] < cap]
                capped = False
                if remaining == 0:
                    return
