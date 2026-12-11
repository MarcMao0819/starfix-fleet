"""Isolation gate tests for fleet-member.py write entrypoints.

Verifies that when a test-isolated instance inherits FLEET_TABLE pointing outside its
own temporary FLEET_HOME, every write command in fleet-member.py refuses with a
non-zero exit code, leaves the outside roster byte-for-byte intact, and creates neither
a .lock nor a .bak file next to the outside roster.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(SCRIPTS / "fleet-member.py")]


class FleetMemberIsolationTests(unittest.TestCase):
    def setUp(self):
        self.home_tmp = tempfile.TemporaryDirectory()
        self.outside_tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.home_tmp.name)
        self.outside = Path(self.outside_tmp.name)
        self.outside_table = self.outside / "fleet-table.json"
        self.initial_data = {
            "cap": {
                "name": "正式舰长",
                "role": "captain",
                "backend": "tmux",
                "cmd": "sleep 1",
                "vendor": "claude",
            },
            "imp": {
                "name": "接管成员",
                "role": "crew",
                "captain": "cap",
                "backend": "tmux",
                "cmd": "sleep 1",
                "import_token": "tok-123",
            },
        }
        self.before_bytes = (json.dumps(self.initial_data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.outside_table.write_bytes(self.before_bytes)
        self.iso_env = {
            **os.environ,
            "FLEET_HOME": str(self.home),
            "FLEET_TABLE": str(self.outside_table),
            "FLEET_TEST_ISOLATED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for key in ("TMUX", "TMUX_PANE", "FLEET_IMPORT_TOKEN"):
            self.iso_env.pop(key, None)

    def tearDown(self):
        self.home_tmp.cleanup()
        self.outside_tmp.cleanup()

    def _assert_blocked(self, action, *args):
        proc = subprocess.run(
            [*CLI, action, *args],
            env=self.iso_env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0, f"{action} should fail: stdout={proc.stdout!r} stderr={proc.stderr!r}")
        self.assertIn("测试实例只能改本实例自己的名册", proc.stdout, f"{action} missing Chinese refusal: {proc.stdout!r}")
        self.assertIn(f"TEST_ISOLATION_BLOCKED exit=fleet-member.{action}", proc.stderr, proc.stderr)
        self.assertEqual(self.outside_table.read_bytes(), self.before_bytes, f"{action} mutated outside roster")
        self.assertFalse(self.outside_table.with_suffix(".json.lock").exists(), f"{action} created outside .lock")
        self.assertFalse(self.outside_table.with_suffix(".json.bak").exists(), f"{action} created outside .bak")

    def test_add_blocked_for_outside_roster(self):
        self._assert_blocked(
            "add", "--key", "m1", "--name", "外部写入测试", "--role", "crew", "--captain", "cap", "--cmd", "sleep 1"
        )

    def test_set_blocked_for_outside_roster(self):
        self._assert_blocked("set", "cap", "--handoff-percent", "70")

    def test_remove_blocked_for_outside_roster(self):
        self._assert_blocked("remove", "imp", "--import-token", "tok-123")

    def test_finish_import_blocked_for_outside_roster(self):
        self._assert_blocked("finish-import", "imp", "--import-token", "tok-123")

    def test_join_blocked_for_outside_roster(self):
        self._assert_blocked("join", "--key", "cap")

    def test_bind_blocked_for_outside_roster(self):
        self._assert_blocked("bind", "cap")

    def test_snapshot_blocked_for_outside_roster(self):
        self._assert_blocked("snapshot", "cap")

    def test_move_to_tmux_blocked_for_outside_roster(self):
        self._assert_blocked("move-to-tmux", "cap", "--wait", "1")

    def test_resume_all_blocked_for_outside_roster(self):
        self._assert_blocked("resume-all")

    def test_reseat_blocked_for_outside_roster(self):
        self._assert_blocked("reseat", "cap", "--seat", "pro", "--wait", "1")

    def test_write_inside_own_fleet_home_still_succeeds(self):
        own_table = self.home / "fleet-table.json"
        own_table.write_bytes(self.before_bytes)
        env = dict(self.iso_env, FLEET_TABLE=str(own_table))
        added = subprocess.run(
            [*CLI, "add", "--key", "m1", "--name", "本实例成员", "--role", "crew", "--captain", "cap", "--cmd", "sleep 1"],
            env=env, capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
        updated = subprocess.run(
            [*CLI, "set", "m1", "--handoff-percent", "75"],
            env=env, capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        saved = json.loads(own_table.read_text(encoding="utf-8"))
        self.assertEqual(saved["m1"]["handoff_percent"], 75)
        self.assertEqual(self.outside_table.read_bytes(), self.before_bytes)


if __name__ == "__main__":
    unittest.main()
