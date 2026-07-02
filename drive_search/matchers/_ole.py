"""Best-effort text extraction from legacy OLE (compound binary) Office files.

Word ``.doc`` and PowerPoint ``.ppt`` store their text inside an OLE2 stream
interleaved with binary structures, and there is no clean pure-Python parser for
the full format. For *search* we don't need a perfect render — just the readable
text — so we pull out runs of printable ASCII, stored either as 8-bit text or as
UTF-16LE. This locates terms in typical (English/ASCII) engineering documents
without decoding megabytes of binary, and never raises on malformed input.
"""
from __future__ import annotations

import io
import re

import olefile

#: OLE2 compound-file magic header (.doc / .xls / .ppt and other legacy formats).
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
#: Printable ASCII stored as UTF-16LE: each printable byte followed by a NUL.
_UTF16LE_RUN = re.compile(rb"(?:[\x20-\x7e\t]\x00){4,}")
#: Printable ASCII stored as 8-bit bytes.
_ASCII_RUN = re.compile(rb"[\x20-\x7e\t]{4,}")


def extract_ole_text(raw: bytes) -> str:
    """Scrape readable text runs (8-bit and UTF-16LE) out of OLE stream bytes."""
    parts: list[str] = []
    for match in _UTF16LE_RUN.finditer(raw):
        parts.append(match.group().decode("utf-16-le", errors="ignore"))
    for match in _ASCII_RUN.finditer(raw):
        parts.append(match.group().decode("ascii", errors="ignore"))
    return " ".join(parts)


def ole_stream_text(data: bytes, stream_name: str) -> str | None:
    """Return best-effort text from one OLE stream.

    Returns ``None`` when ``data`` is not an OLE file or the stream is absent, so
    a mis-named file is skipped quietly rather than logged as an error.
    """
    if not data.startswith(_OLE_MAGIC):
        return None
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        if not ole.exists(stream_name):
            return None
        raw = ole.openstream(stream_name).read()
    finally:
        ole.close()
    return extract_ole_text(raw)
