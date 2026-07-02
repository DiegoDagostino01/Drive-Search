"""Filename matcher — applies to every file regardless of extension."""
from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from ..config import (
    SCORE_FILENAME_EXACT,
    SCORE_FILENAME_PARTIAL,
    SCORE_PATH_PARTIAL,
)
from ..models import FileEntry, Match, SearchQuery
from .base import Matcher, contains, looks_like_identifier, normalize_identifier

_PREFIX_MIN_COMPACT_CHARS = 8
_PREFIX_MIN_COMPACT_RATIO_NUMERATOR = 3
_PREFIX_MIN_COMPACT_RATIO_DENOMINATOR = 4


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

    def supports(self, path: Path) -> bool:
        return True

    def search_all(
        self, entry: FileEntry, queries: Sequence[SearchQuery]
    ) -> list[Match]:
        path = entry.path
        name = path.name
        stem = path.stem
        parent_text = str(path.parent)
        modified = entry.modified
        size = entry.size_bytes
        matches: list[Match] = []

        for query in queries:
            cs = query.case_sensitive
            name_cmp = name if cs else name.casefold()
            stem_cmp = stem if cs else stem.casefold()
            parent_cmp = parent_text if cs else parent_text.casefold()
            normalized_name: str | None = None
            normalized_stem: str | None = None
            normalized_parent: str | None = None
            for needle in query.needles:
                needle_cmp = needle if cs else needle.casefold()
                is_identifier = _looks_like_identifier_cached(needle)
                normalized_needle = ""
                if is_identifier:
                    normalized_needle = _normalize_identifier_cached(needle, cs)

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

                parent_matches = needle_cmp in parent_cmp
                if (
                    not parent_matches
                    and is_identifier
                    and _could_contain_identifier(parent_cmp, normalized_needle)
                ):
                    if normalized_parent is None:
                        normalized_parent = _normalize_identifier_cached(parent_text, cs)
                    parent_matches = normalized_needle in normalized_parent

                if parent_matches:
                    folder_location = _matching_folder(path, needle, case_sensitive=cs)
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

                if not is_identifier:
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
                folder_prefix = ""
                if prefix_anchor in parent_cmp:
                    folder_prefix = _qualifying_prefix(
                        parent_text,
                        needle,
                        case_sensitive=query.case_sensitive,
                        known_identifier=True,
                    )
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


@lru_cache(maxsize=4096)
def _looks_like_identifier_cached(text: str) -> bool:
    return looks_like_identifier(text)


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


def _matching_folder(path: Path, needle: str, *, case_sensitive: bool) -> str:
    """Name of the nearest ancestor folder whose name contains ``needle``."""
    for parent in path.parents:
        if parent.name and contains(
            parent.name, needle, case_sensitive=case_sensitive
        ):
            return parent.name
    return "parent folder"


def _qualifying_prefix(
    haystack: str,
    needle: str,
    *,
    case_sensitive: bool,
    known_identifier: bool = False,
) -> str:
    """Longest leading part of ``needle`` present in ``haystack``, else ``""``.

    Only a "substantial" prefix qualifies: at least 8 compact identifier
    characters and at least 75% of the compact ``needle`` length.
    Used only when the full needle is absent, to surface a shorter existing name
    that the needle extends (e.g. ``ID285TH1`` -> ``ID285``). Matching is
    case-insensitive unless ``case_sensitive`` is set; the returned prefix
    preserves the needle's case.
    """
    if not known_identifier and not _looks_like_identifier_cached(needle):
        return ""

    compact_needle = _normalize_identifier_cached(needle, case_sensitive)
    min_compact_len = max(
        _PREFIX_MIN_COMPACT_CHARS,
        (
            len(compact_needle) * _PREFIX_MIN_COMPACT_RATIO_NUMERATOR
            + _PREFIX_MIN_COMPACT_RATIO_DENOMINATOR
            - 1
        )
        // _PREFIX_MIN_COMPACT_RATIO_DENOMINATOR,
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
