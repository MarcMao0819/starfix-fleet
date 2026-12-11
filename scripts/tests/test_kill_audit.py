import concurrent.futures
import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import kill_audit
import fleet_move


class KillAuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, FLEET_HOME=folder.name, FLEET_MEMBER_KEY="test-seat")
        env.start()
        self.addCleanup(env.stop)
        self.log = Path(folder.name) / ".audit/kill.log"

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_empty_group_sends_nothing_and_probe_does_not_log(self):
        with patch.object(kill_audit, "group_pids", return_value=[]), \
                patch.object(os, "killpg") as group, patch.object(os, "kill") as single:
            kill_audit.signal_group(4312, signal.SIGKILL, "test.py", "sleep")
            group.assert_not_called()
            kill_audit.signal_pid(4312, 0, "test.py", "sleep")
            single.assert_called_once_with(4312, 0)
        self.assertFalse(self.log.exists())

    def test_six_real_targets_are_logged_before_the_sender_calls_killpg(self):
        code = ("import subprocess, time; "
                "children = [subprocess.Popen(['/bin/sleep', '20']) for i in range(5)]; "
                "print(*(p.pid for p in children), flush=True); time.sleep(20)")
        proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                                stdout=subprocess.PIPE, text=True)
        send = os.killpg
        try:
            pids = sorted([proc.pid, *map(int, proc.stdout.readline().split())])
            self.assertEqual(len(pids), 6)

            def verified_send(pgid, sig):
                row, = self.rows()
                self.assertEqual(row["pids"], pids)
                self.assertEqual(row["signal"], "SIGTERM")
                self.assertEqual(row["member"], "test-seat")
                self.assertEqual(row["script"], "example.py")
                self.assertEqual(row["command"], ("python test worker\n\x1b" + "a" * 500)[:300])
                self.assertEqual(row["timezone"], "Asia/Singapore")
                self.assertRegex(row["time"], r"T\d\d:\d\d:\d\d\.\d{3}\+08:00$")
                return send(pgid, sig)

            with patch.object(os, "killpg", side_effect=verified_send) as sender:
                kill_audit.signal_group(proc.pid, signal.SIGTERM, "/fixture/example.py",
                                        "python test worker\n\x1b" + "a" * 500)
                sender.assert_called_once_with(proc.pid, signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=3), -signal.SIGTERM)
        finally:
            if proc.poll() is None:
                send(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)
            proc.stdout.close()

    def test_concurrent_append_keeps_each_large_record_intact(self):
        def record(index):
            pids = list(range(1000 + index, 2000 + index))
            kill_audit.record_signal(pids, signal.SIGTERM, "test.py", "worker")

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(record, range(32)))
        self.assertEqual(sorted(tuple(row["pids"]) for row in self.rows()),
                         [tuple(range(1000 + n, 2000 + n)) for n in range(32)])

    def test_child_uses_original_api_and_keeps_argv_out_of_audit(self):
        class Child:
            pid = 4312
            args = ["ssh", "-i", "fixture-secret", "--token=fixture-token"]

            def terminate(self):
                raise ProcessLookupError

        with self.assertRaises(ProcessLookupError):
            kill_audit.signal_child(Child(), signal.SIGTERM, "remote-board.py", "ssh -N -T")
        self.assertEqual(self.rows()[0]["command"], "ssh -N -T")
        self.assertNotIn("fixture-secret", self.log.read_text())
        self.assertNotIn("fixture-token", self.log.read_text())

    def test_move_audits_the_spawned_attach_without_socket_or_target_values(self):
        proc = Mock(pid=4312, returncode=None)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock()
        with patch.dict(os.environ, FLEET_TMUX="/fixture/tmux", FLEET_TMUX_SOCKET="/fixture/private.sock"), \
                patch.object(asyncio, "create_subprocess_exec", return_value=proc) as spawn:
            with self.assertRaisesRegex(ValueError, "提前退出"):
                asyncio.run(fleet_move.wait_tmux_prompt({"key": "test-seat"}, "=fixture-target", 1))
        self.assertIn("attach", spawn.call_args.args)
        self.assertIn("-C", spawn.call_args.args)
        command = self.rows()[0]["command"]
        self.assertEqual(command, "tmux -S [redacted] -C attach -t [redacted]")
        self.assertNotIn("private.sock", self.log.read_text())
        self.assertNotIn("fixture-target", self.log.read_text())
        proc.terminate.assert_called_once()


LOAD_ELSEWHERE = r"""
import importlib, importlib.util, os, sys
scripts, how, name, path = sys.argv[1:5]
if any(os.path.realpath(entry or ".") == scripts for entry in sys.path):
    raise SystemExit("scripts directory already on sys.path")
if how == "package":
    sys.path.append(scripts)
    importlib.import_module(name)
else:
    spec = importlib.util.spec_from_file_location(name, os.path.join(scripts, path))
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
print("LOADED", name)
"""


class KillAuditImportTests(unittest.TestCase):
    """Callers load these files from other directories; the kill_audit import must not depend on them."""

    def load(self, how, name, path=""):
        scripts = os.path.realpath(Path(__file__).resolve().parents[1])
        with tempfile.TemporaryDirectory() as elsewhere:
            return subprocess.run([sys.executable, "-I", "-c", LOAD_ELSEWHERE, scripts, how, name, path],
                                  cwd=elsewhere, capture_output=True, text=True, timeout=60)

    def test_spec_loaded_from_another_directory(self):
        for name, path in (("fleet_peer", "fleet-peer.py"), ("remote_board", "remote-board.py"),
                           ("codex_composer", "lib/codex_composer.py")):
            with self.subTest(path=path):
                proc = self.load("file", name, path)
                self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "LOADED " + name), proc.stderr)

    def test_codex_composer_imported_as_package_module(self):
        proc = self.load("package", "lib.codex_composer")
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "LOADED lib.codex_composer"), proc.stderr)


if __name__ == "__main__":
    unittest.main()
