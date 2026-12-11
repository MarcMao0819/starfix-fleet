"""Peer receiver behavior: claims before typing, owner mark, ordered pulls,
outbox rows with from, chat states and upstreams.json. Every delivery here is a stub."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_host_send import CONFIRM, SCRIPTS, authorize, host_send, keypair, keys_home, quiet_notices, signed, waiguan
from fleet_env import child_env, module_fixture
import peer_chat
import peer_inbox as inbox
import peer_outbox as box
import peer_pairing

setUpModule, tearDownModule = module_fixture()


class Crash(BaseException):
    """The board dying while the terminal is being typed into."""


def stamp(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Receiver(unittest.TestCase):
    """A Mac receiver with one auto-paired upstream key and one secretary."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        environ = patch.dict(os.environ, dict(child_env(self.root), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        self.notices = quiet_notices(self)
        (self.root / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"}}), encoding="utf-8")
        self.key = keypair(self.root, "up")
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        body, self.fp = signed(self.key, action="announce", alias="上游", request_id="announce")
        self.token = host_send.handle(self.root, body)["token"]
        self.peer = peer_pairing.peer_id(self.fp)

    def send(self, request_id, sender, purpose="send", text="你好 PEER"):
        body, _ = signed(self.key, action="send", alias="上游", request_id=request_id, member="@secretary",
                         text=text, token=self.token, purpose=purpose)
        return host_send.handle(self.root, body, sender=sender)

    def seen(self):
        return json.loads((self.root / "remote-send.json").read_text(encoding="utf-8"))["seen"]

    def chat(self):
        """Messages only; the auto_paired note from setUp is left out."""
        return [m for m in peer_chat.read(self.root, self.peer)["messages"] if m["kind"] == "msg"]


class ClaimTests(Receiver):
    def test_receiver_claim_before_delivery_dedups_retry(self):
        typed = []

        def dies_while_typing(root, row, text, alias):
            # The claim is on disk before the terminal is touched.
            self.assertEqual(self.seen()["r1"]["result"], "UNCONFIRMED")
            typed.append(text)
            raise Crash()

        with self.assertRaises(Crash):
            self.send("r1", dies_while_typing)
        again = self.send("r1", lambda *args: typed.append("again") or ("DELIVERED", ""))
        self.assertEqual((again["code"], again["result"]), ("duplicate", "UNCONFIRMED"))
        self.assertEqual(len(typed), 1, "a resend after a crash never types twice")

    def test_definite_not_typed_result_allows_retry(self):
        calls = []

        def sender(root, row, text, alias):
            calls.append(text)
            return ("SESSION_GONE", "") if len(calls) == 1 else ("DELIVERED", "")

        self.assertEqual(self.send("r2", sender)["result"], "SESSION_GONE")
        self.assertNotIn("r2", self.seen())
        self.assertEqual(self.chat(), [], "nothing reached the secretary, so nothing is recorded yet")
        self.assertEqual(self.send("r2", sender)["result"], "DELIVERED")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.seen()["r2"]["result"], "DELIVERED")
        row, = self.chat()
        self.assertEqual((row["request_id"], row["dir"], row["from"], row["state"]),
                         ("r2", "in", "peer_secretary", "delivered"))
        self.assertEqual(host_send.NOT_TYPED, inbox.host.NOT_TYPED)

    def test_isolation_blocked_result_drops_the_claim_and_allows_retry(self):
        # ISO-GUARD on 1618: a test instance refuses after the claim is on disk; nothing was typed, so the
        # claim goes and the same id is judged again instead of coming back as a duplicate.
        calls = []

        def sender(root, row, text, alias):
            calls.append(text)
            return (host_send.isolation_guard.BLOCKED, "refused") if len(calls) == 1 else ("DELIVERED", "")

        self.assertEqual(self.send("r3", sender)["code"], "test_isolation_blocked")
        self.assertNotIn("r3", self.seen())
        self.assertEqual(self.chat(), [], "nothing reached the secretary, so nothing is recorded")
        again = self.send("r3", sender)
        self.assertEqual((again["code"], again["result"]), ("sent", "DELIVERED"))
        self.assertEqual(len(calls), 2)

    def test_seen_kept_8_days(self):
        path = self.root / "remote-send.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["seen"] = {"old": {"fingerprint": self.fp, "result": "DELIVERED", "at": stamp(9)},
                         "week": {"fingerprint": self.fp, "result": "DELIVERED", "at": stamp(7)},
                         "untimed": {"fingerprint": self.fp, "result": "DELIVERED"}}
        path.write_text(json.dumps(state), encoding="utf-8")
        self.send("now", lambda *args: ("DELIVERED", ""))
        self.assertEqual(list(self.seen()), ["week", "untimed", "now"])
        self.assertTrue(self.seen()["now"]["at"])
        with patch.object(host_send, "SEEN_LIMIT", 2):
            self.send("later", lambda *args: ("DELIVERED", ""))
        self.assertEqual(list(self.seen()), ["now", "later"], "over the limit the oldest go first")


