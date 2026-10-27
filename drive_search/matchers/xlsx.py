"""XLSX matcher using python-calamine (Rust): one segment per non-empty cell.

Values are normalised to match the previous openpyxl output: integral floats
below 1e15 print without ``.0``, a midnight ``date`` prints as a midnight
``datetime``. calamine renders error cells (``#N/A``, ``#DIV/0!`` ...) as ``''``,
so their text is recovered from the sheet XML.
"""
from __future__ import annotations

import datetime as dt
import io
import posixpath
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from lxml import etree
from openpyxl.utils import coordinate_to_tuple, get_column_letter
from python_calamine import CalamineWorkbook, SheetTypeEnum

from ..config import XLSX_EXTENSIONS
from . import _ooxml
from ._ooxml import PKG_REL_NS, R_NS, parse_xml, read_part
from .base import ContentMatcher, Segment

_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_ERROR_MARKER = b't="e"'
_CHUNK = 1 << 20


def _cell_text(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    elif isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        value = dt.datetime.combine(value, dt.time())
    return str(value).strip()


def _sheet_parts(package: zipfile.ZipFile) -> dict[str, str]:
    """Worksheet name -> part name, via ``workbook.xml`` and its relationships."""
    workbook = parse_xml(read_part(package, "xl/workbook.xml"))
    rels = parse_xml(read_part(package, "xl/_rels/workbook.xml.rels"))
    targets = {
        rel.get("Id"): rel.get("Target")
        for rel in rels.findall(f"{{{PKG_REL_NS}}}Relationship")
    }
    parts: dict[str, str] = {}
    for sheet in workbook.iter(_S + "sheet"):
        target = targets[sheet.get(f"{{{R_NS}}}id")]
        if target.startswith("/"):
            parts[sheet.get("name")] = target[1:]
        else:
            parts[sheet.get("name")] = posixpath.normpath(posixpath.join("xl", target))
    return parts


def _chunks(package: zipfile.ZipFile, info: zipfile.ZipInfo, budget: list[int]) -> Iterator[bytes]:
    """Yield a member's bytes, charging the actual decompressed size to ``budget``."""
    with package.open(info) as fh:
        while chunk := fh.read(_CHUNK):
            budget[0] += len(chunk)
            if budget[0] > _ooxml.MAX_PART_BYTES:
                raise ValueError(f"{info.filename!r} exceeds the decompressed size cap")
            yield chunk


def _error_cells(package: zipfile.ZipFile, info: zipfile.ZipInfo) -> dict[tuple[int, int], str]:
    """1-based ``(row, col)`` -> error text for every ``t="e"`` cell in one sheet."""
    parser = etree.XMLPullParser(
        events=("start", "end"),
        tag=(_S + "c", _S + "row"),
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
    )
    errors: dict[tuple[int, int], str] = {}
    row = col = 0  # running position: r attributes are optional in the spec
    for chunk in _chunks(package, info, [0]):
        parser.feed(chunk)
        for event, element in parser.read_events():
            if element.tag == _S + "row":
                if event == "start":
                    row, col = int(element.get("r") or row + 1), 0
                else:
                    element.clear()
            elif event == "end":
                if element.get("r"):
                    row, col = coordinate_to_tuple(element.get("r"))
                else:
                    col += 1
                if element.get("t") == "e":
                    errors[(row, col)] = element.findtext(_S + "v", default="")
                while element.getprevious() is not None:  # keep memory flat
                    del element.getparent()[0]
    return errors


def _sheet_errors(package: zipfile.ZipFile) -> dict[str, dict[tuple[int, int], str]]:
    """Error cells per sheet name, for sheets that contain any.

    calamine trusts zip headers, so this streams every member once through a shared
    byte budget before calamine opens the archive: the actual decompressed bytes are
    capped, not just the declared sizes.
    """
    infos = package.infolist()
    if sum(info.file_size for info in infos) > _ooxml.MAX_PART_BYTES:
        raise ValueError("workbook declares more than the decompressed size cap")
    for info in infos:
        if info.compress_size and info.file_size / info.compress_size > _ooxml.MAX_COMPRESSION_RATIO:
            raise ValueError(f"{info.filename!r} has suspicious compression ratio")

    names_by_part = {part: name for name, part in _sheet_parts(package).items()}
    budget = [0]
    flagged: list[zipfile.ZipInfo] = []
    # Every member is read, not just sheets: a CRC-valid full read proves calamine
    # (which trusts the same headers) decompresses no more than the declared sizes.
    for info in infos:
        tail = b""
        found = False
        for chunk in _chunks(package, info, budget):
            if info.filename in names_by_part and not found:
                window = tail + chunk
                found = _ERROR_MARKER in window
                tail = window[-(len(_ERROR_MARKER) - 1):]
        if found and info.filename in names_by_part:
            flagged.append(info)
    return {names_by_part[info.filename]: _error_cells(package, info) for info in flagged}


def _apply_errors(rows: list[list[Any]], top: int, left: int, errors: dict[tuple[int, int], str]) -> None:
    for (row, col), text in errors.items():
        r, c = row - top - 1, col - left - 1
        if 0 <= r < len(rows) and 0 <= c < len(rows[r]):
            rows[r][c] = text


class XlsxMatcher(ContentMatcher):
    """Yield each non-empty cell's value with a ``sheet 'X' cell B12`` location.

    Only worksheets are read (chart and dialog sheets are skipped, hidden sheets
    are included). Cached formula values are read, not formulas.
    """

    extensions = XLSX_EXTENSIONS

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            errors_by_sheet = _sheet_errors(package)
        buffer = io.BytesIO(data)  # kept alive for the workbook's lifetime
        workbook = CalamineWorkbook.from_filelike(buffer)
        try:
            for meta in workbook.sheets_metadata:
                if meta.typ != SheetTypeEnum.WorkSheet:
                    continue
                title = meta.name
                sheet = workbook.get_sheet_by_name(title)
                rows = sheet.to_python(skip_empty_area=True)
                if not rows:
                    continue
                # skip_empty_area trims leading blank rows/columns; sheet.start restores them.
                top, left = sheet.start
                if title in errors_by_sheet:
                    _apply_errors(rows, top, left, errors_by_sheet[title])
                for row_offset, row in enumerate(rows):
                    row_index = top + row_offset + 1
                    row_values: list[str] = []
                    for col_offset, value in enumerate(row):
                        text = _cell_text(value)
                        if text:
                            row_values.append(text)
                            column = get_column_letter(left + col_offset + 1)
                            yield text, f"sheet '{title}' cell {column}{row_index}"
                    if len(row_values) >= 2:
                        yield " | ".join(row_values), f"sheet '{title}' row {row_index}"
                        label = row_values[0]
                        value = " | ".join(row_values[1:])
                        yield f"{label} = {value}", f"sheet '{title}' row {row_index} label/value"
        finally:
            workbook.close()

