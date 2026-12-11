import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sessions import screen_guess, tmux_activity
from sessions.member_activity import MemberActivity


class ScreenTests(unittest.TestCase):
    def test_visible_busy_idle_and_confirmation(self):
        for text, status in [
            ("◦ Working (4s • esc to interrupt)\n› Ask Codex to do anything", "busy"),
            ("Working (\n› Ask Codex to do anything", "busy"),
            ("• Queued follow-up inputs\n  ↳ next step\n• 1 background terminal running\n› Ask Codex to do anything", "busy"),
            ("• 2 background terminals running\n› Ask Codex to do anything", "busy"),
            ("Working\n❯", "busy"), ("Done\n› Ask Codex to do anything", "idle"),
            ("Running\n>", "busy"),
            ("Do you want to proceed?\n❯ 1. Yes\n  2. No\nEnter to select · Esc to cancel", "waiting"),
            ("› 1. Yes, proceed (y)\n  2. No\nPress enter to confirm or esc to cancel", "waiting"),
            ("Allow access to this file?\n❯ 1. Allow\n  2. Deny", "waiting"),
            ("Told the user to choose ❯ 1. Yes", None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(screen_guess.tmux_status(text), status)


class TmuxActivityTests(unittest.TestCase):
    def setUp(self):
        binary = shutil.which("tmux") or "/opt/homebrew/bin/tmux"
        if not os.access(binary, os.X_OK):
            self.skipTest("requires tmux")
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.socket = self.root / "test.sock"
        self.env = patch.dict(os.environ, FLEET_HOME=tmp.name, FLEET_TMUX_SOCKET=str(self.socket),
                              FLEET_TMUX=binary, CLAUDE_CONFIG_DIR=tmp.name)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.cmd = [binary, "-S", str(self.socket), "-f", "/dev/null"]
        self.addCleanup(subprocess.run, [*self.cmd, "kill-server"], capture_output=True)
        self.activity = MemberActivity()
        self.processes = Mock()
        self.processes.list.return_value = []

    def read(self, rows):
        return self.activity.read(rows, self.processes)[0]

    def test_stopped_server_is_cached_and_is_not_started(self):
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            for _ in range(3):
                self.assertEqual(self.read({"absent": {"backend": "tmux"}}), {})
            start.assert_called_once()
        self.assertFalse(self.socket.exists())

    def test_roster_changes_share_the_rolling_process_budget(self):
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            for member in range(8):
                self.assertEqual(self.read({str(member): {"backend": "tmux"}}), {})
            self.assertEqual(start.call_count, 4)

    def test_batch_capture_cache_refresh_and_closed_pane(self):
        script = self.root / "screen.py"
        script.write_text("import pathlib, sys, time\n"
                          "p = pathlib.Path(sys.argv[1]); old = None\n"
                          "while True:\n"
                          "    text = p.read_text()\n"
                          "    if text != old:\n"
                          "        print('\\033[2J\\033[H' + text, flush=True); old = text\n"
                          "        p.with_suffix('.shown').write_text(text)\n"
                          "    time.sleep(.01)\n")
        table = {"direct": {"backend": "tmux", "cmd": "unset NO_COLOR; exec codex"},
                 "glm": {"backend": "tmux", "session": "alternate", "vendor": "glm"}}
        def show(name, text):
            (self.root / name).write_text(text)

        def wait_for_screen(name, text):
            path = (self.root / name).with_suffix(".shown")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if path.exists() and path.read_text() == text:
                    return
                time.sleep(.01)
            self.fail(f"{name} did not display {text}")

        for name, initial in [("direct", "❯"), ("alternate", "Working")]:
            show(name, initial)
            subprocess.run([*self.cmd, "new-session", "-d", "-s", name, sys.executable, str(script),
                            str(self.root / name)], check=True)
            wait_for_screen(name, initial)

        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            first = self.read(table)
            self.assertEqual(first, {"direct": {"status": "idle", "basis": "screen"},
                                     "glm": {"status": "busy", "basis": "screen"}})
            show("direct", "❯ 1. Yes\nEnter to confirm · Esc to cancel")
            wait_for_screen("direct", "❯ 1. Yes\nEnter to confirm · Esc to cancel")
            self.assertEqual(self.read(table), first)
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0].count("list-panes"), 1)
            self.assertGreaterEqual(tmux_activity.SAMPLE_SECONDS, 10)
            self.activity.tmux.guesses = {identity: (0, guess) for identity, (_, guess)
                                          in self.activity.tmux.guesses.items()}
            self.assertEqual(self.read(table)["direct"], {"status": "waiting", "basis": "screen"})
            self.assertEqual(start.call_count, 2)
        subprocess.run([*self.cmd, "kill-session", "-t", "=direct"], check=True)
        closed = self.read(table)
        self.assertEqual(closed["direct"], {"status": "exited"})
        self.assertEqual(closed["glm"], first["glm"])
        subprocess.run([*self.cmd, "kill-server"], check=True)
        self.assertEqual(self.read(table), {})
