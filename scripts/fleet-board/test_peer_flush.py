"""The remote-board report worker flushes the card's send queue on connect and every
round, before it pulls reports; links/<card id>.json and the snapshot's peer_chat. Every send is a stub."""
import base64
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from test_host_send import host_send, quiet_notices, remote_board as reader
from fleet_env import child_env, module_fixture
import peer_chat
import peer_outbox as box
import peer_queue

setUpModule, tearDownModule = module_fixture()

CARD = "card-1"


def rid(n):
    return f"{n:032x}"


class FlushTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        quiet_notices(self)
        self.key = self.home / "key"
        self.key.write_text("not used: signing is stubbed", encoding="ascii")
        (self.home / "peers.json").write_text(json.dumps([{
            "id": CARD, "alias": "隔壁", "address": "host", "port": 1, "key_path": str(self.key),
            "peer_secretary": {"key": "sec", "name": "书记"}}]), encoding="utf-8")
        self.events = []
        self.replies = {}

    def submit(self, path, port, key, message, tokens, **kwargs):
        """The colleague board: announce hands out a token, a send answers from self.replies."""
        if "announce" in message:
            self.events.append("announce")
            reply = self.replies.get("announce", {"ok": True, "code": "paired", "token": "t"})
            if reply.get("token"):
                tokens[message["announce"]["alias"]] = reply["token"]
            return {k: v for k, v in reply.items() if k != "token"}
        fields = message["send"]
        self.events.append(("send", fields["request_id"], fields["owner"], fields["member"]))
        reply = self.replies.get(fields["request_id"], {"ok": True, "code": "sent", "result": "DELIVERED"})
        if isinstance(reply, Exception):
            raise reply
        return reply

    def poll(self, *args):
        self.events.append("poll")
        return dict(pending=0, last_error=None, last_ok_at="now")

    def enqueue(self, n, sender="secretary"):
        peer_queue.enqueue(self.home, CARD, rid(n), sender, f"话{n}")

    def states(self):
        return {m["request_id"]: (m["state"], m["reason"]) for m in peer_chat.read(self.home, CARD)["messages"]
                if m["kind"] == "msg"}

    def watch_rounds(self, rounds, legacy=False, between=None):
        """Run the real report worker until it has pulled `rounds` times; between(n) runs after pull n."""
        pulls = []

        def poll(*args):
            pulls.append(1)
            if between:
                between(len(pulls))
            return self.poll(*args)

        with patch.object(reader, "submit", self.submit), patch.object(reader, "poll_reports", poll), \
                patch.object(reader, "ROUND_SECONDS", 0.05):
            with reader.report_watch("", 1, self.key, "host", legacy) as watch:
                deadline = time.monotonic() + 10
                while len(pulls) < rounds and time.monotonic() < deadline:
                    time.sleep(0.01)
        self.assertGreaterEqual(len(pulls), rounds)
        return watch

    def test_remote_board_flushes_on_connect_and_each_round(self):
        self.enqueue(1)
        self.enqueue(2, "owner")
        self.watch_rounds(2, between=lambda n: n == 1 and self.enqueue(3))
        sends = [event[1] for event in self.events if isinstance(event, tuple)]
        self.assertEqual(sends, [rid(1), rid(2), rid(3)])
        first_poll = self.events.index("poll")
        self.assertLess(self.events.index(("send", rid(2), True, "@secretary:sec")), first_poll,
                        "the first round flushes before it pulls")
        self.assertGreater(self.events.index(("send", rid(3), False, "@secretary:sec")), first_poll)
        self.assertEqual(self.events.count("announce"), 1, "one token serves the flush and the pull")
        self.assertEqual(peer_queue.load(self.home, CARD)["rows"], [])
        self.assertEqual({state for state, _ in self.states().values()}, {"delivered"})

    def test_legacy_colleague_gets_no_owner_mark(self):
        self.enqueue(1, "owner")
        self.watch_rounds(1, legacy=True)
        self.assertIn(("send", rid(1), False, "@secretary:sec"), self.events)
        self.assertTrue(reader.legacy_board({"service": "fleet-board-v1"}))
        self.assertTrue(reader.legacy_board({"features": "peer-chat-1"}))
        self.assertFalse(reader.legacy_board({"features": ["peer-chat-1"]}))

    def test_offline_and_off_keep_the_head_and_stop(self):
        self.enqueue(1)
        self.enqueue(2)
        self.replies[rid(1)] = OSError("tunnel gone")
        self.watch_rounds(1)
        self.assertEqual(peer_queue.load(self.home, CARD)["rows"][0]["reason"], "offline")
        self.assertEqual([e for e in self.events if isinstance(e, tuple)][-1][1], rid(1), "the tail never overtakes")
        self.replies = {"announce": {"ok": False, "code": "off"}}
        self.events.clear()
        self.watch_rounds(1)
        self.assertEqual(self.states()[rid(1)], ("queued", "off"))
        self.assertEqual([e for e in self.events if isinstance(e, tuple)], [], "no send without a token")

    def test_revoked_reply_fails_queue_and_marks_the_link(self):
        self.enqueue(1)
        self.enqueue(2)
        self.replies = {"announce": {"ok": False, "code": "not_paired", "reason": "revoked"}}
        watch = self.watch_rounds(1)
        self.assertEqual(self.states(), {rid(1): ("failed", "revoked"), rid(2): ("failed", "revoked")})
        self.assertTrue(watch.revoked)
        watch.board_seen({"members": []})
        self.assertTrue(peer_queue.read_link(self.home, CARD)["revoked_by_peer"])

    def test_board_round_writes_link_and_snapshot_peer_chat(self):
        self.enqueue(1)
        self.replies["announce"] = {"ok": False, "code": "not_paired", "reason": "not_authorized"}
        watch = self.watch_rounds(1)
        extra = watch.board_seen({"members": [{"key": "sec", "live": "busy"}, {"key": "x", "live": "idle"}],
                                  "version": 1500})
        link = peer_queue.read_link(self.home, CARD)
        self.assertEqual((link["secretary_live"], link["build"], link["legacy"], link["revoked_by_peer"]),
                         ("busy", 1500, False, False))
        self.assertTrue(link["last_ok_at"])
        self.assertEqual(extra["peer_chat"]["queued"], 1)
        self.assertEqual(extra["peer_chat"]["blocked"], "not_authorized")
        path = peer_queue.link_path(self.home, CARD)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(watch.board_seen({"members": [{"key": "sec", "live": "\x1b[31m"}]})["peer_chat"]["queued"], 1)
        self.assertIsNone(peer_queue.read_link(self.home, CARD)["secretary_live"], "only the four live words pass")

    def test_unregistered_host_flushes_nothing(self):
        self.enqueue(1)
        with patch.object(reader, "submit", self.submit):
            self.assertIsNone(reader.flush_queue(str(self.home), "", 1, self.key, "other-host", {}, False))
        self.assertEqual(self.events, [])
        self.assertEqual(len(peer_queue.load(self.home, CARD)["rows"]), 1)


