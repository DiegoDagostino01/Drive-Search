"""Framework-independent coordinator between the GUI and the search engine.

Contains no PySide6 types, so it can be unit-tested without a display. It
validates user input, invokes :func:`drive_search.main.run_search`, and returns
plain data the widgets can render.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from ..config import (
    DEFAULT_MATCH_STRICTNESS,
    LOGGER_NAME,
    extensions_for_categories,
    strictness_by_label,
)
from ..main import CancelCallback, MatchCallback, ProgressCallback, run_search
from ..models import Match, parse_queries
from ..paths import is_directory, path_exists

logger = logging.getLogger(LOGGER_NAME)


@dataclass(slots=True)
class SearchRequest:
    """User-entered search parameters collected by the UI."""

    directories: list[str]
    query: str
    search_contents: bool = False
    case_sensitive: bool = False
    #: Selected file-type category names (see ``FILE_TYPE_CATEGORIES``); an empty
    #: list means "all file types" (no restriction).
    file_types: list[str] = field(default_factory=list)
    #: Explicitly chosen extensions (e.g. ``".pdf"``); combined with any
    #: ``file_types`` above. Empty means no extension restriction from here.
    file_extensions: list[str] = field(default_factory=list)
    #: Name of the match-strictness level (see ``MATCH_STRICTNESS_LEVELS``); how
    #: much of an engineering identifier must be present for a partial match.
    strictness: str = DEFAULT_MATCH_STRICTNESS
    #: Maximum results kept after ranking (per query); 0 or less means unlimited.
    top: int = 1000


@dataclass(slots=True)
class SearchOutcome:
    """Result of a search: ``results`` plus error/cancellation status."""

    results: list[Match] = field(default_factory=list)
    error: str | None = None
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None


class SearchViewModel:
    """Validates input and runs searches, returning plain ``SearchOutcome`` data."""

    def run(
        self,
        request: SearchRequest,
        on_progress: ProgressCallback | None = None,
        should_cancel: CancelCallback | None = None,
        on_match: MatchCallback | None = None,
    ) -> SearchOutcome:
        roots: list[Path] = []
        for directory in request.directories:
            directory = directory.strip()
            if not directory:
                continue
            candidate = Path(directory).expanduser()
            if path_exists(candidate) and is_directory(candidate):
                roots.append(candidate)
        if not roots:
            return SearchOutcome(
                error="Please choose at least one folder that exists."
            )

        queries = parse_queries(request.query, case_sensitive=request.case_sensitive)
        if not queries:
            return SearchOutcome(error="Please enter something to search for.")

        extensions = extensions_for_categories(request.file_types)
        if request.file_extensions:
            explicit = frozenset(request.file_extensions)
            extensions = explicit if extensions is None else extensions | explicit

        try:
            results = run_search(
                queries=queries,
                roots=roots,
                extensions=extensions,
                content=request.search_contents,
                top=request.top if request.top > 0 else None,
                show_progress=False,
                on_progress=on_progress,
                should_cancel=should_cancel,
                on_match=on_match,
                strictness=strictness_by_label(request.strictness),
            )
        except Exception:  # noqa: BLE001 - show a friendly message, log the detail
            logger.exception("Search failed for %s", roots)
            return SearchOutcome(
                error="The search could not be completed. Please check the "
                "folders and try again."
            )
        cancelled = should_cancel() if should_cancel is not None else False
        return SearchOutcome(results=results, cancelled=cancelled)

    def export(self, outcome: SearchOutcome, output: Path) -> None:
        """Write ``outcome`` to CSV or Excel, chosen by the file suffix."""
        from ..exporter import to_csv, to_excel

        if output.suffix.lower() == ".csv":
            to_csv(outcome.results, output)
        else:
            to_excel(outcome.results, output)


def format_duration(seconds: float) -> str:
    """Render a short, human-friendly duration like ``45s`` or ``2m 05s``."""
    total_seconds = int(round(max(0.0, seconds)))
    if total_seconds < 60:
        return f"{total_seconds}s"
    minutes, secs = divmod(total_seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def eta_text(processed: int, total: int, elapsed: float) -> str:
    """Return an ``about X left`` ETA string, or a placeholder when too early."""
    if processed <= 0 or total <= 0:
        return ""
    if elapsed < 0.5 or processed < 3:
        return "  \u00b7 estimating time\u2026"
    rate = processed / elapsed
    if rate <= 0:
        return ""
    remaining = max(0, total - processed)
    return f"  \u00b7 about {format_duration(remaining / rate)} left"


def shorten_path(path: str, max_parts: int = 4) -> str:
    """Return a compact tail of a path (its last ``max_parts`` components).

    Keeps long network paths readable in a fixed-width label, e.g.
    ``\u2026\\Analysis_03_06_2019\\..._Results.xlsx``.
    """
    parts = [part for part in path.replace("/", "\\").split("\\") if part]
    if len(parts) <= max_parts:
        return path
    return "\u2026\\" + "\\".join(parts[-max_parts:])
