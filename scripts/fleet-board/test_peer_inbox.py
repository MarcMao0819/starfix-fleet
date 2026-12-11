import base64
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_host_send import (authorize, host_send as host, keypair, keys_home, quiet_notices,
                            remote_board as remote, signed, waiguan)
from fleet_env import module_fixture
import fleet_recall
import peer_inbox as inbox
import peer_outbox as box
import send_feed
import wezterm_host

# No outer FLEET_HOME, FLEET_TABLE, FLEET_SCRIPTS_DIR or TMUX while this module runs.
setUpModule, tearDownModule = module_fixture()


class InboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.local, self.remote = root / "client", root / "server"
        self.local.mkdir()
        self.remote.mkdir()
        self.key = keypair(root, "up")
        self.peer = dict(id="test", address="localhost", key_path=str(self.key), alias="同事",
                         peer_secretary={"key": "sec"})
        self.roster = self.local / "fleet-table.json"
        self.set_roster({"local": {"role": "secretary", "backend": "tmux"}})
        env = patch.dict(os.environ, FLEET_HOME=str(self.local), FLEET_TABLE=str(self.roster), FLEET_REMOTE_PEER_ID="test")
        env.start()
        self.addCleanup(env.stop)
        quiet_notices(self)
        host.enable(self.remote, host.CONFIRM)
        announce, self.fp = signed(self.key, action="announce", request_id="announce", alias="同事")
        authorize(keys_home(self), self.key)
        host.handle(self.remote, announce)
        self.blank = dict(pending=0, last_ok_at=None, last_error=None)

    def set_roster(self, rows):
        self.roster.write_text(json.dumps(rows), encoding="utf-8")

    def cli(self, *args, text=None):
        return subprocess.run([sys.executable, str(Path(host.__file__).resolve().parents[1] / "fleet-peer.py"),
                               *args], input=text, text=True, capture_output=True, env=dict(os.environ,
                               FLEET_HOME=str(self.remote), FLEET_TABLE=str(self.remote / "fleet-table.json")))

    def test_process_to_http_and_local_secretary_after_lost_ack(self):
        board = wezterm_host.bind(self.remote)
        self.addCleanup(board.server_close)
        threading.Thread(target=board.serve_forever, daemon=True).start()
        self.addCleanup(board.shutdown)
        port = board.server_port
        self.peer["port"] = port
        mirror = self.local / "peers.json"
        mirror.write_text(json.dumps([self.peer]))
        message = "第一行\n/clear 只作原文"
        source = self.local / "report.txt"
        source.write_text(message)
        self.assertEqual(self.cli("report", "--to", "同事", str(source)).returncode, 0)
        self.assertEqual(self.cli("report", "-", text=message).returncode, 0)
        self.assertEqual(self.cli("push-update", "x").returncode, 1)
        delivery = []
        def send(root, target, text, source, vendor, delivery_id):
            delivery.append((target["key"], text, delivery_id))
            return "QUEUED", ""
        def poll():
            # Each call starts with a new process's in-memory state.
            return remote.poll_reports(self.local, "", port, self.key, self.peer["address"],
                                       {}, self.blank)
        original = remote.post
        def lost_ack(path, port, route, body, *wait):
            if route == box.ACK:
                raise OSError("offline")
            return original(path, port, route, body, *wait)
        with patch.object(remote, "Forward", lambda path, port: http.client.HTTPConnection("localhost", port)), \
                patch.object(host, "deliver_terminal", send):
            self.set_roster({"a": {"role": "secretary"}, "b": {"role": "secretary"}})
            status = poll()
            self.assertEqual((status["pending"], status["last_error"]), (2, "NO_SECRETARY"))
            self.set_roster({"new": {"role": "secretary", "backend": "tmux"}})
            with patch.object(remote, "post", lost_ack):
                self.assertEqual(poll()["last_error"], "UNREACHABLE")
            self.assertEqual(len(delivery), 1)
            # Re-registration via another SSH address must resume the same mailbox claim.
            self.peer["address"] = "alternate"
            mirror.write_text(json.dumps([self.peer]))
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                recovered = list(pool.map(lambda _: poll(), range(2)))
            self.assertTrue(all(s["pending"] == 0 and s["last_ok_at"] for s in recovered))
            self.assertEqual([(k, t) for k, t, _ in delivery], [("new", waiguan("同事", "test", message))] * 2)
            self.assertEqual(len({ident for _, _, ident in delivery}), 2)
            self.assertEqual(poll()["pending"], 0)
            host.revoke(self.remote, self.fp)
            self.assertEqual(poll()["last_error"], "REVOKED")
            mirror.write_text("[]")
            self.assertIsNone(poll())
        self.assertEqual(len(delivery), 2)
        self.assertFalse(list(self.local.rglob("*.receipt")))

    def test_unconfirmed_claim_never_blindly_retypes(self):
        box.report(self.remote, None, "m")
        row, = box.rows_of(box.box_path(self.remote, self.fp))
        def request(route, seq, ident):
            self.assertEqual(route, box.READ)
            return dict(ok=True, pending=1, rows=[row], mailbox="a" * 32)
        calls = []
        def send(*args):
            calls.append(1)
            return "UNCONFIRMED"
        for _ in range(2):
            state = inbox.poll(self.local, self.peer, self.fp, request, self.blank, lambda: True, send)
            self.assertEqual(state["last_error"], "UNCONFIRMED")
            self.assertEqual(state["pending"], 1)
        self.assertEqual(calls, [1])

    def test_prior_report_delivery_ignores_client_receipts_even_for_the_same_id(self):
        ident = "report-" + "a" * 40
        for event_id in ("say-local", ident):
            send_feed.note(self.local, id=event_id, status="delivered", source="client",
                           to="local", **{"from": "local"})
        self.assertEqual(inbox.prior_delivery(self.local, ident), "UNCONFIRMED")
        fleet_recall.save(self.local, dict(id=ident, status="queued", source="client"))
        self.assertEqual(inbox.prior_delivery(self.local, ident), "UNCONFIRMED")
        send_feed.note(self.local, id=ident, status="delivered", source="remote:test", to="local")
        self.assertEqual(inbox.prior_delivery(self.local, ident), "DELIVERED")

    def test_bracketed_local_name_delivers_without_brackets_in_the_header(self):
        box.report(self.remote, None, "周报")
        row, = box.rows_of(box.box_path(self.remote, self.fp))
        acked = []
        def request(route, seq, ident):
            if route == box.ACK:
                acked.append(ident)
                return dict(ok=True, pending=0)
            return dict(ok=True, pending=1, rows=[row], mailbox="b" * 32)
        sent = []
        def send(home, target, text, alias, delivery_id):
            sent.append((target["key"], text, alias))
            return "DELIVERED"
        control = inbox.poll(self.local, dict(self.peer, alias="a\x1bb"), self.fp, request, self.blank,
                             lambda: True, send)
        self.assertEqual(control["last_error"], "INVALID")
        self.assertEqual(sent, [])
        state = inbox.poll(self.local, dict(self.peer, alias="【办公室】Mac"), self.fp, request, self.blank,
                           lambda: True, send)
        self.assertIsNone(state["last_error"])
        self.assertEqual(sent, [("local", waiguan("办公室Mac", "test", "周报"), "【办公室】Mac")])
        self.assertEqual(acked, [row["request_id"]])

    def test_receipt_directories_are_private(self):
        box.report(self.remote, None, "m")
        row, = box.rows_of(box.box_path(self.remote, self.fp))
        def request(route, seq, ident):
            return dict(ok=True, pending=1, rows=[row], mailbox="c" * 32)
        previous = os.umask(0o022)
        try:
            inbox.poll(self.local, self.peer, self.fp, request, self.blank, lambda: True, lambda *args: "UNCONFIRMED")
        finally:
            os.umask(previous)
        modes = [(self.local / name).stat().st_mode & 0o777 for name in ("peers", "peers/receipts")]
        self.assertEqual(modes, [0o700, 0o700])

    def test_transcript_reader_can_publish_while_report_delivery_is_pending(self):
        waiting = threading.Event()
        finished = threading.Event()
        def poll(home, path, port, key, name, tokens, status, stopped):
            waiting.set()
            stopped.wait(2)
            finished.set()
            return status
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd) as stream, os.fdopen(write_fd, "w") as commands:
            commands.write("{}\n")
            commands.flush()
            def fetch(path, port, route):
                if route == "/api/identity":
                    return dict(service="fleet-board-v1", port=port, instance="test")
                self.assertTrue(waiting.wait(1))
                return {"members": []}
            def publish(**snapshot):
                self.assertFalse(finished.is_set())
                commands.close()
            with patch.object(remote, "fetch", fetch), patch.object(remote, "poll_reports", poll):
                remote.observe("", 1, stream, publish, self.key, "local")
        self.assertTrue(finished.is_set())

    def test_unsigned_and_tampered_http(self):
        with wezterm_host.bind(self.remote) as board:
            threading.Thread(target=board.serve_forever, daemon=True).start()
            try:
                with patch.object(remote, "Forward", lambda path, port: http.client.HTTPConnection("localhost", port)):
                    def get(headers):
                        return remote.exchange("", board.server_port, "GET", box.READ + "?since=0", headers=headers)
                    self.assertEqual(get({})["code"], "not_paired")
                    token_body = signed(self.key, action="announce", request_id="announce", alias="同事")[0]
                    token = host.handle(self.remote, token_body)["token"]
                    body = remote.signed_fields(self.key, "同事", "0" * 32, "", "1", box.READ, token)
                    proof = base64.b64encode(json.dumps(body).encode()).decode()
                    self.assertEqual(get({"X-Peer-Proof": proof})["code"], "not_paired")
                    self.assertEqual(get({"X-Peer-Proof": proof, "Origin": "null"})["code"], "read_only")
                    body["seq"] = 1
                    self.assertEqual(remote.post("", board.server_port, box.ACK, body)["code"], "not_paired")
            finally:
                board.shutdown()
