"""PySide6 application bootstrap for the Drive Search GUI.

Run with ``python -m drive_search.gui`` or the root ``run_gui.py`` script.
"""
from __future__ import annotations

import logging
import multiprocessing
import os
import sys
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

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


def _place_on_primary_screen(window: QMainWindow) -> None:
    """Center ``window`` on the primary screen.

    The platform can hand a fresh window a remembered position — for example on
    a secondary monitor that is not in use or has been disconnected — so the
    window is "shown" yet invisible to the user and the app appears not to run.
    Placing the window explicitly on the primary screen guarantees it opens
    where the user is actually looking.
    """
    app = QApplication.instance()
    if app is None:
        return
    primary = app.primaryScreen()
    if primary is None:
        return
    area = primary.availableGeometry()
    # Keep the top-left corner on-screen even when the window is larger than
    # the screen (e.g. a small laptop display).
    x = area.x() + max(0, (area.width() - window.width()) // 2)
    y = area.y() + max(0, (area.height() - window.height()) // 2)
    window.move(x, y)


#: Qt platform plugins that render nothing to the screen. An interactive
#: launch that picks one of these up starts and logs normally but never shows
#: a window.
_HEADLESS_QPA_PLATFORMS: frozenset[str] = frozenset({"offscreen", "minimal"})


def _ensure_visible_platform() -> str | None:
    """Make sure an interactive launch uses a platform that can show windows.

    ``QT_QPA_PLATFORM=offscreen`` is convenient for running the test suite
    without a display, but when the variable leaks into a normal launch — it
    can be persisted at the Windows *user* scope — Qt renders every widget
    off-screen: the process starts and logs ``Drive Search starting`` while no
    window ever appears, and the console shows
    ``This plugin does not support propagateSizeHints()`` plus a
    ``QFontDatabase: Cannot find font directory ...`` warning.

    Must be called *before* the ``QApplication`` is constructed, because that
    is when Qt reads the variable. Returns the headless platform that was
    dropped, or ``None`` when nothing was changed. Set
    ``DRIVE_SEARCH_HEADLESS=1`` to keep a headless platform for automated
    smoke tests.
    """
    requested = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    if requested not in _HEADLESS_QPA_PLATFORMS:
        return None
    if os.environ.get("DRIVE_SEARCH_HEADLESS", "") == "1":
        return None
    os.environ.pop("QT_QPA_PLATFORM", None)
    return requested


def main() -> int:
    """Launch the Drive Search window and run the Qt event loop."""
    multiprocessing.freeze_support()
    dropped_platform = _ensure_visible_platform()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Drive Search")
    app.setOrganizationName("Eaton")
    app.setStyleSheet(STYLESHEET)

    log_path = _setup_logging()
    _install_excepthook(log_path)
    logger.info("Drive Search starting (log file: %s)", log_path)
    logger.info("Qt platform: %s", app.platformName())
    if dropped_platform is not None:
        logger.warning(
            "QT_QPA_PLATFORM=%s cannot show a window; using the native Qt "
            "platform instead. Remove the QT_QPA_PLATFORM environment "
            "variable, or set DRIVE_SEARCH_HEADLESS=1 if a headless launch "
            "was intended.",
            dropped_platform,
        )

    window = MainWindow()
    window.show()
    _place_on_primary_screen(window)
    return app.exec()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
