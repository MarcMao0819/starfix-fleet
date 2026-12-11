import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DEMO = HERE / "demo"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(DEMO))
import board
import play


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")}


class PlayerTest(unittest.TestCase):
    def test_every_step_is_visible_in_real_board_parser(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp) / "play"
            shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("__pycache__"))
            script = json.loads((DEMO / "script.json").read_text(encoding="utf-8"))
            home = play.DemoHome(stack, root)
            player = play.Player(home, script, tag="fixed")
            # The canned opening messages end at 10:15 on the demo date.
            start = datetime(2030, 1, 1, 12)

            def get_board(now):
                paths = map(str, (root, root / play.ACTIVATOR, root / "fleet-snapshot.txt",
                                  root / "steward/data/status.json"))
                with patch.object(board.time, "time", return_value=now.timestamp()):
                    return board.build_board(*paths, now=now.timestamp(), demo=True)

            initial = snapshot(root)
            before = get_board(start)
            for step in script["steps"]:
                with self.subTest(event=step["event"]):
                    now = start + timedelta(seconds=step["at"])
                    player.step(step, now)
                    after = get_board(now)
                    crew = next((row["status"] for row in after["crew"] if row["role"] == play.CREW), None)
                    self.assertEqual({"crew": crew, "chat": len(after["chat"]) - len(before["chat"]),
                                      "exchanges": len(after["exchanges"]) - len(before["exchanges"]),
                                      "pending": after["captain"]["pending_questions"] - before["captain"]["pending_questions"]},
                                     step["expect"])
                    if step["event"] in ("chat", "answer"):
                        self.assertEqual(after["chat"][-1]["text_en"], step["en"])
            self.assertEqual(script["duration"], 90)
            player.restore()
            self.assertEqual(snapshot(root), initial)

    def test_loop_restores_before_second_round_including_initially_missing_directories(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            (root / play.MARKER).write_bytes(play.MARKER_VALUE)
            before = snapshot(root)
            script = json.loads((DEMO / "script.json").read_text(encoding="utf-8"))
            player = play.Player(play.DemoHome(stack, root), script, tag="loop")
            def wait(_):
                if wait.calls == len(script["steps"]) + 1:
                    self.assertEqual(snapshot(root), before)
                    raise KeyboardInterrupt
                wait.calls += 1
            wait.calls = 0
            with self.assertRaises(KeyboardInterrupt):
                player.play(2, True, clock=lambda: 0, sleep=wait)

    def test_marker_required_no_writes_and_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as target:
            root, outside = Path(temp), Path(target)
            (outside / "keep").write_text("synthetic sentinel")
            before = snapshot(outside)
            command = [sys.executable, str(DEMO / "play.py"), "--home", str(root), "--speed", "1000", "--once"]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("演示标记", result.stderr)
            self.assertFalse(list(root.iterdir()))
            (root / play.MARKER).write_bytes(play.MARKER_VALUE)
            (root / "receipts").symlink_to(outside, target_is_directory=True)
            result = subprocess.run(command, capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(snapshot(outside), before)
            self.assertFalse((root / play.CHAT).exists())


if __name__ == "__main__":
    unittest.main()
