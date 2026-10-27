"""Qt table model for search results: one row per ``Match``."""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from ..models import Match

COLUMNS = ["Rank", "Query", "Filename", "Type", "Score", "Location", "Modified", "Path"]
PATH_COLUMN = COLUMNS.index("Path")
QUERY_COLUMN = COLUMNS.index("Query")
#: Columns rendered right-aligned (numeric).
_RIGHT_ALIGNED_COLUMNS = {COLUMNS.index("Rank"), COLUMNS.index("Score")}


#: One formatter per column in ``COLUMNS`` order; ``data()`` runs only the requested one.
_CELL_FORMATTERS = (
    lambda rank_no, match: str(rank_no),
    lambda rank_no, match: match.query,
    lambda rank_no, match: match.path.name,
    lambda rank_no, match: match.match_type,
    lambda rank_no, match: f"{match.score:.0f}",
    lambda rank_no, match: match.location,
    lambda rank_no, match: match.modified.strftime("%Y-%m-%d %H:%M"),
    lambda rank_no, match: str(match.path),
)


class ResultsTableModel(QAbstractTableModel):
    """Holds the displayed matches; rank is the 1-based row position."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._matches: list[Match] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._matches)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            row = index.row()
            return _CELL_FORMATTERS[index.column()](row + 1, self._matches[row])
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() in _RIGHT_ALIGNED_COLUMNS:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def headerData(self, section: int, orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section]
        return None

    def append_matches(self, matches: Iterable[Match]) -> None:
        """Append one batch of rows with a single insert notification."""
        batch = list(matches)
        if not batch:
            return
        start = len(self._matches)
        self.beginInsertRows(QModelIndex(), start, start + len(batch) - 1)
        self._matches.extend(batch)
        self.endInsertRows()

    def set_matches(self, matches: Iterable[Match]) -> None:
        """Replace all rows (final ranked results)."""
        self.beginResetModel()
        self._matches = list(matches)
        self.endResetModel()

    def clear(self) -> None:
        self.set_matches([])

    def match_at(self, row: int) -> Match | None:
        if 0 <= row < len(self._matches):
            return self._matches[row]
        return None
