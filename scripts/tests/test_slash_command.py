import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import slash_command as slash


class SlashCommandTests(unittest.TestCase):
    def test_a_refused_slash_line_is_rejected_and_a_picker_is_a_menu(self):
        message = "/测试S2 斜杠开头的一句话"
        screen = "Unrecognized command '/测试S2'\n› " + message + "\n"
        self.assertEqual(slash.outcome("DRAFT_PRESENT", message, message, screen), "rejected")
        self.assertEqual(slash.outcome("DRAFT_PRESENT", "/测试S2 …", message, screen), "rejected")
        self.assertEqual(slash.outcome("DRAFT_PRESENT", "第一项\n第二项", "/model", "› picker"), "menu")
        self.assertEqual(slash.outcome("MENU", "", "/model", ""), "menu")
        self.assertEqual(slash.outcome("DRAFT_PRESENT", "你好", "你好", "unrecognized command"), "")
        self.assertEqual(slash.outcome("IDLE", "", message, "Unrecognized command '/测试S2'\n› "), "rejected")
        self.assertEqual(slash.outcome("IDLE", "", "/model", "Unrecognized command '/测试S2'\n› "), "")


if __name__ == "__main__":
    unittest.main()
