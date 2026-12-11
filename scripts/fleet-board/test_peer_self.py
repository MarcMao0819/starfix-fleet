"""Verify signed outward names from peers/self.json and the default 同事 label.
The remote board receives the sender's outward name. The local card alias stays local.
The tests stub scutil and terminal delivery."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_host_send import (CONFIRM, SCRIPTS, authorize, host_send, keypair, keys_home, quiet_notices,
                            remote_board as reader, signed)
from fleet_env import child_env, module_fixture
import peer_pairing
import peer_queue

setUpModule, tearDownModule = module_fixture()

_spec = importlib.util.spec_from_file_location("fleet_peer_self", SCRIPTS / "fleet-peer.py")
fleet_peer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fleet_peer)

CARD = "card-a"
CARD_NAME = "同事甲"
OUTWARD = "同事乙"
REAL_RUN = subprocess.run
# What the App hands remote-board on stdin for its own announce and send: the card's name as the alias.
APP_MESSAGES = ({"announce": {"alias": CARD_NAME, "request_id": "announce"}},
                {"send": {"alias": CARD_NAME, "member": "sec", "text": "你好", "request_id": "app-send"}})


def scutil_calls(test):
    """Every scutil call from any module during the test, answered with a made-up computer name so an old
    reader would show it; every other program runs as it is."""
    calls = []

    def run(args, *rest, **kwargs):
        program = args if isinstance(args, str) else str(args[0]) if args else ""
        if "scutil" in program:
            calls.append(list(args) if not isinstance(args, str) else [args])
            return subprocess.CompletedProcess(args, 0, "测试\x07机【甲】\n", "")
        return REAL_RUN(args, *rest, **kwargs)

    stub = patch.object(subprocess, "run", run)
    stub.start()
    test.addCleanup(stub.stop)
    return calls


def write_self(home, value):
    path = Path(home) / "peers" / "self.json"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding="utf-8")


class SelfAliasTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.scutil = scutil_calls(self)

    def test_self_json_alias_is_trimmed_and_used(self):
        write_self(self.home, {"alias": "  办公室 Mac \n"})
        self.assertEqual(host_send.self_alias(self.home), "办公室 Mac")
        self.assertEqual(self.scutil, [])

    def test_without_a_usable_self_json_the_name_is_tongshi_and_scutil_is_never_asked(self):
        for value in (None, "{broken", {"alias": ""}, {"alias": "   "}, {"alias": "长" * 41}, {"alias": "a\x1bb"},
                      {"alias": 7}, ["办公室"], {"name": "办公室"}):
            if value is not None:
                write_self(self.home, value)
            self.assertEqual(host_send.self_alias(self.home), "同事", repr(value))
        write_self(self.home, {"alias": "长" * 40})
        self.assertEqual(host_send.self_alias(self.home), "长" * 40, "40 characters is still a name")
        self.assertEqual(host_send.self_alias(""), "同事", "no fleet home, no file read")
        self.assertEqual(self.scutil, [], "the computer's name is never read")


class WireTests(unittest.TestCase):
    """The card is called 同事甲 on this Mac, this Mac calls itself 同事乙: the colleague sees 同事乙."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "here"
        self.colleague = Path(tmp.name) / "colleague"
        for folder in (self.home, self.colleague):
            folder.mkdir()
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        quiet_notices(self)
        self.scutil = scutil_calls(self)
        self.addCleanup(patch.stopall)
        self.key = keypair(self.home, "mac")
        authorize(self.keys, self.key)
        host_send.enable(self.colleague, CONFIRM)
        (self.colleague / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"}}), encoding="utf-8")
        (self.home / "peers.json").write_text(json.dumps([{
            "id": CARD, "alias": CARD_NAME, "address": "host", "port": 1, "key_path": str(self.key),
            "peer_secretary": {"key": "sec", "name": "书记"}}], ensure_ascii=False), encoding="utf-8")
        self.wire = []
        self.typed = []

    def post(self, path, port, route, payload, *rest):
        """The colleague's board, in this process: every request body is kept as it crossed the wire."""
        self.wire.append(json.dumps(payload, ensure_ascii=False))

        def secretary(root, row, text, alias):
            self.typed.append(text.splitlines()[0])
            return "DELIVERED", ""

        with patch.dict(os.environ, child_env(self.colleague)):
            return host_send.handle(self.colleague, payload, sender=secretary)

    def flush(self, *texts):
        for n, text in enumerate(texts):
            peer_queue.enqueue(self.home, CARD, f"{len(self.wire) + n:032x}", "secretary", text)
        with patch.object(reader, "post", self.post):
            reader.flush_queue(str(self.home), "", 1, self.key, "host", {}, False)

    def paired_alias(self):
        row, = host_send.load(self.colleague)["paired"]
        return row["alias"]

    def test_card_name_never_crosses_and_the_colleague_shows_the_outward_name(self):
        write_self(self.home, {"alias": OUTWARD})
        self.flush("第一句")
        self.assertTrue(self.typed[0].startswith(f"【外舰·{OUTWARD}】"), self.typed)
        self.assertEqual(self.paired_alias(), OUTWARD)
        self.assertEqual([row["alias"] for row in host_send.public_view(host_send.load(self.colleague))["paired"]],
                         [OUTWARD])
        self.assertTrue(self.wire)
        self.assertFalse([body for body in self.wire if CARD_NAME in body], "the card's name stays on this Mac")

    def say(self):
        """fleet-peer.py say to the card, in this process, through the colleague's board above."""
        @contextlib.contextmanager
        def opener(peer):
            yield "", 1

        source = self.home / "say.txt"
        source.write_text("你好", encoding="utf-8")
        held = io.StringIO()
        with patch.object(fleet_peer.remote, "post", self.post), \
                patch.object(fleet_peer, "_checked_identity", return_value={"features": ["peer-chat-1"]}), \
                contextlib.redirect_stdout(held):
            code = fleet_peer.cmd_say(str(self.home), CARD, str(source), opener=opener, request_id="e" * 32)
        self.assertEqual(code, 0)
        self.assertTrue(held.getvalue().startswith("DELIVERED "), held.getvalue())

    def observe(self):
        """remote-board's observe_board reading APP_MESSAGES from a pipe as the App writes them; returns the
        alias of each message as it was handed to submit."""
        sent = []
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "w", encoding="utf-8") as commands:
            for message in APP_MESSAGES:
                print(json.dumps(message, ensure_ascii=False), file=commands)

        def submit(path, port, key, message, tokens, **kwargs):
            sent.append(json.loads(json.dumps(message)))
            return {"ok": True, "code": "paired"}

        with os.fdopen(read_fd, encoding="utf-8") as inputs, \
                patch.object(reader, "fetch", return_value={"members": []}), patch.object(reader, "submit", submit):
            reader.observe_board("", 1, inputs, lambda **fields: None, str(self.key), lambda: None)
        self.assertEqual([next(iter(message)) for message in sent], ["announce", "send"])
        return [next(iter(message.values()))["alias"] for message in sent]

    def test_the_apps_own_announce_and_send_carry_tongshi_without_self_json(self):
        self.assertEqual(self.observe(), ["同事", "同事"])
        self.assertEqual(self.scutil, [], "the send path never asks scutil")

    def test_the_apps_own_announce_and_send_carry_the_name_set_in_self_json(self):
        write_self(self.home, {"alias": OUTWARD})
        self.assertEqual(self.observe(), [OUTWARD, OUTWARD])
        self.assertEqual(self.scutil, [])

    def test_say_signs_the_outward_name_too(self):
        write_self(self.home, {"alias": OUTWARD})
        self.say()
        self.assertTrue(self.typed[0].startswith(f"【外舰·{OUTWARD}】"))
        self.assertFalse([body for body in self.wire if CARD_NAME in body])

    def test_without_self_json_the_board_flush_announces_and_signs_tongshi(self):
        self.flush("第一句")
        self.assertTrue(self.typed[0].startswith("【外舰·同事】"), self.typed)
        self.assertEqual(self.paired_alias(), "同事")
        self.assertTrue(self.wire)
        self.assertFalse([body for body in self.wire if CARD_NAME in body or "测试机甲" in body])
        self.assertEqual(self.scutil, [], "the send path never asks scutil")

    def test_without_self_json_say_announces_and_signs_tongshi(self):
        self.say()
        self.assertTrue(self.typed[0].startswith("【外舰·同事】"), self.typed)
        self.assertEqual(self.paired_alias(), "同事")
        self.assertFalse([body for body in self.wire if CARD_NAME in body or "测试机甲" in body])
        self.assertEqual(self.scutil, [], "the send path never asks scutil")

    def test_a_1407_pairing_under_the_card_name_takes_the_new_name_and_changes_apply_at_once(self):
        # 1407 announced the card's own name; the colleague stored it at pairing time.
        body, _ = signed(self.key, action="announce", alias=CARD_NAME, request_id="announce")
        self.assertEqual(host_send.handle(self.colleague, body)["code"], "paired")
        self.assertEqual(self.paired_alias(), CARD_NAME)
        write_self(self.home, {"alias": OUTWARD})
        self.flush("升级后第一句")
        self.assertEqual(self.paired_alias(), OUTWARD)
        self.assertTrue(self.typed[-1].startswith(f"【外舰·{OUTWARD}】"))
        write_self(self.home, {"alias": "新名字"})
        self.flush("改名后")
        self.assertEqual(self.paired_alias(), "新名字", "read fresh on every send, no restart")
        self.assertTrue(self.typed[-1].startswith("【外舰·新名字】"))
        self.assertEqual(peer_pairing.peer_id(host_send.load(self.colleague)["paired"][0]["fingerprint"])[:3], "up-")


