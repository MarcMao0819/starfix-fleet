"""看板管理口 POST /api/delivery-dismiss：本机所有者凭据、归属、状态与演示只读。"""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fleet_recall
import server

TEXT = "第一行提醒\n第二行也要原样留着\n"
OWNER = "test-owner"


class DismissEndpoint(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.roster = {
            "crew-a": {"backend": "tmux", "session": "pane-a", "vendor": "claude"},
            "crew-b": {"backend": "tmux", "session": "pane-b", "vendor": "claude"},
        }
        (self.home / "fleet-table.json").write_text(
            json.dumps(self.roster, ensure_ascii=False), encoding="utf-8")
        self.saved = {name: os.environ.get(name) for name in
                      ("FLEET_HOME", "FLEET_TABLE", "TMUX", "TMUX_PANE", "FLEET_HOST_SEND")}
        for name in self.saved:
            os.environ.pop(name, None)
        os.environ["FLEET_HOME"] = str(self.home)
        os.environ["FLEET_TABLE"] = str(self.home / "fleet-table.json")
        self.addCleanup(self.restore_env)
        self.board = self.start_board(demo=False)

    def restore_env(self):
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def start_board(self, demo):
        paths = {"root": str(self.home), "fleet_table": str(self.home / "fleet-table.json"),
                 "demo": demo, "activator": str(self.home / "tasks.json"),
                 "snapshot": str(self.home / "snapshot.txt"), "steward": str(self.home / "status.json")}

        class Handler(server.Handler):
            pass

        Handler.paths = paths
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.owner_token = OWNER
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()

        def cleanup():
            httpd.shutdown()
            thread.join()
            httpd.server_close()

        self.addCleanup(cleanup)
        return httpd

    def queue_row(self, ident, status="untracked", key="crew-a", target="pane-a", text=TEXT):
        row = dict(id=ident, text=text, status=status, backend="tmux", target=target,
                   socket="", cli="claude", at=1, local=False, recipientKey=key)
        fleet_recall.save(self.home, row)
        return row

    def call(self, payload, token=OWNER, host=None, board=None):
        board = board or self.board
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Starfix-Owner"] = token
        if host is not None:
            headers["Host"] = host
        conn = http.client.HTTPConnection(*board.server_address, timeout=5)
        try:
            conn.request("POST", "/api/delivery-dismiss",
                         body=json.dumps(payload, ensure_ascii=False), headers=headers)
            response = conn.getresponse()
            raw = response.read()
            return response.status, json.loads(raw)
        finally:
            conn.close()

    def events(self):
        path = self.home / ".send-feed.jsonl"
        if not path.exists():
            return []
        return [json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class WithdrawOverHttp(DismissEndpoint):
    def test_the_owner_withdraws_one_untracked_delivery(self):
        self.queue_row("d-1")
        status, payload = self.call({"id": "d-1", "key": "crew-a"})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"id": "d-1", "status": "recalled", "text": TEXT})
        stored = fleet_recall.load(self.home, "d-1")
        self.assertEqual(stored["status"], "recalled")
        self.assertEqual(stored["text"], TEXT)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.events()[0]["status"], "recalled")

    def test_a_missing_credential_is_refused(self):
        self.queue_row("d-2")
        status, payload = self.call({"id": "d-2", "key": "crew-a"}, token=None)
        self.assertEqual(status, 403)
        self.assertEqual(fleet_recall.load(self.home, "d-2")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_a_wrong_credential_is_refused(self):
        self.queue_row("d-3")
        status, payload = self.call({"id": "d-3", "key": "crew-a"}, token="not-the-owner")
        self.assertEqual(status, 403)
        self.assertEqual(fleet_recall.load(self.home, "d-3")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_a_forwarded_request_without_a_credential_is_refused(self):
        self.queue_row("d-4")
        status, payload = self.call({"id": "d-4", "key": "crew-a"}, token=None, host="board.example")
        self.assertEqual(status, 403)
        self.assertEqual(fleet_recall.load(self.home, "d-4")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_a_demo_instance_refuses_even_the_test_credential(self):
        self.queue_row("d-5")
        demo = self.start_board(demo=True)
        status, payload = self.call({"id": "d-5", "key": "crew-a"}, board=demo)
        self.assertEqual(status, 403)
        self.assertEqual(fleet_recall.load(self.home, "d-5")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_a_second_call_reports_the_current_state(self):
        self.queue_row("d-6")
        self.assertEqual(self.call({"id": "d-6", "key": "crew-a"})[0], 200)
        status, payload = self.call({"id": "d-6", "key": "crew-a"})
        self.assertEqual(status, 409)
        self.assertEqual(payload, {"error": "not_untracked", "status": "recalled"})
        self.assertEqual(len(self.events()), 1)

    def test_another_member_is_not_found(self):
        self.queue_row("d-7", key="crew-a")
        status, payload = self.call({"id": "d-7", "key": "crew-b"})
        self.assertEqual(status, 404)
        self.assertEqual(payload, {"error": "not_found"})
        self.assertNotIn(TEXT, json.dumps(payload))
        self.assertEqual(fleet_recall.load(self.home, "d-7")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_an_unknown_delivery_is_not_found(self):
        status, payload = self.call({"id": "missing", "key": "crew-a"})
        self.assertEqual(status, 404)
        self.assertEqual(payload, {"error": "not_found"})

    def test_an_invalid_request_is_refused(self):
        self.queue_row("d-8")
        for payload in ({}, {"id": "d-8"}, {"key": "crew-a"},
                        {"id": "d 8", "key": "crew-a"}, {"id": "d-8", "key": "crew a"},
                        {"id": 8, "key": "crew-a"}):
            with self.subTest(payload=payload):
                status, body = self.call(payload)
                self.assertEqual(status, 400)
        self.assertEqual(fleet_recall.load(self.home, "d-8")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_two_members_with_the_same_text_are_handled_apart(self):
        self.queue_row("d-10", key="crew-a", target="pane-a")
        self.queue_row("d-11", key="crew-b", target="pane-b")
        self.assertEqual(self.call({"id": "d-10", "key": "crew-a"})[0], 200)
        status, payload = self.call({"id": "d-11", "key": "crew-a"})
        self.assertEqual(status, 404)
        self.assertEqual(fleet_recall.load(self.home, "d-10")["status"], "recalled")
        self.assertEqual(fleet_recall.load(self.home, "d-11")["status"], "untracked")
        self.assertEqual(self.call({"id": "d-11", "key": "crew-b"})[0], 200)
        self.assertEqual(fleet_recall.load(self.home, "d-11")["status"], "recalled")
        self.assertEqual(len(self.events()), 2)

    def test_a_busy_lock_reports_the_retry(self):
        self.queue_row("d-12")
        with patch.object(fleet_recall, "sender_lock", side_effect=TimeoutError):
            status, payload = self.call({"id": "d-12", "key": "crew-a"})
        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "busy"})
        self.assertEqual(fleet_recall.load(self.home, "d-12")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_the_board_never_writes_the_owner_chat(self):
        chat = self.home / "owner-chat.jsonl"
        chat.write_text(json.dumps({"ts": "1999-01-01 10:00", "from": "负责人", "to": "crew-a",
                                    "text": TEXT, "deliveryId": "d-9", "recipientKey": "crew-a"},
                                   ensure_ascii=False) + "\n", encoding="utf-8")
        before = chat.read_bytes()
        self.queue_row("d-9")
        self.call({"id": "d-9", "key": "crew-a"})
        self.call({"id": "d-9", "key": "crew-a"})
        self.call({"id": "d-9", "key": "crew-b"})
        self.assertEqual(chat.read_bytes(), before)
        self.assertEqual(len(self.events()), 1)


if __name__ == "__main__":
    unittest.main()
