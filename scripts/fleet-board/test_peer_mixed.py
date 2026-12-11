"""Compatibility with build 1407: old outbox rows without from, the 1407 log rows that
name them, and the unsigned hint a new upstream adds to its pull proof. Nothing is delivered anywhere."""
import base64
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import patch

from test_host_send import (CONFIRM, SCRIPTS, authorize, host_send, keypair, keys_home, quiet_notices,
                            remote_board as reader, signed)
from fleet_env import child_env, module_fixture
import peer_chat
import peer_import
import peer_outbox as box
import peer_pairing

setUpModule, tearDownModule = module_fixture()

OLD = "0123456789abcdef0123456789abcdef"


class Colleague(unittest.TestCase):
    """A Mac colleague upgraded from 1407: one paired upstream, remote-send on."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        environ = patch.dict(os.environ, dict(child_env(self.root), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        quiet_notices(self)
        self.key = keypair(self.root, "up")
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        body, self.fp = signed(self.key, action="announce", alias="上游", request_id="announce")
        self.token = host_send.handle(self.root, body)["token"]
        self.peer = peer_pairing.peer_id(self.fp)
        # The auto_paired note opened the record; a 1407 home had none, so its import has not run yet.
        chat = self.root / "peers" / "chat"
        (chat / peer_import.MARK).unlink()
        (chat / f"{self.peer}.jsonl").unlink()

    def old_report(self, at):
        """A report 1407 queued: its outbox row (no from) and its log row (report_out, QUEUED, 80 characters)."""
        box.save_rows(box.box_path(self.root, self.fp), [{"seq": 1, "at": at, "request_id": OLD, "text": "老汇报全文"}])
        line = {"ts": "1999-11-30T08:00:00Z", "dir": "report_out", "peer_id": "", "alias": "上游",
                "fp8": host_send.fp8_of(self.fp), "request_id": OLD, "code": "QUEUED", "preview": "老汇报全文"}
        with (self.root / "peers" / "log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")

    def pull(self, route, seq=0, ident="f" * 32):
        body, _ = signed(self.key, action="", alias="上游", request_id=ident, text=str(seq), purpose=route,
                         token=self.token)
        return box.authorized(self.root, route, seq, body)

    def message(self):
        found, = [m for m in peer_chat.read(self.root, self.peer)["messages"] if m["kind"] == "msg"]
        return found


class OldOutboxTests(Colleague):
    def test_legacy_outbox_rows_without_from(self):
        self.old_report(time.time())
        message = self.message()  # first access: the import runs
        self.assertEqual((message["request_id"], message["state"], message["from"], message["legacy"]),
                         (OLD, "queued", "secretary", True), "imported under the 1407 row's own request_id")
        status, page = self.pull(box.READ)
        self.assertEqual(status, 200)
        row, = page["rows"]
        self.assertEqual(row, {"seq": 1, "at": row["at"], "request_id": OLD, "text": "老汇报全文"},
                         "served as 1407 stored it, no from added")
        self.assertEqual(self.pull(box.ACK, 1, OLD)[0], 200)
        self.assertEqual(self.message()["state"], "delivered")

    def test_old_report_that_expires_is_dropped(self):
        self.old_report(time.time() - box.TTL - 60)
        self.assertEqual(self.message()["state"], "queued")
        self.assertEqual(self.pull(box.READ)[1]["rows"], [])
        self.assertEqual((self.message()["state"], self.message()["reason"]), ("dropped", "expired"))

    def test_expiry_on_the_first_pull_still_imports_the_row_as_queued_first(self):
        # The pull is the first access: the record opens (and imports) before the outbox loses the row.
        self.old_report(time.time() - box.TTL - 60)
        self.assertEqual(self.pull(box.READ)[1]["rows"], [])
        self.assertEqual((self.message()["state"], self.message()["reason"]), ("dropped", "expired"))

    def test_acked_on_the_first_pull_is_delivered(self):
        self.old_report(time.time())
        self.assertEqual(self.pull(box.ACK, 1, OLD)[0], 200)
        self.assertEqual(self.message()["state"], "delivered")


def legacy_reader_accepts(body, cursor, route):
    """Build 1407 checks the following fields in a pull proof. It reads
    these keys only, so anything else in the proof never reaches it."""
    if any(not isinstance(body[key], str) for key in ("public_key", "signature", "request_id", "alias", "token")):
        return False
    if not re.fullmatch(r"[0-9a-f]{32}", body["request_id"]):
        return False
    fingerprint = host_send.fingerprint_of(body["public_key"])
    payload = host_send.canonical(body["alias"], fingerprint, body["request_id"], "", str(cursor), route)
    return host_send.verify(body["public_key"], fingerprint, payload, body["signature"])


class ProofTests(Colleague):
    def test_new_outbox_proof_extras_ignored_by_legacy_reader(self):
        sent = []

        def exchange(path, port, method, route, body=None, headers=None, **rest):
            sent.append(headers["X-Peer-Proof"])
            return {"ok": True, "rows": [], "pending": 0}

        hint = {"secretary": "上游书记", "build": 1500}
        with patch.object(reader, "exchange", exchange):
            reader.outbox_request("", 1, self.key, "上游", self.token, box.READ, 7, "a" * 32, None, hint)
        proof, = sent
        self.assertLess(len(proof), 16 * 1024, "within the 1407 proof size limit")
        body = json.loads(base64.b64decode(proof, validate=True))
        self.assertEqual(body["peer"], hint)
        self.assertTrue(legacy_reader_accepts(body, 7, box.READ), "the hint is outside the signature")
        self.assertEqual(self.pull_with(body, 7)[0], 200)
        self.assertEqual(box.read_upstreams(self.root)[self.fp]["secretary_name"], "上游书记")

    def pull_with(self, body, seq):
        return box.authorized(self.root, box.READ, seq, body)


if __name__ == "__main__":
    unittest.main()