class RefreshTests(unittest.TestCase):
    """A Mac receiver refreshes the paired name only from a verified request past the blacklist and
    authorized_keys, and only to a name header_name leaves as it is."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        environ = patch.dict(os.environ, child_env(self.root))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        quiet_notices(self)
        self.key = keypair(self.root, "up")
        authorize(self.keys, self.key)
        host_send.enable(self.root, CONFIRM)
        self.assertEqual(self.announce(CARD_NAME)["code"], "paired")

    def announce(self, alias):
        body, _ = signed(self.key, action="announce", alias=alias, request_id="announce")
        return host_send.handle(self.root, body)

    def name(self):
        return [row["alias"] for row in host_send.load(self.root).get("paired") or []]

    def test_only_a_clean_name_replaces_the_old_one(self):
        self.assertEqual(self.announce("【新】名")["code"], "paired")
        self.assertEqual(self.name(), [CARD_NAME], "a name with header brackets keeps the old one")
        for refused in ("长" * 41, "a\x1bb"):  # Refused whole before pairing is even looked at.
            self.assertEqual(self.announce(refused)["code"], "bad_request", repr(refused))
            self.assertEqual(self.name(), [CARD_NAME])
        self.assertEqual(self.announce(OUTWARD)["code"], "paired")
        self.assertEqual(self.name(), [OUTWARD])

    def test_refused_requests_never_rename(self):
        (self.keys / ".ssh" / "authorized_keys").unlink()
        self.assertEqual(self.announce(OUTWARD)["reason"], "not_authorized")
        self.assertEqual(self.name(), [CARD_NAME], "a key no longer in authorized_keys renames nothing")
        authorize(self.keys, self.key)
        _, fingerprint = signed(self.key, action="announce", alias=OUTWARD, request_id="x")
        host_send.revoke(self.root, fingerprint)
        self.assertEqual(self.announce(OUTWARD)["reason"], "revoked")
        self.assertEqual([row["alias"] for row in host_send.load(self.root)["revoked"]], [CARD_NAME])

    def test_windows_keeps_the_1407_name(self):
        with patch.dict(os.environ, {"FLEET_HOST_SEND": "1"}):
            body, fingerprint = signed(self.key, action="announce", alias=OUTWARD, request_id="announce")
            host_send.handle(self.root, body)
            rows = host_send.load(self.root).get("paired") or []
        self.assertEqual([row["alias"] for row in rows if row["fingerprint"] == fingerprint], [CARD_NAME])


if __name__ == "__main__":
    unittest.main()
