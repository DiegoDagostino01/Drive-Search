"""PPTX matcher using zipfile + lxml: text frames and tables, per slide.

Mirrors python-pptx 1.0 semantics (slide order from ``sldIdLst``, top-level
``spTree`` shapes only, ``TextFrame.text``, ``Paragraph.text`` and table cells).
"""
from __future__ import annotations

import posixpath
from collections.abc import Iterator
from pathlib import Path

from lxml import etree

from ..config import PPTX_EXTENSIONS
from ._ooxml import A_NS, P_NS, PKG_REL_NS, R_NS, open_package, parse_xml, read_part
from .base import ContentMatcher, Segment

_P = f"{{{P_NS}}}"
_A = f"{{{A_NS}}}"
_R = f"{{{R_NS}}}"
_TABLE_URI = "http://schemas.openxmlformats.org/drawingml/2006/table"


def _paragraph_text(paragraph: etree._Element) -> str:
    """Concatenate ``a:r`` / ``a:fld`` text and ``a:br`` as vertical tab, in order."""
    parts: list[str] = []
    for child in paragraph:
        if child.tag in (_A + "r", _A + "fld"):
            t = child.find(_A + "t")
            parts.append("" if t is None or t.text is None else t.text)
        elif child.tag == _A + "br":
            parts.append("\v")
    return "".join(parts)


def _body_text(tx_body: etree._Element | None) -> str:
    if tx_body is None:
        return ""
    return "\n".join(_paragraph_text(p) for p in tx_body if p.tag == _A + "p")


def _slide_paths(package) -> list[str]:
    """Slide part names in ``sldIdLst`` order, resolved against ``ppt/``."""
    presentation = parse_xml(read_part(package, "ppt/presentation.xml"))
    rels = parse_xml(read_part(package, "ppt/_rels/presentation.xml.rels"))
    targets = {
        rel.get("Id"): rel.get("Target")
        for rel in rels.findall(f"{{{PKG_REL_NS}}}Relationship")
        if rel.get("TargetMode") != "External"
    }
    paths: list[str] = []
    for sld_id in presentation.iter(_P + "sldId"):
        target = targets.get(sld_id.get(_R + "id"))
        if target is None:
            continue
        if target.startswith("/"):
            paths.append(target[1:])
        else:
            paths.append(posixpath.normpath(posixpath.join("ppt", target)))
    return paths


def _table_segments(tbl: etree._Element, location: str) -> Iterator[Segment]:
    for row_index, tr in enumerate(tbl.findall(_A + "tr"), start=1):
        row_values: list[str] = []
        for tc in tr.findall(_A + "tc"):
            text = _body_text(tc.find(_A + "txBody")).strip()
            if text:
                row_values.append(text)
                yield text, location
        if len(row_values) >= 2:
            yield " | ".join(row_values), f"{location} table row {row_index}"


class PptxMatcher(ContentMatcher):
    """Yield shape and table text with a ``slide N`` location (1-based)."""

    extensions = PPTX_EXTENSIONS

    def _iter_segments(self, path: Path, data: bytes) -> Iterator[Segment]:
        with open_package(data) as package:
            for index, slide_path in enumerate(_slide_paths(package), start=1):
                location = f"slide {index}"
                slide = parse_xml(read_part(package, slide_path))
                sp_tree = slide.find(f"{_P}cSld/{_P}spTree")
                if sp_tree is None:
                    continue
                # Top-level shapes only: group shapes are not descended into.
                for shape in sp_tree:
                    if shape.tag == _P + "sp":
                        text = _body_text(shape.find(_P + "txBody"))
                        if text:
                            yield text, location
                    elif shape.tag == _P + "graphicFrame":
                        graphic_data = shape.find(f"{_A}graphic/{_A}graphicData")
                        if graphic_data is not None and graphic_data.get("uri") == _TABLE_URI:
                            tbl = graphic_data.find(_A + "tbl")
                            if tbl is not None:
                                yield from _table_segments(tbl, location)

