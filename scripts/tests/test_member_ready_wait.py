import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    "create_session_for_ready_test", Path(__file__).resolve().parents[1] / "fleet-create-session.py"
)
session = importlib.util.module_from_spec(spec)
spec.loader.exec_module(session)

IDLE = ">_ OpenAI Codex\n\n› \x1b[2mAsk Codex to do anything\x1b[0m\n\n  ? for shortcuts"
BUSY = IDLE + "\n  Waiting for startup"
APPROVAL = IDLE + "\nDo you want to proceed?"


class MemberReadyWaitTests(unittest.TestCase):
    def test_minimax_creation_uses_the_registered_transport(self):
        token = "a" * 32
        key = "sample"
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        table = Path(directory.name) / "fleet-table.json"
        roster = b"{}\n"
        table.write_bytes(roster)
        for registered, vendor in (("opencode", "opencode"), ("codex", "minimax")):
            with self.subTest(registered=registered):
                row = dict(cmd=f"/fixture/{registered}", import_token=token, cwd="/sample")
                with patch.dict(os.environ, {"FLEET_TABLE": str(table)}), \
                     patch.object(session, "pending", return_value=({}, None, row)), \
                     patch.object(session.fleet, "Tmux") as tmux, \
                     patch.object(session, "wait_for_prompt") as wait, \
                     patch.object(session, "prepare_welcome", return_value=("welcome prompt", "keyword")) as prepare, \
                     patch.object(session.fleet, "command", return_value=subprocess.CompletedProcess([], 0, "DELIVERED")) as send, \
                     patch.object(sys, "stdin", io.StringIO("welcome")):
                    args = SimpleNamespace(step="ready", key=key, token=token, vendor="minimax")
                    session.run(args)
                    wait.assert_called_once_with(tmux.return_value, key, token, vendor, row["cwd"])
                    args.step = "welcome"
                    session.run(args)
                    prepare.assert_called_once_with(table, key, token, vendor, "welcome")
                    env = send.call_args.kwargs["env"]
                    self.assertEqual(env.get("FLEET_CODEX_WELCOME_TOKEN"), token if vendor == "minimax" else None)
                    self.assertEqual(table.read_bytes(), roster)

    def test_no_permissions_footer_needed_but_drafts_work_and_dialogs_are_blocked(self):
        for vendor in ("codex", "glm", "minimax"):
            with self.subTest(vendor=vendor):
                self.assertTrue(session.member_ready.is_ready(vendor, IDLE))
                self.assertFalse(session.member_ready.is_ready(vendor, BUSY))
                self.assertFalse(session.member_ready.is_ready(vendor, APPROVAL))
                self.assertFalse(session.member_ready.is_ready(vendor, IDLE.replace("\x1b[2m", "")))

    def test_wait_restarts_stability_interval_after_busy_frame(self):
        tmux = Mock()
        tmux.owned_pane.return_value = ["$1", "%1", "tty", "0", "0", "1", "1"]
        clock = [0.0]
        seen = []

        def capture(*args):
            seen.append(clock[0])
            frame = BUSY if len(seen) == 2 else IDLE
            return subprocess.CompletedProcess(args, 0, frame, "")

        def sleep(seconds):
            clock[0] += seconds

        tmux.call.side_effect = capture
        with patch.object(session.time, "monotonic", lambda: clock[0]), patch.object(session.time, "sleep", sleep):
            session.wait_for_prompt(tmux, "test", "token", "codex", "/tmp")
        self.assertGreaterEqual(len(seen), 4)
        self.assertGreaterEqual(seen[-1] - seen[2], 0.5)

    def test_ready_deadline_by_vendor(self):
        for vendor in ("cursor-agent", "cursor-crew", "cursor", "codex", "glm", "minimax", "agy", "claude", "opencode"):
            with self.subTest(vendor=vendor):
                tmux = Mock()
                tmux.owned_pane.return_value = ["$1", "%1", "tty", "0", "0", "1", "1"]
                tmux.call.return_value = subprocess.CompletedProcess([], 0, "", "")
                clock = [0.0]

                def sleep(seconds):
                    clock[0] += seconds

                with patch.object(session.time, "monotonic", lambda: clock[0]), patch.object(session.time, "sleep", sleep), \
                     patch.object(session.member_ready, "is_ready", return_value=False), self.assertRaises(session.StepFailure) as err:
                    session.wait_for_prompt(tmux, "test", "token", vendor)
                self.assertEqual(err.exception.code, "ready_failed")
                self.assertEqual(clock[0], 75 if vendor.startswith("cursor") else 30)
