"""Central configuration: traversal rules, supported extensions, limits, scoring.

All tunable constants live here so the rest of the package contains no magic
numbers. Values are intentionally plain module-level constants (no env parsing)
to keep the tool dependency-free and predictable.
"""
from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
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
DEFAULT_INDEX_MAX_BYTES: Final = 2 * 1024 * 1024 * 1024  # 2 GB cap on cached segments

#: Default worker-thread count for content matching. Reading a file's bytes is
#: I/O bound and releases the GIL, so on high-latency network/UNC shares the win
#: comes from overlapping many outstanding reads, not from CPU cores -- hence a
#: high flat default rather than one tied to the core count. Peak memory scales
#: with this (each worker may briefly buffer a file up to
#: ``DEFAULT_MAX_SIZE_BYTES``), so pair a very high value with a smaller
#: ``--max-size`` on memory-tight machines. Pass ``workers=`` to override, or
#: ``processes=`` to parse on a process pool (CPU-bound parsing) instead.
# UNC T:\Projects\787 (2.1 GB content): 32 threads ~11.6 MB/s vs 96 at ~7.9 MB/s (GIL-bound).
DEFAULT_WORKERS: Final = 32

#: Content-search worker processes (GUI and CLI default). UNC T:\Projects\787 reached ~39 MB/s at 12 processes vs ~12 MB/s with threads.
# Capped at 16: each child holds its own parser memory, and gains flatten well before the ~60 MB/s network ceiling.
DEFAULT_CONTENT_PROCESSES: Final = min(os.cpu_count() or 1, 16)

#: Directory-scanning threads for remote (UNC / mapped network) and unknown drives.
#: Traversal is pure latency on network drives, so oversubscribe to overlap
#: per-directory round-trips. It is cheap (little memory or CPU), so it can run
#: ahead of content matching and keep the read pool fed. Use 1 for a serial walk.
DEFAULT_SCAN_WORKERS: Final = 24

#: Directory-scanning threads for a fixed local drive (Windows only; the default
#: when the caller passes no ``scan_workers``). Scan-only, 200k files, median files/s:
#: generated flat tree 1: 100k, 2: 79k, 4: 67k, 24: 62k; real C:\Windows (slow
#: listings) 1: 8.7k, 2: 10.6k, 4: 10.8k, 24: 10.9k. 2 keeps worst-case loss to ~20%
#: on either tree (1 is an equally defensible choice). Remote keeps 24.
LOCAL_SCAN_WORKERS: Final = 2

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

# --- Match strictness (partial identifier matching) ------------------------
# The filename matcher has a "longest-prefix" fallback: when a full engineering
# identifier is absent, it can still surface a file/folder whose name contains
# the leading *part* of the term the search extends (searching ``ID285TH1``
# still flags an existing ``ID285``). How much of the term must be present for
# such a partial match to qualify is the "strictness" of the search. Each level
# sets a minimum number of compact identifier characters AND a minimum fraction
# of the compact term; a partial match must clear both. ``Exact`` turns the
# fallback off entirely, so only whole terms match.


@dataclass(frozen=True)
class MatchStrictness:
    """A named search-strictness level.

    ``whole_word`` (the strictest ``Exact`` level) requires every search term to
    match a *complete* word in the name or path, so ``G`` matches a standalone
    ``G`` but not the ``g`` inside ``meeting``. The looser levels match terms as
    substrings anywhere and additionally allow a *partial* engineering-identifier
    prefix (``min_prefix_chars`` / ``min_prefix_ratio``) when the full term is
    absent; ``allow_partial=False`` turns that prefix fallback off.
    """

    label: str
    description: str
    min_prefix_chars: int
    min_prefix_ratio: float
    allow_partial: bool = True
    whole_word: bool = False


#: Ordered strictest-first for display in the GUI. ``Balanced`` reproduces the
#: original hard-coded behaviour (>= 8 compact chars and >= 75% of the term).
MATCH_STRICTNESS_LEVELS: Final[tuple[MatchStrictness, ...]] = (
    MatchStrictness(
        "Exact",
        "Whole words only, exactly as typed",
        0,
        1.0,
        allow_partial=False,
        whole_word=True,
    ),
    MatchStrictness("Strict", "Match at least 90% (min 10 characters)", 10, 0.90),
    MatchStrictness("Balanced", "Match at least 75% (min 8 characters)", 8, 0.75),
    MatchStrictness("Relaxed", "Match at least 60% (min 5 characters)", 5, 0.60),
)

#: The level applied when the user makes no explicit choice.
DEFAULT_MATCH_STRICTNESS: Final = "Balanced"

_STRICTNESS_BY_LABEL: Final[dict[str, MatchStrictness]] = {
    level.label: level for level in MATCH_STRICTNESS_LEVELS
}


def strictness_by_label(label: str | None) -> MatchStrictness:
    """Return the named strictness level, or the default for an unknown label."""
    if label and label in _STRICTNESS_BY_LABEL:
        return _STRICTNESS_BY_LABEL[label]
    return _STRICTNESS_BY_LABEL[DEFAULT_MATCH_STRICTNESS]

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

#: Content occurrences collected per needle per file. Ranking sums at most
#: ``SCORE_CONTENT_CAP / SCORE_CONTENT_PER_OCCURRENCE`` hits and shows 5 as evidence.
MAX_OCCURRENCES_PER_NEEDLE: Final = 5
