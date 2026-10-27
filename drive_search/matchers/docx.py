"""DOCX matcher using zipfile + lxml: body paragraphs and table cells.

Mirrors python-docx 1.2 semantics (``Paragraph.text``, ``Run.text``,
``Hyperlink.text``, ``_Cell.text`` and ``_Row.cells``) so segment output matches
the previous implementation. Only direct children are read, as python-docx does.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from lxml import etree

from ..config import DOCX_EXTENSIONS
from ._ooxml import W_NS, open_package, parse_xml, read_part
from .base import ContentMatcher, Segment

_W = f"{{{W_NS}}}"


def _run_text(run: etree._Element) -> str:
    parts: list[str] = []
    for child in run:
        tag = child.tag
        if tag == _W + "t":
            parts.append(child.text or "")
        elif tag in (_W + "tab", _W + "ptab"):
            parts.append("\t")
        elif tag == _W + "cr":
            parts.append("\n")
        elif tag == _W + "br":
            parts.append("\n" if child.get(_W + "type", "textWrapping") == "textWrapping" else "")
        elif tag == _W + "noBreakHyphen":
            parts.append("-")
    return "".join(parts)


def _paragraph_text(paragraph: etree._Element) -> str:
    parts: list[str] = []
    for child in paragraph:
        if child.tag == _W + "r":
            parts.append(_run_text(child))
        elif child.tag == _W + "hyperlink":
            parts.append("".join(_run_text(r) for r in child if r.tag == _W + "r"))
    return "".join(parts)


def _cell_text(tc: etree._Element) -> str:
    return "\n".join(_paragraph_text(p) for p in tc if p.tag == _W + "p")


def _grid_span(tc: etree._Element) -> int:
    span = tc.find(f"{_W}tcPr/{_W}gridSpan")
    return 1 if span is None else int(span.get(_W + "val", "1"))


def _is_continue(tc: etree._Element) -> bool:
    merge = tc.find(f"{_W}tcPr/{_W}vMerge")
    return merge is not None and merge.get(_W + "val", "continue") == "continue"


def _grid_before(tr: etree._Element) -> int:
    node = tr.find(f"{_W}trPr/{_W}gridBefore")
    return 0 if node is None else int(node.get(_W + "val", "0"))


def _table_segments(table: etree._Element, t_index: int) -> Iterator[Segment]:
    previous: dict[int, tuple[str, int]] | None = None  # grid offset -> (text, span)
    for r_index, tr in enumerate(table.findall(_W + "tr"), start=1):
        resolved: dict[int, tuple[str, int]] = {}
        grid = _grid_before(tr)
        row_values: list[str] = []
        c_index = 0
        for tc in tr.findall(_W + "tc"):
            offset = grid
            span = _grid_span(tc)
            grid += span
            if _is_continue(tc):
                # Vertical-merge continuation: repeat the cell above; orphans read as empty.
                text, root_span = previous[offset] if previous and offset in previous else ("", span)
            else:
                text, root_span = _cell_text(tc), span
            resolved[offset] = (text, root_span)
            for _ in range(root_span):
                c_index += 1
                value = text.strip()
                if value:
                    row_values.append(value)
                    yield value, f"table {t_index} row {r_index} col {c_index}"
        if len(row_values) >= 2:
            yield " | ".join(row_values), f"table {t_index} row {r_index}"
        previous = resolved


class DocxMatcher(ContentMatcher):
    """Yield paragraph and table-cell text with descriptive locations."""

    extensions = DOCX_EXTENSIONS

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        with open_package(data) as package:
            root = parse_xml(read_part(package, "word/document.xml"))
        body = root.find(_W + "body")
        if body is None:
            return
        for p_index, paragraph in enumerate(body.findall(_W + "p"), start=1):
            text = _paragraph_text(paragraph)
            if text:
                yield text, f"paragraph {p_index}"
        for t_index, table in enumerate(body.findall(_W + "tbl"), start=1):
            yield from _table_segments(table, t_index)
