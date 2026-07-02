"""Enable ``python -m drive_search``."""
from __future__ import annotations

from .cli import main

# Guard so worker processes spawned by ``ProcessPoolExecutor`` (``--processes``)
# re-import this module without re-running the search (Windows uses 'spawn').
if __name__ == "__main__":
    raise SystemExit(main())
