"""The three iTerm delivery outcomes exercised through send-to-session.sh.

Enter never sent -> rc 2 PASTE_NOT_VERIFIED, one dispatch row, and our text is on record, so a retry
                    submits what is already in the box instead of pasting a second copy.
Delivered        -> rc 0 DELIVERED or QUEUED, one row, Enter exactly once, even when the empty box
                    shows up a few reads late.
Cannot tell      -> rc 1 UNCONFIRMED, one row, Enter exactly once (never a blind second Enter).

The fake osascript draws a small Claude Code screen: history above, the box between two rules, a footer.
A stub iterm2 module keeps the Python API path out, so every step goes through AppleScript, the path an
older iTerm falls back to. HOME is the temporary fleet home so no real transcript is looked at.
"""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture(prefix="iterm-send-env-")

RULE = "─" * 60
BADGE = "  ⎿  Queued · ctrl+x ctrl+s to send now"
HINT = "Press up to edit queued messages"
MESSAGE = "[ITERM-SEND-T] 合成测试短句：只回复「收到」"
KEY = "[ITERM-SEND-T]"
SID = "ITERM-SEND-TEST-SESSION"
REMOTE_SOURCE = "remote:同事甲"
RECIPIENT = "scribe"


def screen(state):
    lines = ["❯ " + text for text in state["history"]]
    queued = ["❯ " + text for text in state["queue"]]
    if queued:
        lines += queued + [BADGE]
    # With messages waiting and an untouched box, Claude Code shows this hint in the box.
    prompt = state["draft"] or (HINT if state["queue"] else "")
    footer = "  esc to interrupt" if state["working"] and not state["draft"] else "  ? for shortcuts"
    return "\n".join([*lines, RULE, "❯\xa0" + prompt, RULE, footer])


def fake_osascript(args):
    state_path = Path(os.environ["FLEET_HOME"]) / "terminal.json"
    state = json.loads(state_path.read_text())
    script = sys.stdin.read()
    if "contents of s" in script:  # read the screen
        if "clear_after_reads" in state:
            if state["clear_after_reads"] > 0:
                state["clear_after_reads"] -= 1
            else:
                state["history"].append(state["draft"])
                state["draft"] = ""
                del state["clear_after_reads"]
        print(screen(state))
    elif "character id submitCode" in script:  # Enter (or Tab)
        state["enter_calls"] += 1
        if state.get("enter_mode") == "error":
            state_path.write_text(json.dumps(state))
            sys.exit(1)
        if state["working"]:
            state["queue"].append(state["draft"])
            state["draft"] = ""
        else:
            state["clear_after_reads"] = state.get("clear_after", 0)
        print("STEP2_OK")
    elif "write text msg newline NO" in script:  # the paste
        state["paste_calls"] += 1
        mode = state.get("paste_mode", "ok")
        if mode == "error":
            state_path.write_text(json.dumps(state))
            sys.exit(1)
        if mode == "not_found":
            print("NOT_FOUND")
        elif mode != "silent":
            state["draft"] += args[2]
            print("STEP1_OK")
    state_path.write_text(json.dumps(state))


