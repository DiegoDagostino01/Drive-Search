"""Background worker that runs a search off the UI thread."""
from __future__ import annotations

import logging
import threading
import time

from PySide6.QtCore import QThread, Signal

from ..config import LOGGER_NAME
from ..models import Match, SearchProgress
from .viewmodel import SearchOutcome, SearchRequest, SearchViewModel

logger = logging.getLogger(LOGGER_NAME)

#: Minimum seconds between progress signals (caps cross-thread UI updates).
_PROGRESS_INTERVAL = 0.08
#: Minimum seconds between breadcrumb log lines (a post-mortem trail on a crash).
_LOG_INTERVAL = 5.0
#: Throttle for streamed match batches (seconds since last emit, or batch size).
_MATCH_INTERVAL = 0.1
_MATCH_BATCH = 200


class SearchWorker(QThread):
    """Runs one search on a worker thread and emits progress plus the result.

    Keeping the search off the UI thread stops the window from freezing while a
    large or network drive is scanned. The per-file progress callbacks are
    throttled before being emitted as ``progressed`` signals so the UI is not
    flooded on large trees.
    """

    completed = Signal(object)  # emits a SearchOutcome
    progressed = Signal(object)  # emits a SearchProgress
    matched = Signal(object)  # emits a list[Match] of newly found results

    def __init__(
        self,
        viewmodel: SearchViewModel,
        request: SearchRequest,
        parent: object | None = None,
    ) -> None:
        super().__init__(parent)
        self._viewmodel = viewmodel
        self._request = request
        self._cancel = threading.Event()
        self._last_emit = 0.0
        self._last_phase: str | None = None
        self._match_buffer: list[Match] = []
        self._last_match_emit = 0.0
        self._last_log = 0.0

    def run(self) -> None:  # executed on the worker thread
        request = self._request
        logger.info(
            "Search started (content=%s, case_sensitive=%s, types=%s): %r in %s",
            request.search_contents,
            request.case_sensitive,
            request.file_extensions or "all",
            request.query,
            request.directories,
        )
        try:
            outcome = self._viewmodel.run(
                request,
                on_progress=self._emit_progress,
                should_cancel=self._cancel.is_set,
                on_match=self._emit_match,
            )
        except Exception:  # noqa: BLE001 - last-resort guard; viewmodel already catches
            logger.exception("Search worker crashed")
            outcome = SearchOutcome(
                error="The search stopped unexpectedly. See the log file for details."
            )
        if outcome.error:
            logger.warning("Search ended with error: %s", outcome.error)
        else:
            logger.info(
                "Search finished: %d result(s)%s",
                len(outcome.results),
                " (cancelled)" if outcome.cancelled else "",
            )
        self.completed.emit(outcome)

    def stop(self) -> None:
        """Request cancellation; the search returns the results found so far."""
        self._cancel.set()

    def _emit_progress(self, progress: SearchProgress) -> None:
        now = time.monotonic()
        if now - self._last_log >= _LOG_INTERVAL:
            self._last_log = now
            total = f"/{progress.total}" if progress.total else ""
            logger.info(
                "%s %s%s | %s",
                progress.phase,
                progress.processed,
                total,
                progress.current or "",
            )
        phase_changed = progress.phase != self._last_phase
        is_final = progress.total is not None and progress.processed >= progress.total
        if phase_changed or is_final or (now - self._last_emit) >= _PROGRESS_INTERVAL:
            self._last_emit = now
            self._last_phase = progress.phase
            self.progressed.emit(progress)

    def _emit_match(self, new_matches: list[Match]) -> None:
        self._match_buffer.extend(new_matches)
        now = time.monotonic()
        if (
            now - self._last_match_emit >= _MATCH_INTERVAL
            or len(self._match_buffer) >= _MATCH_BATCH
        ):
            self._last_match_emit = now
            batch = self._match_buffer
            self._match_buffer = []
            self.matched.emit(batch)
