"""Product send, recall and member-page settlement against disposable terminal and log fixtures."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time
import unittest
import uuid
from unittest.mock import patch

import test_fleet_recall as fixture
from test_fleet_recall import SCRIPTS, codex_screen, log_takes
import fleet_recall as ledger
from sessions import codex_queue
from sessions.member_transcript import MemberTranscript

# Imported as iterm2 only by the isolated test's child interpreters.
class Line:
    def __init__(self, text):
        self.string = text

    def string_at(self, index):
        return self.string[index]

    def style_at(self, index):
        return None


class OfflineSession:
    async def async_get_variable(self, name):
        return "/dev/fixture"

    async def async_get_screen_contents(self):
        from types import SimpleNamespace
        state = json.loads((Path(os.environ["FLEET_HOME"]) / "terminal.json").read_text())
        rows = codex_screen(state, False).splitlines()
        return SimpleNamespace(number_of_lines=len(rows), line=lambda i: Line(rows[i]))

    async def async_send_text(self, data, suppress_broadcast):
        path = Path(os.environ["FLEET_HOME"]) / "terminal.json"
        state = json.loads(path.read_text())
        if data.startswith("\x1b[200~"):
            state["draft"] += data[6:-6]
        elif data in ("\t", "\r"):
            state["queue"].append(state.pop("draft"))
            state.update(draft="", keys=state["keys"] + [data])
            switch_after_submit(state)
        elif data == "\x1b[1;2D":
            state["draft"] = state["queue"].pop()
        elif set(data) == {"\x7f"}:
            state["draft"] = state["draft"][:-len(data)]
        else:
            raise AssertionError(data)
        path.write_text(json.dumps(state))


async def async_get_app(connection):
    from types import SimpleNamespace
    return SimpleNamespace(get_session_by_id=lambda key: OfflineSession())


def run_until_complete(main):
    import asyncio
    asyncio.run(main(None))


def switch_after_submit(state):
    if "switchTo" in state:
        Path(os.environ["FLEET_TABLE"]).write_text(json.dumps(state.pop("switchTo")))


class TerminalReceipts(unittest.TestCase):
    setUp = fixture.RecallThroughTerminal.setUp
    screen = fixture.RecallThroughTerminal.screen
    state = fixture.RecallThroughTerminal.state
    edit = fixture.RecallThroughTerminal.edit
    recall = fixture.RecallThroughTerminal.recall

    def send_cli(self, ident, text="sample", backend="tmux", **env):
        if backend == "iterm":
            args = ["send-to-session.sh", "--verbatim", "--codex", self.tab]
        else:
            args = ["send-to-tmux.sh", "--codex", "--", "test"]
        return subprocess.run(["bash", SCRIPTS / args[0], *args[1:], text, text],
                              env=dict(self.env, FLEET_DELIVERY_ID=ident, **env),
                              text=True, capture_output=True, timeout=30)

    def configure(self, backend):
        self.screen("codex")
        if backend == "iterm":
            self.tab = str(uuid.uuid4())
            table = Path(self.env["FLEET_TABLE"])
            roster = json.loads(table.read_text())
            roster["test"].update(backend="iterm", iterm=self.tab)
            table.write_text(json.dumps(roster))
            # A copy, not a link: the test-instance gate accepts only stand-ins whose real path is in this test's
            # own directory. The osascript stand-in answers as iTerm does for a session it does not have.
            shutil.copyfile(Path(__file__).resolve(), self.home / "iterm2.py")
            osascript = self.home / "bin" / "osascript"
            osascript.parent.mkdir(exist_ok=True)
            osascript.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n")
            osascript.chmod(0o700)
            self.env["PATH"] = os.pathsep.join([str(osascript.parent), self.env["PATH"]])
            self.env["PYTHONPATH"] = os.pathsep.join([str(self.home), str(SCRIPTS / "tests"),
                                                      str(SCRIPTS), self.env.get("PYTHONPATH", "")])

    def check_bookmark(self, backend):
        self.configure(backend)
        path = Path(self.state()["log"])
        log_takes(self.state(), ["earlier input"])
        offset = path.stat().st_size
        done = self.send_cli("marked", backend=backend)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "QUEUED cli=codex id=marked"), done.stderr)
        row = ledger.load(self.home, "marked")
        self.assertEqual((row["codexMark"]["path"], row["codexMark"]["offset"]), (str(path.resolve()), offset))
        self.assertEqual(self.send_cli("marked", backend=backend).stdout, done.stdout)
        self.assertEqual(len(self.state()["keys"]), 1)
        self.assertEqual(self.recall("marked")[:2], (0, "RECALLED marked"))
        path.unlink()
        # No bookmark can be taken from a busy Codex whose transcript is gone. tmux has typed
        # nothing at this point, so it says so: rc2, retryable. iTerm still
        # answers from its older exit and is not changed here.
        typed = len(self.state()["keys"])
        missing = self.send_cli("missing", backend=backend, FLEET_CODEX_MARK_WAIT="0.5")
        expected = ((2, "COMPOSER_BUSY_ABORT session=test cli=codex state=WORKING reason=no-receipt-context")
                    if backend == "tmux" else (1, "UNCONFIRMED"))
        self.assertEqual((missing.returncode, missing.stdout.strip()), expected, missing.stderr)
        self.assertIsNone(ledger.load(self.home, "missing"))
        self.assertEqual((self.state()["draft"], self.state()["queue"]), ("", []))
        self.assertEqual(len(self.state()["keys"]), typed)              # nothing typed, no draft left behind

        path.touch()
        roster = json.loads(Path(self.env["FLEET_TABLE"]).read_text())
        new_sid = str(uuid.uuid4())
        path.with_name("rollout-other-" + new_sid + ".jsonl").touch()
        roster["test"]["agent_session"] = new_sid
        self.edit(switchTo=roster)
        changed = self.send_cli("changed", backend=backend)
        self.assertEqual((changed.returncode, changed.stdout.strip()), (1, "UNCONFIRMED cli=codex"), changed.stderr)
        self.assertEqual(ledger.load(self.home, "changed")["status"], "unconfirmed")
        self.assertNotIn("codexMark", ledger.load(self.home, "changed"))
        count = len(self.state()["keys"])
        self.assertEqual(self.send_cli("changed", backend=backend).returncode, 1)
        self.assertEqual(len(self.state()["keys"]), count)

    def test_tmux_submission_bookmark_and_binding_change(self):
        self.check_bookmark("tmux")

    def test_iterm_submission_bookmark_and_binding_change(self):
        self.check_bookmark("iterm")

    def record_with_recheck(self, answers):
        """Tab was pressed under a verified mark; the binding lookup right after answers in turn."""
        self.screen("codex")
        Path(self.state()["log"]).write_text('{"type":"session_meta","payload":{}}\n')
        env = patch.dict(os.environ, {"CODEX_HOME": self.env["CODEX_HOME"], "FLEET_TMUX_SOCKET": self.env["FLEET_TMUX_SOCKET"],
                                     "FLEET_TMUX": self.env["FLEET_TMUX"]})
        env.start(); self.addCleanup(env.stop)
        row = dict(backend="tmux", target="test", cli="codex", socket=self.env["FLEET_TMUX_SOCKET"])
        saved = ledger.recall_binding(self.home, row)
        context = dict(at=time.time_ns(), binding=saved, mark=codex_queue.bookmark(saved["path"]))
        environ = patch.dict(os.environ, {"FLEET_RECEIPT_CONTEXT": json.dumps(context)})
        environ.start(); self.addCleanup(environ.stop)
        with patch.object(ledger, "recall_binding", side_effect=[dict(saved, **answer) for answer in answers]) as lookup, \
                patch.object(ledger.time, "sleep") as sleep:
            try:
                return ledger.record(self.home, "tmux", "test", "codex", "忙时排一句", ident="recheck",
                                     status="queued"), lookup.call_count, sleep.call_count
            except ValueError as error:
                return str(error), lookup.call_count, sleep.call_count

    def test_record_rechecks_a_binding_that_momentarily_has_no_path(self):
        # Under a busy Codex the lookup misses once (no path, same member), then is back:
        # the message is queued with its mark instead of being called unconfirmed.
        ident, asks, pauses = self.record_with_recheck([dict(path=None, dev=None, ino=None), {}])
        self.assertEqual((ident, asks, pauses), ("recheck", 2, 1))
        row = ledger.load(self.home, "recheck")
        self.assertEqual((row["status"], row["codexMark"]["path"]), ("queued", str(Path(self.state()["log"]).resolve())))

    def test_record_does_not_wait_for_another_member_or_file(self):
        for answer in (dict(member="other"), dict(path="/elsewhere/rollout.jsonl")):
            with self.subTest(answer=answer):
                self.home.joinpath(".send-queue").mkdir(exist_ok=True)
                error, asks, pauses = self.record_with_recheck([answer])
                self.assertEqual((error, asks, pauses), ("missing or changed pre-submit bookmark", 1, 0))
                self.assertEqual(ledger.load(self.home, "recheck")["status"], "unconfirmed")
                self.assertNotIn("codexMark", ledger.load(self.home, "recheck"))

    def legacy(self, ident, text, **fields):
        ledger.save(self.home, dict(dict(id=ident, backend="tmux", target="test", cli=self.state()["kind"],
                                         text=text, at=time.time_ns(), socket=self.env["FLEET_TMUX_SOCKET"], status="queued"), **fields))

    def test_one_take_cannot_be_shared_between_recall_and_transcript(self):
        for cli in ("claude", "codex"):
            for order in ("recall-first", "poll-first", "newest-first"):
                with self.subTest(cli=cli, order=order):
                    self.screen(cli)
                    a, b = cli + order + "-a", cli + order + "-b"
                    text = "same " + order
                    self.legacy(a, text)
                    self.legacy(b, text)
                    state = self.state()
                    log_takes(state, [text])
                    if cli == "codex":
                        with Path(state["log"]).open("a") as f:
                            item = dict(type="message", role="user", content=[dict(type="input_text", text=text)])
                            f.write(json.dumps(dict(type="response_item", timestamp=time.time_ns(), payload=item)) + "\n")
                    roster = json.loads(Path(self.env["FLEET_TABLE"]).read_text())
                    with patch.dict(os.environ, self.env):
                        service = MemberTranscript(dict(root=self.home, fleet_table=self.env["FLEET_TABLE"]))
                        def poll():
                            service.settle_taken("test", roster["test"], Path(state["log"]), cli, {})
                        if order == "poll-first":
                            poll()
                        if order == "newest-first":
                            self.assertEqual(self.recall(b)[0], 1)
                        self.assertEqual(self.recall(a)[0], 2)
                        for _ in range(3):
                            poll()
                        self.assertEqual(self.recall(b)[:2], (1, f"FAILED {b} 对方没收到这句"))
                    self.assertEqual([ledger.load(self.home, k)["status"] for k in (a, b)], ["delivered", "failed"])

    def test_absence_ignores_history_other_session_and_assistant(self):
        for cli in ("codex", "claude"):
            self.screen(cli)
            text = "fixture " + cli
            state = self.state()
            log_takes(state, [text])
            ident = "old-" + cli
            self.legacy(ident, text, status="untracked")
            log_takes(dict(state, log=str(self.home / "other.jsonl")), [text])
            with Path(state["log"]).open("a") as f:
                item = dict(type="message", role="assistant", content=[dict(type="text", text=text)])
                f.write(json.dumps(dict(type="response_item", payload=item, timestamp=time.time_ns())) + "\n")
            self.legacy("later-" + cli, "other")
            log_takes(state, ["other"])
            self.assertEqual(self.recall(ident)[:2], (1, f"FAILED {ident} 对方没收到这句"))
            self.assertEqual(ledger.load(self.home, "later-" + cli)["status"], "queued")
            self.assertEqual(self.state()["keys"], [])
            self.assertIn(dict(id=ident, text=text, status="failed", at=str(ledger.load(self.home, ident)["at"])),
                          ledger.pending_for(self.home, "test"))
            events = ledger.send_feed.feed(self.home, "0")["events"]
            self.assertEqual([(e["id"], e["status"], e["to"]) for e in events if e["id"] == ident],
                             [(ident, "failed", "test")])
