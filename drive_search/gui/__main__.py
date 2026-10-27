"""Enable ``python -m drive_search.gui``."""
from __future__ import annotations

if __name__ == "__main__":
    import multiprocessing

    from .app import main

    multiprocessing.freeze_support()
    raise SystemExit(main())
