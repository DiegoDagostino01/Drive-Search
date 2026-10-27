"""Relevance scoring: aggregate raw matches into one ranked result per file."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from .config import RECENCY_DAYS, SCORE_CONTENT_CAP, SCORE_RECENCY_BOOST
from .models import Match, SearchQuery


def rank(
    matches: list[Match],
    query: SearchQuery,
    *,
    top: int | None = None,
    now: datetime | None = None,
) -> list[Match]:
    """Collapse raw matches into one representative, scored ``Match`` per file.

    Per-file score = best filename signal (exact 100 / partial 50)
    + content (10 per occurrence, capped at 50)
    + recency (+5 if modified within ``RECENCY_DAYS``) + conservative stacked
    evidence bonuses when independent filename/folder/content signals agree.

    AND semantics: a file is kept only when every query needle is covered by its
    filename and/or content matches. Results are sorted by score (desc) then by
    modified time (desc); ``top`` truncates the list when given.
    """
    return _rank_one(matches, query, top=top, now=now or datetime.now())


def rank_multi(
    matches: list[Match],
    queries: Sequence[SearchQuery],
    *,
    top: int | None = None,
    now: datetime | None = None,
) -> list[Match]:
    """Rank ``matches`` independently for each query in ``queries``.

    Matches are grouped by the query they satisfied (``Match.query``); each query
    is ranked on its own (its own AND coverage and ``top`` limit), and the groups
    are concatenated in the order the queries were given. A file matching several
    queries appears once per matched query, each tagged with that query.
    """
    now = now or datetime.now()
    by_query: dict[str, list[Match]] = defaultdict(list)
    for match in matches:
        by_query[match.query].append(match)

    results: list[Match] = []
    for query in queries:
        results.extend(
            _rank_one(by_query.get(query.raw, []), query, top=top, now=now)
        )
    return results


def _rank_one(
    matches: list[Match],
    query: SearchQuery,
    *,
    top: int | None,
    now: datetime,
) -> list[Match]:
    """Rank a single query's matches into one representative result per file."""
    recency_cutoff = now - timedelta(days=RECENCY_DAYS)
    required = set(query.needles)

    by_path: dict[Path, list[Match]] = defaultdict(list)
    for match in matches:
        by_path[match.path].append(match)

    results: list[Match] = []
    for path, group in by_path.items():
        covered = {m.needle for m in group if m.needle}
        if required and not required.issubset(covered):
            continue

        # A "folder" hit (needle in a parent folder name) is a name-level signal
        # like a filename hit, just lower-scored, so group them together.
        filename_hits = [m for m in group if m.match_type in ("filename", "folder")]
        content_hits = [m for m in group if m.match_type == "content"]

        filename_score = max((m.score for m in filename_hits), default=0.0)
        content_score = min(sum(m.score for m in content_hits), SCORE_CONTENT_CAP)
        modified = group[0].modified
        recency = SCORE_RECENCY_BOOST if modified >= recency_cutoff else 0.0
        has_filename = any(m.match_type == "filename" for m in group)
        has_folder = any(m.match_type == "folder" for m in group)
        has_content = bool(content_hits)

        stack_bonus = 0.0
        if has_filename and has_content:
            stack_bonus += 10.0
        if has_folder and has_content:
            stack_bonus += 8.0
        if has_filename and has_folder and has_content:
            stack_bonus += 5.0

        evidence: list[str] = []
        for hit in filename_hits:
            if hit.match_type == "filename":
                evidence.append(f"filename matched {hit.needle!r}: {hit.snippet}")
            elif hit.match_type == "folder":
                evidence.append(f"folder matched {hit.needle!r}: {hit.location}")
        # Round-robin one line per needle (first-seen order) so every covered needle is shown.
        hits_by_needle: dict[str, list[Match]] = defaultdict(list)
        for hit in content_hits:
            hits_by_needle[hit.needle].append(hit)
        shown_content = [
            hits[round_index]
            for round_index in range(max((len(h) for h in hits_by_needle.values()), default=0))
            for hits in hits_by_needle.values()
            if round_index < len(hits)
        ][:5]
        for hit in shown_content:
            evidence.append(
                f"content matched {hit.needle!r} at {hit.location}: {hit.snippet}"
            )
        if recency:
            evidence.append("recent file boost applied")

        # Prefer a content hit for the displayed snippet/location/type (more
        # informative); fall back to the filename hit when there is no content.
        representative = content_hits[0] if content_hits else filename_hits[0]
        results.append(
            Match(
                path=path,
                match_type=representative.match_type,
                score=filename_score + content_score + recency + stack_bonus,
                snippet=representative.snippet,
                location=representative.location,
                modified=modified,
                size_bytes=group[0].size_bytes,
                query=query.raw,
                evidence=evidence,
            )
        )

    results.sort(key=lambda m: (m.score, m.modified), reverse=True)
    return results[:top] if top is not None else results
