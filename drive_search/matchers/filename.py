"""Filename matcher — applies to every file regardless of extension."""
from __future__ import annotations

import math
import re
from collections import OrderedDict
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from ..config import (
    SCORE_FILENAME_EXACT,
    SCORE_FILENAME_PARTIAL,
    SCORE_PATH_PARTIAL,
    MatchStrictness,
)
from ..models import FileEntry, Match, SearchQuery
from .base import Matcher, contains, looks_like_identifier, normalize_identifier

_PREFIX_MIN_COMPACT_CHARS = 8
_PREFIX_MIN_COMPACT_RATIO_NUMERATOR = 3
_PREFIX_MIN_COMPACT_RATIO_DENOMINATOR = 4
#: The default (``Balanced``) prefix-coverage fraction, kept as a float so the
#: configurable strictness levels and the historical defaults share one source.
_DEFAULT_PREFIX_RATIO = (
    _PREFIX_MIN_COMPACT_RATIO_NUMERATOR / _PREFIX_MIN_COMPACT_RATIO_DENOMINATOR
)
#: Parents kept in the per-matcher cache; the walker interleaves directories.
_PARENT_CACHE_MAX = 4096


class FilenameMatcher(Matcher):
    """Match query needles against the file name and its parent folders.

    A needle found in the file's own name is the strongest signal (exact when the
    stem equals it, else partial). A needle found only in a *parent folder* name
    still matches, at a lower score, with match type ``"folder"`` — so searching a
    part number like ``39-0097-5010`` finds every file inside a folder named for
    it, not just the rare file that repeats the number in its own name.

    Engineering identifiers ignore separator style, so a part number written
    ``558-2-30196`` is also found by ``558 2 30196``, ``558_2_30196`` or
    ``5582030196`` without compressing ordinary search phrases.

    Uses the size/mtime already captured by the scanner, so it performs no
    filesystem syscalls of its own.
    """

    def __init__(self, strictness: MatchStrictness | None = None) -> None:
        """Configure how much of an engineering identifier must be present for a
        *partial* filename/folder match to qualify (see :class:`MatchStrictness`).

        With no ``strictness`` the original defaults apply (>= 8 compact chars
        and >= 75% of the term), so existing callers are unchanged. ``Exact``
        strictness disables the partial fallback so only whole terms match.
        """
        if strictness is None:
            self._allow_partial = True
            self._min_prefix_chars = _PREFIX_MIN_COMPACT_CHARS
            self._min_prefix_ratio = _DEFAULT_PREFIX_RATIO
            self._whole_word = False
        else:
            self._allow_partial = strictness.allow_partial
            self._min_prefix_chars = strictness.min_prefix_chars
            self._min_prefix_ratio = strictness.min_prefix_ratio
            self._whole_word = strictness.whole_word
        # parent_text -> {(case_sensitive, needle): parent-level outcome}, LRU-bounded.
        # not thread-safe: one matcher per run_search, used from one thread
        self._parent_cache: OrderedDict[str, dict[tuple[bool, str], tuple]] = OrderedDict()

    def supports(self, path: Path) -> bool:
        return True

    def search_all(
        self, entry: FileEntry, queries: Sequence[SearchQuery]
    ) -> list[Match]:
        path = entry.path
        name = path.name
        stem = path.stem
        parent_text = str(path.parent)
        parent_slots = self._parent_slots(parent_text)
        modified = entry.modified
        size = entry.size_bytes
        matches: list[Match] = []

        for query in queries:
            cs = query.case_sensitive
            name_cmp = name if cs else name.casefold()
            stem_cmp = stem if cs else stem.casefold()
            normalized_name: str | None = None
            normalized_stem: str | None = None
            for needle in query.needles:
                needle_cmp = needle if cs else needle.casefold()
                is_identifier = _looks_like_identifier_cached(needle)
                normalized_needle = ""
                if is_identifier:
                    normalized_needle = _normalize_identifier_cached(needle, cs)

                # ``Exact`` strictness matches each term as a *whole word* (so a
                # lone ``G`` matches a standalone ``G``, not the ``g`` inside
                # ``meeting``), separator-insensitively for part numbers. The
                # looser levels keep plain substring matching plus the partial
                # prefix fallback below.
                whole_word_pattern = (
                    _whole_word_pattern(needle, cs) if self._whole_word else None
                )
                if self._whole_word and whole_word_pattern is None:
                    continue  # a punctuation-only term can never be a whole word

                if whole_word_pattern is not None:
                    name_matches = whole_word_pattern.search(name) is not None
                else:
                    name_matches = needle_cmp in name_cmp
                    if (
                        not name_matches
                        and is_identifier
                        and _could_contain_identifier(name_cmp, normalized_needle)
                    ):
                        if normalized_name is None:
                            normalized_name = normalize_identifier(name, case_sensitive=cs)
                        name_matches = normalized_needle in normalized_name

                if name_matches:
                    exact = stem_cmp == needle_cmp
                    if not exact and is_identifier:
                        if normalized_stem is None:
                            normalized_stem = normalize_identifier(stem, case_sensitive=cs)
                        exact = normalized_needle == normalized_stem
                    matches.append(
                        Match(
                            path=path,
                            match_type="filename",
                            score=(
                                SCORE_FILENAME_EXACT
                                if exact
                                else SCORE_FILENAME_PARTIAL
                            ),
                            snippet=name,
                            location="filename",
                            modified=modified,
                            size_bytes=size,
                            needle=needle,
                            query=query.raw,
                        )
                    )
                    continue

                key = (cs, needle)
                outcome = parent_slots.get(key)
                if outcome is None:
                    outcome = parent_slots[key] = self._parent_outcome(
                        parent_text, path, needle, cs, is_identifier,
                        normalized_needle, whole_word_pattern,
                    )
                parent_matches, folder_location, folder_prefix = outcome

                if parent_matches:
                    matches.append(
                        Match(
                            path=path,
                            match_type="folder",
                            score=SCORE_PATH_PARTIAL,
                            snippet=name,
                            location=folder_location,
                            modified=modified,
                            size_bytes=size,
                            needle=needle,
                            query=query.raw,
                        )
                    )
                    continue

                if not is_identifier or not self._allow_partial:
                    continue

                # Longest-prefix fallback: the full term is absent, so match
                # the longest leading part of it that exists (searching
                # ``ID285TH1`` still flags an existing ``ID285``). Names first,
                # then folders; scored in proportion to how much of the term
                # matched, so these rank below full hits and longer prefixes
                # rank above shorter ones. ``needle`` stays the original term
                # so AND-coverage in the ranker still counts it as satisfied.
                name_prefix = ""
                prefix_anchor = normalized_needle[0]
                if prefix_anchor in name_cmp:
                    name_prefix = _qualifying_prefix(
                        name,
                        needle,
                        case_sensitive=query.case_sensitive,
                        known_identifier=True,
                        min_chars=self._min_prefix_chars,
                        min_ratio=self._min_prefix_ratio,
                    )
                if name_prefix:
                    matches.append(
                        Match(
                            path=path,
                            match_type="filename",
                            score=SCORE_FILENAME_PARTIAL
                            * len(name_prefix)
                            / len(needle),
                            snippet=name,
                            location=f"name ~ {name_prefix}",
                            modified=modified,
                            size_bytes=size,
                            needle=needle,
                            query=query.raw,
                        )
                    )
                    continue
                if folder_prefix:
                    matches.append(
                        Match(
                            path=path,
                            match_type="folder",
                            score=SCORE_PATH_PARTIAL
                            * len(folder_prefix)
                            / len(needle),
                            snippet=name,
                            location=f"folder ~ {folder_prefix}",
                            modified=modified,
                            size_bytes=size,
                            needle=needle,
                            query=query.raw,
                        )
                    )
        return matches

    def _parent_slots(self, parent_text: str) -> dict[tuple[bool, str], tuple]:
        """Per-parent outcome dict, moved to the LRU front on access."""
        cache = self._parent_cache
        slots = cache.get(parent_text)
        if slots is None:
            slots = cache[parent_text] = {}
            if len(cache) > _PARENT_CACHE_MAX:
                cache.popitem(last=False)
        else:
            cache.move_to_end(parent_text)
        return slots

    def _parent_outcome(
        self,
        parent_text: str,
        path: Path,
        needle: str,
        cs: bool,
        is_identifier: bool,
        normalized_needle: str,
        pattern: "re.Pattern[str] | None",
    ) -> tuple[bool, str, str]:
        """``(parent_matches, folder_location, folder_prefix)``; depends only on the parent."""
        parent_cmp = parent_text if cs else parent_text.casefold()
        if pattern is not None:
            parent_matches = pattern.search(parent_text) is not None
        else:
            needle_cmp = needle if cs else needle.casefold()
            parent_matches = needle_cmp in parent_cmp
            if (
                not parent_matches
                and is_identifier
                and _could_contain_identifier(parent_cmp, normalized_needle)
            ):
                parent_matches = normalized_needle in _normalize_identifier_cached(parent_text, cs)
        if parent_matches:
            return True, _matching_folder(path, needle, case_sensitive=cs, pattern=pattern), ""
        folder_prefix = ""
        if is_identifier and self._allow_partial and normalized_needle[0] in parent_cmp:
            folder_prefix = _qualifying_prefix(
                parent_text,
                needle,
                case_sensitive=cs,
                known_identifier=True,
                min_chars=self._min_prefix_chars,
                min_ratio=self._min_prefix_ratio,
            )
        return False, "", folder_prefix