class ITermSendOutcomes(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="iterm-send-")
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.log = self.home / "log" / "dispatch.log"
        self.terminal = self.home / "terminal.json"
        self.terminal.write_text(json.dumps({"history": [], "queue": [], "draft": "", "working": False,
                                                  "paste_calls": 0, "enter_calls": 0}))
        fake = self.home / "osascript"
        fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
        fake.chmod(0o700)
        stub = self.home / "stub"
        stub.mkdir()
        (stub / "iterm2.py").write_text('raise ImportError("ITERM-SEND test stub: no iTerm2 Python API")\n')
        self.env = child_env(str(self.home), HOME=str(self.home), PATH=str(self.home) + os.pathsep + os.environ["PATH"],
                             PYTHONPATH=str(stub), PYTHONDONTWRITEBYTECODE="1", FLEET_SEND_WAIT="0",
                             FLEET_TARGET_VENDOR="Claude", FLEET_DELIVERY_ID="iterm-send-test",
                             FLEET_DISPATCH_SOURCE="client", DISPATCH_LOG=str(self.log), FLEET_TEST_ISOLATED="1")

    def dispatch_rows(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def send(self, *, source="client", verbatim=True, ident=None):
        env = self.env.copy()
        if ident is not None:
            env["FLEET_DELIVERY_ID"] = ident
        if source is None:
            del env["FLEET_DISPATCH_SOURCE"]
        else:
            env["FLEET_DISPATCH_SOURCE"] = source
        flags = ["--verbatim"] if verbatim else []
        before = self.dispatch_rows()
        result = subprocess.run(["bash", SCRIPTS / "send-to-session.sh", *flags, "--queue-ok", SID, MESSAGE, KEY],
                                env=env, text=True, capture_output=True, timeout=60)
        after = self.dispatch_rows()
        self.assertEqual(len(after), len(before) + 1, result.stdout + result.stderr + repr(after))
        self.assertEqual(before, after[:-1])
        fields = after[-1].split("\t")
        self.assertEqual(len(fields), 4)
        self.assertEqual(fields[1], SID)
        self.assertEqual(fields[2], source or ("client" if verbatim else KEY))
        return result, fields[-1]

    def remote_send(self, ident, *, working=False):
        import host_send

        row = dict(key=RECIPIENT, backend="iterm", iterm=SID, vendor="Claude", role="secretary")
        roster = self.home / "fleet-table.json"
        roster.write_text(json.dumps({RECIPIENT: row}))
        self.put(history=[], queue=[], draft="", working=working)
        # ISO-GUARD: in a test instance host_send hands iTerm typing only to a sender inside the test's own
        # directory. This one passes straight to the real send-to-session.sh, which still judges its own
        # osascript and iterm2 (both this test's stand-ins).
        own = self.home / "own-scripts"
        own.mkdir(exist_ok=True)
        (own / "send-to-session.sh").write_text(
            "exec bash " + shlex.quote(str(SCRIPTS / "send-to-session.sh")) + ' "$@"\n', encoding="utf-8")
        with patch.dict(os.environ, dict(self.env, FLEET_SCRIPTS_DIR=str(own)), clear=True):
            word, detail = host_send.deliver_terminal(self.home, row, MESSAGE, REMOTE_SOURCE, "Claude", ident)
        self.assertEqual(word, "QUEUED" if working else "DELIVERED", detail)
        return word

    def test_external_iterm_dispatch_and_receipt_keep_source(self):
        import fleet_recall
        import send_feed

        ident = "report-queued"
        self.remote_send(ident, working=True)
        event, = send_feed.feed(self.home, "0")["events"]
        receipt = fleet_recall.load(self.home, ident)
        for record, source in (("dispatch", self.dispatch_rows()[0].split("\t")[2]),
                               ("receipt", receipt["source"]), ("feed", event["source"])):
            with self.subTest(record=record):
                self.assertEqual(source, REMOTE_SOURCE)
        self.assertEqual((receipt["id"], receipt["status"], receipt["recipientKey"]), (ident, "queued", RECIPIENT))
        self.assertEqual((event["id"], event["status"], event["to"]), (ident, "queued", RECIPIENT))

    def test_external_iterm_prior_delivery_recovers_delivered_and_queued(self):
        import peer_inbox

        for working in (False, True):
            with self.subTest(working=working):
                ident = "report-queued" if working else "report-delivered"
                word = self.remote_send(ident, working=working)
                self.assertEqual(peer_inbox.prior_delivery(self.home, ident), word)

    def test_external_iterm_direct_is_not_an_owner_delivery(self):
        import board
        import fleet_recall
        import send_feed

        ident = "report-delivered"
        self.remote_send(ident)
        event, = send_feed.feed(self.home, "0")["events"]
        with self.subTest(record="feed"):
            self.assertEqual((event["id"], event["status"], event["source"]), (ident, "delivered", REMOTE_SOURCE))
            self.assertNotIn("text", event)
        receipt = fleet_recall.load(self.home, ident)
        self.assertEqual((receipt["stage"], receipt["source"], receipt["room"]), ("delivered", REMOTE_SOURCE, False))

        chat = self.home / "owner-chat.jsonl"
        self.assertEqual(board.load_chat(chat, root=self.home), [])
        # Even a matching delivery id and recipient cannot attach a peer receipt to an owner line.
        collision = {"from": "负责人", "text": MESSAGE, "deliveryId": ident, "recipientKey": RECIPIENT}
        client_id = "say-client-control"
        chat.write_text(json.dumps(collision) + "\n" + json.dumps(dict(collision, deliveryId=client_id)) + "\n")
        send_feed.note(self.home, id=client_id, source="client", status="delivered", to=RECIPIENT)
        external, client = board.load_chat(chat, root=self.home)
        self.assertNotIn("deliveryStatus", external)
        self.assertEqual(client["deliveryStatus"], "delivered")

    def test_deferred_iterm_dispatch_keeps_saved_non_client_source(self):
        import deferred_send
        import fleet_recall

        ident = "report-deferred"
        row = dict(id=ident, backend="iterm", target=SID, endpoint=SID, binding=SID, cli="claude", vendor="Claude",
                   keyword=KEY, source=REMOTE_SOURCE, text=MESSAGE, at=time.time_ns(), socket="", status="deferred",
                   local=True, recipientKey=RECIPIENT)
        (self.home / "fleet-table.json").write_text(json.dumps({RECIPIENT: {"backend": "iterm", "iterm": SID}}))
        fleet_recall.save(self.home, row)
        with patch.dict(os.environ, self.env, clear=True), fleet_recall.sender_lock(self.home, "deferred:" + ident) as lock:
            status = deferred_send.attempt(self.home, row, lock)
        self.assertEqual(status, "delivered")
        _, target, source, status = self.dispatch_rows()[0].split("\t")
        self.assertEqual((target, source, status), (SID, REMOTE_SOURCE, "delivered"))
        self.assertEqual(fleet_recall.load(self.home, ident)["source"], REMOTE_SOURCE)

    def test_dispatch_source_defaults_and_explicit_client(self):
        import send_feed

        cases = ((None, True), ("", True), ("client", True), (None, False), ("", False), (REMOTE_SOURCE, False))
        for index, (source, verbatim) in enumerate(cases):
            with self.subTest(source=source, verbatim=verbatim):
                self.put(history=[], queue=[], draft="", working=False)
                ident = f"dispatch-source-{index}"
                result, status = self.send(source=source, verbatim=verbatim, ident=ident)
                self.assertEqual((result.returncode, status), (0, "delivered"), result.stdout + result.stderr)
                event = send_feed.feed(self.home, "0")["events"][-1]
                self.assertEqual(event["id"], ident)
                self.assertEqual(event["source"], source or ("client" if verbatim else KEY))

    def state(self):
        return json.loads(self.terminal.read_text())

    def put(self, **changes):
        state = self.state()
        state.update(changes)
        self.terminal.write_text(json.dumps(state))

    def record(self):
        path = self.home / ".send-drafts" / hashlib.sha256(SID.encode()).hexdigest()
        return path.read_text() if path.exists() else None

    def test_paste_without_a_reply_is_retryable_and_remembered(self):
        for mode in ("silent", "not_found", "error"):
            with self.subTest(mode):
                self.put(paste_mode=mode, draft="", history=[], enter_calls=0, paste_calls=0)
                result, state = self.send()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertTrue(result.stdout.startswith("PASTE_NOT_VERIFIED cli=claude"), result.stdout)
                self.assertEqual(state, "paste-not-verified")
                self.assertEqual(self.state()["enter_calls"], 0, "no Enter may follow an unverified paste")
                self.assertEqual(self.record(), MESSAGE, "our text must be on record for the retry")

    def test_retry_submits_our_leftover_text_without_pasting_twice(self):
        self.put(paste_mode="silent")
        self.send()
        # The silent paste had in fact reached the box: the retry must recognise it and press Enter once.
        self.put(paste_mode="ok", draft=MESSAGE)
        result, state = self.send()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("DELIVERED"), result.stdout)
        self.assertEqual(state, "delivered")
        terminal = self.state()
        self.assertEqual(terminal["paste_calls"], 1, "the retry must not paste a second copy")
        self.assertEqual(terminal["enter_calls"], 1)
        self.assertEqual(terminal["history"], [MESSAGE])
        self.assertIsNone(self.record())

    def test_retry_pastes_afresh_when_the_unverified_paste_never_landed(self):
        self.put(paste_mode="not_found")
        self.send()
        self.put(paste_mode="ok", draft="")
        result, state = self.send()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("DELIVERED"), result.stdout)
        self.assertEqual(state, "delivered")
        self.assertEqual(self.state()["paste_calls"], 2)
        self.assertEqual(self.state()["history"], [MESSAGE])
        self.assertIsNone(self.record())

    def test_delivered_counts_even_when_the_empty_box_shows_up_late(self):
        self.put(clear_after=3)
        result, state = self.send()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("DELIVERED cli=claude"), result.stdout)
        self.assertEqual(state, "delivered")
        self.assertEqual(self.state()["enter_calls"], 1)
        self.assertEqual(self.state()["history"], [MESSAGE])

    def test_queued_while_working_is_one_row_and_one_enter(self):
        self.put(working=True)
        result, state = self.send()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("QUEUED cli=claude id=iterm-send-test"), result.stdout)
        self.assertEqual(state, "queued")
        self.assertEqual(self.state()["enter_calls"], 1)
        self.assertEqual(self.state()["queue"], [MESSAGE])

    def test_unconfirmed_after_enter_never_presses_enter_twice(self):
        self.put(clear_after=999)
        result, state = self.send()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("UNCONFIRMED cli=claude"), result.stdout)
        self.assertEqual(state, "unconfirmed")
        self.assertEqual(self.state()["enter_calls"], 1)
        self.assertEqual(self.state()["history"], [])


if __name__ == "__main__":
    if sys.argv[1:2] == ["-"]:
        fake_osascript(sys.argv[1:])
    else:
        unittest.main()
