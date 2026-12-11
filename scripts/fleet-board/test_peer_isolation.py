"""An isolated board sends pairing notices only to the secretary registered in its own fleet."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_host_send import CONFIRM, HERE, authorize, host_send, keypair, keys_home, signed
from fleet_env import child_env, module_fixture
import peer_chat
import peer_pairing

setUpModule, tearDownModule = module_fixture()

SECRETARY = {"sec": {"name": "书记", "role": "secretary", "backend": "iterm", "iterm": "w0t0p0:LEAK-TEST"}}
# Every module that pairs keys in this process; each must keep the notice away from the shell's own fleet.
PAIRING_MODULES = ("test_peer_outbox", "test_peer_inbox", "test_peer_pairing")


class OwnRosterTests(unittest.TestCase):
    """Pairing notices resolve the secretary from the board's own fleet home."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "home"
        self.other = Path(tmp.name) / "other-fleet"
        for folder in (self.root, self.other):
            folder.mkdir()
            (folder / "fleet-table.json").write_text(json.dumps(SECRETARY), encoding="utf-8")
        self.keys = keys_home(self)
        self.typed = []

        def deliver(root, row, text, alias):
            self.typed.append((str(root), row["key"], text))
            return "DELIVERED", "DELIVERED"

        for patcher in (patch.object(host_send, "NOTICE_IN_BACKGROUND", False),
                        patch.object(host_send, "deliver", deliver)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def autopair(self, table):
        with patch.dict(os.environ, dict(child_env(self.root), FLEET_TABLE=str(table))):
            os.environ.pop("FLEET_HOST_SEND", None)
            host_send.enable(self.root, CONFIRM)
            key = keypair(self.root, "up")
            authorize(self.keys, key)
            body, fingerprint = signed(key, action="announce", alias="up", request_id="announce")
            self.assertEqual(host_send.handle(self.root, body)["code"], "paired")
        return fingerprint

    def test_another_fleets_roster_in_fleet_table_reaches_no_secretary(self):
        fingerprint = self.autopair(self.other / "fleet-table.json")
        self.assertEqual(self.typed, [])
        notes = [item for item in peer_chat.read(self.root, peer_pairing.peer_id(fingerprint))["messages"]
                 if item.get("note") == "auto_paired"]
        self.assertEqual(len(notes), 1)

    def test_own_roster_secretary_gets_one_new_upstream_line(self):
        fingerprint = self.autopair(self.root / "fleet-table.json")
        line = f"【外舰提示】新上游 up（{host_send.fp8_of(fingerprint)}）已自动配对，不认识就去设置里撤销"
        self.assertEqual(self.typed, [(str(self.root), "sec", line)])
        self.assertNotIn(fingerprint, line)


class LiveShellTests(unittest.TestCase):
    """The pairing test modules started from a shell whose fleet variables name a live-looking fleet:
    its secretary receives nothing. That shell's send scripts and tmux only record, so nothing is typed anywhere."""

    def test_pairing_modules_from_a_live_shell_reach_its_secretary_zero_times(self):
        tmp = Path(tempfile.mkdtemp(prefix="leak-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        live, scripts, tools = tmp / "live", tmp / "app-scripts", tmp / "bin"
        for folder in (live, scripts, tools):
            folder.mkdir()
        (live / "fleet-table.json").write_text(json.dumps(SECRETARY), encoding="utf-8")
        typed = tmp / "typed.log"
        recorder = f'#!/bin/sh\necho "$0 $*" >> {shlex.quote(str(typed))}\necho DELIVERED\n'
        for path in (scripts / "send-to-session.sh", scripts / "send-to-tmux.sh", tools / "tmux", tools / "osascript"):
            path.write_text(recorder, encoding="utf-8")
            path.chmod(0o755)
        # Built from nothing (env -i): only what a live window would carry, all of it pointing at stand-ins.
        # A private TMUX_TMPDIR means even a real tmux binary could not reach any server outside this test.
        shell = {"HOME": os.environ.get("HOME", str(tmp)), "TMPDIR": tempfile.gettempdir(),
                 "TMUX_TMPDIR": str(tmp), "PATH": f"{tools}{os.pathsep}/usr/bin:/bin:/usr/sbin:/sbin",
                 "FLEET_HOME": str(live), "FLEET_TABLE": str(live / "fleet-table.json"),
                 "FLEET_SCRIPTS_DIR": str(scripts), "FLEET_TMUX": str(tools / "tmux"),
                 "TMUX": f"{tmp}/live-tmux,1,0", "TMUX_PANE": "%0"}
        proc = subprocess.run([sys.executable, "-m", "unittest", *PAIRING_MODULES], cwd=HERE, env=shell,
                              capture_output=True, text=True, timeout=600)
        self.assertFalse(typed.exists(), typed.read_text(encoding="utf-8") if typed.exists() else "")
        self.assertEqual(proc.returncode, 0, proc.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
