"""The authorized-keys fixture changes only its own complete line."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import peer_live_access


@unittest.skipUnless(os.name == "posix", "loopback SSH fixture uses POSIX file locks")
class CleaningTests(unittest.TestCase):
    def test_preserves_concurrent_edits_and_file_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "authorized"
            backup = path.with_suffix(".bak")
            original = b"# initial\r\n"
            path.write_bytes(original)
            path.chmod(0o640)
            with peer_live_access.test_forward(path, backup, "test-key comment", 9):
                self.assertEqual(backup.read_bytes(), original)
                # A concurrent edit can also mention the marker as an unrelated comment.
                path.write_bytes(b"# modified\r\n" + path.read_bytes()[len(original):] + b"# keep comment\n")
            self.assertEqual(path.read_bytes(), b"# modified\r\n# keep comment\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    def test_restores_missing_file_and_missing_final_newline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "authorized"
            with peer_live_access.test_forward(path, path.with_suffix(".first"), "test-key", 9):
                self.assertTrue(path.exists())
            self.assertFalse(path.exists())
            path.write_bytes(b"no newline")
            with peer_live_access.test_forward(path, path.with_suffix(".second"), "test-key", 9):
                pass
            self.assertEqual(path.read_bytes(), b"no newline")
