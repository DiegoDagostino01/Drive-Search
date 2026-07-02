"""Root launch script for the Drive Search GUI.

Usage::

    python run_gui.py

Requires the GUI dependency (PySide6): ``pip install -e ".[gui]"``.
"""
from __future__ import annotations

from drive_search.gui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