class OwnerMarkTests(Receiver):
    def test_from_owner_signs_purpose_send_owner_and_header_marks_owner(self):
        typed = []
        done = self.send("o1", lambda root, row, text, alias: typed.append(text) or ("DELIVERED", ""),
                         purpose="send-owner")
        self.assertEqual(done["result"], "DELIVERED")
        self.assertEqual(typed, [waiguan("上游", self.peer, "你好 PEER", owner=True)])
        self.assertEqual(self.chat()[0]["from"], "peer_owner")
        # The mark is signed: a sentence signed as a plain send cannot be relabelled as the owner's.
        body, _ = signed(self.key, action="send", alias="上游", request_id="o2", member="@secretary",
                         text="x", token=self.token)
        body["purpose"] = "send-owner"
        self.assertEqual(host_send.handle(self.root, body, sender=lambda *a: typed.append("x"))["code"], "bad_request")
        announce, _ = signed(self.key, action="announce", alias="上游", request_id="o3", purpose="send-owner")
        self.assertEqual(host_send.handle(self.root, announce)["code"], "bad_request")
        self.assertEqual(len(typed), 1)

    def test_windows_host_does_not_know_send_owner(self):
        with patch.dict(os.environ, {"FLEET_HOST_SEND": "1"}):
            reply = self.send("w1", lambda *args: ("DELIVERED", ""), purpose="send-owner")
        self.assertEqual(reply["code"], "bad_request")


class OutboxChatTests(Receiver):
    def read(self, route=box.READ, seq=0, ident="0" * 32, hint=None):
        body, _ = signed(self.key, action="", alias="上游", request_id=ident, text=str(seq), purpose=route,
                         token=self.token)
        if hint is not None:
            body["peer"] = hint
        return box.authorized(self.root, route, seq, body)

    def test_colleague_say_writes_outbox_and_chat_row(self):
        result = box.report(self.root, self.peer, "早上好", sender="owner", request_id="a" * 32)
        self.assertEqual((result["code"], result["peer_id"], result["known"]), ("QUEUED_OFFLINE", self.peer, False))
        row, = box.rows_of(box.box_path(self.root, self.fp))
        self.assertEqual((row["from"], row["request_id"], row["text"]), ("owner", "a" * 32, "早上好"))
        message, = self.chat()
        self.assertEqual((message["dir"], message["from"], message["state"]), ("out", "owner", "queued"))
        again = box.report(self.root, self.peer, "早上好", sender="owner", request_id="a" * 32)
        self.assertTrue(again["known"])
        self.assertEqual(len(box.rows_of(box.box_path(self.root, self.fp))), 1, "the same request id is stored once")
        host_send.disable(self.root)
        off = box.report(self.root, None, "关着也收下")
        self.assertEqual(off["code"], "OFF")
        self.assertEqual(self.chat()[-1]["reason"], "off")

    def test_ack_marks_colleague_chat_delivered(self):
        box.report(self.root, None, "第一句", request_id="b" * 32)
        status, page = self.read()
        self.assertEqual(status, 200)
        row, = page["rows"]
        self.assertEqual(self.chat()[0]["state"], "queued")
        status, _ = self.read(box.ACK, row["seq"], row["request_id"])
        self.assertEqual(status, 200)
        self.assertEqual(self.chat()[0]["state"], "delivered")

    def test_upstream_pull_hint_is_cleaned_and_legacy_without_it(self):
        self.read(hint={"secretary": "书\x1b记【甲】" + "长" * 50, "build": 1500})
        entry = box.read_upstreams(self.root)[self.fp]
        self.assertEqual(entry["secretary_name"], ("书记甲" + "长" * 50)[:40])
        self.assertEqual((entry["build"], entry["legacy"]), (1500, False))
        self.assertTrue(entry["last_pull_at"])
        with patch.object(box, "TOUCH_EVERY", 0):
            self.read()
        self.assertTrue(box.read_upstreams(self.root)[self.fp]["legacy"], "a 1407 upstream sends no hint")

    def test_revoked_upstream_say_refused(self):
        host_send.revoke(self.root, self.fp)
        result = box.report(self.root, self.peer, "撤了还发")
        self.assertEqual(result["code"], "REVOKED")
        self.assertFalse(box.box_path(self.root, self.fp).exists() and box.rows_of(box.box_path(self.root, self.fp)))


