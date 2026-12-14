"""Persistent content index (``drive_search.index``) and its use by ``run_search``."""
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import string
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

from _fixtures import NEEDLE, make_docx, make_pdf, make_pptx, make_text_tree, make_xlsx

from drive_search import cli
from drive_search import index as index_module
from drive_search import main
from drive_search.config import LOGGER_NAME
from drive_search.index import ContentIndex
from drive_search.main import run_search
from drive_search.matchers import matcher_for
from drive_search.models import FileEntry, parse_queries, parse_query

_real_extract = main._extract_segments_task


def _paths(results) -> list[str]:
    return sorted(str(m.path) for m in results)


def _entry(path: Path, size: int = 10, mtime: float = 1.0) -> FileEntry:
    return FileEntry(path=path, size_bytes=size, mtime=mtime)


class ContentIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.db = self.dir / "index.sqlite3"
        self.index = ContentIndex(self.db)
        self.segments = [("page 1", f"some text {NEEDLE} here")]

    def tearDown(self) -> None:
        self.index.close()
        self._tmp.cleanup()

    def test_hit_after_put(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        self.assertEqual(self.index.get(entry), self.segments)

    def test_miss_when_absent(self) -> None:
        self.assertIsNone(self.index.get(_entry(self.dir / "missing.txt")))

    def test_miss_on_size_or_mtime_change(self) -> None:
        path = self.dir / "a.txt"
        self.index.put(_entry(path, size=10, mtime=1.0), self.segments)
        self.assertIsNone(self.index.get(_entry(path, size=11, mtime=1.0)))
        self.assertIsNone(self.index.get(_entry(path, size=10, mtime=2.0)))

    def test_miss_on_extractor_version_change(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        with mock.patch.object(index_module, "EXTRACTOR_VERSION", index_module.EXTRACTOR_VERSION + 1):
            other = ContentIndex(self.db)
            try:
                self.assertIsNone(other.get(entry))
            finally:
                other.close()

    def test_injection_safe_path(self) -> None:
        evil = _entry(self.dir / "x'); DROP TABLE files; --.txt")
        self.index.put(evil, self.segments)
        self.assertEqual(self.index.get(evil), self.segments)
        self.assertEqual(self.index.stats().files, 1)

    def test_storage_layout(self) -> None:
        source = Path(index_module.__file__).read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"^\s*(import|from)\s+pickle", source, re.M))
        self.index.put(_entry(self.dir / "a.txt"), self.segments)
        self.index.close()
        conn = sqlite3.connect(self.db)
        try:
            text, lengths, locations = conn.execute(
                "SELECT text, lengths, locations FROM files"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(zlib.decompress(text), b"page 1")
        self.assertEqual(zlib.decompress(lengths), (6).to_bytes(4, "little"))
        self.assertEqual(json.loads(zlib.decompress(locations)), [self.segments[0][1]])

    def test_eviction_respects_cap_and_keeps_newest(self) -> None:
        cap = 64 * 1024
        rng = random.Random(0)
        small = ContentIndex(self.dir / "evict.sqlite3", max_bytes=cap)
        try:
            last = None
            for i in range(20):
                text = "".join(rng.choice(string.ascii_letters) for _ in range(20000))
                last = _entry(self.dir / f"f{i}.txt")
                small.put(last, [("loc", text)])
            self.assertLessEqual(small.stats().stored_bytes, cap)
            self.assertIsNotNone(small.get(last))
        finally:
            small.close()

    def test_clear_empties_index(self) -> None:
        self.index.put(_entry(self.dir / "a.txt"), self.segments)
        self.index.clear()
        self.assertEqual(self.index.stats().files, 0)

    def test_corrupt_db_falls_back_with_warning(self) -> None:
        bad = self.dir / "bad.sqlite3"
        bad.write_bytes(b"this is not a sqlite database " * 200)
        idx = ContentIndex(bad)
        try:
            with self.assertLogs(LOGGER_NAME, level="WARNING"):
                self.assertIsNone(idx.get(_entry(self.dir / "a.txt")))
        finally:
            idx.close()

    def test_locked_db_falls_back_without_error(self) -> None:
        self.index.put(_entry(self.dir / "seed.txt"), self.segments)
        self.index.close()
        blocker = sqlite3.connect(self.db, isolation_level=None)
        try:
            blocker.execute("BEGIN EXCLUSIVE")
            idx = ContentIndex(self.db, busy_timeout_s=0.1)
            entry = _entry(self.dir / "a.txt")
            try:
                # Reads can succeed under WAL; the write needs the lock and must not raise.
                with self.assertLogs(LOGGER_NAME, level="WARNING"):
                    idx.put(entry, self.segments)
                self.assertIsNone(idx.get(entry))
            finally:
                idx.close()
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()


class IndexedSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "tree"
        self.root.mkdir()
        make_text_tree(self.root)
        make_pdf(self.root / "doc.pdf")
        make_docx(self.root / "doc.docx")
        make_xlsx(self.root / "sheet.xlsx")
        make_pptx(self.root / "deck.pptx")
        self.query = parse_query(NEEDLE)
        self.baseline = _paths(
            run_search(self.query, roots=[self.root], content=True, processes=0)
        )
        self.assertTrue(self.baseline)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _search(self, index: ContentIndex | None, processes: int = 0):
        return run_search(
            self.query,
            roots=[self.root],
            content=True,
            processes=processes,
            index=index,
        )

    def test_cold_and_warm_match_baseline_threads(self) -> None:
        idx = ContentIndex(self.dir / "index.sqlite3")
        try:
            self.assertEqual(_paths(self._search(idx)), self.baseline)
            self.assertEqual(_paths(self._search(idx)), self.baseline)
        finally:
            idx.close()

    def test_cold_and_warm_match_baseline_process_pool(self) -> None:
        idx = ContentIndex(self.dir / "index.sqlite3")
        try:
            self.assertEqual(_paths(self._search(idx, processes=2)), self.baseline)
            self.assertEqual(_paths(self._search(idx, processes=2)), self.baseline)
        finally:
            idx.close()

    def test_warm_run_skips_extraction(self) -> None:
        idx = ContentIndex(self.dir / "index.sqlite3")
        try:
            self._search(idx)  # cold: populates the index
            with mock.patch.object(
                main, "_extract_segments_task", side_effect=_real_extract
            ) as spy:
                self._search(idx)  # warm: should hit for every file
            spy.assert_not_called()
        finally:
            idx.close()

    def test_failed_extraction_is_not_cached(self) -> None:
        idx = ContentIndex(self.dir / "index.sqlite3")
        bad = self.root / "bad.txt"
        bad.write_text(NEEDLE, encoding="utf-8")
        try:
            def fake(entry, data):  # noqa: ANN001
                if entry.path == bad:
                    return [], "boom"
                return _real_extract(entry, data)

            with mock.patch.object(main, "_extract_segments_task", side_effect=fake):
                self._search(idx)
            self.assertIsNone(idx.get(FileEntry.from_path(bad)))
            self.assertIsNotNone(idx.get(FileEntry.from_path(self.root / "doc.docx")))
        finally:
            idx.close()

    def test_two_indexes_on_one_db_agree(self) -> None:
        db = self.dir / "shared.sqlite3"
        results: dict[str, list[str]] = {}

        def worker(name: str) -> None:
            idx = ContentIndex(db)
            try:
                results[name] = _paths(self._search(idx))
            finally:
                idx.close()

        threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results["a"], self.baseline)
        self.assertEqual(results["b"], self.baseline)

    def test_match_segments_equals_search_all(self) -> None:
        path = self.root / "doc.docx"
        entry = FileEntry.from_path(path)
        queries = parse_queries(NEEDLE)
        matcher = matcher_for(path)
        data = path.read_bytes()
        segments, err = matcher.extract_segments(path, data)
        self.assertIsNone(err)
        self.assertEqual(
            matcher.match_segments(entry, queries, segments),
            matcher.search_all(entry, queries),
        )


class ContentIndexHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.db = self.dir / "index.sqlite3"
        self.index = ContentIndex(self.db)
        self.segments = [("page 1", f"some text {NEEDLE} here")]

    def tearDown(self) -> None:
        self.index.close()
        self._tmp.cleanup()

    def test_get_decodes_outside_lock(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        real_inflate = index_module._inflate
        lock_free: list[bool] = []

        def probe(blob: bytes, limit: int) -> bytes:
            def try_lock() -> None:
                acquired = self.index._lock.acquire(blocking=False)
                if acquired:
                    self.index._lock.release()
                lock_free.append(acquired)

            worker = threading.Thread(target=try_lock)
            worker.start()
            worker.join()
            return real_inflate(blob, limit)

        with mock.patch.object(index_module, "_inflate", side_effect=probe):
            self.assertEqual(self.index.get(entry), self.segments)
        self.assertTrue(lock_free)
        self.assertTrue(all(lock_free))

    def test_corrupt_blob_is_miss_and_row_deleted(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        self.index.close()
        raw = sqlite3.connect(self.db)
        try:
            raw.execute("UPDATE files SET text = ?", (b"not zlib data",))
            raw.commit()
        finally:
            raw.close()
        idx = ContentIndex(self.db)
        try:
            with self.assertLogs(LOGGER_NAME, level="WARNING"):
                self.assertIsNone(idx.get(entry))
            self.assertEqual(idx.stats().files, 0)
        finally:
            idx.close()

    def test_parse_locations_rejects_wrong_types(self) -> None:
        for bad in ([1, "x"], {"a": "b"}, "ab"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    index_module._parse_locations(json.dumps(bad).encode("ascii"))

    def test_inflate_rejects_payload_over_limit(self) -> None:
        with self.assertRaises(ValueError):
            index_module._inflate(zlib.compress(b"a" * 1000), 100)

    def test_corrupt_db_warning_names_fix(self) -> None:
        bad = self.dir / "bad.sqlite3"
        bad.write_bytes(b"this is not a sqlite database " * 200)
        idx = ContentIndex(bad)
        try:
            with self.assertLogs(LOGGER_NAME, level="WARNING") as captured:
                idx.get(_entry(self.dir / "a.txt"))
            self.assertIn("--clear-index", captured.output[0])
            self.assertIn("Clear index", captured.output[0])
        finally:
            idx.close()

    def test_corrupt_lengths_is_miss_and_row_deleted(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        self.index.close()
        raw = sqlite3.connect(self.db)
        try:
            raw.execute("UPDATE files SET lengths = ?", (zlib.compress((999).to_bytes(4, "little")),))
            raw.commit()
        finally:
            raw.close()
        idx = ContentIndex(self.db)
        try:
            with self.assertLogs(LOGGER_NAME, level="WARNING"):
                self.assertIsNone(idx.get(entry))
            self.assertEqual(idx.stats().files, 0)
        finally:
            idx.close()

    def test_schema_v1_db_is_recreated(self) -> None:
        db = self.dir / "v1.sqlite3"
        conn = sqlite3.connect(db)
        try:
            conn.executescript(
                "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "INSERT INTO meta VALUES ('schema_version', '1'), ('extractor_version', '1');"
                "CREATE TABLE files (path TEXT PRIMARY KEY, size INTEGER NOT NULL,"
                " mtime REAL NOT NULL, extractor_version INTEGER NOT NULL,"
                " segments BLOB NOT NULL, stored_bytes INTEGER NOT NULL, last_used REAL NOT NULL);"
                "INSERT INTO files VALUES ('old', 10, 1.0, 1, x'00', 1, 1.0);"
            )
        finally:
            conn.close()
        idx = ContentIndex(db)
        try:
            entry = _entry(self.dir / "a.txt")
            idx.put(entry, self.segments)
            self.assertEqual(idx.get(entry), self.segments)
            self.assertEqual(idx.stats().files, 1)
        finally:
            idx.close()

    def test_last_used_index_exists(self) -> None:
        self.index.put(_entry(self.dir / "a.txt"), self.segments)
        self.index.close()
        conn = sqlite3.connect(self.db)
        try:
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        finally:
            conn.close()
        self.assertIn("files_last_used", names)

    def test_eviction_counts_rows_from_other_instances(self) -> None:
        cap = 64 * 1024
        db = self.dir / "shared_evict.sqlite3"
        rng = random.Random(1)

        def text() -> str:
            return "".join(rng.choice(string.ascii_letters) for _ in range(20000))

        writer_a = ContentIndex(db, max_bytes=cap)
        writer_b = ContentIndex(db, max_bytes=cap)
        try:
            writer_a.stats()  # open both now so each loads its starting total (0)
            writer_b.stats()
            for i in range(4):
                writer_a.put(_entry(self.dir / f"a{i}.txt"), [("loc", text())])
            for i in range(10):
                writer_b.put(_entry(self.dir / f"b{i}.txt"), [("loc", text())])
        finally:
            writer_a.close()
            writer_b.close()
        conn = sqlite3.connect(db)
        try:
            (on_disk,) = conn.execute("SELECT COALESCE(SUM(stored_bytes), 0) FROM files").fetchone()
        finally:
            conn.close()
        self.assertLessEqual(on_disk, cap)


class CachedDocPrefilterTests(unittest.TestCase):
    SEGMENTS = [
        ("abc", "l1"),
        ("def", "l2"),
        ("ßtrasse ABC", "l3"),
        ("İstanbul", "l4"),
        ("", "l5"),
        ("hello  world", "l6"),
        ("lone \ud800 surrogate", "l7"),
    ]
    RAWS = ["cde", "ABC", "abc", "ss", "i", "\"hello  world\"", "abc def", "zzz", "l", "\ud800"]

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.index = ContentIndex(self.dir / "i.sqlite3")
        self.entry = _entry(self.dir / "x.txt")
        self.index.put(self.entry, self.SEGMENTS)
        self.gate = main._ParseGate()

    def tearDown(self) -> None:
        self.index.close()
        self._tmp.cleanup()

    def test_hit_path_equals_direct_matching(self) -> None:
        matcher = matcher_for(self.entry.path)
        for raw in self.RAWS:
            for case_sensitive in (False, True):
                queries = parse_queries(raw, case_sensitive=case_sensitive)
                with self.subTest(raw=raw, case_sensitive=case_sensitive):
                    expected = matcher.match_segments(self.entry, queries, self.SEGMENTS)
                    actual = main._index_task(self.entry, queries, self.index, None, self.gate)
                    self.assertEqual(actual, expected)

    def test_cross_segment_needle_never_matches(self) -> None:
        queries = parse_queries("cde")
        self.assertEqual(main._index_task(self.entry, queries, self.index, None, self.gate), [])

    def test_non_candidate_skips_locations(self) -> None:
        # Lengths are decoded once per hit: they bound the text size for the read budget.
        # Locations are decoded only for a candidate.
        with mock.patch.object(
            index_module, "_parse_lengths", wraps=index_module._parse_lengths
        ) as lengths, mock.patch.object(
            index_module, "_parse_locations", wraps=index_module._parse_locations
        ) as locations:
            self.assertEqual(
                main._index_task(self.entry, parse_queries("zzz"), self.index, None, self.gate), []
            )
            lengths.assert_called_once()
            locations.assert_not_called()
            main._index_task(self.entry, parse_queries("abc"), self.index, None, self.gate)
            self.assertEqual(lengths.call_count, 2)
            locations.assert_called_once()

    def test_might_match_is_case_aware(self) -> None:
        doc = self.index.probe(self.entry).load()
        self.assertIsNotNone(doc)
        self.assertTrue(doc.might_match(parse_queries("HELLO")))
        self.assertFalse(doc.might_match(parse_queries("HELLO", case_sensitive=True)))


class IndexInsideRootsTests(unittest.TestCase):
    def test_equal_nested_and_sibling_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "tree"
            self.assertEqual(index_module.index_inside_roots(root, [root]), root)
            self.assertEqual(index_module.index_inside_roots(root / "sub" / "i.db", [root]), root)
            self.assertIsNone(index_module.index_inside_roots(base / "tree2" / "i.db", [root]))
            self.assertIsNone(index_module.index_inside_roots(base / "i.db", [root]))


class _RecordingBudget(main._ByteBudget):
    """Byte budget that records every grant so tests can check hits stay within it."""

    def __init__(self, budget: int) -> None:
        super().__init__(budget)
        self._log_lock = threading.Lock()
        self.granted: list[int] = []
        self.outstanding = 0
        self.peak = 0

    def reserve(self, amount: int) -> int:
        granted = super().reserve(amount)
        with self._log_lock:
            self.granted.append(granted)
            self.outstanding += granted
            self.peak = max(self.peak, self.outstanding)
        return granted

    def release(self, amount: int) -> None:
        with self._log_lock:
            self.outstanding -= amount
        super().release(amount)


class HitBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "tree"
        self.root.mkdir()
        make_text_tree(self.root)
        make_docx(self.root / "doc.docx")
        self.query = parse_query(NEEDLE)
        self.index = ContentIndex(self.dir / "index.sqlite3")
        run_search(self.query, roots=[self.root], content=True, processes=0, index=self.index)

    def tearDown(self) -> None:
        self.index.close()
        self._tmp.cleanup()

    def test_hits_reserve_and_release_within_budget(self) -> None:
        budget = _RecordingBudget(main._READ_BUDGET_BYTES)
        with mock.patch.object(main, "_read_budget", budget), mock.patch.object(
            main, "_read_bytes", wraps=main._read_bytes
        ) as reads:
            results = run_search(self.query, roots=[self.root], content=True, processes=0, index=self.index)
        self.assertTrue(results)
        reads.assert_not_called()  # warm hits read nothing from disk
        self.assertGreater(len(budget.granted), 0)
        self.assertEqual(budget.outstanding, 0)
        self.assertLessEqual(budget.peak, main._READ_BUDGET_BYTES)


class ContentIndexFollowUpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.db = self.dir / "index.sqlite3"
        self.index = ContentIndex(self.db)
        self.segments = [("page 1", f"some text {NEEDLE} here")]

    def tearDown(self) -> None:
        self.index.close()
        self._tmp.cleanup()

    def test_oversize_entry_is_not_cached(self) -> None:
        with mock.patch.object(index_module, "_MAX_DECODED_BYTES", 1000):
            with self.assertLogs(LOGGER_NAME, level="INFO") as captured:
                self.index.put(_entry(self.dir / "big.txt"), [("x" * 5000, "loc")])
        self.assertIn("too large to cache", captured.output[0])
        self.assertEqual(self.index.stats().files, 0)

    def test_over_cap_row_is_miss_and_kept(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, [("x" * 5000, "loc")])
        with mock.patch.object(index_module, "_MAX_DECODED_BYTES", 1000):
            self.assertIsNone(self.index.get(entry))
        self.assertEqual(self.index.stats().files, 1)
        self.assertEqual(self.index.get(entry), [("x" * 5000, "loc")])

    def test_budget_exhaustion_is_miss_not_corruption(self) -> None:
        blob = zlib.compress(b"abc")
        on_corrupt = mock.Mock()
        doc = index_module.CachedDoc("abc", 3, blob, blob, 0, on_corrupt=on_corrupt)
        self.assertIsNone(doc.segments())
        on_corrupt.assert_not_called()

    def test_clear_removes_sidecars_before_main_file(self) -> None:
        self.index.put(_entry(self.dir / "a.txt"), self.segments)
        self.index.close()
        for suffix in ("-wal", "-shm"):
            Path(str(self.db) + suffix).touch()
        removed: list[str] = []
        real_remove = os.remove

        def recording(path: str) -> None:
            removed.append(Path(path).name)
            real_remove(path)

        with mock.patch.object(index_module.os, "remove", side_effect=recording):
            self.assertIsNone(ContentIndex(self.db).clear())
        self.assertEqual(removed, ["index.sqlite3-wal", "index.sqlite3-shm", "index.sqlite3"])
        self.assertFalse(self.db.exists())

    def test_clear_in_use_returns_message(self) -> None:
        self.index.put(_entry(self.dir / "a.txt"), self.segments)
        self.index.close()
        real_remove = os.remove

        def held(path: str) -> None:
            if Path(path) == self.db:
                raise PermissionError(32, "in use")
            real_remove(path)

        with mock.patch.object(index_module.os, "remove", side_effect=held), self.assertLogs(
            LOGGER_NAME, level="WARNING"
        ):
            message = ContentIndex(self.db).clear()
        self.assertEqual(message, index_module._IN_USE_MESSAGE)
        self.assertTrue(self.db.exists())

    def test_read_index_stats_is_read_only_and_creates_nothing(self) -> None:
        absent = self.dir / "absent"
        self.assertEqual(index_module.read_index_stats(absent / "i.sqlite3").files, 0)
        self.assertFalse(absent.exists())

        self.index.put(_entry(self.dir / "a.txt"), self.segments)
        with mock.patch.object(index_module.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            stats = index_module.read_index_stats(self.db)
        self.assertEqual(stats.files, 1)
        self.assertIn("mode=ro", connect.call_args.args[0])
        self.assertTrue(connect.call_args.kwargs.get("uri"))

    def test_repeat_put_keeps_accounting_exact(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        once = self.index.stats().stored_bytes
        self.index.put(entry, self.segments)
        self.assertEqual(self.index.stats().stored_bytes, once)
        self.assertEqual(self.index.stats().files, 1)
        self.assertEqual(index_module.read_index_stats(self.db).stored_bytes, once)

    def test_touch_flush_writes_outside_lock(self) -> None:
        entry = _entry(self.dir / "a.txt")
        self.index.put(entry, self.segments)
        for i in range(index_module._FLUSH_TOUCHES_AT):
            self.index._touched[f"k{i}"] = 1.0
        real_write = self.index._write_touches
        lock_free: list[bool] = []

        def probe(batch: dict[str, float]) -> None:
            def try_lock() -> None:
                acquired = self.index._lock.acquire(blocking=False)
                if acquired:
                    self.index._lock.release()
                lock_free.append(acquired)

            worker = threading.Thread(target=try_lock)
            worker.start()
            worker.join()
            real_write(batch)

        with mock.patch.object(self.index, "_write_touches", side_effect=probe):
            self.assertEqual(self.index.get(entry), self.segments)
        self.assertEqual(lock_free, [True])


class _EventBudget(main._ByteBudget):
    """Byte budget that logs reserve/release into a list shared with the inflate probe."""

    def __init__(self, budget: int, events: list[tuple[str, int]]) -> None:
        super().__init__(budget)
        self._events = events
        self._log_lock = threading.Lock()
        self.outstanding = 0

    def reserve(self, amount: int) -> int:
        granted = super().reserve(amount)
        with self._log_lock:
            self.outstanding += granted
            self._events.append(("reserve", granted))
        return granted

    def release(self, amount: int) -> None:
        with self._log_lock:
            self.outstanding -= amount
            self._events.append(("release", amount))
        super().release(amount)


def _stored_text_blob(db: Path) -> bytes:
    conn = sqlite3.connect(db)
    try:
        (blob,) = conn.execute("SELECT text FROM files").fetchone()
    finally:
        conn.close()
    return blob


class ReserveBeforeInflateTests(unittest.TestCase):
    """A cached hit reserves its decoded-size bound on the read budget before the text inflates."""

    SEGMENTS = [
        ("plain ascii " + NEEDLE, "p1"),
        ("中文 ünïcode 😀", "p2"),
        ("lone \ud800 surrogate", "p3"),
    ]
    QUERY = "ascii"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.db = self.dir / "index.sqlite3"
        self.index = ContentIndex(self.db)
        self.entry = _entry(self.dir / "x.txt")
        self.index.put(self.entry, self.SEGMENTS)
        self.gate = main._ParseGate()
        self.events: list[tuple[str, int]] = []
        self.text_blob = _stored_text_blob(self.db)
        self.expected = matcher_for(self.entry.path).match_segments(
            self.entry, parse_queries(self.QUERY), self.SEGMENTS
        )

    def tearDown(self) -> None:
        self.index.close()
        self._tmp.cleanup()

    def _inflate_probe(self):  # type: ignore[no-untyped-def]
        """Log every inflate, tagged ``inflate-text`` for the stored text blob only."""
        real = index_module._inflate

        def probe(blob: bytes, limit: int) -> bytes:
            kind = "inflate-text" if blob == self.text_blob else "inflate-other"
            self.events.append((kind, limit))
            return real(blob, limit)

        return mock.patch.object(index_module, "_inflate", new=probe)

    def _kinds(self) -> list[str]:
        return [kind for kind, _ in self.events]

    def _overwrite(self, sql: str, params: tuple) -> None:  # type: ignore[type-arg]
        raw = sqlite3.connect(self.db)
        try:
            raw.execute(sql, params)
            raw.commit()
        finally:
            raw.close()

    def test_text_inflate_follows_reservation_and_is_sized_from_it(self) -> None:
        budget = _EventBudget(main._READ_BUDGET_BYTES, self.events)
        with mock.patch.object(main, "_read_budget", budget), self._inflate_probe():
            found = main._index_task(self.entry, parse_queries(self.QUERY), self.index, None, self.gate)
        self.assertEqual(found, self.expected)
        kinds = self._kinds()
        self.assertEqual(kinds.count("inflate-text"), 1)
        self.assertLess(kinds.index("reserve"), kinds.index("inflate-text"))
        granted = self.events[kinds.index("reserve")][1]
        inflate_limit = self.events[kinds.index("inflate-text")][1]
        decoded = len("".join(text for text, _ in self.SEGMENTS).encode("utf-8", "surrogatepass"))
        self.assertGreaterEqual(inflate_limit, decoded)  # the bound covers the real text
        self.assertEqual(granted, main._HIT_COPIES * inflate_limit)
        self.assertEqual(budget.outstanding, 0)

    def test_inflate_waits_until_the_budget_has_room(self) -> None:
        size = main._HIT_COPIES * self.index.probe(self.entry).decoded_bound
        budget = _EventBudget(size, self.events)
        held = budget.reserve(size)  # another worker holds the whole budget
        found: list = []

        def worker() -> None:
            found.extend(main._index_task(self.entry, parse_queries(self.QUERY), self.index, None, self.gate))

        thread = threading.Thread(target=worker, daemon=True)
        with mock.patch.object(main, "_read_budget", budget), self._inflate_probe():
            thread.start()
            try:
                thread.join(timeout=0.3)
                self.assertTrue(thread.is_alive())  # parked in reserve, not inflating
                self.assertNotIn("inflate-text", self._kinds())
            finally:
                budget.release(held)  # always free the worker, even when an assertion fails
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(found, self.expected)
        kinds = self._kinds()
        self.assertLess(kinds.index("release"), kinds.index("inflate-text"))
        self.assertEqual(budget.outstanding, 0)

    def test_over_cap_hit_releases_its_reservation(self) -> None:
        big = _entry(self.dir / "big.txt")
        self.index.put(big, [("x" * 5000, "loc")])
        budget = _EventBudget(main._READ_BUDGET_BYTES, self.events)
        with mock.patch.object(main, "_read_budget", budget), mock.patch.object(
            index_module, "_MAX_DECODED_BYTES", 1000
        ), self.assertLogs(LOGGER_NAME, level="WARNING"):
            # Over-cap is a miss: the file is re-read (absent here, so skipped), the row is kept.
            main._index_task(big, parse_queries("x"), self.index, None, self.gate)
        self.assertIn("reserve", self._kinds())
        self.assertEqual(budget.outstanding, 0)
        self.assertEqual(self.index.stats().files, 2)

    def test_corrupt_text_releases_and_drops_row(self) -> None:
        self._overwrite("UPDATE files SET text = ?", (b"not zlib data",))
        budget = _EventBudget(main._READ_BUDGET_BYTES, self.events)
        with mock.patch.object(main, "_read_budget", budget), self.assertLogs(LOGGER_NAME, level="WARNING"):
            main._index_task(self.entry, parse_queries(self.QUERY), self.index, None, self.gate)
        self.assertIn("reserve", self._kinds())
        self.assertEqual(budget.outstanding, 0)
        self.assertEqual(self.index.stats().files, 0)

    def test_lengths_shorter_than_text_is_corrupt_not_a_miss(self) -> None:
        # One code point claimed for text that is far longer: the bound is too small, so
        # the row is corrupt (dropped), not merely over the cap (kept).
        self._overwrite("UPDATE files SET lengths = ?", (zlib.compress((1).to_bytes(4, "little")),))
        budget = _EventBudget(main._READ_BUDGET_BYTES, self.events)
        with mock.patch.object(main, "_read_budget", budget), self.assertLogs(
            LOGGER_NAME, level="WARNING"
        ) as captured:
            main._index_task(self.entry, parse_queries(self.QUERY), self.index, None, self.gate)
        self.assertIn("Corrupt index entry", captured.output[0])
        self.assertEqual(budget.outstanding, 0)
        self.assertEqual(self.index.stats().files, 0)

    def test_exception_in_match_releases_reservation(self) -> None:
        budget = _EventBudget(main._READ_BUDGET_BYTES, self.events)
        with mock.patch.object(main, "_read_budget", budget), mock.patch.object(
            index_module.CachedDoc, "might_match", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                main._index_task(self.entry, parse_queries(self.QUERY), self.index, None, self.gate)
        self.assertIn("reserve", self._kinds())
        self.assertEqual(budget.outstanding, 0)

    def test_decoded_bound_covers_multibyte_text(self) -> None:
        texts = ["abc", "中" * 100, "😀" * 50, "\ud800" * 10, "ß İ ﬁ", ""]
        for i, text in enumerate(texts):
            entry = _entry(self.dir / f"m{i}.txt")
            self.index.put(entry, [(text, "loc")])
            pending = self.index.probe(entry)
            self.assertIsNotNone(pending)
            actual = len(text.encode("utf-8", "surrogatepass"))
            with self.subTest(text=text[:10]):
                self.assertGreaterEqual(pending.decoded_bound, actual)
                doc = pending.load()
                self.assertIsNotNone(doc)
                self.assertEqual(doc.text_bytes, actual)


    def test_reservation_shrinks_to_decoded_size_after_load(self) -> None:
        budget = _EventBudget(main._READ_BUDGET_BYTES, self.events)
        held_at_match: list[int] = []
        real_might_match = index_module.CachedDoc.might_match

        def record(doc, queries):  # type: ignore[no-untyped-def]
            held_at_match.append(budget.outstanding)
            return real_might_match(doc, queries)

        with mock.patch.object(main, "_read_budget", budget), self._inflate_probe(), mock.patch.object(
            index_module.CachedDoc, "might_match", record
        ):
            found = main._index_task(self.entry, parse_queries(self.QUERY), self.index, None, self.gate)
        self.assertEqual(found, self.expected)
        decoded = len("".join(text for text, _ in self.SEGMENTS).encode("utf-8", "surrogatepass"))
        # Matching runs under the shrunken reservation: 3 x the real decoded size, not 3 x the bound.
        self.assertEqual(held_at_match, [main._HIT_COPIES * decoded])
        bound = self.events[self._kinds().index("inflate-text")][1]
        self.assertGreater(bound, decoded)
        # The surplus is handed back right after the inflate, and nothing stays outstanding.
        self.assertIn(("release", main._HIT_COPIES * (bound - decoded)), self.events)
        self.assertLess(self._kinds().index("inflate-text"), self.events.index(
            ("release", main._HIT_COPIES * (bound - decoded))
        ))
        self.assertEqual(budget.outstanding, 0)

    def test_lengths_over_cap_is_miss_and_row_kept(self) -> None:
        with mock.patch.object(index_module, "_MAX_LENGTHS_BYTES", 2):
            self.assertIsNone(self.index.probe(self.entry))
        self.assertEqual(self.index.stats().files, 1)
        self.assertIsNotNone(self.index.probe(self.entry))

    def test_oversize_lengths_are_not_stored(self) -> None:
        with mock.patch.object(index_module, "_MAX_LENGTHS_BYTES", 8), self.assertLogs(
            LOGGER_NAME, level="INFO"
        ) as captured:
            self.index.put(_entry(self.dir / "many.txt"), [("a", "l")] * 3)  # 12 bytes of lengths
        self.assertIn("too large to cache", captured.output[0])
        self.assertEqual(self.index.stats().files, 1)  # only the setUp row


class CliIndexArgumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "tree"
        self.root.mkdir()
        make_text_tree(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_index_inside_search_root_exits_2(self) -> None:
        argv = [
            "--root", str(self.root), "--content", "--index",
            "--index-path", str(self.root / "idx.sqlite3"), "reprime",
        ]
        with mock.patch.object(cli, "run_search") as run, self.assertLogs(LOGGER_NAME, level="ERROR"):
            code = cli.main(argv)
        self.assertEqual(code, 2)
        run.assert_not_called()

    def test_index_outside_roots_is_allowed(self) -> None:
        argv = [
            "--root", str(self.root), "--content", "--index",
            "--index-path", str(self.dir / "idx.sqlite3"), "reprime",
        ]
        with mock.patch.object(cli, "run_search", return_value=[]) as run:
            self.assertEqual(cli.main(argv), 0)
        run.assert_called_once()

    def test_query_required_without_clear_index(self) -> None:
        with mock.patch.object(cli, "run_search") as run, self.assertLogs(LOGGER_NAME, level="ERROR") as captured:
            code = cli.main(["--root", str(self.root)])
        self.assertEqual(code, 2)
        self.assertIn("A query is required unless --clear-index is given.", captured.output[0])
        run.assert_not_called()

    def test_clear_index_needs_no_query(self) -> None:
        argv = ["--root", str(self.root), "--clear-index", "--index-path", str(self.dir / "c.sqlite3")]
        self.assertEqual(cli.main(argv), 0)


if __name__ == "__main__":
    unittest.main()
