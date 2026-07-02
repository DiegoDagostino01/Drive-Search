"""Keep the machine awake during long operations (Windows).

A search over a large network drive can outlast the system idle-sleep timer; if
the PC sleeps mid-search the scan freezes and mapped drives (``T:\\`` etc.) may
drop, losing results. While a search runs the GUI asks Windows to stay awake via
``SetThreadExecutionState`` — the *system* stays awake, but the display may still
switch off. The lock is reference-counted so several concurrent searches share
one OS request, and it is released when the last one ends. On non-Windows
platforms every call is a harmless no-op.
"""
from __future__ import annotations

import ctypes
import logging
import sys

from .config import LOGGER_NAME

logger = logging.getLogger(LOGGER_NAME)

# EXECUTION_STATE flags from <winbase.h>.
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


class KeepAwake:
    """Reference-counted "don't sleep" lock.

    Each :meth:`acquire` must be balanced by a :meth:`release`; nested
    acquisitions coalesce into a single OS request, and the system is allowed to
    sleep again only once the count returns to zero.
    """

    def __init__(self) -> None:
        self._depth = 0

    def acquire(self) -> None:
        self._depth += 1
        if self._depth == 1:
            self._set(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)

    def release(self) -> None:
        if self._depth == 0:
            return
        self._depth -= 1
        if self._depth == 0:
            self._set(_ES_CONTINUOUS)  # clear the "system required" request

    @property
    def active(self) -> bool:
        return self._depth > 0

    def _set(self, flags: int) -> None:
        if sys.platform != "win32":
            return
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
        except Exception:  # noqa: BLE001 - a power hint must never break the app
            logger.debug("SetThreadExecutionState failed", exc_info=True)


#: Process-wide lock shared by every search window.
KEEP_AWAKE = KeepAwake()
