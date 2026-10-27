"""Default directory-scan workers depend on the drive type (F19); explicit values win.

The Windows drive-type call is mocked, so these run on any platform.
"""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from drive_search import cli, main
from drive_search.config import DEFAULT_SCAN_WORKERS, LOCAL_SCAN_WORKERS

DRIVE_FIXED, DRIVE_REMOTE, DRIVE_UNKNOWN = 3, 4, 0


class ScanWorkersForRootTests(unittest.TestCase):
    def _resolve(self, root: str, drive_kind: int | None = None) -> tuple[int, mock.Mock]:
        with mock.patch.object(main.sys, "platform", "win32"), mock.patch.object(
            main, "_drive_type", return_value=drive_kind if drive_kind is not None else 0
        ) as drive_type:
            return main._scan_workers_for(Path(root)), drive_type

    def test_fixed_local_drive_gets_local_default(self) -> None:
        workers, drive_type = self._resolve(r"C:\Data", DRIVE_FIXED)
        self.assertEqual(workers, LOCAL_SCAN_WORKERS)
        drive_type.assert_called_once_with("C:\\")

    def test_remote_drive_keeps_default(self) -> None:
        workers, drive_type = self._resolve(r"T:\Projects", DRIVE_REMOTE)
        self.assertEqual(workers, DEFAULT_SCAN_WORKERS)
        drive_type.assert_called_once_with("T:\\")

    def test_unknown_drive_keeps_default(self) -> None:
        workers, _ = self._resolve(r"Z:\x", DRIVE_UNKNOWN)
        self.assertEqual(workers, DEFAULT_SCAN_WORKERS)

    def test_unc_path_is_remote_without_a_drive_query(self) -> None:
        workers, drive_type = self._resolve(r"\\server\share\folder")
        self.assertEqual(workers, DEFAULT_SCAN_WORKERS)
        drive_type.assert_not_called()

    def test_non_windows_keeps_default_without_a_drive_query(self) -> None:
        with mock.patch.object(main.sys, "platform", "linux"), mock.patch.object(
            main, "_drive_type", return_value=DRIVE_FIXED
        ) as drive_type:
            self.assertEqual(main._scan_workers_for(Path("/home/x")), DEFAULT_SCAN_WORKERS)
        drive_type.assert_not_called()

    def test_failed_drive_query_falls_back_to_default(self) -> None:
        # _drive_type maps a ctypes failure to 0 (unknown); that must not pick the local count.
        workers, _ = self._resolve(r"C:\Data", None)
        self.assertEqual(workers, DEFAULT_SCAN_WORKERS)


class IterAllFilesScanWorkersTests(unittest.TestCase):
    def _scanned_with(self, scan_workers: int | None, drive_kind: int) -> list[int]:
        seen: list[int] = []

        def fake_iter_files(root, **kwargs):  # type: ignore[no-untyped-def]
            seen.append(kwargs["scan_workers"])
            return iter(())

        with mock.patch.object(main.sys, "platform", "win32"), mock.patch.object(
            main, "_drive_type", return_value=drive_kind
        ), mock.patch.object(main, "iter_files", side_effect=fake_iter_files):
            list(
                main._iter_all_files(
                    [Path(r"C:\a"), Path(r"T:\b")],
                    max_size_bytes=1,
                    extensions=None,
                    scan_workers=scan_workers,
                )
            )
        return seen

    def test_none_resolves_per_root(self) -> None:
        self.assertEqual(self._scanned_with(None, DRIVE_FIXED), [LOCAL_SCAN_WORKERS] * 2)
        self.assertEqual(self._scanned_with(None, DRIVE_REMOTE), [DEFAULT_SCAN_WORKERS] * 2)

    def test_explicit_value_wins_over_drive_type(self) -> None:
        self.assertEqual(self._scanned_with(5, DRIVE_FIXED), [5, 5])
        self.assertEqual(self._scanned_with(1, DRIVE_REMOTE), [1, 1])


class CliScanWorkersTests(unittest.TestCase):
    def test_flag_defaults_to_per_root_resolution(self) -> None:
        self.assertIsNone(cli._build_parser().parse_args(["query"]).scan_workers)

    def test_explicit_flag_is_kept(self) -> None:
        self.assertEqual(
            cli._build_parser().parse_args(["query", "--scan-workers", "7"]).scan_workers, 7
        )


if __name__ == "__main__":
    unittest.main()
