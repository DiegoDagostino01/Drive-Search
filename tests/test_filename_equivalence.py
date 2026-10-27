"""Equivalence of the cached FilenameMatcher against the pre-cache implementation."""
from __future__ import annotations

import random
import unittest
from pathlib import Path
from unittest.mock import patch

from drive_search.config import (
    SCORE_FILENAME_EXACT,
    SCORE_FILENAME_PARTIAL,
    SCORE_PATH_PARTIAL,
    strictness_by_label,
)
from drive_search.matchers import filename as filename_module
from drive_search.matchers.base import normalize_identifier
from drive_search.matchers.filename import (
    FilenameMatcher,
    _could_contain_identifier,
    _looks_like_identifier_cached,
    _matching_folder,
    _normalize_identifier_cached,
    _qualifying_prefix,
    _whole_word_pattern,
)
from drive_search.models import FileEntry, Match, SearchQuery, parse_query

LABELS = ("Exact", "Strict", "Balanced", "Relaxed", None)
RAW_QUERIES = (
    "39-0097-5QTP",
    "39 0097 5QTP",
    "3900975QTP",
    "558-2-30196",
    "5582030196",
    "558230196",
    "ID285TH12",
    "ID284TH1",
    "ID-285-TH1",
    "G",
    "g",
    "meeting",
    "reprime",
    '"delivery pressure"',
    "report 39-0097",
    "ID285 report",
    "39-0097-5QTP ID285",
    "ABCDEFGH",
    "Reports",
    "legacy",
    "x",
    "a.b",
)


