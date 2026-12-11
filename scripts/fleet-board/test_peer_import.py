"""1407 rows of peers/log.jsonl copied once into the conversation records. Nothing here is
delivered anywhere; the log rows are written by hand the way 1407 wrote them."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_host_send import host_send
from fleet_env import child_env, module_fixture
import peer_chat
import peer_import
import peer_outbox as box
import peer_pairing

setUpModule, tearDownModule = module_fixture()

UP = "SHA256:" + "U" * 43
TWIN_A = "SHA256:" + "T" * 8 + "a" * 35
TWIN_B = "SHA256:" + "T" * 8 + "b" * 35


def rid(n):
    return f"{n:032x}"


def old_row(direction, n, code, preview, peer_id="", fp8="", ts="1999-11-30T08:00:00Z"):
    """A row as 1407's append_peer_log wrote it: no chat field."""
    return {"ts": ts, "dir": direction, "peer_id": peer_id, "alias": "某人", "fp8": fp8, "request_id": rid(n),
            "code": code, "preview": preview}


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        state = {"revision": 2, "enabled": True, "epoch": 1, "readonly": [], "revoked": [], "seen": {}, "recent": [],
                 "paired": [{"alias": "上游", "fingerprint": UP, "token": "t", "epoch": 1},
                            {"alias": "双胞甲", "fingerprint": TWIN_A, "token": "t", "epoch": 1},
                            {"alias": "双胞乙", "fingerprint": TWIN_B, "token": "t", "epoch": 1}]}
        (self.home / "remote-send.json").write_text(json.dumps(state), encoding="utf-8")
        self.up = peer_pairing.peer_id(UP)

    def write_log(self, rows, extra=b""):
        folder = self.home / "peers"
        folder.mkdir(mode=0o700, exist_ok=True)
        data = b"".join(json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)
        (folder / "log.jsonl").write_bytes(data + extra)

    def messages(self, peer):
        return [m for m in peer_chat.read(self.home, peer)["messages"] if m["kind"] == "msg"]

    def notes(self, peer):
        return [m for m in peer_chat.read(self.home, peer)["messages"] if m["kind"] == "note"]

    def mark(self):
        return json.loads((self.home / "peers" / "chat" / peer_import.MARK).read_text(encoding="utf-8"))

    def test_log_jsonl_import_idempotent(self):
        long_text = "长" * 80
        self.write_log([
            old_row("out", 1, "DELIVERED", long_text, peer_id="card-a", ts="1999-11-30T01:00:00Z"),
            old_row("out", 2, "UNREACHABLE", "没送到", peer_id="card-a"),
            old_row("report_in", 3, "QUEUED", "同事汇报", peer_id="card-a"),
            old_row("report_in", 4, "UNCONFIRMED", "汇报", peer_id="card-a"),
            old_row("report_in", 4, "DELIVERED", "汇报", peer_id="card-a"),
            old_row("in", 5, "UNCONFIRMED", "上游来话", fp8="U" * 8),
            old_row("report_out", 6, "QUEUED", "已被拉走", fp8="U" * 8),
            old_row("report_out", 7, "QUEUED", "还在发件箱", fp8="U" * 8),
            old_row("in", 8, "DELIVERED", "对不上", fp8="ZZZZZZZZ"),
            old_row("in", 9, "DELIVERED", "两台同前缀", fp8="T" * 8),
            old_row("push", 10, "prompted", "1500", peer_id="card-a"),
            old_row("out", 11, "DELIVERED", "没有卡号"),
            dict(old_row("out", 12, "DELIVERED", "新版写的", peer_id="card-a"), chat=True),
        ], extra=b"{torn line\n")
        box.save_rows(box.box_path(self.home, UP), [{"seq": 7, "at": 1, "request_id": rid(7), "text": "还在发件箱"}])

        card = self.messages("card-a")  # the first read imports
        self.assertEqual([(m["request_id"], m["dir"], m["from"], m["state"], m["reason"]) for m in card], [
            (rid(1), "out", "secretary", "delivered", None),
            (rid(2), "out", "secretary", "failed", "invalid"),
            (rid(3), "in", "peer_secretary", "delivered", None),
            (rid(4), "in", "peer_secretary", "delivered", None)])
        self.assertTrue(all(m["legacy"] and m["truncated"] for m in card))
        self.assertEqual((card[0]["text"], card[0]["at"]), (long_text, "1999-11-30T01:00:00Z"))
        self.assertEqual([(n["note"], n["count"]) for n in self.notes("card-a")], [("imported", 4)])
        upstream = self.messages(self.up)
        self.assertEqual([(m["request_id"], m["dir"], m["from"], m["state"]) for m in upstream], [
            (rid(5), "in", "peer_secretary", "unconfirmed"),
            (rid(6), "out", "secretary", "delivered"),
            (rid(7), "out", "secretary", "queued")])
        for twin in (TWIN_A, TWIN_B):
            self.assertEqual(self.messages(peer_pairing.peer_id(twin)), [], "an fp8 two upstreams share is skipped")
        self.assertEqual(self.mark()["imported"], 7)
        self.assertEqual(self.mark()["skipped"], 4, "torn line, no match, shared fp8, out row without a card id")
        self.assertEqual(os.stat(self.home / "peers" / "chat" / peer_import.MARK).st_mode & 0o777, 0o600)

        before = {peer: (self.home / "peers" / "chat" / f"{peer}.jsonl").read_bytes() for peer in ("card-a", self.up)}
        (self.home / "peers" / "chat" / peer_import.MARK).unlink()  # as if the first run died before its mark
        self.messages("card-a")
        after = {peer: (self.home / "peers" / "chat" / f"{peer}.jsonl").read_bytes() for peer in ("card-a", self.up)}
        self.assertEqual(after, before, "a rerun adds nothing twice")
        self.assertEqual(self.mark()["imported"], 0)

    def test_a_sentence_this_build_recorded_is_never_replaced_by_its_log_row(self):
        # peer_inbox logs a report before it writes the record; the import that write triggers skips the row.
        host_send.append_peer_log(self.home, direction="report_in", peer_id="card-a", alias="同事",
                                  fingerprint=UP, request_id=rid(20), code="DELIVERED", preview="全文" * 60)
        with peer_chat.open_chat(self.home, "card-a") as chat:
            chat.add(rid(20), "in", "peer_secretary", "全文" * 60, "delivered")
        message, = self.messages("card-a")
        self.assertEqual((message["text"], message["legacy"], message["truncated"]), ("全文" * 60, False, False))
        row = json.loads((self.home / "peers" / "log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertIs(row["chat"], True)
        self.assertEqual((self.mark()["imported"], self.mark()["skipped"]), (0, 0))

    def test_a_failed_import_writes_no_mark_and_is_tried_again(self):
        self.write_log([old_row("out", 1, "DELIVERED", "老话", peer_id="card-a")])
        with patch.object(peer_import, "run", side_effect=OSError("disk")):
            with peer_chat.open_chat(self.home, "card-b") as chat:
                chat.add(rid(2), "out", "owner", "照常发", "queued")
        self.assertFalse((self.home / "peers" / "chat" / peer_import.MARK).exists())
        self.assertEqual(self.messages("card-b")[0]["text"], "照常发", "sending is not held up")
        self.assertEqual(self.messages("card-a")[0]["text"], "老话", "the next access imports")
        self.assertEqual(self.mark()["imported"], 1)

    def test_a_reader_waits_only_briefly_for_another_import(self):
        self.write_log([old_row("out", 1, "DELIVERED", "老话", peer_id="card-a")])
        lock = peer_chat.chat_dir(self.home) / peer_import.LOCK
        with lock.open("a+b") as held, patch.object(peer_import, "WAIT", 0.2):
            host_send.acquire_lock(held)
            with peer_chat.open_chat(self.home, "card-b") as chat:
                chat.add(rid(2), "out", "owner", "不等太久", "queued")
            self.assertFalse((self.home / "peers" / "chat" / peer_import.MARK).exists())
        self.assertEqual(len(self.messages("card-a")), 1)


if __name__ == "__main__":
    unittest.main()
