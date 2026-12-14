"""Builders for real sample documents used by the test suite.

These are plain functions (not pytest fixtures) so the same helpers work under
both ``python -m unittest discover -s tests`` and ``pytest``. ``_fixtures`` does
not match the ``test*`` discovery pattern, so it is never collected as a test.
"""
from __future__ import annotations

from pathlib import Path

NEEDLE = "reprime"


def make_text_tree(root: Path) -> Path:
    """Create text-family files, junk dirs, and a nested dir; return ``root``."""
    (root / "notes.txt").write_text(
        "first line\nplease reprime the pump\nlast line\n", encoding="utf-8"
    )
    (root / "reprime.md").write_text("# heading\nno keyword here\n", encoding="utf-8")
    (root / "data.csv").write_text("a,b,c\n1,reprime,3\n", encoding="utf-8")
    (root / "app.py").write_text("def reprime():\n    return True\n", encoding="utf-8")
    (root / "config.json").write_text('{"action": "reprime"}\n', encoding="utf-8")
    (root / "page.xml").write_text(
        "<root><step>reprime</step></root>\n", encoding="utf-8"
    )
    (root / "system.log").write_text(
        "INFO start\nWARN reprime needed\n", encoding="utf-8"
    )
    (root / "unrelated.txt").write_text("nothing to see here\n", encoding="utf-8")

    junk = root / "node_modules"
    junk.mkdir()
    (junk / "ignored.txt").write_text("reprime in junk\n", encoding="utf-8")

    git = root / ".git"
    git.mkdir()
    (git / "config").write_text("reprime\n", encoding="utf-8")

    docs = root / "docs"
    docs.mkdir()
    (docs / "deep.txt").write_text("deep reprime occurrence\n", encoding="utf-8")
    return root


def make_pdf(path: Path) -> Path:
    """Write a 2-page PDF with the keyword on page 2."""
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "intro page without the keyword")
    doc.new_page().insert_text((72, 72), "please reprime the system here")
    doc.save(str(path))
    doc.close()
    return path


def make_docx(path: Path) -> Path:
    """Write a DOCX with the keyword in the second paragraph."""
    import docx

    document = docx.Document()
    document.add_paragraph("introduction without the keyword")
    document.add_paragraph("step two: reprime the unit")
    document.save(str(path))
    return path


def make_xlsx(path: Path) -> Path:
    """Write an XLSX with the keyword in sheet 'Data' cell B12."""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet["A1"] = "header"
    sheet["B12"] = "reprime"
    workbook.save(str(path))
    return path


def make_pptx(path: Path) -> Path:
    """Write a PPTX with the keyword on slide 1."""
    from pptx import Presentation
    from pptx.util import Inches

    presentation = Presentation()
    blank = presentation.slide_layouts[6]
    slide = presentation.slides.add_slide(blank)
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    box.text_frame.text = "reprime appears on this slide"
    presentation.slides.add_slide(blank)
    presentation.save(str(path))
    return path
