"""Shared zip/XML helpers for the OOXML (DOCX/PPTX) matchers.

Parts are read with a hard decompressed-size cap so a zip bomb cannot exhaust
memory. XML is parsed with entity resolution and network access disabled.
"""
from __future__ import annotations

import io
import zipfile

from lxml import etree

#: Largest decompressed part we will read (bytes).
MAX_PART_BYTES = 256 * 1024 * 1024
#: Largest total decompressed bytes read from one package (bytes).
MAX_PACKAGE_BYTES = 256 * 1024 * 1024
#: Reject parts whose declared compression ratio exceeds this (repetitive sheets reach ~1000:1).
MAX_COMPRESSION_RATIO = 1000

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


class OoxmlPackage(zipfile.ZipFile):
    """A zip package that counts the decompressed bytes read through ``read_part``."""

    def __init__(self, data: bytes) -> None:
        super().__init__(io.BytesIO(data))
        self.bytes_read = 0


def open_package(data: bytes) -> OoxmlPackage:
    return OoxmlPackage(data)


def read_part(package: zipfile.ZipFile, name: str) -> bytes:
    """Return the bytes of ``name``; raise ``ValueError`` if it or the package total is too large."""
    info = package.getinfo(name)
    if info.file_size > MAX_PART_BYTES:
        raise ValueError(f"part {name!r} exceeds {MAX_PART_BYTES} bytes")
    if info.compress_size and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
        raise ValueError(f"part {name!r} has suspicious compression ratio")
    # Plain ZipFile objects (xlsx) get the counter attached on first use.
    used = getattr(package, "bytes_read", 0)
    limit = min(MAX_PART_BYTES, MAX_PACKAGE_BYTES - used)
    with package.open(info) as fh:
        # Trust nothing in the header: bound the actual bytes read as well.
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"part {name!r} exceeds the decompressed size cap")
    package.bytes_read = used + len(data)
    return data


def parse_xml(data: bytes) -> etree._Element:
    # A fresh parser per call keeps this safe across worker threads.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    return etree.fromstring(data, parser)
