"""Unit tests for the results table model (headless Qt)."""
from __future__ import annotations

import os
import unittest
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QApplication

from drive_search.gui.results_model import COLUMNS, ResultsTableModel
from drive_search.models import Match


def _match(name: str, score: float = 50.0) -> Match:
    return Match(
        path=Path("C:/data") / name,
        match_type="filename",
        score=score,
        snippet="",
        location="page 1",
        modified=datetime(2024, 3, 5, 14, 7),
        size_bytes=10,
        query="valve",
    )


class ResultsTableModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = QApplication.instance() or QApplication([])
        self.model = ResultsTableModel()

    def _cell(self, row: int, col: int):
        return self.model.data(self.model.index(row, col), Qt.ItemDataRole.DisplayRole)

    def test_append_batches_accumulate_rows(self) -> None:
        self.model.append_matches([_match("a.pdf"), _match("b.pdf")])
        self.model.append_matches([_match("c.pdf")])
        self.assertEqual(self.model.rowCount(), 3)
        self.assertEqual(self._cell(2, COLUMNS.index("Filename")), "c.pdf")

    def test_append_emits_one_insert_per_batch(self) -> None:
        inserted: list[tuple[int, int]] = []
        self.model.rowsInserted.connect(lambda _p, first, last: inserted.append((first, last)))
        self.model.append_matches([_match("a.pdf"), _match("b.pdf")])
        self.model.append_matches([_match("c.pdf")])
        self.assertEqual(inserted, [(0, 1), (2, 2)])

    def test_append_empty_batch_is_noop(self) -> None:
        self.model.append_matches([])
        self.assertEqual(self.model.rowCount(), 0)

    def test_set_matches_resets_model(self) -> None:
        self.model.append_matches([_match("old.pdf")])
        resets: list[bool] = []
        self.model.modelReset.connect(lambda: resets.append(True))
        self.model.set_matches([_match("x.pdf"), _match("y.pdf")])
        self.assertEqual(resets, [True])
        self.assertEqual(self.model.rowCount(), 2)
        self.assertEqual(self._cell(0, COLUMNS.index("Filename")), "x.pdf")

    def test_clear_empties_model(self) -> None:
        self.model.append_matches([_match("a.pdf")])
        self.model.clear()
        self.assertEqual(self.model.rowCount(), 0)

    def test_data_formats_every_column(self) -> None:
        self.model.set_matches([_match("valve.pdf", score=87.6)])
        expected = {
            "Rank": "1",
            "Query": "valve",
            "Filename": "valve.pdf",
            "Type": "filename",
            "Score": "88",
            "Location": "page 1",
            "Modified": "2024-03-05 14:07",
            "Path": str(Path("C:/data") / "valve.pdf"),
        }
        self.assertEqual(
            [self._cell(0, col) for col in range(len(COLUMNS))],
            [expected[name] for name in COLUMNS],
        )

    def test_rank_follows_row_order_across_batches(self) -> None:
        self.model.append_matches([_match("a.pdf")])
        self.model.append_matches([_match("b.pdf")])
        self.assertEqual(self._cell(1, COLUMNS.index("Rank")), "2")

    def test_numeric_columns_are_right_aligned(self) -> None:
        self.model.set_matches([_match("a.pdf")])
        align = self.model.data(
            self.model.index(0, COLUMNS.index("Score")),
            Qt.ItemDataRole.TextAlignmentRole,
        )
        self.assertTrue(align & Qt.AlignmentFlag.AlignRight)
        name_align = self.model.data(
            self.model.index(0, COLUMNS.index("Filename")),
            Qt.ItemDataRole.TextAlignmentRole,
        )
        self.assertIsNone(name_align)

    def test_header_labels_match_column_order(self) -> None:
        labels = [
            self.model.headerData(col, Qt.Orientation.Horizontal) for col in range(len(COLUMNS))
        ]
        self.assertEqual(labels, COLUMNS)

    def test_row_order_matches_insertion_order(self) -> None:
        self.model.append_matches([_match("first.pdf"), _match("second.pdf")])
        self.assertEqual(self._cell(0, COLUMNS.index("Filename")), "first.pdf")
        self.assertEqual(self._cell(1, COLUMNS.index("Filename")), "second.pdf")

    def test_match_at_returns_row_or_none(self) -> None:
        first = _match("a.pdf")
        self.model.set_matches([first])
        self.assertIs(self.model.match_at(0), first)
        self.assertIsNone(self.model.match_at(1))
        self.assertIsNone(self.model.match_at(-1))

    def test_invalid_index_returns_none(self) -> None:
        self.assertIsNone(self.model.data(QModelIndex()))


if __name__ == "__main__":
    unittest.main()
