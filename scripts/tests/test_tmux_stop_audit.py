"""Exercise tmux stop and startup auditing on a socket owned by the test."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "fleet-board"))
sys.path.insert(0, str(SCRIPTS))
import member_terminal


class TmuxStopAuditTests(unittest.TestCase):
    def setUp(self):
        binary = shutil.which("tmux")
        if not binary:
            self.skipTest("tmux required")
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.table = self.root / "fleet-table.json"
        self.table.write_text('{"fixture-seat":{"backend":"tmux","session":"fixture-seat"}}')
        env = patch.dict(os.environ, FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table),
                         FLEET_TMUX=binary, FLEET_TMUX_SOCKET=str(self.root / "sock"))
        env.start()
        self.addCleanup(env.stop)
        self.tmux = member_terminal.fleet.Tmux()
        self.addCleanup(self.tmux.call, "kill-server")
        self.log = self.root / ".audit/kill.log"
        self.ready = self.root / "ready"
        self.observation = self.root / "observed"
        self.token = "a" * 32
        self.probe = self.root / "probe.py"
        self.probe.write_text("""import os, pathlib, signal, sys
ready, audit, observation = map(pathlib.Path, sys.argv[1:])
def hangup(*_):
    observation.write_text(audit.read_text() if audit.exists() else 'missing')
    raise SystemExit(0)
signal.signal(signal.SIGHUP, hangup)
ready.write_text(str(os.getpid()))
while True:
    signal.pause()
""")
        result = self.tmux.call("new-session", "-d", "-P", "-F", "#{pane_pid}", "-s", "fixture-seat",
                                "-e", "FLEET_MEMBER_KEY=fixture-seat", "-e", f"FLEET_HOME={self.root}",
                                "-e", f"FLEET_IMPORT_TOKEN={self.token}", sys.executable, str(self.probe),
                                str(self.ready), str(self.log), str(self.observation))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.pid = int(result.stdout.strip())
        self.wait_file(self.ready)

    def wait_file(self, path):
        until = time.monotonic() + 5
        while not path.exists() and time.monotonic() < until:
            time.sleep(0.02)
        self.assertTrue(path.exists(), path.name)

    def shell(self, *args, env=None):
        return subprocess.run(["bash", SCRIPTS / "tmux/fleet-tmux.sh", *args], env=env,
                              capture_output=True, text=True, timeout=8)

    def shell_stop(self, key):
        result = self.shell("stop", key)
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_received_audit(self, script, action, member=None, pid=None):
        self.wait_file(self.observation)
        evidence = self.observation.read_text()
        self.assertNotEqual(evidence, "missing")
        row, = map(json.loads, evidence.splitlines())
        self.assertEqual(row["pids"], [pid if pid is not None else self.pid])
        self.assertEqual(row["script"], script)
        self.assertEqual(row["action"], action)
        self.assertEqual(row["signal"], "SIGHUP")
        self.assertEqual(row["signal_source"], "tmux")
        self.assertEqual(row.get("member"), member)
        self.assertNotIn(self.token, evidence)

    def test_shell_single(self):
        self.shell_stop("fixture-seat")
        self.assert_received_audit("fleet-tmux.sh", "kill-session", "fixture-seat")

    def test_shell_all(self):
        self.shell_stop("--all")
        self.assert_received_audit("fleet-tmux.sh", "kill-server")

    def test_board_close(self):
        binding, _ = member_terminal.tmux_target("fixture-seat", {"creation_id": self.token}, self.table)
        member_terminal.tmux_stop(binding)
        self.assert_received_audit("member_terminal.py", "kill-session")

    def test_import_rollback(self):
        self.tmux.stop("fixture-seat", self.token)
        self.assert_received_audit("fleet-import.py", "kill-session", "fixture-seat")

    def adapter(self, source):
        path = self.root / "tmux-adapter"
        path.write_text(f"#!{sys.executable}\nimport os, subprocess, sys, time\n"
                        f"binary = {os.environ['FLEET_TMUX']!r}\nargs = sys.argv[1:]\n"
                        + source + "\nos.execv(binary, [binary, *args])\n")
        path.chmod(0o700)
        return str(path)

    def reject_inventory(self, output=None):
        return self.adapter("""
if any('pane_dead' in arg for arg in args) and ('list-panes' in args or 'if-shell' in args):
    if OUTPUT is None:
        sys.exit(17)
    print(OUTPUT)
    sys.exit(0)
