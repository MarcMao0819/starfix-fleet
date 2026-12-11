"""Colleague say: local fixed checks, including the PEER-MESSAGE-TEST delivery keyword."""
import contextlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS / "tests" / "fixtures"))
from fleet_env import child_env, module_fixture

spec = importlib.util.spec_from_file_location("fleet_peer", SCRIPTS / "fleet-peer.py")
peer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)

setUpModule, tearDownModule = module_fixture()


def keypair(directory):
    private = Path(directory) / "mac"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(private), "-N", "", "-C", "peer-cli-key"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return private


class PeerCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.key = keypair(self.root)
        self.env = child_env(self.root, FLEET_PREFERENCES_SUITE="peer-cli-test", PYTHONDONTWRITEBYTECODE="1")

    def write_peers(self, rows):
        (self.root / "peers.json").write_text(json.dumps(rows), encoding="utf-8")

    def test_mac_bundle_lists_the_peer_program(self):
        text = (ROOT / "apps/mac/scripts/build-app.sh").read_text(encoding="utf-8")
        for script in ("fleet-peer.py", "remote-board.py", "fleet-board/peer_inbox.py",
                       "fleet-board/peer_outbox.py", "fleet-board/host_send.py", "fleet_roster.py", "lib/kill_audit.py",
                       "fleet-board/peer_chat.py", "fleet-board/peer_queue.py", "fleet-board/peer_pairing.py",
                       "fleet-board/peer_say.py", "fleet-board/authorized_keys.py", "fleet-board/peer_api.py",
                       "fleet-board/peer_import.py"):
            self.assertIn("\n  " + script + "\n", text)
            self.assertTrue((SCRIPTS / script).is_file())

    def test_say_line_hides_transport_detail(self):
        import peer_queue

        def said(reply):
            state, reason, _ = peer_queue.classify(reply)
            return peer.peer_say.line(peer.peer_say.message_code({"state": state, "reason": reason}))

        self.assertEqual(said({"code": "sent", "result": "DELIVERED", "text": "DELIVERED cli=claude"}),
                         "DELIVERED 已送到对方书记")
        # A sentence that definitely was not typed stays queued and goes again.
        self.assertEqual(said({"code": "sent", "result": "SESSION_GONE", "text": "SESSION_GONE"}),
                         "TARGET_BUSY 已排队：对方书记这次打不进，过一会儿重试")
        self.assertTrue(said({"code": "no_secretary", "text": "对方还没有书记"}).startswith("NO_SECRETARY"))

    def test_list_skips_unregistered_and_reports_unreachable(self):
        self.write_peers([
            {"id": "one", "alias": "甲", "address": "127.0.0.1", "port": 9,
             "key_path": str(self.key), "peer_secretary": {"key": "sec", "name": "书记"}},
            {"id": "two", "alias": "乙", "address": "127.0.0.1", "port": 9,
             "key_path": str(self.key), "peer_secretary": None, "registered_at": None},
        ])

        @contextlib.contextmanager
        def down(_peer):
            raise OSError("down")
            yield

        import io
        held = io.StringIO()
        with contextlib.redirect_stdout(held):
            self.assertEqual(peer.cmd_list(self.root, down), 0)
        rows = json.loads(held.getvalue())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["alias"], "甲")
        self.assertEqual(rows[0]["secretary"], "书记")
        self.assertFalse(rows[0]["online"])
        self.assertIsNone(rows[0]["version"])
        self.assertEqual(rows[0]["pairing"], "unreachable")

    def test_say_rejects_a_long_body_without_logging_the_tail(self):
        self.write_peers([
            {"id": "one", "alias": "甲", "address": "127.0.0.1", "port": 9,
             "key_path": str(self.key), "peer_secretary": {"key": "sec", "name": "书记"}},
            {"id": "two", "alias": "甲", "address": "127.0.0.1", "port": 9,
             "key_path": str(self.key), "peer_secretary": {"key": "other", "name": "另一位"}},
        ])
        env = dict(self.env)
        proc = subprocess.run([sys.executable, str(SCRIPTS / "fleet-peer.py"), "say", "甲", "-"],
                              input="hi PEER-MESSAGE-TEST", text=True, capture_output=True, env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.strip(), "INVALID 发不进（称呼不唯一，请用编号）")
        body = ("C" * 80) + "TAIL-NOT-IN-LOG-PEER-MESSAGE-TEST" + ("C" * 4000)
        proc = subprocess.run([sys.executable, str(SCRIPTS / "fleet-peer.py"), "say", "one", "-"],
                              input=body, text=True, capture_output=True, env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(proc.stdout.startswith("TOO_LONG "), proc.stdout)
        self.assertIn("4000", proc.stdout)
        log = (self.root / "peers" / "log.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("TAIL-NOT-IN-LOG-PEER-MESSAGE-TEST", log)
        self.assertIn("C" * 80, log)
        self.assertNotIn("BEGIN OPENSSH PRIVATE KEY", log)
        self.assertNotIn("OPENSSH PRIVATE KEY", log)

    def test_say_offline_queues_without_showing_the_key(self):
        self.write_peers([{
            "id": "one", "alias": "甲", "address": "127.0.0.1", "port": 9,
            "key_path": str(self.key), "peer_secretary": {"key": "sec", "name": "书记"},
        }])
        proc = subprocess.run([sys.executable, str(SCRIPTS / "fleet-peer.py"), "say", "甲", "-"],
                              input="你好 PEER-MESSAGE-TEST", text=True, capture_output=True, env=self.env)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(proc.stdout.startswith("QUEUED_OFFLINE "), proc.stdout)
        self.assertNotIn("PRIVATE", proc.stdout)

    def test_close_stops_only_the_tunnel_it_started(self):
        first = peer.Tunnel.__new__(peer.Tunnel)
        second = peer.Tunnel.__new__(peer.Tunnel)
        first.closed = second.closed = False
        first.directory = tempfile.mkdtemp(prefix="fleet-peer-", dir="/tmp")
        second.directory = tempfile.mkdtemp(prefix="fleet-peer-", dir="/tmp")
        first_child = subprocess.Popen(["sleep", "30"])
        second_child = subprocess.Popen(["sleep", "30"])
        first.ssh = first_child
        second.ssh = second_child
        first_dir = Path(first.directory)
        peer._TUNNELS.extend([first, second])
        self.addCleanup(lambda: second_child.poll() is not None or second_child.kill())
        first.close()
        self.assertIsNotNone(first_child.wait(timeout=3))
        self.assertFalse(first_dir.exists())
        self.assertIsNone(second_child.poll())
        second.close()

    def test_reap_without_a_live_child_sends_and_logs_nothing(self):
        child = Mock()
        child.poll.return_value = 0
        with patch.dict("os.environ", FLEET_HOME=str(self.root)):
            peer._reap(None)
            peer._reap(child)
        child.terminate.assert_not_called()
        child.kill.assert_not_called()
        child.wait.assert_not_called()
        self.assertFalse((self.root / ".audit/kill.log").exists())


if __name__ == "__main__":
    unittest.main()
