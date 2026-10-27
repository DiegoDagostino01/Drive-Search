"""Persistent content cache: extracted segments per file, keyed by (path, size, mtime).

Stores the output of ``ContentMatcher.extract_segments`` so warm searches skip
parsing. Query-independent, so one cache serves every search. Plain stdlib
``sqlite3``; no Qt. Any SQLite failure disables the index for this instance and
the search continues without it.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
import time
import zlib
from array import array
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_INDEX_MAX_BYTES, LOGGER_NAME
from .models import FileEntry, SearchQuery

logger = logging.getLogger(LOGGER_NAME)

SCHEMA_VERSION = 2
# ponytail: bump when extraction output changes for the same file, so stale rows are dropped.
EXTRACTOR_VERSION = 1

Segment = tuple[str, str]

_FLUSH_TOUCHES_AT = 512
_EVICT_TARGET_RATIO = 0.9  # hysteresis: evict down to 90% of the cap, not just under it
_MAX_DECODED_BYTES = 64 * 1024 * 1024  # per-file decoded cap; hits reserve a multiple of it on the read budget
# UTF-8 (and ``surrogatepass``) never spends more than 4 bytes per code point. The stored
# segment lengths count code points, so this turns them into a safe decoded-size bound.
_MAX_UTF8_BYTES_PER_CODE_POINT = 4
# Honest lengths are 4 bytes per segment. A larger blob is a miss, never inflated past this,
# and ``_encode`` refuses to store one (or the row would miss on every search).
_MAX_LENGTHS_BYTES = 16 * 1024 * 1024
_CORRUPT_HINT = "run with --clear-index or use 'Clear index' in the app"
_IN_USE_MESSAGE = "The index is in use by another search. Close other searches and try again."

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS files ("
    " path TEXT PRIMARY KEY,"
    " size INTEGER NOT NULL,"
    " mtime REAL NOT NULL,"
    " extractor_version INTEGER NOT NULL,"
    " text BLOB NOT NULL,"
    " lengths BLOB NOT NULL,"
    " locations BLOB NOT NULL,"
    " stored_bytes INTEGER NOT NULL,"
    " last_used REAL NOT NULL)",
    "CREATE INDEX IF NOT EXISTS files_last_used ON files(last_used)",
)


@dataclass(frozen=True)
class IndexStats:
    path: Path
    files: int
    stored_bytes: int
    db_bytes: int
    max_bytes: int
    enabled: bool


def default_index_path() -> Path:
    """``%LOCALAPPDATA%\\drive_search\\content_index.sqlite3``, or ``~/.drive_search`` if unset."""
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) / "drive_search" if local else Path.home() / ".drive_search"
    return base / "content_index.sqlite3"


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def index_inside_roots(index_path: Path, roots: Iterable[Path]) -> Path | None:
    """Return the first root equal to or containing ``index_path``, else ``None``."""
    target = os.path.normcase(os.path.realpath(str(index_path)))
    for root in roots:
        base = os.path.normcase(os.path.realpath(str(root))).rstrip(os.sep) + os.sep
        if target == base.rstrip(os.sep) or target.startswith(base):
            return root
    return None


def _db_bytes(path: Path) -> int:
    total = 0
    for candidate in (path, Path(str(path) + "-wal")):
        try:
            total += candidate.stat().st_size
        except OSError:
            pass
    return total


def read_index_stats(path: Path | str, *, max_bytes: int = DEFAULT_INDEX_MAX_BYTES) -> IndexStats:
    """Stats for display. Never creates, migrates, or checkpoints the index file."""
    db = Path(os.path.abspath(path))
    if not db.exists():
        return IndexStats(path=db, files=0, stored_bytes=0, db_bytes=0, max_bytes=max_bytes, enabled=True)
    files = stored = 0
    enabled = True
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=1.0)
        try:
            files, stored = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(stored_bytes), 0) FROM files"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.debug("Content index stats unavailable: %s", exc)
        enabled = False
    return IndexStats(
        path=db,
        files=int(files),
        stored_bytes=int(stored),
        db_bytes=_db_bytes(db),
        max_bytes=max_bytes,
        enabled=enabled,
    )


_LEN_TYPE = next(code for code in "IL" if array(code).itemsize == 4)
_LEN_SIZE = array(_LEN_TYPE).itemsize
_BIG_ENDIAN = sys.byteorder == "big"


class _LimitExceeded(ValueError):
    """Data is over a size limit: a miss, not corruption, so the stored row is kept."""


def _inflate(blob: bytes, limit: int) -> bytes:
    if limit <= 0:  # zlib reads max_length=0 as unlimited; refuse instead
        raise _LimitExceeded("cached data exceeds the decode limit")
    decompressor = zlib.decompressobj()
    # One byte of headroom so an exact-size payload still reaches end-of-stream.
    payload = decompressor.decompress(blob, limit + 1)
    if len(payload) > limit or decompressor.unconsumed_tail:
        raise _LimitExceeded("cached data exceeds the decode limit")
    if not decompressor.eof:
        raise ValueError("cached data is truncated")
    return payload


def _encode(segments: Sequence[Segment]) -> tuple[bytes, bytes, bytes]:
    """Return ``(text, lengths, locations)`` blobs; raises on a malformed segment."""
    texts: list[str] = []
    lengths: array[int] = array(_LEN_TYPE)
    locations: list[str] = []
    for raw_segment in segments:
        segment: object = raw_segment
        if not isinstance(segment, (tuple, list)) or len(segment) != 2:
            raise ValueError("segment is not a pair")
        text, location = segment
        if not (isinstance(text, str) and isinstance(location, str)):
            raise ValueError("segment parts must be str")
        texts.append(text)
        lengths.append(len(text))  # OverflowError above 4 G code points
        locations.append(location)
    if _BIG_ENDIAN:
        lengths.byteswap()
    text_payload = "".join(texts).encode("utf-8", "surrogatepass")
    if len(text_payload) > _MAX_DECODED_BYTES:
        raise _LimitExceeded(f"{len(text_payload)} bytes of text")
    lengths_payload = lengths.tobytes()
    if len(lengths_payload) > _MAX_LENGTHS_BYTES:
        raise _LimitExceeded(f"{len(lengths_payload)} bytes of segment lengths")
    return (
        zlib.compress(text_payload, 6),
        zlib.compress(lengths_payload, 6),
        zlib.compress(json.dumps(locations).encode("ascii"), 6),
    )


def _parse_lengths(payload: bytes) -> array[int]:
    if len(payload) % _LEN_SIZE:
        raise ValueError("cached lengths have a bad size")
    lengths: array[int] = array(_LEN_TYPE)
    lengths.frombytes(payload)
    if _BIG_ENDIAN:
        lengths.byteswap()
    return lengths


def _parse_locations(payload: bytes) -> list[str]:
    raw: object = json.loads(payload)
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError("cached locations are not a list of strings")
    return [str(item) for item in raw]


class CachedDoc:
    """One cached file: ``text`` is decoded up front, lengths and locations on demand."""

    def __init__(
        self,
        text: str,
        text_bytes: int,
        lengths_blob: bytes,
        locations_blob: bytes,
        budget_left: int,
        on_corrupt: Callable[[BaseException], None],
        *,
        lengths: array[int] | None = None,  # already parsed by PendingDoc; then budget_left excludes them
    ) -> None:
        self.text = text
        self.text_bytes = text_bytes  # decoded UTF-8 size
        self._lengths_blob = lengths_blob
        self._locations_blob = locations_blob
        self._lengths = lengths
        self._budget = budget_left  # decode bytes left across the blobs still to inflate
        self._on_corrupt = on_corrupt
        self._folded: str | None = None

    def might_match(self, queries: Sequence[SearchQuery]) -> bool:
        """False means the matcher would find nothing; True may be a cross-segment false positive."""
        for query in queries:
            for needle in query.needles:
                if not needle:  # the matcher never matches an empty needle
                    continue
                if query.case_sensitive:
                    if needle in self.text:
                        return True
                else:
                    if self._folded is None:
                        self._folded = self.text.casefold()
                    if needle.casefold() in self._folded:
                        return True
        return False

    def segments(self) -> list[Segment] | None:
        """Rebuild the exact segment list; ``None`` (row dropped) if the metadata is corrupt."""
        try:
            if self._lengths is None:
                lengths = _parse_lengths(self._take(self._lengths_blob))
            else:
                lengths = self._lengths
            locations = _parse_locations(self._take(self._locations_blob))
        except _LimitExceeded:
            return None  # over the per-file budget: miss, keep the row
        except (zlib.error, ValueError, TypeError) as exc:
            self._on_corrupt(exc)
            return None
        if len(lengths) != len(locations) or sum(lengths) != len(self.text):
            self._on_corrupt(ValueError("segment metadata does not match the text"))
            return None
        segments: list[Segment] = []
        pos = 0
        for length, location in zip(lengths, locations):
            segments.append((self.text[pos : pos + length], location))
            pos += length
        return segments

    def _take(self, blob: bytes) -> bytes:
        payload = _inflate(blob, self._budget)
        self._budget -= len(payload)
        return payload


class PendingDoc:
    """A cached row with its lengths decoded and its text blob still compressed.

    ``decoded_bound`` is an upper bound on the decoded text size. A caller reserves
    budget for it, then calls :meth:`load`, which inflates the text under that bound.
    """

    def __init__(
        self,
        index: ContentIndex,
        key: str,
        blobs: tuple[bytes, bytes, bytes],
        stored: int,
        lengths: array[int],
        lengths_bytes: int,
    ) -> None:
        self._index = index
        self._key = key
        self._blobs = blobs  # (text, lengths, locations), as stored
        self._stored = stored
        self._lengths = lengths
        self._lengths_bytes = lengths_bytes  # decoded size of the lengths blob, charged to the file budget
        self._code_points = sum(lengths)
        self.decoded_bound = min(_MAX_DECODED_BYTES, _MAX_UTF8_BYTES_PER_CODE_POINT * self._code_points)

    def load(self) -> CachedDoc | None:
        """Inflate the text, never past ``decoded_bound``. ``None`` is a miss or a dropped corrupt row."""
        text_blob, lengths_blob, locations_blob = self._blobs
        bound = self.decoded_bound
        try:
            # The limit is the reserved bound, so the inflate can never exceed the reservation.
            payload = _inflate(text_blob, max(bound, 1))
            text = payload.decode("utf-8", "surrogatepass")
        except _LimitExceeded:
            if bound < _MAX_DECODED_BYTES:
                # Honest rows never inflate past their own bound, so this row is corrupt.
                self._drop(ValueError("text is longer than its segment lengths allow"))
            return None  # otherwise over the decode cap: miss, keep the row
        except (zlib.error, ValueError, TypeError) as exc:
            self._drop(exc)
            return None
        if len(text) != self._code_points:
            self._drop(ValueError("segment metadata does not match the text"))
            return None
        self._index._touch(self._key)
        return CachedDoc(
            text,
            len(payload),
            lengths_blob,
            locations_blob,
            _MAX_DECODED_BYTES - len(payload) - self._lengths_bytes,
            on_corrupt=self._drop,
            lengths=self._lengths,
        )

    def _drop(self, exc: BaseException) -> None:
        self._index._drop_corrupt(self._key, self._blobs, self._stored, exc)


class ContentIndex:
    """One SQLite connection shared across threads, serialised by a lock."""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        max_bytes: int = DEFAULT_INDEX_MAX_BYTES,
        busy_timeout_s: float = 5.0,
    ) -> None:
        self.path = Path(path) if path is not None else default_index_path()
        self._max_bytes = max_bytes
        self._busy_timeout_s = busy_timeout_s
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._disabled = False
        self._total = 0  # sum of stored_bytes; loaded on open, kept in step with puts/evictions
        self._touched: dict[str, float] = {}  # last_used updates, flushed in batches

    # -- public API -------------------------------------------------------

    def probe(self, entry: FileEntry) -> PendingDoc | None:
        """Validate the row and decode only its segment lengths; ``None`` is a miss.

        The text stays compressed. Budget-aware callers reserve ``pending.decoded_bound``
        and then call :meth:`PendingDoc.load`, so the text is never inflated unbudgeted.
        """
        key = _key(entry.path)
        with self._lock:
            conn = self._connection()
            if conn is None:
                return None
            try:
                row = conn.execute(
                    "SELECT size, mtime, extractor_version, text, lengths, locations, stored_bytes"
                    " FROM files WHERE path = ?",
                    (key,),
                ).fetchone()
            except sqlite3.Error as exc:
                self._disable(exc)
                return None
        if row is None or row[0] != entry.size_bytes or row[1] != entry.mtime:
            return None
        if row[2] != EXTRACTOR_VERSION:
            return None
        blobs = (row[3], row[4], row[5])
        stored = row[6]
        try:
            lengths_payload = _inflate(row[4], _MAX_LENGTHS_BYTES)
            lengths = _parse_lengths(lengths_payload)
        except _LimitExceeded:
            return None  # over the decode cap: miss, keep the row
        except (zlib.error, ValueError, TypeError) as exc:
            self._drop_corrupt(key, blobs, stored, exc)
            return None
        return PendingDoc(self, key, blobs, stored, lengths, len(lengths_payload))

    def lookup(self, entry: FileEntry) -> CachedDoc | None:
        """Return the cached file when (size, mtime, extractor) match, with its text decoded."""
        pending = self.probe(entry)
        return None if pending is None else pending.load()

    def _touch(self, key: str) -> None:
        """Record a ``last_used`` update; flush the pending batch once it is large enough."""
        with self._lock:
            self._touched[key] = time.time()
            batch = self._take_touches() if len(self._touched) >= _FLUSH_TOUCHES_AT else None
        if batch:
            self._write_touches(batch)

    def get(self, entry: FileEntry) -> list[Segment] | None:
        """Return cached segments when (size, mtime, extractor) match; otherwise ``None``."""
        doc = self.lookup(entry)
        return None if doc is None else doc.segments()

    def put(self, entry: FileEntry, segments: list[Segment]) -> None:
        """Store segments for ``entry``. Only call for successful extractions."""
        try:
            blobs = _encode(segments)  # CPU work stays outside the lock
        except _LimitExceeded as exc:
            logger.info("Not caching %s: too large to cache (%s)", entry.path, exc)
            return
        except (ValueError, OverflowError) as exc:
            logger.warning("Not caching %s: %s", entry.path, exc)
            return
        stored = sum(len(blob) for blob in blobs)
        key = _key(entry.path)
        with self._lock:
            conn = self._connection()
            if conn is None:
                return
            try:
                conn.execute("BEGIN IMMEDIATE")
                old = conn.execute(
                    "SELECT stored_bytes FROM files WHERE path = ?", (key,)
                ).fetchone()
                conn.execute(
                    "INSERT OR REPLACE INTO files"
                    " (path, size, mtime, extractor_version, text, lengths, locations,"
                    " stored_bytes, last_used)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        key,
                        entry.size_bytes,
                        entry.mtime,
                        EXTRACTOR_VERSION,
                        *blobs,
                        stored,
                        time.time(),
                    ),
                )
                conn.execute("COMMIT")
                self._total += stored - (old[0] if old else 0)
                if self._total > self._max_bytes:
                    self._evict(conn)
            except sqlite3.Error as exc:
                self._rollback(conn)
                self._disable(exc)

    def clear(self) -> str | None:
        """Delete the index files. Returns ``None`` on success, else a user-facing error."""
        with self._lock:
            self._close_locked()
            # Sidecars first: if the main file is held open, its -wal/-shm are too, so nothing is half-removed.
            for suffix in ("-wal", "-shm", ""):
                try:
                    os.remove(str(self.path) + suffix)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.warning("Could not delete %s: %s", self.path, exc)
                    return _IN_USE_MESSAGE
            self._total = 0
            self._disabled = False  # reopened lazily on next use
            return None

    def stats(self) -> IndexStats:
        with self._lock:
            conn = self._connection()
            files = 0
            if conn is not None:
                try:
                    files = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
                except sqlite3.Error as exc:
                    self._disable(exc)
            return IndexStats(
                path=self.path,
                files=files,
                stored_bytes=self._total,
                db_bytes=_db_bytes(self.path),
                max_bytes=self._max_bytes,
                enabled=not self._disabled,
            )

    def close(self) -> None:
        with self._lock:
            batch = self._take_touches() if self._conn is not None and not self._disabled else {}
        self._write_touches(batch)
        with self._lock:
            self._close_locked()

    # -- internals (callers hold ``self._lock``) --------------------------

    def _connection(self) -> sqlite3.Connection | None:
        if self._disabled:
            return None
        if self._conn is not None:
            return self._conn
        conn: sqlite3.Connection | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            conn = sqlite3.connect(
                str(self.path),
                timeout=self._busy_timeout_s,
                check_same_thread=False,
                isolation_level=None,  # autocommit; explicit BEGIN/COMMIT where needed
            )
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            for statement in _SCHEMA:
                conn.execute(statement)
            self._migrate(conn)
            self._total = int(
                conn.execute("SELECT COALESCE(SUM(stored_bytes), 0) FROM files").fetchone()[0]
            )
        except (sqlite3.Error, OSError) as exc:
            if conn is not None:
                conn.close()
            corrupt = isinstance(exc, sqlite3.DatabaseError) and not isinstance(
                exc, sqlite3.OperationalError
            )
            self._disable(exc, hint=_CORRUPT_HINT if corrupt else None)
            return None
        self._conn = conn
        return conn

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Recreate tables when schema or extractor version changed; stored rows would be stale."""
        wanted = {"schema_version": str(SCHEMA_VERSION), "extractor_version": str(EXTRACTOR_VERSION)}
        if self._read_meta(conn) == wanted:
            return
        conn.execute("BEGIN IMMEDIATE")
        # Re-read under the write lock: another process may have migrated while we waited.
        if self._read_meta(conn) != wanted:
            conn.execute("DROP TABLE IF EXISTS files")
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.executemany(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", list(wanted.items())
            )
        conn.execute("COMMIT")

    @staticmethod
    def _read_meta(conn: sqlite3.Connection) -> dict[str, str]:
        return dict(conn.execute("SELECT key, value FROM meta").fetchall())

    def _drop_corrupt(
        self,
        key: str,
        blobs: tuple[bytes, bytes, bytes],
        stored_bytes: int,
        exc: BaseException,
    ) -> None:
        """Log and delete the row, but only if it still holds the exact corrupt ``blobs``."""
        logger.warning("Corrupt index entry %s; re-parsing: %s", key, exc)
        with self._lock:
            conn = self._connection()
            if conn is None:
                return
            try:
                deleted = conn.execute(
                    "DELETE FROM files WHERE path = ? AND text = ? AND lengths = ? AND locations = ?",
                    (key, *blobs),
                ).rowcount
            except sqlite3.Error as db_exc:
                self._disable(db_exc)
                return
            if deleted:
                self._total -= stored_bytes

    def _take_touches(self) -> dict[str, float]:
        """Swap out the pending ``last_used`` updates; the caller holds the lock."""
        batch, self._touched = self._touched, {}
        return batch

    def _write_touches(self, batch: dict[str, float]) -> None:
        """Write ``last_used`` on a short-lived connection, so the shared lock is not held during I/O."""
        if not batch:
            return
        try:
            conn = sqlite3.connect(str(self.path), timeout=self._busy_timeout_s, isolation_level=None)
            try:
                self._apply_touches(conn, batch)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            with self._lock:
                self._disable(exc)

    @staticmethod
    def _apply_touches(conn: sqlite3.Connection, batch: dict[str, float]) -> None:
        if not batch:
            return
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "UPDATE files SET last_used = ? WHERE path = ?",
            [(stamp, key) for key, stamp in batch.items()],
        )
        conn.execute("COMMIT")

    def _evict(self, conn: sqlite3.Connection) -> None:
        """Remove least-recently-used rows until the on-disk total is under the target."""
        self._apply_touches(conn, self._take_touches())
        # Recomputed from disk: other instances may have written rows this one never counted.
        total = int(conn.execute("SELECT COALESCE(SUM(stored_bytes), 0) FROM files").fetchone()[0])
        target = int(self._max_bytes * _EVICT_TARGET_RATIO)
        doomed: list[tuple[str]] = []
        if total > target:
            with closing(
                conn.execute("SELECT path, stored_bytes FROM files ORDER BY last_used ASC")
            ) as cursor:
                for path, size in cursor:
                    if total <= target:
                        break
                    doomed.append((path,))
                    total -= size
        if doomed:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("DELETE FROM files WHERE path = ?", doomed)
            conn.execute("COMMIT")
        self._total = total

    @staticmethod
    def _rollback(conn: sqlite3.Connection) -> None:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass

    def _disable(self, exc: BaseException, hint: str | None = None) -> None:
        if not self._disabled:
            message = "Content index unavailable, searching without it: %s"
            if hint:
                message += ". Fix: " + hint
            logger.warning(message, exc)
        self._disabled = True
        self._close_locked()

    def _close_locked(self) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        finally:
            conn.close()
