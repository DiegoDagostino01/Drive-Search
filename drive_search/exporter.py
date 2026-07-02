"""Render and export ranked results: console (rich), CSV, and Excel (openpyxl).

Exported CSV/Excel cells are sanitised against spreadsheet *formula injection*:
snippets, filenames, and locations originate from untrusted files, and a value
beginning with ``= + - @`` (or a control character) could execute when opened in
Excel. Such values are prefixed with a single quote so they stay literal text.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from rich.console import Console
from rich.table import Table

from .config import LOGGER_NAME
from .models import Match

logger = logging.getLogger(LOGGER_NAME)

_HEADERS = [
    "Rank",
    "Filename",
    "Path",
    "Match Type",
    "Score",
    "Snippet",
    "Location",
    "Modified",
    "Size (KB)",
    "Query",
    "Evidence",
]

#: Leading characters a spreadsheet may interpret as the start of a formula.
_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def _sanitize(value: str) -> str:
    """Prefix formula-triggering values with ``'`` so they stay literal text."""
    if value.startswith(_DANGEROUS_PREFIXES):
        return "'" + value
    return value


def _size_kb(size_bytes: int) -> float:
    return round(size_bytes / 1024, 1)


def _modified(match: Match) -> str:
    return match.modified.strftime("%Y-%m-%d %H:%M")


def _row(rank_no: int, match: Match) -> list[object]:
    """Build a sanitised export row (text neutralised, numbers left raw)."""
    return [
        rank_no,
        _sanitize(match.path.name),
        _sanitize(str(match.path)),
        _sanitize(match.match_type),
        round(match.score, 1),
        _sanitize(match.snippet),
        _sanitize(match.location),
        _modified(match),
        _size_kb(match.size_bytes),
        _sanitize(match.query),
        _sanitize(" | ".join(match.evidence)),
    ]


def print_console(results: list[Match], *, console: Console | None = None) -> None:
    """Print a compact, human-readable results table to stdout."""
    console = console or Console()
    if not results:
        console.print("[yellow]No matches found.[/yellow]")
        return

    table = Table(header_style="bold cyan", show_lines=False)
    table.add_column("#", justify="right", style="dim")
    table.add_column("Filename", overflow="fold")
    table.add_column("Type")
    table.add_column("Score", justify="right")
    table.add_column("Snippet", overflow="fold", max_width=60)
    table.add_column("Location")
    table.add_column("Modified")

    for rank_no, match in enumerate(results, start=1):
        table.add_row(
            str(rank_no),
            match.path.name,
            match.match_type,
            f"{match.score:.0f}",
            match.snippet,
            match.location,
            _modified(match),
        )

    console.print(table)
    console.print(f"[green]{len(results)} result(s).[/green]")


def to_csv(results: list[Match], output: Path) -> None:
    """Write all results to a UTF-8 CSV file."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(_HEADERS)
        for rank_no, match in enumerate(results, start=1):
            writer.writerow(_row(rank_no, match))
    logger.info("Wrote %d row(s) to %s", len(results), output)


def to_excel(results: list[Match], output: Path) -> None:
    """Write results to an .xlsx workbook with a frozen, filtered, hyperlinked grid."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Results"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="305496")
    link_font = Font(color="0563C1", underline="single")
    path_col = _HEADERS.index("Path") + 1

    worksheet.append(_HEADERS)
    for col in range(1, len(_HEADERS) + 1):
        cell = worksheet.cell(row=1, column=col)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")

    for rank_no, match in enumerate(results, start=1):
        worksheet.append(_row(rank_no, match))
        path_cell = worksheet.cell(row=rank_no + 1, column=path_col)
        # Hyperlink uses the real path; the displayed (sanitised) text stays safe.
        path_cell.hyperlink = str(match.path)
        path_cell.font = link_font

    worksheet.freeze_panes = "A2"
    last_col = get_column_letter(len(_HEADERS))
    worksheet.auto_filter.ref = f"A1:{last_col}{len(results) + 1}"
    _autosize_columns(worksheet)

    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)
    logger.info("Wrote %d row(s) to %s", len(results), output)


def _autosize_columns(worksheet: Worksheet, *, max_width: int = 80) -> None:
    for col, header in enumerate(_HEADERS, start=1):
        letter = get_column_letter(col)
        widest = len(header)
        for cell in worksheet[letter][1:]:
            if cell.value is not None:
                widest = max(widest, len(str(cell.value)))
        worksheet.column_dimensions[letter].width = min(widest + 2, max_width)
