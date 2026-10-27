"""Root launch script for the Drive Search GUI.

Usage::

    python run_gui.py

Requires the GUI dependency (PySide6): ``pip install -e ".[gui]"``.
"""
from __future__ import annotations

if __name__ == "__main__":
    import multiprocessing

    from drive_search.gui.app import main

    multiprocessing.freeze_support()
    raise SystemExit(main())
