"""Central configuration: traversal rules, supported extensions, limits, scoring.

All tunable constants live here so the rest of the package contains no magic
numbers. Values are intentionally plain module-level constants (no env parsing)
to keep the tool dependency-free and predictable.
"""
from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Final

# --- Logging ---------------------------------------------------------------
LOGGER_NAME: Final = "drive_search"

# --- Traversal -------------------------------------------------------------
#: Directory names skipped during traversal (compared case-insensitively).
SKIP_DIRS: Final[frozenset[str]] = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        "$Recycle.Bin",
        "System Volume Information",
        "AppData",
        ".venv",
        "venv",
    }
)

#: Files whose name starts with one of these prefixes are skipped. ``~$`` marks
#: Microsoft Office owner/lock files (e.g. ``~$Report.docx``) created while a
#: document is open; they are not real documents and cannot be parsed.
SKIP_FILE_PREFIXES: Final[tuple[str, ...]] = ("~$",)

#: Files larger than this are skipped during scanning/matching (bytes).
DEFAULT_MAX_SIZE_BYTES: Final = 50 * 1024 * 1024  # 50 MB

#: Files larger than this have their *content* skipped during a content search;
#: they are still matched by filename. Reading very large files is slow on a
#: network drive and, at high thread counts, the concurrent in-memory buffers can
#: exhaust RAM -- so the content read is capped well below the overall size limit.
DEFAULT_MAX_CONTENT_BYTES: Final = 5 * 1024 * 1024  # 5 MB

#: Default worker-thread count for content matching. Reading a file's bytes is
#: I/O bound and releases the GIL, so on high-latency network/UNC shares the win
#: comes from overlapping many outstanding reads, not from CPU cores -- hence a
#: high flat default rather than one tied to the core count. Peak memory scales
#: with this (each worker may briefly buffer a file up to
#: ``DEFAULT_MAX_SIZE_BYTES``), so pair a very high value with a smaller
#: ``--max-size`` on memory-tight machines. Pass ``workers=`` to override, or
#: ``processes=`` to parse on a process pool (CPU-bound parsing) instead.
DEFAULT_WORKERS: Final = 96

#: Directory-scanning threads. Traversal is pure latency on network drives, so
#: oversubscribe to overlap per-directory round-trips. It is cheap (little memory
#: or CPU), so it can run ahead of content matching and keep the read pool fed.
#: Use 1 for a serial (deterministic) walk.
DEFAULT_SCAN_WORKERS: Final = 24

#: A single directory listing (or file stat) slower than this many seconds is
#: logged at WARNING with its path, to pinpoint the specific network locations
#: that stall a scan. Purely diagnostic -- it does not change traversal.
SLOW_IO_WARN_SECONDS: Final = 2.0

# --- Supported extensions --------------------------------------------------
# Filename matching applies to ALL files; content matching is limited to these.
TEXT_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".txt", ".md", ".csv", ".log", ".json", ".xml", ".py"}
)
PDF_EXTENSIONS: Final[frozenset[str]] = frozenset({".pdf"})
DOCX_EXTENSIONS: Final[frozenset[str]] = frozenset({".docx"})
XLSX_EXTENSIONS: Final[frozenset[str]] = frozenset({".xlsx"})
PPTX_EXTENSIONS: Final[frozenset[str]] = frozenset({".pptx"})
#: Legacy binary Office formats: ``.xls`` via xlrd; ``.doc`` / ``.ppt`` read
#: best-effort (readable text scraped from their OLE streams).
DOC_EXTENSIONS: Final[frozenset[str]] = frozenset({".doc"})
XLS_EXTENSIONS: Final[frozenset[str]] = frozenset({".xls"})
PPT_EXTENSIONS: Final[frozenset[str]] = frozenset({".ppt"})

#: Every content-searchable extension.
CONTENT_EXTENSIONS: Final[frozenset[str]] = (
    TEXT_EXTENSIONS
    | PDF_EXTENSIONS
    | DOCX_EXTENSIONS
    | XLSX_EXTENSIONS
    | PPTX_EXTENSIONS
    | DOC_EXTENSIONS
    | XLS_EXTENSIONS
    | PPT_EXTENSIONS
)