@lru_cache(maxsize=4096)
def _looks_like_identifier_cached(text: str) -> bool:
    return looks_like_identifier(text)


@lru_cache(maxsize=8192)
def _whole_word_pattern(needle: str, case_sensitive: bool) -> "re.Pattern[str] | None":
    """Compile a whole-word, separator-insensitive pattern for ``needle``.

    The needle is split into runs of alphanumerics on any separator and rejoined
    allowing any separators between them, so ``39-0097-5QTP`` also matches
    ``39 0097 5QTP`` or ``3900975QTP`` -- but only as a *complete* token, never
    inside a larger word (a lone ``G`` will not match the ``g`` in ``meeting``).
    Returns ``None`` for a needle with no alphanumeric characters (which can
    never form a word). Compiled results are cached because the needle set is
    tiny and reused across every scanned file.
    """
    groups = [group for group in re.split(r"[^0-9A-Za-z]+", needle) if group]
    if not groups:
        return None
    body = r"[^0-9A-Za-z]*".join(re.escape(group) for group in groups)
    pattern = rf"(?<![0-9A-Za-z]){body}(?![0-9A-Za-z])"
    return re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)


@lru_cache(maxsize=65536)
def _normalize_identifier_cached(text: str, case_sensitive: bool) -> str:
    return normalize_identifier(text, case_sensitive=case_sensitive)


