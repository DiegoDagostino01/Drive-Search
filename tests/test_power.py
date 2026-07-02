"""Tests for the keep-awake (don't-sleep) lock — reference counting & safety."""
from __future__ import annotations

import unittest

from drive_search.power import (
    _ES_CONTINUOUS,
    _ES_SYSTEM_REQUIRED,
    KeepAwake,
)


class KeepAwakeTests(unittest.TestCase):
    def _patched(self) -> tuple[KeepAwake, list[int]]:
        lock = KeepAwake()
        calls: list[int] = []
        lock._set = calls.append  # type: ignore[method-assign]
        return lock, calls

    def test_nested_acquire_makes_one_os_request(self) -> None:
        lock, calls = self._patched()
        lock.acquire()
        lock.acquire()  # nested -> coalesced
        self.assertTrue(lock.active)
        self.assertEqual(calls, [_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED])

    def test_releases_only_when_count_returns_to_zero(self) -> None:
        lock, calls = self._patched()
        lock.acquire()
        lock.acquire()
        lock.release()
        self.assertTrue(lock.active)  # still one holder
        self.assertEqual(len(calls), 1)
        lock.release()
        self.assertFalse(lock.active)
        self.assertEqual(calls, [_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED, _ES_CONTINUOUS])

    def test_release_without_acquire_is_safe(self) -> None:
        lock, calls = self._patched()
        lock.release()  # must not go negative or call the OS
        self.assertFalse(lock.active)
        self.assertEqual(calls, [])

    def test_set_is_a_noop_off_windows(self) -> None:
        # The real _set must never raise on a non-Windows platform.
        import sys
        from unittest.mock import patch

        lock = KeepAwake()
        with patch.object(sys, "platform", "linux"):
            lock.acquire()
            lock.release()  # no exception


if __name__ == "__main__":
    unittest.main()