""".replace("OUTPUT", repr(output)))

    def assert_kept_target(self):
        result = self.tmux.call("display-message", "-p", "-t", "=fixture-seat:", "#{pane_pid}")
        self.assertEqual(result.stdout.strip(), str(self.pid), result.stderr)
        self.assertFalse(self.observation.exists())

    def test_shell_single_refuses_failed_inventory(self):
        env = dict(os.environ, FLEET_TMUX=self.reject_inventory())
        result = self.shell("stop", "fixture-seat", env=env)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assert_kept_target()
        self.assertFalse(self.log.exists())

    def assert_shell_all_refuses_inventory(self, output):
        env = dict(os.environ, FLEET_TMUX=self.reject_inventory(output))
        result = self.shell("stop", "--all", env=env)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assert_kept_target()
        self.assertFalse(self.log.exists())

    def test_shell_all_refuses_failed_inventory(self):
        self.assert_shell_all_refuses_inventory(None)

    def test_shell_all_refuses_empty_inventory(self):
        self.assert_shell_all_refuses_inventory("")

    def test_shell_all_refuses_invalid_inventory(self):
        self.assert_shell_all_refuses_inventory(f"{self.pid}|0|0\nmalformed")

    def test_board_refuses_failed_inventory(self):
        binding, _ = member_terminal.tmux_target("fixture-seat", {"creation_id": self.token}, self.table)
        with patch.dict(os.environ, FLEET_TMUX=self.reject_inventory()):
            with self.assertRaises(member_terminal.Problem):
                member_terminal.tmux_stop(binding)
        self.assert_kept_target()
        self.assertFalse(self.log.exists())

    def test_import_refuses_failed_inventory(self):
        with patch.dict(os.environ, FLEET_TMUX=self.reject_inventory()):
            with self.assertRaises(member_terminal.fleet.ImportErrorDetail):
                self.tmux.stop("fixture-seat", self.token)
        self.assert_kept_target()
        self.assertFalse(self.log.exists())

    def startup_fixture(self):
        self.table.write_text(json.dumps({"new-seat": {"backend": "tmux", "cmd": "exit 12"}}))
        self.observation = self.root / "startup-observed"
        ready = self.root / "startup-ready"
        probe_args = [sys.executable, str(self.probe), str(ready), str(self.log), str(self.observation)]
        wait_for_probe = f"for i in $(seq 1 40); do test -s {shlex.quote(str(ready))} && exit 0; sleep 0.05; done; exit 1"
        adapter = self.adapter(f"""
if 'new-session' in args and '/bin/sleep' in args:
    index = args.index('/bin/sleep')
    args[index:index + 2] = {probe_args!r} + [';', 'run-shell', {wait_for_probe!r}]
""")
        nested = self.tmux.call("display-message", "-p", "-t", "=fixture-seat:", "#{socket_path},#{pid},0|#{pane_id}")
        tmux, pane = nested.stdout.strip().split("|")
        return ready, dict(os.environ, FLEET_TMUX=adapter, SHELL="/bin/sh", TMUX=tmux, TMUX_PANE=pane)

    def test_startup_audits_replacement_before_hangup(self):
        ready, env = self.startup_fixture()
        result = self.shell("up", "new-seat", env=env)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("退出码 12", result.stderr)
        self.assertNotEqual(self.tmux.call("has-session", "-t", "=new-seat").returncode, 0)
        self.assertEqual(self.tmux.call("has-session", "-t", "=fixture-seat").returncode, 0)
        self.wait_file(ready)
        self.assert_received_audit("fleet-tmux.sh", "respawn-pane", "new-seat", pid=int(ready.read_text()))

    def test_startup_refuses_replacement_if_audit_cannot_be_written(self):
        ready, env = self.startup_fixture()
        self.log.parent.touch()
        result = self.shell("up", "new-seat", env=env)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.wait_file(ready)
        pane = self.tmux.call("display-message", "-p", "-t", "=new-seat:", "#{pane_pid}")
        self.assertEqual(pane.stdout.strip(), ready.read_text())
        self.assertFalse(self.observation.exists())

    def test_confirmed_dead_pane_closes_without_hangup_row(self):
        created = self.tmux.call("new-session", "-d", "-s", "fixture-dead", "/bin/sleep", "1", ";",
                                 "set-option", "-p", "-t", "=fixture-dead:", "remain-on-exit", "on")
        self.assertEqual(created.returncode, 0, created.stderr)
        deadline = time.monotonic() + 3
        while True:
            snapshot = self.tmux.call("display-message", "-p", "-t", "=fixture-dead:", "#{pane_dead}")
            if snapshot.stdout.strip() == "1" or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        self.assertEqual(snapshot.stdout.strip(), "1", snapshot.stderr)
        self.shell_stop("fixture-dead")
        self.assertNotEqual(self.tmux.call("has-session", "-t", "=fixture-dead").returncode, 0)
        self.assert_kept_target()
        self.assertFalse(self.log.exists())

    def test_missing_targets_do_not_write(self):
        self.shell_stop("missing")
        self.tmux.stop("fixture-seat", "b" * 32)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.tmux.call("has-session", "-t", "=fixture-seat").returncode, 0)


if __name__ == "__main__":
    unittest.main()
