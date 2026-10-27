"""drive_search — recursive filename + content search for local/UNC drives.

A modular CLI that walks a directory tree, matches a query against filenames and
(optionally) file contents across common engineering document formats, ranks the
results by relevance, and exports them to the console, CSV, or Excel.
"""
from __future__ import annotations

__version__ = "1.1.0"

__all__ = ["__version__"]
