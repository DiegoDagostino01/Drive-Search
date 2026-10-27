"""Content search in process-pool mode (``run_search(processes=...)``).

Exercises the opt-in process pool end to end: it confirms the worker payloads
(``FileEntry`` and queries in, ``list[Match]`` back) survive pickling across the
Windows 'spawn' process boundary and that results match the default thread path.
"""
from __future__ import annotations

import logging
import multiprocessing
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _fixtures import make_docx, make_pdf, make_pptx, make_text_tree, make_xlsx

from drive_search import cli, main
from drive_search.config import DEFAULT_CONTENT_PROCESSES
from drive_search.main import run_search
from drive_search.models import parse_query

_real_content_match = main._content_match


def _content_match_requiring_bytes(entry, queries, data=None):  # type: ignore[no-untyped-def]
    """Child-side stand-in: fails unless the parent handed over the bytes."""
    if data is None:
        raise RuntimeError("child was not given bytes")
    return _real_content_match(entry, queries, data)


def _content_match_crashing_in_child(entry, queries, data=None):  # type: ignore[no-untyped-def]
    """Child-side stand-in: hard-kills the worker process for ``crash.txt`` only."""
    if entry.path.name == "crash.txt" and multiprocessing.parent_process() is not None:
        os._exit(1)
    return _real_content_match(entry, queries, data)


class ProcessPoolModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_text_tree(Path(self._tmp.name))
        self._baseline_children = list(multiprocessing.active_children())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _new_children(self) -> list[multiprocessing.process.BaseProcess]:
        return [
            child
            for child in multiprocessing.active_children()
            if child not in self._baseline_children
        ]

    def _leftover_children(self, timeout: float = 2.0) -> list[multiprocessing.process.BaseProcess]:
        deadline = time.monotonic() + timeout
        leftover = self._new_children()
        while leftover and time.monotonic() < deadline:
            time.sleep(0.05)
            leftover = self._new_children()
        return leftover

    def test_process_mode_matches_thread_mode(self) -> None:
        query = parse_query("reprime")
        threaded = run_search(
            query, root=self.root, content=True, show_progress=False
        )
        processed = run_search(
            query, root=self.root, content=True, show_progress=False, processes=1
        )
        self.assertTrue(processed)  # sanity: the pool actually returned matches
        self.assertEqual(
            sorted(str(match.path) for match in threaded),
            sorted(str(match.path) for match in processed),
        )

    def test_zero_processes_uses_threads(self) -> None:
        # processes=0 must behave exactly like the default (threaded) path.
        query = parse_query("reprime")
        default = run_search(query, root=self.root, content=True, show_progress=False)
        explicit = run_search(
            query, root=self.root, content=True, show_progress=False, processes=0
        )
        self.assertEqual(
            sorted(str(match.path) for match in default),
            sorted(str(match.path) for match in explicit),
        )

    def test_filename_only_search_starts_no_pool(self) -> None:
        with mock.patch.object(main, "ProcessPoolExecutor") as pool_cls:
            run_search(
                parse_query("reprime"),
                root=self.root,
                content=False,
                show_progress=False,
                processes=2,
            )
        pool_cls.assert_not_called()

    def test_content_search_without_content_files_starts_no_pool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "blob.bin").write_bytes(b"reprime")
            with mock.patch.object(main, "ProcessPoolExecutor") as pool_cls:
                run_search(
                    parse_query("reprime"),
                    root=Path(tmp),
                    content=True,
                    show_progress=False,
                    processes=2,
                )
        pool_cls.assert_not_called()

    def test_cancel_leaves_no_worker_processes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(40):
                (Path(tmp) / f"doc{i:02}.txt").write_text("reprime", encoding="utf-8")
            cancelled_at: list[float] = []

            def should_cancel() -> bool:
                # Cancel as soon as a worker process exists, i.e. mid-search.
                if not cancelled_at and self._new_children():
                    cancelled_at.append(time.monotonic())
                return bool(cancelled_at)

            run_search(
                parse_query("reprime"),
                root=Path(tmp),
                content=True,
                show_progress=False,
                processes=2,
                should_cancel=should_cancel,
            )
            returned = time.monotonic()
        self.assertTrue(cancelled_at, "cancel was never triggered")
        self.assertLess(returned - cancelled_at[0], 3.0)
        self.assertEqual(self._leftover_children(), [])

    def test_children_receive_bytes_instead_of_reading_files(self) -> None:
        query = parse_query("reprime")
        threaded = run_search(query, root=self.root, content=True, show_progress=False)
        with mock.patch.object(main, "_content_match", _content_match_requiring_bytes):
            processed = run_search(
                query, root=self.root, content=True, show_progress=False, processes=2
            )
        # A child without bytes raises, which drops its matches and fails this check.
        self.assertEqual(
            sorted(str(m.path) for m in threaded),
            sorted(str(m.path) for m in processed),
        )

    def test_unreadable_file_is_skipped_with_one_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "good.txt").write_text("reprime", encoding="utf-8")
            (Path(tmp) / "bad.txt").write_text("reprime", encoding="utf-8")
            real_open = open

            def flaky_open(path, *args, **kwargs):  # type: ignore[no-untyped-def]
                if "bad.txt" in str(path):
                    raise PermissionError(13, "Access is denied", str(path))
                return real_open(path, *args, **kwargs)

            with mock.patch.object(main, "open", flaky_open, create=True), \
                    self.assertLogs(main.logger, level="WARNING") as logs:
                results = run_search(
                    parse_query("reprime"),
                    root=Path(tmp),
                    content=True,
                    show_progress=False,
                    processes=1,
                )
        self.assertEqual([m.path.name for m in results], ["good.txt"])
        self.assertEqual(sum("bad.txt" in line for line in logs.output), 1)

    def test_crashed_parse_worker_falls_back_to_threads_with_one_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            names = ["crash.txt"] + [f"doc{i:02}.txt" for i in range(10)]
            for name in names:
                (Path(tmp) / name).write_text("reprime", encoding="utf-8")
            with mock.patch.object(main, "_content_match", _content_match_crashing_in_child), \
                    self.assertLogs(main.logger, level="WARNING") as logs:
                results = run_search(
                    parse_query("reprime"),
                    root=Path(tmp),
                    content=True,
                    show_progress=False,
                    processes=2,
                )
        self.assertEqual(sorted(m.path.name for m in results), sorted(names))
        errors = [r for r in logs.records if r.levelno >= logging.ERROR]
        self.assertEqual(len(errors), 1)
        self.assertFalse([r for r in logs.records if r.levelno == logging.WARNING])
        self.assertEqual(self._leftover_children(), [])

    def test_cancel_during_reads_returns_promptly_and_leaves_nothing_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(40):
                (Path(tmp) / f"doc{i:02}.txt").write_text("reprime", encoding="utf-8")
            real_read = main._read_bytes

            def slow_read(entry):  # type: ignore[no-untyped-def]
                time.sleep(1.0)
                return real_read(entry)

            cancelled_at: list[float] = []

            def should_cancel() -> bool:
                if not cancelled_at and self._new_children():
                    cancelled_at.append(time.monotonic())
                return bool(cancelled_at)

            threads_before = threading.active_count()
            with mock.patch.object(main, "_read_bytes", slow_read):
                run_search(
                    parse_query("reprime"),
                    root=Path(tmp),
                    content=True,
                    show_progress=False,
                    processes=2,
                    should_cancel=should_cancel,
                )
            returned = time.monotonic()
            deadline = returned + 3.0
            while threading.active_count() > threads_before and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertTrue(cancelled_at, "cancel was never triggered")
        self.assertLess(returned - cancelled_at[0], 3.0)
        self.assertEqual(self._leftover_children(), [])
        self.assertLessEqual(threading.active_count(), threads_before)

    def test_process_mode_matches_thread_mode_on_mixed_formats(self) -> None:
        make_pdf(self.root / "manual.pdf")
        make_docx(self.root / "report.docx")
        make_xlsx(self.root / "sheet.xlsx")
        make_pptx(self.root / "deck.pptx")
        query = parse_query("reprime")
        threaded = run_search(query, root=self.root, content=True, show_progress=False)
        processed = run_search(
            query, root=self.root, content=True, show_progress=False, processes=2
        )

        def key(m):  # type: ignore[no-untyped-def]
            return (str(m.path), m.score, m.snippet, str(m.location))

        self.assertEqual(sorted(map(key, threaded)), sorted(map(key, processed)))
        suffixes = {m.path.suffix for m in processed}
        self.assertTrue({".pdf", ".docx", ".xlsx", ".pptx"} <= suffixes)


class CliDefaultProcessesTests(unittest.TestCase):
    def test_default_is_content_processes(self) -> None:
        args = cli._build_parser().parse_args(["query"])
        self.assertEqual(args.processes, DEFAULT_CONTENT_PROCESSES)

    def test_zero_selects_threads(self) -> None:
        args = cli._build_parser().parse_args(["query", "--processes", "0"])
        self.assertEqual(args.processes, 0)


if __name__ == "__main__":
    unittest.main()
