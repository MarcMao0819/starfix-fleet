"""A Mac pairs any key in authorized_keys, refuses the rest, keeps a blacklist; Windows stays 1407."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_host_send import CONFIRM, HERE, authorize, host_send, keypair, keys_home, quiet_notices, signed
from fleet_env import child_env, module_fixture
import peer_outbox as box
import peer_pairing

# No outer FLEET_HOME, FLEET_TABLE, FLEET_SCRIPTS_DIR or TMUX while this module runs.
setUpModule, tearDownModule = module_fixture()


def delivered(sent):
    def sender(root, row, text, alias):
        sent.append((row["key"], text))
        return "DELIVERED", "DELIVERED"
    return sender


class MacPairingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        environ = patch.dict(os.environ, child_env(self.root))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        self.notices = quiet_notices(self)
        (self.root / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"},
        }), encoding="utf-8")
        self.key = keypair(self.root, "upstream")

    def announce(self, key=None, alias="上游"):
        body, fingerprint = signed(key or self.key, action="announce", alias=alias, request_id="announce")
        return host_send.handle(self.root, body), fingerprint

    def say(self, token, request_id, key=None, sent=None, text="你好 PEER"):
        body, _ = signed(key or self.key, action="send", alias="上游", request_id=request_id,
                         member="@secretary", text=text, token=token)
        return host_send.handle(self.root, body, sender=delivered([] if sent is None else sent))

    def outbox(self, token, key=None):
        body, _ = signed(key or self.key, action="", alias="上游", request_id="0" * 32, text="0",
                         purpose=box.READ, token=token)
        return box.authorized(self.root, box.READ, 0, body)

    def test_authorized_key_autopairs_on_first_announce_and_send(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        reply, fingerprint = self.announce()
        self.assertEqual(reply["code"], "paired")
        self.assertTrue(reply["token"])
        row, = host_send.load(self.root)["paired"]
        self.assertEqual((row["fingerprint"], row["source"], row["alias"]), (fingerprint, "authorized_keys", "上游"))
        self.assertTrue(row["paired_at"])
        sent = []
        self.assertEqual(self.say(reply["token"], "first", sent=sent)["result"], "DELIVERED")
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.outbox(reply["token"])[0], 200)

    def test_off_still_answers_off_for_an_authorized_key(self):
        authorize(self.keys, self.key)
        self.assertEqual(self.announce()[0]["code"], "off")

    def test_local_forged_key_not_in_authorized_keys_is_refused_on_send_announce_and_outbox(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        token = self.announce()[0]["token"]
        forged = keypair(self.root, "forged")
        reply, _ = self.announce(forged, alias="上游")
        self.assertEqual((reply["code"], reply["reason"]), ("not_paired", "not_authorized"))
        self.assertNotIn("token", reply)
        sent = []
        for borrowed in (token, ""):
            refused = self.say(borrowed, "forged-" + str(bool(borrowed)), key=forged, sent=sent)
            self.assertEqual((refused["code"], refused["reason"]), ("not_paired", "not_authorized"))
        self.assertEqual(sent, [])
        self.assertEqual(self.outbox(token, key=forged), (403, {"code": "not_paired", "reason": "not_authorized"}))
        state = host_send.load(self.root)
        self.assertEqual(len(state["paired"]), 1)
        self.assertNotIn("pending", state)
        log = (self.root / "peers" / "log.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("你好 PEER", log)

    def test_marked_lines_are_not_login_keys_on_announce_send_and_outbox(self):
        # An @revoked or @cert-authority line does not authorize an individual signing key.
        host_send.enable(self.root, CONFIRM)
        public = Path(str(self.key) + ".pub").read_text(encoding="ascii").strip()
        sent = []
        for marker in ("@revoked", "@cert-authority"):
            with self.subTest(marker=marker):
                path = self.keys / ".ssh" / "authorized_keys"
                path.write_text(f"{marker} {public}\n", encoding="ascii")
                os.chmod(path, 0o600)
                reply, _ = self.announce()
                self.assertEqual((reply["code"], reply.get("reason")), ("not_paired", "not_authorized"))
                self.assertNotIn("token", reply)
                refused = self.say("", "marked-" + marker[1:], sent=sent)
                self.assertEqual((refused["code"], refused.get("reason")), ("not_paired", "not_authorized"))
                self.assertEqual(self.outbox(""), (403, {"code": "not_paired", "reason": "not_authorized"}))
        self.assertEqual(sent, [])
        self.assertEqual(host_send.load(self.root)["paired"], [])

    def test_key_removed_from_authorized_keys_stops_and_returns_when_added_back(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        token = self.announce()[0]["token"]
        (self.keys / ".ssh" / "authorized_keys").write_text("", encoding="ascii")
        self.assertEqual(self.say(token, "gone")["reason"], "not_authorized")
        self.assertEqual(self.outbox(token)[1]["reason"], "not_authorized")
        view = host_send.public_view(host_send.load(self.root))
        self.assertFalse(view["paired"][0]["authorized"])
        authorize(self.keys, self.key)
        self.assertEqual(self.say(token, "back")["result"], "DELIVERED")

    def test_unsafe_authorized_keys_refuses_and_status_says_so(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        os.chmod(self.keys / ".ssh" / "authorized_keys", 0o666)
        self.assertEqual(self.announce()[0]["reason"], "not_authorized")
        self.assertEqual(host_send.public_view(host_send.load(self.root))["authorized_keys"], "unsafe")

    def test_revoke_blacklists_even_if_still_authorized(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        reply, fingerprint = self.announce()
        host_send.revoke(self.root, fingerprint)
        again, _ = self.announce()
        self.assertEqual((again["code"], again["reason"]), ("not_paired", "revoked"))
        self.assertEqual(self.say(reply["token"], "after-revoke")["reason"], "revoked")
        self.assertEqual(self.outbox(reply["token"]), (403, {"code": "not_paired", "reason": "revoked"}))
        view = host_send.public_view(host_send.load(self.root))
        self.assertEqual(view["paired"], [])
        entry, = view["revoked"]
        self.assertEqual((entry["alias"], entry["fingerprint"]), ("上游", fingerprint))
        self.assertTrue(entry["revoked_at"])
        host_send.revoke(self.root, fingerprint)
        self.assertEqual(len(host_send.load(self.root)["revoked"]), 1)

    def test_unblock_restores_on_next_request(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        _, fingerprint = self.announce()
        host_send.revoke(self.root, fingerprint)
        host_send.unblock(self.root, fingerprint)
        reply, _ = self.announce()
        self.assertEqual(reply["code"], "paired")
        self.assertEqual(self.say(reply["token"], "restored")["result"], "DELIVERED")
        self.assertEqual(host_send.load(self.root)["revoked"], [])

    def test_status_has_no_pending_and_reports_authorized_keys_state(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        _, fingerprint = self.announce()
        view = host_send.public_view(host_send.load(self.root))
        self.assertEqual(set(view), {"enabled", "paired", "revoked", "recent", "authorized_keys"})
        row, = view["paired"]
        self.assertEqual(set(row), {"alias", "fingerprint", "paired_at", "peer_id", "authorized", "source"})
        self.assertEqual(row["peer_id"], peer_pairing.peer_id(fingerprint))
        self.assertRegex(row["peer_id"], r"^up-[0-9a-f]{16}$")
        self.assertTrue(row["authorized"])
        self.assertNotIn("token", json.dumps(view))
        (self.keys / ".ssh" / "authorized_keys").unlink()
        self.assertEqual(host_send.public_view(host_send.load(self.root))["authorized_keys"], "missing")

    def cli(self, *args):
        proc = subprocess.run([sys.executable, "-c", (
            "import sys; sys.path.insert(0, sys.argv[1]); import authorized_keys, host_send; "
            "authorized_keys.home = lambda: sys.argv[2]; raise SystemExit(host_send.main(sys.argv[3:]))"),
            str(HERE), str(self.keys), *args, "--home", str(self.root)],
            capture_output=True, text=True, check=False, env=dict(os.environ))
        return proc.returncode, json.loads(proc.stdout)

    def test_command_revoke_unblock_and_status_shape(self):
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        _, fingerprint = self.announce()
        code, revoked = self.cli("revoke", "--fingerprint", fingerprint)
        self.assertEqual(code, 0)
        self.assertEqual([row["fingerprint"] for row in revoked["revoked"]], [fingerprint])
        self.assertNotIn("pending", revoked)
        code, cleared = self.cli("unblock", "--fingerprint", fingerprint)
        self.assertEqual((code, cleared["revoked"]), (0, []))
        self.assertEqual(self.cli("status")[1]["authorized_keys"], "ok")

    def v1_state(self, **extra):
        state = {"revision": 1, "enabled": True, "epoch": 3, "readonly": ["SHA256:" + "R" * 43],
                 "pending": [{"alias": "等批", "fingerprint": "SHA256:" + "P" * 43, "at": "1999-12-01T00:00:00Z"}],
                 "paired": [{"alias": "老上游", "fingerprint": "SHA256:" + "A" * 43, "token": "tok", "epoch": 3}],
                 "seen": {"r1": {"fingerprint": "SHA256:" + "A" * 43, "result": "DELIVERED"},
                          "r2": {"fingerprint": "SHA256:" + "B" * 43, "result": "DELIVERED"},
                          "r3": {"fingerprint": "SHA256:" + "P" * 43, "result": "DELIVERED"},
                          "r4": {"fingerprint": "SHA256:" + "R" * 43, "result": "UNCONFIRMED"}},
                 "recent": []}
        state.update(extra)
        (self.root / "remote-send.json").write_text(json.dumps(state), encoding="utf-8")
        return state

    def test_migrate_v1_drops_pending_keeps_paired_and_stays_enabled(self):
        self.v1_state()
        state = host_send.load(self.root)
        self.assertEqual(state["revision"], 2)
        self.assertTrue(state["enabled"])
        self.assertEqual(state["epoch"], 3)
        self.assertNotIn("pending", state)
        row, = state["paired"]
        self.assertEqual((row["token"], row["source"]), ("tok", "legacy"))
        self.assertTrue(all(entry.get("at") for entry in state["seen"].values()))
        on_disk = json.loads((self.root / "remote-send.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["revision"], 2)
        again = host_send.load(self.root)
        self.assertEqual(again, on_disk)

    def test_migrate_v1_blacklists_seen_fingerprints_not_paired_or_pending(self):
        self.v1_state()
        revoked = host_send.load(self.root)["revoked"]
        self.assertEqual([(row["fingerprint"], row["source"], row["alias"]) for row in revoked],
                         [("SHA256:" + "B" * 43, "migrated", "")])

    def test_migration_failure_keeps_v1_and_delivers_nothing(self):
        self.v1_state()
        authorize(self.keys, self.key)
        before = (self.root / "remote-send.json").read_bytes()
        with patch.object(host_send, "_write", side_effect=OSError("disk full")):
            reply, _ = self.announce()
            self.assertEqual(reply["code"], "bad_request")
            self.assertIn("升级没写成", reply["text"])
        self.assertEqual((self.root / "remote-send.json").read_bytes(), before)
        os.chmod(self.root, 0o500)
        self.addCleanup(os.chmod, self.root, 0o700)
        code, body = self.cli("status")
        self.assertEqual((code, body), (1, {"error": "migrate_failed"}))

    def test_older_than_v1_still_turns_off(self):
        self.v1_state(revision=0)
        state = host_send.load(self.root)
        self.assertFalse(state["enabled"])
        self.assertEqual(state["paired"][0]["token"], "")
        self.assertEqual(state["revision"], 2)


class WindowsStays1407Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        environ = patch.dict(os.environ, child_env(self.root, FLEET_HOST_SEND="1"))
        environ.start()
        self.addCleanup(environ.stop)
        self.keys = keys_home(self)
        self.notices = quiet_notices(self)

    def test_windows_host_keeps_pending_allow_and_never_reads_authorized_keys(self):
        key = keypair(self.root, "mac")
        authorize(self.keys, key)
        with patch.object(host_send.authorized_keys, "load", side_effect=AssertionError("read")):
            body, fingerprint = signed(key, action="announce", alias="书房", request_id="announce")
            reply = host_send.handle(self.root, body)
            self.assertEqual(reply["code"], "not_paired")
            self.assertNotIn("reason", reply)
            state = host_send.load(self.root)
            self.assertEqual([row["fingerprint"] for row in state["pending"]], [fingerprint])
            self.assertEqual(state["revision"], 1)
            self.assertIn("pending", host_send.public_view(state))
            host_send.allow(self.root, fingerprint)
            host_send.enable(self.root, CONFIRM)
            self.assertEqual(host_send.handle(self.root, body)["code"], "paired")
            host_send.revoke(self.root, fingerprint)
            self.assertNotIn("revoked", host_send.load(self.root))
            with self.assertRaises(ValueError):
                host_send.unblock(self.root, fingerprint)
            owner, _ = signed(key, action="send", alias="书房", request_id="o1", member="@secretary",
                              text="x", purpose="send-owner")
            self.assertEqual(host_send.handle(self.root, owner)["code"], "bad_request")

    def test_windows_v1_file_is_not_migrated(self):
        state = {"revision": 1, "enabled": True, "epoch": 1, "readonly": [], "paired": [],
                 "pending": [{"alias": "a", "fingerprint": "SHA256:" + "P" * 43}], "seen": {}, "recent": []}
        (self.root / "remote-send.json").write_text(json.dumps(state), encoding="utf-8")
        loaded = host_send.load(self.root)
        self.assertEqual(loaded, state)


if __name__ == "__main__":
    unittest.main()
