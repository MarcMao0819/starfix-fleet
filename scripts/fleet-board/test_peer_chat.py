"""conversation record, send queue, ordered flush."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import peer_chat
import peer_queue

PEER = "card-1"


def rid(n):
    return f"{n:032x}"


class ChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def add(self, n, **fields):
        with peer_chat.open_chat(self.home, PEER) as chat:
            return chat.add(rid(n), fields.get("dir", "out"), fields.get("sender", "secretary"),
                            fields.get("text", f"话{n}"), fields.get("state", "queued"))

    def state(self, n, state, reason=None):
        with peer_chat.open_chat(self.home, PEER) as chat:
            return chat.set_state(rid(n), state, reason)

    def test_one_message_per_request_id_and_forward_only_states(self):
        first = self.add(1)
        again = self.add(1, text="别的")
        self.assertEqual(again["text"], "话1")
        self.assertEqual(again["rev"], first["rev"])
        self.assertTrue(self.state(1, "queued", "offline"))
        self.assertTrue(self.state(1, "delivered"))
        self.assertFalse(self.state(1, "queued", "offline"))
        self.assertFalse(self.state(1, "dropped", "expired"))
        self.add(2)
        self.assertTrue(self.state(2, "dropped", "expired"))
        self.assertFalse(self.state(2, "failed", "invalid"))
        self.assertTrue(self.state(2, "delivered"), "a dropped row that was in flight still lands")
        page = peer_chat.read(self.home, PEER)
        self.assertEqual([(m["request_id"], m["state"]) for m in page["messages"]],
                         [(rid(1), "delivered"), (rid(2), "delivered")])

    def test_chat_since_rev_sees_state_changes_after_compaction(self):
        for n in range(5):
            self.add(n)
        mark = peer_chat.read(self.home, PEER)["next"]
        self.state(0, "delivered")
        with patch.object(peer_chat, "MAX_MESSAGES", 3):
            self.add(5)
        lines = (peer_chat.chat_path(self.home, PEER)).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        page = peer_chat.read(self.home, PEER, since=mark)
        self.assertEqual([m["request_id"] for m in page["messages"]], [rid(5)])
        self.add(6)
        self.assertGreater(peer_chat.read(self.home, PEER)["next"], page["next"])
        later = peer_chat.read(self.home, PEER, since=page["next"])
        self.assertEqual([m["request_id"] for m in later["messages"]], [rid(6)])
        self.state(4, "delivered")
        self.assertEqual([m["request_id"] for m in peer_chat.read(self.home, PEER, since=later["next"])["messages"]],
                         [rid(4)])

    def test_limit_pages_in_change_order(self):
        for n in range(5):
            self.add(n)
        self.state(0, "delivered")
        first = peer_chat.read(self.home, PEER, since=0, limit=3)
        self.assertTrue(first["more"])
        rest = peer_chat.read(self.home, PEER, since=first["next"], limit=10)
        seen = {m["request_id"]: m["state"] for m in first["messages"] + rest["messages"]}
        self.assertEqual(seen[rid(0)], "delivered")
        self.assertEqual(len(seen), 5)
        self.assertFalse(rest["more"])

    def test_chat_files_private_and_atomic(self):
        self.add(1)
        path = peer_chat.chat_path(self.home, PEER)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.home / "peers").stat().st_mode & 0o777, 0o700)
        with path.open("ab") as handle:
            handle.write(b'{"rev": 99, "kind": "msg", "requ')
        self.add(2)
        self.assertEqual({m["request_id"] for m in peer_chat.read(self.home, PEER)["messages"]}, {rid(1), rid(2)})
        with self.assertRaises(ValueError):
            peer_chat.chat_path(self.home, "../x")

    def test_header_names_the_side_and_the_reply_command(self):
        with patch.dict(os.environ, {"FLEET_SCRIPTS_DIR": "/opt/starfix/scripts"}):
            self.assertEqual(peer_chat.header("【办公室】Mac", False, "up-0011223344556677"),
                             "【外舰·办公室Mac】回话：python3 /opt/starfix/scripts/fleet-peer.py say "
                             "up-0011223344556677 -（正文走标准输入，单条不超过 4000 字节）")
            self.assertTrue(peer_chat.header("x", True, "c").startswith("【外舰·x·负责人】"))
        home = Path(peer_chat.__file__).resolve().parents[2]
        with patch.dict(os.environ, {}), patch("authorized_keys.home", return_value=str(home)):
            os.environ.pop("FLEET_SCRIPTS_DIR", None)
            self.assertIn("python3 ~/scripts/fleet-peer.py", peer_chat.header("x", False, "c"))

    def test_a_scripts_link_inside_the_home_never_shows_the_account(self):
        # <home>/apps/scripts links to a shared folder outside the home.
        with tempfile.TemporaryDirectory() as outer:
            account = Path(outer) / "Users" / "someaccount"
            shared = Path(outer) / "Shared" / "scripts"
            shared.mkdir(parents=True)
            (account / "apps").mkdir(parents=True)
            (account / "apps" / "scripts").symlink_to(shared)
            with patch("authorized_keys.home", return_value=str(account)):
                shown = peer_chat.header("x", False, "c", account / "apps" / "scripts")
        self.assertNotIn("someaccount", shown)
        self.assertIn("python3 ~/apps/scripts/fleet-peer.py say c -", shown)


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.sent = []

    def enqueue(self, n, sender="secretary"):
        return peer_queue.enqueue(self.home, PEER, rid(n), sender, f"话{n}")

    def messages(self):
        return {m["request_id"]: (m["state"], m["reason"]) for m in peer_chat.read(self.home, PEER)["messages"]
                if m["kind"] == "msg"}

    def rows(self):
        return [row["request_id"] for row in peer_queue.load(self.home, PEER)["rows"]]

    def sender(self, *replies):
        replies = list(replies)

        def send_one(row):
            self.sent.append(row["request_id"])
            reply = replies.pop(0) if replies else {"code": "sent", "result": "DELIVERED"}
            if isinstance(reply, Exception):
                raise reply
            return reply
        return send_one

    def test_enqueue_is_idempotent_by_request_id(self):
        first, _ = self.enqueue(1, sender="owner")
        again, _ = peer_queue.enqueue(self.home, PEER, rid(1), "secretary", "别的话")
        self.assertEqual((again["from"], again["text"]), ("owner", "话1"))
        self.assertEqual(self.rows(), [rid(1)])
        path = peer_queue.queue_path(self.home, PEER)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        queue = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(queue["rows"][0]), {"seq", "request_id", "created_at", "from", "text", "state",
                                                  "reason", "attempts", "last_attempt_at", "next_at"})

    def test_flush_in_order_head_blocks_tail(self):
        for n in range(3):
            self.enqueue(n)
        peer_queue.flush(self.home, PEER, self.sender({"code": "off"}), budget=5)
        self.assertEqual(self.sent, [rid(0)])
        self.assertEqual(self.messages()[rid(0)], ("queued", "off"))
        self.assertEqual(self.rows(), [rid(0), rid(1), rid(2)])
        peer_queue.flush(self.home, PEER, self.sender(), budget=5)
        self.assertEqual(self.sent, [rid(0)], "the held head waits its 60 seconds and nothing passes it")
        future = datetime.now(timezone.utc) + timedelta(seconds=61)
        with patch.object(peer_queue, "datetime", wraps=datetime) as clock:
            clock.now.return_value = future
            peer_queue.flush(self.home, PEER, self.sender(), budget=5)
        self.assertEqual(self.sent, [rid(0), rid(0), rid(1), rid(2)])
        self.assertEqual(self.rows(), [])
        self.assertEqual({state for state, _ in self.messages().values()}, {"delivered"})

    def test_offline_keeps_the_row_and_retries_next_pass(self):
        self.enqueue(1)
        peer_queue.flush(self.home, PEER, self.sender(peer_queue.Offline()), budget=5)
        self.assertEqual(self.messages()[rid(1)], ("queued", "offline"))
        peer_queue.flush(self.home, PEER, self.sender(), budget=5)
        self.assertEqual(self.sent, [rid(1), rid(1)])
        self.assertEqual(self.messages()[rid(1)], ("delivered", None))

    def test_flush_resend_same_request_id_after_crash_in_sending(self):
        self.enqueue(1)
        self.enqueue(2)

        def crash(row):
            self.sent.append(row["request_id"])
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            peer_queue.flush(self.home, PEER, crash, budget=5)
        self.assertEqual(peer_queue.load(self.home, PEER)["rows"][0]["state"], "sending")
        peer_queue.flush(self.home, PEER, self.sender({"code": "duplicate", "result": "DELIVERED"}), budget=5)
        self.assertEqual(self.sent, [rid(1), rid(1), rid(2)])
        self.assertEqual(self.rows(), [])

    def test_receiver_results_map_to_states(self):
        cases = [
            ({"code": "sent", "result": "QUEUED"}, ("delivered", "queued_at_target", True)),
            ({"code": "sent", "result": "UNCONFIRMED_x"}, ("unconfirmed", None, True)),
            ({"code": "sent", "result": "TARGET_INTERACTIVE"}, ("queued", "target_busy", False)),
            ({"code": "not_paired", "reason": "not_authorized"}, ("queued", "not_authorized", False)),
            ({"code": "not_paired"}, ("queued", "not_paired_legacy", False)),
            ({"code": "not_paired", "reason": "revoked"}, ("failed", "revoked", False)),
            ({"code": "no_secretary"}, ("queued", "no_secretary", False)),
            ({"code": "readonly"}, ("failed", "read_only", True)),
            ({"code": "bad_request"}, ("failed", "invalid", True)),
        ]
        for reply, expected in cases:
            with self.subTest(reply=reply):
                self.assertEqual(peer_queue.classify(reply), expected)

    def test_revoked_reply_fails_whole_queue_visibly(self):
        for n in range(3):
            self.enqueue(n)
        peer_queue.flush(self.home, PEER, self.sender({"code": "not_paired", "reason": "revoked"}), budget=5)
        self.assertEqual(self.sent, [rid(0)])
        self.assertEqual(self.rows(), [])
        self.assertEqual(set(self.messages().values()), {("failed", "revoked")})

    def test_unconfirmed_settles_and_the_next_goes(self):
        self.enqueue(1)
        self.enqueue(2)
        peer_queue.flush(self.home, PEER, self.sender({"code": "sent", "result": "UNCONFIRMED"}), budget=5)
        self.assertEqual(self.messages(), {rid(1): ("unconfirmed", None), rid(2): ("delivered", None)})

    def test_queue_drops_expired_and_over_500_with_note(self):
        self.enqueue(1)
        old = peer_queue.load(self.home, PEER)
        old["rows"][0]["created_at"] = "1999-01-01T00:00:00Z"
        peer_queue.save(self.home, PEER, old)
        with patch.object(peer_queue, "MAX_ROWS", 2):
            for n in range(2, 6):
                self.enqueue(n)
        self.assertEqual(self.rows(), [rid(4), rid(5)])
        states = self.messages()
        self.assertEqual(states[rid(1)], ("dropped", "expired"))
        self.assertEqual([states[rid(n)] for n in (2, 3)], [("dropped", "over_limit")] * 2)
        notes = [m for m in peer_chat.read(self.home, PEER)["messages"] if m["kind"] == "note"]
        self.assertEqual(sorted((n["reason"], n["count"]) for n in notes),
                         [("expired", 1), ("over_limit", 1), ("over_limit", 1)])

    def test_say_and_remote_board_never_flush_concurrently(self):
        for n in range(3):
            self.enqueue(n)
        inside = threading.Event()
        release = threading.Event()
        active = []

        def slow(row):
            active.append(row["request_id"])
            self.assertEqual(len(active), 1)
            inside.set()
            release.wait(5)
            active.pop()
            return {"code": "sent", "result": "DELIVERED"}

        worker = threading.Thread(target=peer_queue.flush, args=(self.home, PEER, slow, 5))
        worker.start()
        inside.wait(5)
        self.assertFalse(peer_queue.flush(self.home, PEER, self.sender(), budget=5, wait=0.2))
        release.set()
        worker.join()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.rows(), [])

    def test_budget_stops_between_rows(self):
        for n in range(3):
            self.enqueue(n)

        def slow(row):
            self.sent.append(row["request_id"])
            time.sleep(0.3)
            return {"code": "sent", "result": "DELIVERED"}
        peer_queue.flush(self.home, PEER, slow, budget=0.4)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.rows(), [rid(2)])


if __name__ == "__main__":
    unittest.main()