# --- File-type categories (GUI "File types" filter) ------------------------
# Human-friendly groupings the GUI offers so a search can be limited to certain
# kinds of files instead of every file on the drive. The extension lists are
# derived from a survey of a real engineering project drive (``T:\Projects``).
#
# Filename matching normally applies to every file; selecting one or more
# categories restricts the *scan* (and therefore both filename and content
# matching) to these extensions. Leaving the filter on "All" keeps the original
# "search everything" behaviour.
#
# The "CAD and 3D models" group lists the Creo/Pro-E base suffixes (``.prt``,
# ``.asm``, ``.drw`` ...). The scanner also matches their version-numbered
# variants (e.g. ``bracket.prt.3``) against those bases, so the thousands of
# numbered Creo files on the drive are captured (or excluded) correctly.
FILE_TYPE_CATEGORIES: Final[dict[str, frozenset[str]]] = {
    "Documents": frozenset(
        {".pdf", ".doc", ".docx", ".docm", ".dot", ".dotx", ".odt", ".rtf",
         ".txt", ".md", ".log", ".xps", ".wbk", ".wps", ".wpd"}
    ),
    "Spreadsheets": frozenset(
        {".xlsx", ".xls", ".xlsm", ".xlsb", ".xlt", ".xltx", ".xltm", ".xlk",
         ".csv", ".ods", ".tsv"}
    ),
    "Presentations": frozenset(
        {".pptx", ".ppt", ".pptm", ".pps", ".ppsx", ".pot", ".potx", ".odp"}
    ),
    "Emails": frozenset({".msg", ".eml", ".emlx", ".pst", ".ost", ".mbox"}),
    "CAD and 3D models": frozenset(
        {
            # Catia
            ".catpart", ".catproduct", ".catdrawing", ".catscript", ".cat",
            ".cgr", ".3dxml", ".model", ".session", ".exp", ".dlv",
            # Creo / Pro-E base suffixes (numbered variants matched too)
            ".prt", ".asm", ".drw", ".frm", ".sec", ".mfg", ".neu", ".lay",
            ".dtl", ".gph", ".xpr", ".xas",
            # SolidWorks / Solid Edge / Inventor
            ".sldprt", ".sldasm", ".slddrw", ".sldlfp", ".par", ".psm", ".dft",
            ".ipt", ".iam", ".idw", ".ipn",
            # Neutral / interchange 3D
            ".stp", ".step", ".stpz", ".igs", ".iges", ".stl", ".x_t", ".x_b",
            ".xmt_txt", ".sat", ".sab", ".jt", ".obj", ".3ds", ".wrl", ".3mf",
            ".ifc", ".3dm", ".ply", ".off",
        }
    ),
    "Drawings": frozenset(
        {".dwg", ".dxf", ".dwf", ".dwfx", ".dwl", ".dwl2", ".dgn", ".cdw"}
    ),
    "Images": frozenset(
        {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".wmf",
         ".emf", ".svg", ".ico", ".webp", ".heic"}
    ),
    "Project and notes": frozenset(
        {".mpp", ".mpx", ".mpd", ".vsd", ".vsdx", ".vsdm", ".vssx", ".pub",
         ".one", ".onetoc2", ".onepkg"}
    ),
    "Data and analysis": frozenset(
        {".xml", ".json", ".yaml", ".yml", ".ini", ".cfg", ".dat", ".csv",
         ".tsv", ".mat", ".m", ".out", ".cas", ".msh", ".jou", ".trn",
         ".xmcd", ".mcd", ".mcdx", ".xmcdz", ".db", ".mdb", ".accdb"}
    ),
    "Archives": frozenset(
        {".zip", ".7z", ".rar", ".gz", ".tar", ".tgz", ".cab", ".iso"}
    ),
}


def extensions_for_categories(
    categories: Iterable[str] | None,
) -> frozenset[str] | None:
    """Return the union of extensions for the named :data:`FILE_TYPE_CATEGORIES`.

    Returns ``None`` when ``categories`` is empty or ``None`` — meaning "no
    filter; search every file", which preserves the default behaviour. Unknown
    category names contribute nothing.
    """
    if not categories:
        return None
    extensions: set[str] = set()
    for name in categories:
        extensions |= FILE_TYPE_CATEGORIES.get(name, frozenset())
    return frozenset(extensions) or None

# --- Scoring weights -------------------------------------------------------
SCORE_FILENAME_EXACT: Final = 100.0
SCORE_FILENAME_PARTIAL: Final = 50.0
#: Needle found only in a parent folder name (e.g. a part-number folder), not in
#: the file's own name. Lower than a filename hit so those rank first.
SCORE_PATH_PARTIAL: Final = 25.0
SCORE_CONTENT_PER_OCCURRENCE: Final = 10.0
SCORE_CONTENT_CAP: Final = 50.0
SCORE_RECENCY_BOOST: Final = 5.0
RECENCY_DAYS: Final = 30

# --- Snippets / limits -----------------------------------------------------
#: Characters of context included on EACH side of a content hit (~200 total).
SNIPPET_RADIUS: Final = 100

#: Maximum content occurrences collected per file (bounds cost; score caps sooner).
MAX_OCCURRENCES_PER_FILE: Final = 50
