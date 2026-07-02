"""Content-size cap: ``run_search(max_content_bytes=...)``.

Large files must skip the (slow, memory-hungry) content read during a content
search while still being discoverable by filename.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from drive_search.main import run_search
from drive_search.models import parse_query


class ContentSizeLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # Small file: needle only in content, name does not match.
        (self.root / "small.txt").write_text(
            "please reprime now\n", encoding="utf-8"
        )
        # Large file (>1 KB): needle only in content, name does not match.
        bulk = "x" * 5000 + " reprime " + "y" * 5000
        (self.root / "bulk_notes.txt").write_text(bulk, encoding="utf-8")
        # Large file (>1 KB): needle in the FILENAME as well as the content.
        (self.root / "reprime_log.txt").write_text(bulk, encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_large_file_content_skipped_but_filename_kept(self) -> None:
        results = run_search(
            parse_query("reprime"),
            root=self.root,
            content=True,
            show_progress=False,
            max_content_bytes=1000,  # 1 KB cap
        )
        names = {match.path.name for match in results}
        # Small file matched via its content.
        self.assertIn("small.txt", names)
        # Large file whose only hit is content is skipped (too big to read).
        self.assertNotIn("bulk_notes.txt", names)
        # Large file is still found because its *name* matches the query.
        self.assertIn("reprime_log.txt", names)
        self.assertEqual(
            "filename",
            next(m.match_type for m in results if m.path.name == "reprime_log.txt"),
        )

    def test_generous_cap_reads_large_files(self) -> None:
        results = run_search(
            parse_query("reprime"),
            root=self.root,
            content=True,
            show_progress=False,
            max_content_bytes=10 * 1024 * 1024,  # 10 MB cap -> everything read
        )
        names = {match.path.name for match in results}
        self.assertEqual({"small.txt", "bulk_notes.txt", "reprime_log.txt"}, names)


if __name__ == "__main__":
    unittest.main()
