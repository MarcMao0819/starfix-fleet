import hashlib
import http.client
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import board_discovery as discovery
import server


class PublicationTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name) / "board"
        self.root.mkdir()
        self.path = self.root / discovery.RECORD

    def test_legacy_record_and_failed_publication(self):
        self.path.touch(mode=0o600)
        self.path.write_text('{"port":1}')
        with patch.object(discovery.os, "replace", side_effect=OSError("unavailable")):
            with self.assertRaises(OSError), discovery.published(self.root, {"instance": "first"}):
                self.fail("Publication should fail before serving")
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_text(), '{"port":1}')
        with discovery.published(self.root, {"instance": "second"}):
            self.assertEqual(json.loads(self.path.read_text()), {"instance": "second"})
        self.assertFalse(self.path.exists())

    def test_relocated_directory_stays_separate(self):
        moved = self.root.with_name("moved")
        with discovery.published(self.root, {"instance": "first"}):
            self.root.rename(moved)
            self.root.mkdir()
            self.path.write_text("replacement")
        self.assertFalse((moved / discovery.RECORD).exists())
        self.assertEqual(self.path.read_text(), "replacement")

    def test_private_file_requirements(self):
        other = self.root / "fixture"
        other.touch(mode=0o600)
        for kind in ("symlink", "hardlink", "mode", "directory"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.path.symlink_to(other)
                elif kind == "hardlink":
                    os.link(other, self.path)
                elif kind == "mode":
                    self.path.touch()
                    self.path.chmod(0o640)
                else:
                    self.path.mkdir()
                original = self.path.lstat()
                with self.assertRaises(OSError), discovery.published(self.root, {}):
                    self.fail("Invalid file accepted")
                self.assertTrue(os.path.samestat(original, self.path.lstat()))
                if kind == "directory":
                    self.path.rmdir()
                else:
                    self.path.unlink()

    def test_rewritten_record_is_preserved(self):
        with discovery.published(self.root, {"instance": "one"}):
            self.path.write_text('{"instance":"two"}')
        self.assertEqual(json.loads(self.path.read_text()), {"instance": "two"})


class BoardLifecycle(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.home = Path(area.name)
        self.root = self.home / "board"
        self.root.mkdir()
        self.file = self.root / discovery.RECORD
        self.env = dict(os.environ, HOME=str(self.home), FLEET_HOME=str(self.root),
                        FLEET_TABLE=str(self.root / "fleet-table.json"),
                        FLEET_TMUX_SOCKET=str(self.home / "tmux.sock"))

    def start(self, with_parent=False):
        cmd = [sys.executable, server.__file__, "--port", "0"]
        if with_parent:
            cmd = [sys.executable, "-c",
                   "import os, subprocess, sys; "
                   "subprocess.Popen(sys.argv[1:] + ['--parent-pid', str(os.getpid())]); "
                   "sys.stdin.read(1)", *cmd]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=self.env)
        def finish():
            proc.terminate()
            proc.wait(10)
            proc.stdin.close()
            proc.stdout.close()
        self.addCleanup(finish)
        self.assertTrue(select.select([proc.stdout], [], [], 10)[0])
        port = int(proc.stdout.readline().split()[1])
        proc.stdout.readline()
        return proc, port

    def call(self, port, route, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET" if body is None else "POST", route, body,
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = response.read()
            return response.status, json.loads(data) if response.getheader("Content-Type").startswith("application/json") else None
        finally:
            conn.close()

    def test_graceful_exit_restart_and_parent_handoff(self):
        old, old_port = self.start(with_parent=True)
        old_id = self.call(old_port, "/api/identity")[1]
        new, port = self.start()
        new_id = self.call(port, "/api/identity")[1]
        self.assertNotEqual(old_id["instance"], new_id["instance"])
        old.stdin.close()
        old.wait(10)
        # Both writers inherited this pipe. EOF means the watched child has exited too.
        self.assertTrue(select.select([old.stdout], [], [], 10)[0])
        self.assertEqual(old.stdout.read(), b"")
        record = json.loads(self.file.read_bytes())
        # A Mac board also advertises peer-chat-1; a Windows host board (FLEET_HOST_SEND=1) omits it.
        mac = self.env.get("FLEET_HOST_SEND") != "1"
        self.assertEqual(set(new_id), {"port", "pid", "instance", "service", "home"} | ({"features"} if mac else set()))
        if mac:
            self.assertEqual(new_id["features"], ["peer-chat-1", "peer-push-nat-2"])
        self.assertEqual(new_id["service"], "fleet-board-v1")
        self.assertEqual(new_id["home"], hashlib.sha256(os.fsencode(self.root.resolve())).hexdigest())
        self.assertEqual([record[k] for k in ("port", "pid", "instance")],
                         [port, new.pid, new_id["instance"]])
        self.assertEqual((new_id["port"], new_id["pid"]), (port, new.pid))
        self.assertEqual(set(record), {"port", "pid", "instance"})
        new.terminate()
        self.assertEqual(new.wait(10), 0)
        self.assertFalse(self.file.exists())
        restart, port = self.start()
        self.assertNotEqual(self.call(port, "/api/identity")[1]["instance"], new_id["instance"])
        restart.terminate()
        restart.wait(10)
        self.assertFalse(self.file.exists())

    def test_parent_exit_without_successor(self):
        parent, _ = self.start(with_parent=True)
        parent.stdin.close()
        parent.wait(10)
        self.assertTrue(select.select([parent.stdout], [], [], 10)[0])
        self.assertEqual(parent.stdout.read(), b"")
        self.assertFalse(self.file.exists())

    def test_app_demo_uses_its_generated_display_files(self):
        shutil.copytree(server.demo_dir(), self.root, dirs_exist_ok=True)
        (self.root / ".starfix-demo").write_text("starfix-demo-v1\n")
        (self.root / "fleet-table.json").write_text('{"visitor":{"backend":"tmux","name":"Demo Visitor"}}')
        (self.root / "quota.json").write_text('["Visitor quota"]')
        self.env["FLEET_TABLE"] = str(self.home / "unused.json")
        proc, port = self.start()
        self.assertFalse("owner_token" in json.loads(self.file.read_bytes()))
        self.assertEqual(self.call(port, "/api/board")[1]["members"][0]["key"], "visitor")
        self.assertEqual(self.call(port, "/api/usage")[1]["quota"], ["Visitor quota"])
        for route in ("case-propose", "reseat", "remote-send"):
            self.assertEqual(self.call(port, "/api/" + route, "{}")[0], 403)
        proc.terminate()
        proc.wait(10)
        self.assertFalse(self.file.exists())
