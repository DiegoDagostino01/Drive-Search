"""Shared data types and query parsing.

These types form the small "domain" layer that every other module depends on,
which keeps the dependency direction clean (matchers/ranker/exporter import from
here, never the reverse).
"""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .paths import extended_path

#: Fallback for files whose stored timestamp is out of ``datetime``'s range.
_EPOCH = datetime(1970, 1, 1)


@dataclass(slots=True)
class Match:
    """A single relevance signal for a file.

    Content matchers emit one ``Match`` per occurrence; the filename matcher emits
    one per file. The ranker aggregates these into one representative ``Match`` per
    file (with the final ``score``) for display/export.
    """

    path: Path
    match_type: str  # "filename" | "content"
    score: float
    snippet: str
    location: str  # e.g. "page 3", "sheet 'Data' cell B12", "line 42"
    modified: datetime
    size_bytes: int
    needle: str = ""  # internal: which term/phrase matched (for AND coverage)
    query: str = ""  # which query (raw text) this match belongs to (multi-query)
    evidence: list[str] = field(default_factory=list)


@dataclass(slots=True, frozen=True)
class FileEntry:
    """A candidate file plus the size/mtime captured during traversal.

    Carrying the stat data obtained from ``os.scandir`` avoids a second ``stat``
    syscall per file in the matchers (a large saving on network drives) and works
    for paths longer than the Windows 260-character limit, where a fresh ``stat``
    by full path would fail.
    """

    path: Path
    size_bytes: int
    mtime: float

    @classmethod
    def from_path(cls, path: Path) -> "FileEntry":
        """Build a ``FileEntry`` by statting ``path`` (long-path safe)."""
        stat = os.stat(extended_path(path))
        return cls(path=path, size_bytes=stat.st_size, mtime=stat.st_mtime)

    @property
    def modified(self) -> datetime:
        """Modification time as a ``datetime``.

        Some files on network drives carry corrupt / out-of-range timestamps that
        make :func:`datetime.fromtimestamp` raise; those fall back to the Unix
        epoch so a single bad file cannot abort an entire search.
        """
        try:
            return datetime.fromtimestamp(self.mtime)
        except (OSError, ValueError, OverflowError):
            return _EPOCH


@dataclass(slots=True)
class SearchProgress:
    """A progress update emitted while a search runs.

    ``total`` is ``None`` during the scanning phase (the file count is not known
    until traversal finishes) and an integer during the content-reading phase.
    ``current`` is the path most recently processed, for a live "where am I" hint.
    """

    phase: str  # "scanning" | "reading"
    processed: int
    total: int | None = None
    current: str | None = None


@dataclass(slots=True)
class SearchQuery:
    """A parsed query: AND terms plus quoted exact phrases."""

    terms: list[str]
    phrases: list[str]
    raw: str
    case_sensitive: bool = False

    @property
    def needles(self) -> list[str]:
        """All search needles (phrases first, then terms)."""
        return [*self.phrases, *self.terms]

    def normalize(self, text: str) -> str:
        """Case-fold ``text`` unless the query is case-sensitive."""
        return text if self.case_sensitive else text.casefold()


def _dedupe_needles(
    phrases: list[str], terms: list[str], *, case_sensitive: bool
) -> tuple[list[str], list[str]]:
    """Drop needles that duplicate an earlier one, keeping the first spelling.

    Duplicates are judged on the same key the matchers compare on: ``casefold()``
    for case-insensitive queries, the exact string for case-sensitive ones. Phrases
    are scanned before terms, matching the :attr:`SearchQuery.needles` order, so the
    surviving spelling is the first one the user typed in that order.
    """
    seen: set[str] = set()
    kept: list[list[str]] = []
    for group in (phrases, terms):
        unique: list[str] = []
        for needle in group:
            key = needle if case_sensitive else needle.casefold()
            if key in seen:
                continue
            seen.add(key)
            unique.append(needle)
        kept.append(unique)
    return kept[0], kept[1]


def parse_query(raw: str, *, case_sensitive: bool = False) -> SearchQuery:
    """Split a raw query string into AND terms and quoted exact phrases.

    Repeated needles are dropped here (once, at parse time) so the matcher, ranker
    and live stream all see the same needle list. Otherwise ``Pump pump`` would scan
    the same occurrences twice and double-count them in the score. Examples::

        reprime pump        -> terms=["reprime", "pump"], phrases=[]
        "reprime sequence"  -> terms=[], phrases=["reprime sequence"]
        valve "shut off"    -> terms=["valve"], phrases=["shut off"]
        Pump pump           -> terms=["Pump"] (case-insensitive); two terms when case-sensitive
    """
    raw = raw.strip()
    try:
        tokens = shlex.split(raw)
    except ValueError:
        # Unbalanced quotes — fall back to a plain whitespace split.
        tokens = raw.split()

    phrases: list[str] = []
    terms: list[str] = []
    for token in tokens:
        if not token:
            continue
        # shlex strips quotes, so a multi-word token came from a quoted phrase.
        if any(ch.isspace() for ch in token):
            phrases.append(token)
        else:
            terms.append(token)

    if not phrases and not terms and raw:
        terms.append(raw)

    phrases, terms = _dedupe_needles(phrases, terms, case_sensitive=case_sensitive)
    return SearchQuery(
        terms=terms, phrases=phrases, raw=raw, case_sensitive=case_sensitive
    )


def parse_queries(raw: str, *, case_sensitive: bool = False) -> list[SearchQuery]:
    """Split ``raw`` into independent queries on ``;`` and parse each one.

    Each ``;``-separated segment becomes its own :class:`SearchQuery` (keeping the
    usual AND-terms / "quoted phrase" rules within a segment). With no ``;`` this
    returns a single query, identical to :func:`parse_query`. Empty segments and
    segments with no needles are dropped::

        reprime; valve "shut off"  -> [query("reprime"), query('valve "shut off"')]
        reprime                     -> [query("reprime")]
    """
    queries = [
        parse_query(segment, case_sensitive=case_sensitive)
        for segment in raw.split(";")
        if segment.strip()
    ]
    return [query for query in queries if query.needles]
