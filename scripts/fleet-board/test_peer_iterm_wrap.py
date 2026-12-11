"""Verify delivery of a wrapped colleague report with a trailing newline in iTerm Claude.

The composer may hide the trailing newline and wrap a long line. The sender recognizes its
own text and submits it. If Enter is not accepted, the draft and its receipt remain available
for the next send.

The real path runs: peer_inbox.record_delivery -> host_send.deliver_terminal -> send-to-session.sh.
osascript is tests/fixtures/claude_iterm_screen.py, which draws Claude Code's box 160 columns wide with
its soft wraps; an iterm2 stub keeps the Python API out, so every step goes through AppleScript.
"""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from test_host_send import SCRIPTS, quiet_notices
from fleet_env import child_env, module_fixture
import host_send
import peer_chat
import peer_inbox
import peer_say

sys.path.insert(0, str(SCRIPTS / "tests" / "fixtures"))
import claude_iterm_screen as fake  # noqa: E402

setUpModule, tearDownModule = module_fixture()

SID = "PEERWRAP-SESSION"  # No iTerm session has this id; the fake answers for it.
ALIAS = "测试卡"
# One Chinese line far wider than 160 columns, as a colleague's secretary writes a report.
LONG = "这是一句合成的外舰来话正文，" + "专门写得很长，让一百六十列宽的书记窗把它折成两行以上，中间有逗号和句号。" * 3
OTHER = "第二行正文也一样长，" + "看输入框读回时能不能认出这是自己刚贴进去的那一整句话，而不是别人的草稿。" * 3


class PeerReportInClaudeITermTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        tools = self.home / "bin"
        tools.mkdir()
        script = tools / "osascript"
        script.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, fake.__file__]) + ' "$@"\n',
                          encoding="utf-8")
        script.chmod(0o700)
        stub = self.home / "stub"
        stub.mkdir()
        (stub / "iterm2.py").write_text('raise ImportError("test stub: no iTerm2 Python API")\n', encoding="utf-8")
        # ISO-GUARD: in a test instance host_send hands iTerm typing only to a sender inside the test's own
        # directory. This one passes straight to the real send-to-session.sh, which still judges its own
        # osascript and iterm2 (both this test's stand-ins).
        own = self.home / "own-scripts"
        own.mkdir()
        (own / "send-to-session.sh").write_text(
            "exec bash " + shlex.quote(str(SCRIPTS / "send-to-session.sh")) + ' "$@"\n', encoding="utf-8")
        environ = patch.dict(os.environ, child_env(
            self.home, PATH=str(tools) + os.pathsep + os.environ["PATH"], PYTHONPATH=str(stub),
            PYTHONDONTWRITEBYTECODE="1", FLEET_SEND_WAIT="0", FLEET_SCRIPTS_DIR=str(own),
            DISPATCH_LOG=str(self.home / "dispatch.log")))
        environ.start()
        self.addCleanup(environ.stop)
        self.assertEqual(shutil.which("osascript"), str(script), "every AppleScript call must reach the fake")
        quiet_notices(self)
        (self.home / "fleet-table.json").write_text(json.dumps({"sec": {
            "name": "书记", "role": "secretary", "backend": "iterm", "iterm": SID, "vendor": "claude"}}),
            encoding="utf-8")
        self.put(**fake.fresh(width=160))
        self.peer = {"id": str(uuid.uuid4()).upper(), "alias": ALIAS, "address": "host"}
        self.seq = 0

    def put(self, **state):
        path = self.home / "terminal.json"
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        current.update(state)
        path.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")

    def terminal(self):
        return json.loads((self.home / "terminal.json").read_text(encoding="utf-8"))

    def report(self, text):
        """One colleague report through the inbox to this Mac's secretary; (result, typed message, request id)."""
        self.seq += 1
        row = {"request_id": uuid.uuid4().hex, "seq": self.seq, "text": text, "from": "secretary"}
        claim = self.home / "inbox" / "mailbox" / f"{self.seq}.claim"
        claim.parent.mkdir(parents=True, exist_ok=True)
        result = peer_inbox.record_delivery(str(self.home), self.peer, "SHA256:test", row, claim, peer_inbox.deliver)
        return result, peer_chat.framed(ALIAS, False, self.peer["id"], text), row["request_id"]

    def draft_record(self):
        return self.home / ".send-drafts" / hashlib.sha256(SID.encode("utf-8")).hexdigest()

    def state_of(self, request_id):
        return peer_say.chat_message(str(self.home), self.peer["id"], request_id)["state"]

    def dispatch_rows(self):
        path = self.home / "dispatch.log"
        return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def assert_delivered(self, text):
        result, typed, request_id = self.report(text)
        terminal = self.terminal()
        self.assertEqual(result, "DELIVERED", (self.dispatch_rows(), terminal["buffer"][:80]))
        self.assertEqual(terminal["enter_calls"], 1)
        self.assertEqual(terminal["buffer"], "", "nothing is left in the secretary's box")
        self.assertEqual(terminal["history"][-1], typed)
        self.assertEqual(self.state_of(request_id), "delivered")

    def test_a_long_report_with_its_trailing_newline_wraps_and_is_still_submitted(self):
        # Exercise a header and a wrapped Chinese line followed by a newline.
        typed = peer_chat.framed(ALIAS, False, self.peer["id"], LONG + "\n")
        self.assertGreater(sum(fake.columns(ch) for ch in LONG), 160)
        self.assertTrue(typed.count("\n") <= 2 and len(typed) <= 800, "Claude draws it in full, not folded")
        self.assert_delivered(LONG + "\n")

    def test_two_wrapped_lines_with_spaces_before_the_line_break_are_still_submitted(self):
        # Two body lines, both wider than the window; the spaces before the line break are not drawn either.
        self.assert_delivered(LONG + "  \n" + OTHER)

    def test_the_window_takes_the_next_send_after_a_long_wrapped_report(self):
        # After submitting the wrapped report, the composer accepts the next delivery.
        self.report(LONG + "\n")
        word, _ = host_send.deliver_terminal(str(self.home), {"backend": "iterm", "iterm": SID, "key": "sec"},
                                             "下一句：只回复收到", "client", "claude")
        self.assertEqual(word, "DELIVERED")
        self.assertEqual(self.terminal()["buffer"], "")

    def test_enter_not_taken_leaves_the_report_and_its_record_and_the_next_send_submits_it(self):
        self.put(enter_mode="lost")
        result, typed, request_id = self.report(LONG + "\n")
        terminal = self.terminal()
        self.assertEqual(result, "UNCONFIRMED")
        self.assertEqual((terminal["enter_calls"], terminal["erase_calls"]), (1, 0), "one Enter, no delete key")
        self.assertEqual(terminal["buffer"], typed, "the report stays in the box")
        self.assertTrue(self.draft_record().exists(), "the record stays, so the next send knows the text is ours")
        self.assertEqual(self.state_of(request_id), "unconfirmed", "the panel shows it as unconfirmed")
        # The next send of it finds our own text in the box and presses Enter once; no busy refusal.
        self.put(enter_mode="ok")
        word, _ = host_send.deliver_terminal(str(self.home), {"backend": "iterm", "iterm": SID, "key": "sec"},
                                             typed, "remote:" + ALIAS, "claude")
        terminal = self.terminal()
        self.assertEqual(word, "DELIVERED")
        self.assertEqual((terminal["paste_calls"], terminal["enter_calls"], terminal["erase_calls"]), (1, 2, 0))
        self.assertEqual((terminal["history"], terminal["buffer"]), ([typed], ""))

    def test_a_short_report_left_by_an_enter_that_did_not_take_gives_way_to_the_next_one(self):
        # No line wraps (a wide window, whatever the scripts path in the header), and the heredoc's newline is
        # in the box but not drawn: the box shows one character fewer than we typed. Replacing it must erase
        # what we typed, or one character is left and the window refuses every later send as busy.
        self.put(width=400)
        text = "短一点的汇报，只有一行，不折行。\n"
        typed = peer_chat.framed(ALIAS, False, self.peer["id"], text)
        self.assertTrue(all(sum(fake.columns(ch) for ch in line) <= 398 for line in typed.split("\n")))
        self.put(enter_mode="lost")
        self.assertEqual(self.report(text)[0], "UNCONFIRMED")
        self.assertEqual(self.terminal()["buffer"], typed)
        self.put(enter_mode="ok")
        result, second, _ = self.report(OTHER)
        terminal = self.terminal()
        self.assertEqual(result, "DELIVERED", self.dispatch_rows()[-1:])
        self.assertEqual((terminal["history"], terminal["buffer"]), ([second], ""))
        word, _ = host_send.deliver_terminal(str(self.home), {"backend": "iterm", "iterm": SID, "key": "sec"},
                                             "下一句：只回复收到", "client", "claude")
        self.assertEqual(word, "DELIVERED")
        self.assertEqual(self.terminal()["buffer"], "")

    def test_no_delete_key_follows_an_enter_the_window_has_not_drawn_yet(self):
        # Review probe: our Enter is still in the terminal's input queue, the box still draws our report, and
        # the owner's two characters wait behind that Enter. A delete key sent now would land after them.
        self.put(enter_mode="late", late_typed="外加")
        result, typed, _ = self.report(LONG + "\n")
        terminal = fake.settled(self.terminal())
        self.assertEqual(result, "UNCONFIRMED")
        self.assertEqual((terminal["enter_calls"], terminal["erase_calls"]), (1, 0))
        self.assertEqual(terminal["history"], [typed])
        self.assertEqual(terminal["buffer"], "外加", "the owner's characters are still in the box")

    def test_someone_elses_draft_is_never_touched(self):
        self.put(buffer="负责人自己正在打的半句话")
        result, _, request_id = self.report(LONG + "\n")
        terminal = self.terminal()
        self.assertNotEqual(result, "DELIVERED")
        self.assertEqual(terminal["buffer"], "负责人自己正在打的半句话")
        self.assertEqual((terminal["paste_calls"], terminal["enter_calls"], terminal["erase_calls"]), (0, 0, 0))

    def test_a_report_folded_by_claude_is_submitted(self):
        # More than two newlines: Claude shows [Pasted text #1 +3 lines]; the newline count proves it ours.
        self.assert_delivered(LONG + "\n" + OTHER + "\n")


if __name__ == "__main__":
    unittest.main()
