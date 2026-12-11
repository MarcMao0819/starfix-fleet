import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import iterm_resolve


class ITermResolveTests(unittest.TestCase):
    def test_short_id_uses_the_one_open_window(self):
        full = "abcdef01-live-window"
        self.assertEqual(iterm_resolve.match("abcdef01", [full, "other"]), "ok " + full)
        self.assertEqual(iterm_resolve.match(full, [full]), "ok " + full)

    def test_none_or_several_is_a_mismatch_and_a_full_id_is_left_alone(self):
        self.assertEqual(iterm_resolve.match("abcdef01", []), "mismatch")
        self.assertEqual(iterm_resolve.match("abcdef01", ["abcdef01-a", "abcdef01-b"]), "mismatch")
        self.assertEqual(iterm_resolve.match("not-a-short-id", []), "keep")
        self.assertEqual(iterm_resolve.match("", ["abcdef01-a"]), "gone")

    def test_collect_session_ids_falls_back_when_iterm2_module_unavailable(self):
        def broken():
            raise ImportError("no iterm2")

        ids = iterm_resolve.collect_session_ids(primary=broken, fallback=lambda: ["abcdef01-full"])
        self.assertEqual(iterm_resolve.match("abcdef01", ids), "ok abcdef01-full")


if __name__ == "__main__":
    unittest.main()