class SignedPurposeTests(unittest.TestCase):
    def test_owner_flag_signs_send_owner_only_for_a_send(self):
        purposes = []

        def signed_fields(key, alias, request_id, member, text, purpose, token, public=None, until=None):
            purposes.append(purpose)
            return {}

        with patch.object(reader, "signed_fields", signed_fields):
            for message in ({"send": {"alias": "a", "owner": True}}, {"send": {"alias": "a", "owner": False}},
                            {"announce": {"alias": "a", "owner": True}}, {"send": {"alias": "a", "owner": "yes"}}):
                reader.submit("", 1, "k", message, {}, transport=lambda *args: {"ok": True})
        self.assertEqual(purposes, ["send-owner", "send", "send", "send"])


class HintTests(unittest.TestCase):
    def test_new_outbox_proof_carries_the_hint_and_only_on_read(self):
        sent = []

        def exchange(path, port, method, route, body=None, headers=None, *rest, **kwargs):
            sent.append((route, headers, body))
            return {"ok": True}

        hint = {"secretary": "本机书记", "build": 1500}
        with patch.object(reader, "signed_fields", lambda *args, **kwargs: {"signature": "s"}), \
                patch.object(reader, "exchange", exchange):
            reader.outbox_request("", 1, "k", "a", "t", box.READ, 0, None, None, hint)
            reader.outbox_request("", 1, "k", "a", "t", box.ACK, 3, "f" * 32, None, hint)
        proof = json.loads(base64.b64decode(sent[0][1]["X-Peer-Proof"]))
        self.assertEqual(proof["peer"], hint)
        self.assertNotIn(b"peer", sent[1][2])

    def test_local_hint_names_this_sides_secretary(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "fleet-table.json").write_text(json.dumps({
                "s": {"name": "本机书记", "role": "secretary", "backend": "tmux"}}), encoding="utf-8")
            with patch.dict(os.environ, child_env(home)):
                self.assertEqual(reader.local_hint(home)["secretary"], "本机书记")
            with patch.dict(os.environ, dict(child_env(home), FLEET_TABLE=str(Path(home) / "other.json"))):
                self.assertIsNone(reader.local_hint(home)["secretary"], "only this fleet's own roster")


if __name__ == "__main__":
    unittest.main()
