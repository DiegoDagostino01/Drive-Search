"""PySide6 application bootstrap for the Drive Search GUI.

Run with ``python -m drive_search.gui`` or the root ``run_gui.py`` script.
"""
from __future__ import annotations

import logging
import sys
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QMessageBox

from ..config import LOGGER_NAME
from .main_window import MainWindow
from .theme import STYLESHEET

logger = logging.getLogger(LOGGER_NAME)

_log_path: Path | None = None


def _setup_logging() -> Path:
    """Configure rotating-file + console logging; return the log-file path.

    Logs are written to a per-user app-data folder so a packaged (read-only)
    install location is never written to, and they rotate so they cannot grow
    without bound. Safe to call more than once (the first call wins).
    """
    global _log_path
    if _log_path is not None:
        return _log_path

    base = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppLocalDataLocation
    )
    log_dir = (Path(base) if base else Path(tempfile.gettempdir())) / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_dir = Path(tempfile.gettempdir())
    path = log_dir / "drive_search.log"

    file_handler = RotatingFileHandler(
        path, maxBytes=2_000_000, backupCount=5, encoding="utf-8", delay=True
    )
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"
        )
    )
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)

    _log_path = path
    return path


def _install_excepthook(log_path: Path) -> None:
    """Log any unhandled exception (with traceback) and point the user at the log."""
    previous_hook = sys.excepthook

    def _hook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc, tb)
            return
        logger.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
        try:
            QMessageBox.critical(
                None,
                "Drive Search",
                "An unexpected error occurred. Details were written to the log "
                f"file:\n\n{log_path}\n\nPlease send this file to the developer.",
            )
        except Exception:  # noqa: BLE001 - the crash handler must never crash
            pass
        previous_hook(exc_type, exc, tb)

    sys.excepthook = _hook


def main() -> int:
    """Launch the Drive Search window and run the Qt event loop."""
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Drive Search")
    app.setOrganizationName("Eaton")
    app.setStyleSheet(STYLESHEET)

    log_path = _setup_logging()
    _install_excepthook(log_path)
    logger.info("Drive Search starting (log file: %s)", log_path)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