def _oracle_search_all(matcher: FilenameMatcher, entry: FileEntry, queries) -> list[Match]:
    """The uncached ``search_all`` as it stood at HEAD, used as the reference."""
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
        normalized_name = None
        normalized_stem = None
        normalized_parent = None
        for needle in query.needles:
            needle_cmp = needle if cs else needle.casefold()
            is_identifier = _looks_like_identifier_cached(needle)
            normalized_needle = ""
            if is_identifier:
                normalized_needle = _normalize_identifier_cached(needle, cs)
            whole_word_pattern = (
                _whole_word_pattern(needle, cs) if matcher._whole_word else None
            )
            if matcher._whole_word and whole_word_pattern is None:
                continue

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
                        score=SCORE_FILENAME_EXACT if exact else SCORE_FILENAME_PARTIAL,
                        snippet=name,
                        location="filename",
                        modified=modified,
                        size_bytes=size,
                        needle=needle,
                        query=query.raw,
                    )
                )
                continue

            if whole_word_pattern is not None:
                parent_matches = whole_word_pattern.search(parent_text) is not None
            else:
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
                folder_location = _matching_folder(
                    path, needle, case_sensitive=cs, pattern=whole_word_pattern
                )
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

            if not is_identifier or not matcher._allow_partial:
                continue

            name_prefix = ""
            prefix_anchor = normalized_needle[0]
            if prefix_anchor in name_cmp:
                name_prefix = _qualifying_prefix(
                    name,
                    needle,
                    case_sensitive=query.case_sensitive,
                    known_identifier=True,
                    min_chars=matcher._min_prefix_chars,
                    min_ratio=matcher._min_prefix_ratio,
                )
            if name_prefix:
                matches.append(
                    Match(
                        path=path,
                        match_type="filename",
                        score=SCORE_FILENAME_PARTIAL * len(name_prefix) / len(needle),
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
                    min_chars=matcher._min_prefix_chars,
                    min_ratio=matcher._min_prefix_ratio,
                )
            if folder_prefix:
                matches.append(
                    Match(
                        path=path,
                        match_type="folder",
                        score=SCORE_PATH_PARTIAL * len(folder_prefix) / len(needle),
                        snippet=name,
                        location=f"folder ~ {folder_prefix}",
                        modified=modified,
                        size_bytes=size,
                        needle=needle,
                        query=query.raw,
                    )
                )
    return matches


_ROOTS = ("C:\\", "\\\\server\\share\\", "D:\\data\\", "T:\\", "C:\\Deep\\Tree\\")
_FOLDERS = (
    "39-0097-5QTP", "39 0097 5QTP", "390097 5QTP", "39_0097_5QTP", "39-0097-5q",
    "39-0097-5Q candidate", "ID285TH1", "ID-285-TH1", "ID285TH12", "558-2-30196",
    "558/2/30196", "558 2 30196", "558-2-30196 drawing", "meeting", "g", "G",
    "Reports", "x", "39-00 legacy", "reprime", "ABCDEFGH", "a.b", "ÄÖ-ü",
    "Legacy Project", "ID284TH1", "report",
)
_FILES = (
    "39-0097-5QTP.pdf", "39-0097-5QTP", "ID285TH1_report.txt", "558 2 30196.txt",
    "G.txt", "meeting.doc", "report.pdf", ".bashrc", "a.", "noext",
    "39-0097-5Q candidate.pdf", "ID285TH12.txt", "39-00 legacy project.pdf",
    "reprime_log.txt", "558-2-30196.pdf", "ID-284-TH1 thermistor.pdf",
)


def _entry(path_text: str) -> FileEntry:
    return FileEntry(path=Path(path_text), size_bytes=7, mtime=1_700_000_000.0)


def _random_paths(rng: random.Random, count: int, parent_pool: int) -> list[str]:
    parents = []
    for _ in range(parent_pool):
        root = rng.choice(_ROOTS)
        depth = rng.randint(0, 5)
        parts = [rng.choice(_FOLDERS) for _ in range(depth)]
        parents.append(root + "\\".join(parts))
    paths = []
    for _ in range(count):
        parent = rng.choice(parents)
        name = rng.choice(_FILES)
        sep = "" if parent.endswith("\\") else "\\"
        paths.append(parent + sep + name)
    return paths


def _query_sets(rng: random.Random) -> list[list[SearchQuery]]:
    sets: list[list[SearchQuery]] = []
    for _ in range(6):
        queries = []
        for raw in rng.sample(RAW_QUERIES, rng.randint(1, 3)):
            queries.append(parse_query(raw, case_sensitive=rng.random() < 0.3))
        sets.append(queries)
    return sets


class FilenameEquivalenceTests(unittest.TestCase):
    def _assert_equivalent(self, matcher: FilenameMatcher, entries, query_sets) -> None:
        for queries in query_sets:
            actual = [m for e in entries for m in matcher.search_all(e, queries)]
            expected = [m for e in entries for m in _oracle_search_all(matcher, e, queries)]
            self.assertEqual(actual, expected, [q.raw for q in queries])

    def test_random_corpus_matches_oracle_for_every_strictness(self) -> None:
        rng = random.Random(20240601)
        paths = _random_paths(rng, count=1500, parent_pool=120)
        entries = [_entry(p) for p in paths]
        query_sets = _query_sets(rng)
        for label in LABELS:
            strictness = strictness_by_label(label) if label else None
            with self.subTest(strictness=label):
                self._assert_equivalent(FilenameMatcher(strictness), entries, query_sets)

    def test_repeated_parent_and_interleaved_order_hit_cache(self) -> None:
        # Same parent revisited with other parents in between: cache hits must not
        # change any result, including for case-variant parent strings.
        base = "T:\\share\\39-0097-5QTP\\sub"
        variants = [base, base.upper(), base.replace("\\", "/"), "T:\\share\\39 0097 5QTP\\sub"]
        names = ["a.pdf", "39-0097-5QTP.pdf", "report.pdf", "G.txt"]
        entries = [_entry(f"{v}\\{n}") for v in variants for n in names]
        entries = entries + list(reversed(entries)) + entries
        query_sets = [
            [parse_query("39-0097-5QTP")],
            [parse_query("39-0097-5QTP", case_sensitive=True), parse_query("g")],
        ]
        for label in LABELS:
            strictness = strictness_by_label(label) if label else None
            with self.subTest(strictness=label):
                self._assert_equivalent(FilenameMatcher(strictness), entries, query_sets)

    def test_eviction_with_tiny_cache_stays_equivalent(self) -> None:
        rng = random.Random(7)
        entries = [_entry(p) for p in _random_paths(rng, count=800, parent_pool=60)]
        query_sets = _query_sets(rng)
        with patch.object(filename_module, "_PARENT_CACHE_MAX", 2):
            matcher = FilenameMatcher()
            self._assert_equivalent(matcher, entries, query_sets)
            self.assertLessEqual(len(matcher._parent_cache), 2)

    def test_cache_is_bounded_by_default_maxsize(self) -> None:
        matcher = FilenameMatcher()
        queries = [parse_query("39-0097-5QTP")]
        total = filename_module._PARENT_CACHE_MAX + 300
        for index in range(total):
            matcher.search_all(_entry(f"T:\\bulk\\dir{index:05d}\\39-0097-5QTP.pdf"), queries)
        self.assertEqual(len(matcher._parent_cache), filename_module._PARENT_CACHE_MAX)
        # The oldest parents were evicted, the newest retained.
        self.assertNotIn("T:\\bulk\\dir00000", matcher._parent_cache)
        self.assertIn(f"T:\\bulk\\dir{total - 1:05d}", matcher._parent_cache)


if __name__ == "__main__":
    unittest.main()