class PullOrderTests(unittest.TestCase):
    """The card side pulling an upstream outbox: it keeps rows ordered and accepts build 1407 rows without a sender."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name)
        environ = patch.dict(os.environ, dict(child_env(self.local), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        keys_home(self)
        quiet_notices(self)
        (self.local / "fleet-table.json").write_text(json.dumps({
            "local": {"role": "secretary", "backend": "tmux"}}), encoding="utf-8")
        self.peer = dict(id="card", address="localhost", alias="同事")
        self.blank = dict(pending=0, last_ok_at=None, last_error=None)
        self.rows = [dict(seq=1, at=time.time(), request_id="1" * 32, text="一"),
                     dict(seq=2, at=time.time(), request_id="2" * 32, text="二", **{"from": "owner"})]
        self.acked = []

    def request(self, route, seq, ident):
        if route == box.ACK:
            self.acked.append(ident)
            return dict(ok=True, pending=0)
        return dict(ok=True, pending=len(self.rows), rows=[r for r in self.rows if r["seq"] > seq], mailbox="c" * 32)

    def poll(self, send):
        return inbox.poll(self.local, self.peer, "SHA256:" + "A" * 43, self.request, self.blank, lambda: True, send)

    def test_pull_stops_at_failed_head_keeps_order(self):
        typed = []
        self.assertEqual(self.poll(lambda h, t, text, a, d: typed.append(text) or "NO_TARGET")["last_error"],
                         "NO_TARGET")
        self.assertEqual(len(typed), 1, "the second report never overtakes the first")
        self.assertEqual(self.acked, [])
        state = self.poll(lambda h, t, text, a, d: typed.append(text) or "DELIVERED")
        self.assertIsNone(state["last_error"])
        self.assertEqual(typed[1:], [waiguan("同事", "card", "一"), waiguan("同事", "card", "二", owner=True)])
        self.assertEqual(self.acked, ["1" * 32, "2" * 32])
        froms = [m["from"] for m in peer_chat.read(self.local, "card")["messages"]]
        self.assertEqual(froms, ["peer_secretary", "peer_owner"], "a row without from is the secretary's")

    def test_isolation_blocked_head_leaves_no_claim_and_is_tried_again(self):
        # ISO-GUARD on 1618: refused after the claim is written, nothing typed; the claim goes like a
        # NOT_TYPED one, so the head stops the round and is tried again rather than settled as uncertain.
        blocked = inbox.host.isolation_guard.BLOCKED
        typed = []
        state = self.poll(lambda h, t, text, a, d: typed.append(text) or blocked)
        self.assertEqual(state["last_error"], blocked)
        self.assertEqual((len(typed), self.acked), (1, []))
        self.assertEqual(list(self.local.rglob("*.receipt")), [])
        state = self.poll(lambda h, t, text, a, d: typed.append(text) or "DELIVERED")
        self.assertIsNone(state["last_error"])
        self.assertEqual(typed[1:], [waiguan("同事", "card", "一"), waiguan("同事", "card", "二", owner=True)])
        self.assertEqual(self.acked, ["1" * 32, "2" * 32])

    def test_unconfirmed_head_is_settled_and_the_next_goes(self):
        results = iter(["UNCONFIRMED", "DELIVERED"])
        state = self.poll(lambda *args: next(results))
        self.assertEqual(state["last_error"], "UNCONFIRMED")
        self.assertEqual(self.acked, ["2" * 32])
        states = {m["request_id"]: m["state"] for m in peer_chat.read(self.local, "card")["messages"]}
        self.assertEqual(states, {"1" * 32: "unconfirmed", "2" * 32: "delivered"})


class UnconfirmedOnceTests(PullOrderTests):
    def test_unconfirmed_row_pulled_again_is_recorded_once(self):
        # An unacknowledged result may be pulled again. The conversation records it once.
        results = iter(["UNCONFIRMED", "DELIVERED"])
        self.poll(lambda *args: next(results))
        self.rows = [row for row in self.rows if row["request_id"] not in self.acked]
        for _ in range(3):
            self.assertEqual(self.poll(lambda *args: self.fail("an uncertain report is never retyped"))["last_error"],
                             "UNCONFIRMED")
        lines = [json.loads(line) for line in peer_chat.chat_path(self.local, "card").read_text(
            encoding="utf-8").splitlines()]
        mine = [line for line in lines if line.get("request_id") == "1" * 32]
        self.assertEqual([(line["kind"], line["state"]) for line in mine], [("msg", "unconfirmed")])
        self.assertEqual(self.acked, ["2" * 32])


if __name__ == "__main__":
    unittest.main()
