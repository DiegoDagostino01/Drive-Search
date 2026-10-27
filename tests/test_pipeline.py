"""Pipeline concurrency behaviour: bounded in-flight reads, streamed matches,
cancellation mid-read, throttled progress, and tqdm kept out of the engine."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from drive_search import main
from drive_search.main import run_search
from drive_search.models import parse_query

WORKERS = 2
CAP = WORKERS * main._INFLIGHT_PER_WORKER
_original_content_match = main._content_match


def _slow_content_match(entry, queries, data=None):  # type: ignore[no-untyped-def]
    time.sleep(0.01)
    return _original_content_match(entry, queries, data)


def _counting_pool(stats: dict) -> type[ThreadPoolExecutor]:  # type: ignore[type-arg]
    class CountingPool(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):  # type: ignore[no-untyped-def]
            with stats["lock"]:
                stats["inflight"] += 1
                stats["peak"] = max(stats["peak"], stats["inflight"])
            future = super().submit(fn, *args, **kwargs)

            def done(_future) -> None:  # type: ignore[no-untyped-def]
                with stats["lock"]:
                    stats["inflight"] -= 1

            future.add_done_callback(done)
            return future

    return CountingPool


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_content_corpus(self, count: int) -> None:
        for i in range(count):
            (self.root / f"doc{i:03}.txt").write_text("reprime here", encoding="utf-8")

    def test_inflight_content_work_is_capped(self) -> None:
        self._write_content_corpus(60)
        stats = {"lock": threading.Lock(), "inflight": 0, "peak": 0}
        with mock.patch.object(main, "ThreadPoolExecutor", _counting_pool(stats)), \
                mock.patch.object(main, "_content_match", _slow_content_match):
            run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=WORKERS,
                show_progress=False,
            )
        self.assertLessEqual(stats["peak"], CAP)
        self.assertGreater(stats["peak"], 1)

    def test_content_matches_stream_before_scan_completes(self) -> None:
        self._write_content_corpus(40)
        timeline: list[tuple[str, object]] = []
        run_search(
            parse_query("reprime"),
            roots=[self.root],
            content=True,
            workers=WORKERS,
            show_progress=False,
            on_progress=lambda e: timeline.append(("progress", e)),
            on_match=lambda batch: timeline.append(("match", batch)),
        )
        kinds = [kind for kind, _ in timeline]
        self.assertIn("match", kinds)
        first_match = kinds.index("match")
        final_scan = max(
            i
            for i, (kind, event) in enumerate(timeline)
            if kind == "progress"
            and getattr(event, "phase", None) == "scanning"
            and getattr(event, "total", None) is not None
        )
        self.assertLess(first_match, final_scan)

    def test_cancel_mid_read_returns_partial_and_stops(self) -> None:
        self._write_content_corpus(60)
        cancel = threading.Event()

        def on_progress(event) -> None:  # type: ignore[no-untyped-def]
            if event.phase == "reading" and event.processed >= 1:
                cancel.set()

        result: dict[str, list] = {}

        def target() -> None:
            result["partial"] = run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=WORKERS,
                show_progress=False,
                should_cancel=cancel.is_set,
                on_progress=on_progress,
            )

        with mock.patch.object(main, "_content_match", _slow_content_match):
            full = run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=WORKERS,
                show_progress=False,
            )
            worker = threading.Thread(target=target, daemon=True)
            worker.start()
            worker.join(timeout=30)

        self.assertFalse(worker.is_alive())
        partial_paths = {m.path for m in result["partial"]}
        full_paths = {m.path for m in full}
        self.assertTrue(partial_paths <= full_paths)
        self.assertLess(len(result["partial"]), len(full))

    def test_cancel_returns_promptly_with_partial_results(self) -> None:
        self._write_content_corpus(20)

        def slow_content(entry, queries):  # type: ignore[no-untyped-def]
            if entry.path.name == "doc000.txt":
                return _original_content_match(entry, queries)
            time.sleep(3)
            return []

        deadline = time.monotonic() + 0.5
        with mock.patch.object(main, "_content_match", slow_content):
            start = time.monotonic()
            results = run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=WORKERS,
                show_progress=False,
                should_cancel=lambda: time.monotonic() >= deadline,
            )
            elapsed = time.monotonic() - start
        self.assertLess(elapsed, 1.5)
        self.assertEqual([m.path.name for m in results], ["doc000.txt"])

    def test_inflight_cap_uses_processes_when_set(self) -> None:
        self._write_content_corpus(60)
        stats = {"lock": threading.Lock(), "inflight": 0, "peak": 0, "max_workers": None}
        counting = _counting_pool(stats)

        def fake_process_pool(max_workers: int):  # type: ignore[no-untyped-def]
            stats["max_workers"] = max_workers
            return counting(max_workers=max_workers)

        with mock.patch.object(main, "ProcessPoolExecutor", fake_process_pool), \
                mock.patch.object(main, "_content_match", _slow_content_match):
            run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=16,
                processes=WORKERS,
                show_progress=False,
            )
        self.assertEqual(stats["max_workers"], WORKERS)
        self.assertLessEqual(stats["peak"], CAP)
        self.assertGreater(stats["peak"], 1)

    def test_progress_is_throttled_with_phase_boundaries_kept(self) -> None:
        for i in range(1000):
            (self.root / f"file{i:04}.txt").write_text("x", encoding="utf-8")
        events: list = []
        run_search(
            parse_query("zzznomatch"),
            roots=[self.root],
            content=False,
            show_progress=False,
            on_progress=events.append,
        )
        scanning = [e for e in events if e.phase == "scanning"]
        self.assertGreater(len(scanning), 0)
        self.assertLess(len(scanning), 1000)
        self.assertEqual(scanning[0].processed, 1)
        self.assertEqual((scanning[-1].processed, scanning[-1].total), (1000, 1000))

    def test_on_match_error_does_not_abort_search(self) -> None:
        self._write_content_corpus(10)
        calls: list[int] = []

        def failing(batch) -> None:  # type: ignore[no-untyped-def]
            calls.append(len(batch))
            raise RuntimeError("boom")

        with self.assertLogs(main.logger, level="WARNING") as logs:
            results = run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=WORKERS,
                show_progress=False,
                on_match=failing,
            )
        self.assertEqual(len(results), 10)
        self.assertGreater(len(calls), 0)
        self.assertTrue(any("on_match callback failed" in line for line in logs.output))

    def test_process_mode_read_ahead_is_bounded_by_budget(self) -> None:
        self._write_content_corpus(60)  # each file is 12 bytes
        held = {"count": 0, "peak": 0}
        held_lock = threading.Lock()
        real_read = main._read_bytes

        def counted_read(entry):  # type: ignore[no-untyped-def]
            data = real_read(entry)
            with held_lock:
                held["count"] += 1
                held["peak"] = max(held["peak"], held["count"])
            return data

        def parse_and_release(entry, queries, data=None):  # type: ignore[no-untyped-def]
            time.sleep(0.01)
            with held_lock:
                held["count"] -= 1
            return []

        with mock.patch.object(main, "ProcessPoolExecutor", ThreadPoolExecutor), \
                mock.patch.object(main, "_read_bytes", counted_read), \
                mock.patch.object(main, "_content_match", parse_and_release), \
                mock.patch.object(main, "_read_budget", main._ByteBudget(3 * 12)):
            run_search(
                parse_query("reprime"),
                roots=[self.root],
                content=True,
                workers=16,
                processes=WORKERS,
                show_progress=False,
            )
        self.assertLessEqual(held["peak"], 3)
        self.assertGreater(held["peak"], 1)

    def test_engine_does_not_import_tqdm(self) -> None:
        source = Path(main.__file__).read_text(encoding="utf-8")
        self.assertNotIn("tqdm", source)


if __name__ == "__main__":
    unittest.main()