def _could_contain_identifier(haystack: str, normalized_needle: str) -> bool:
    """Cheaply reject haystacks that cannot contain ``normalized_needle``."""
    return (
        bool(normalized_needle)
        and normalized_needle[0] in haystack
        and normalized_needle[-1] in haystack
    )


def _exact_stem_match(stem: str, needle: str, *, case_sensitive: bool) -> bool:
    """True when a filename stem equals the needle literally or as an ID."""
    if case_sensitive:
        if stem == needle:
            return True
    elif stem.casefold() == needle.casefold():
        return True

    if looks_like_identifier(needle):
        return normalize_identifier(stem, case_sensitive=case_sensitive) == normalize_identifier(
            needle, case_sensitive=case_sensitive
        )

    return False


def _matching_folder(
    path: Path,
    needle: str,
    *,
    case_sensitive: bool,
    pattern: "re.Pattern[str] | None" = None,
) -> str:
    """Name of the nearest ancestor folder whose name contains ``needle``.

    When a whole-word ``pattern`` is given (``Exact`` strictness) it is used so
    the reported folder is the one that actually matched as a whole word.
    """
    for parent in path.parents:
        if not parent.name:
            continue
        if pattern is not None:
            if pattern.search(parent.name):
                return parent.name
        elif contains(parent.name, needle, case_sensitive=case_sensitive):
            return parent.name
    return "parent folder"


def _qualifying_prefix(
    haystack: str,
    needle: str,
    *,
    case_sensitive: bool,
    known_identifier: bool = False,
    min_chars: int = _PREFIX_MIN_COMPACT_CHARS,
    min_ratio: float = _DEFAULT_PREFIX_RATIO,
) -> str:
    """Longest leading part of ``needle`` present in ``haystack``, else ``""``.

    Only a "substantial" prefix qualifies: at least ``min_chars`` compact
    identifier characters and at least ``min_ratio`` of the compact ``needle``
    length (defaults: 8 characters and 75%). Used only when the full needle is
    absent, to surface a shorter existing name that the needle extends (e.g.
    ``ID285TH1`` -> ``ID285``). Matching is case-insensitive unless
    ``case_sensitive`` is set; the returned prefix preserves the needle's case.
    """
    if not known_identifier and not _looks_like_identifier_cached(needle):
        return ""

    compact_needle = _normalize_identifier_cached(needle, case_sensitive)
    min_compact_len = max(
        min_chars,
        math.ceil(len(compact_needle) * min_ratio - 1e-9),
    )
    min_raw_len = _raw_prefix_length_for_compact_chars(needle, min_compact_len)
    if min_raw_len >= len(needle):
        return ""  # no *proper* prefix can be long enough to qualify
    hay = haystack if case_sensitive else haystack.casefold()
    ndl = needle if case_sensitive else needle.casefold()
    if ndl[:min_raw_len] not in hay:
        return ""  # cheap early-out: even the shortest qualifying prefix is absent
    # Containment is monotonic in prefix length, so grow to the longest present.
    best = min_raw_len
    for length in range(min_raw_len + 1, len(needle)):
        if ndl[:length] in hay:
            best = length
        else:
            break
    return needle[:best]


def _raw_prefix_length_for_compact_chars(text: str, compact_chars: int) -> int:
    compact_count = 0
    for index, char in enumerate(text, start=1):
        if char.isascii() and char.isalnum():
            compact_count += 1
            if compact_count >= compact_chars:
                return index
    return len(text)
