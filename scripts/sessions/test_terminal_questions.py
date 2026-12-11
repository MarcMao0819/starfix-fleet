import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace

from sessions import answer_question as delivery
from sessions.member_transcript import MemberTranscript
from sessions.question_panel import claude_panel, codex_panel, plan_panel
from sessions.terminal_questions import ASYNC, PLAN, QuestionLog


class QuestionsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "current.jsonl"
        self.log = QuestionLog()

    def append(self, row):
        with self.path.open("a") as handle:
            print(json.dumps(row), file=handle)

    def response(self, **item):
        self.append(dict(type="response_item", payload=item))

    def call(self, tool, call_id="call"):
        self.response(type="function_call", name=tool, call_id=call_id, arguments=json.dumps(dict(questions=[
            dict(id="a", question="First?", options=[{"label": "One"}]), dict(id="b", title="Second?")
        ])))

    def event(self, kind, **payload):
        self.append(dict(type="event_msg", payload=dict(type=kind, **payload)))

    def user(self, text):
        self.response(type="message", role="user", content=[{"text": text}])

    def accepted(self, call_id="call"):
        self.response(type="function_call_output", call_id=call_id, output='{"accepted":true}')

    def ask_claude(self):
        self.append(dict(type="assistant", toolUseResult={}, message=dict(content=[dict(
            type="tool_use", name="AskUserQuestion", id="tool",
            input=dict(questions=[dict(question="Tree?", options=[{"label": "Oak"}])]))])))

    def test_async_partial_reply_after_work_and_split_line(self):
        self.call(ASYNC)
        self.response(type="function_call_output", call_id="call", output='{"accepted":true}')
        self.response(type="message", role="assistant", content=[{"text": "working"}])
        self.log.read("codex", self.path)
        self.assertEqual(set(self.log.pending), {("call", 0), ("call", 1)})
        reply = json.dumps([dict(questionItemId=json.dumps([ASYNC, "call", 0]), answer="One")])
        tag = "<send_user_message_question_reply>" + reply + "</send_user_message_question_reply>"
        line = json.dumps(dict(type="response_item", payload=dict(type="message", role="user", content=[dict(text=tag)])))
        with self.path.open("a") as f:
            f.write(line[:20])
        self.assertFalse(self.log.read("codex", self.path))
        with self.path.open("a") as f:
            f.write(line[20:] + "\n")
        replies = self.log.read("codex", self.path)
        self.assertEqual(replies["call", 0][1], "One")
        self.assertEqual(list(self.log.pending), [("call", 1)])
        self.assertFalse(self.log.read("codex", self.path))

    def test_async_question_expires_when_its_turn_completes(self):
        self.call(ASYNC)
        self.accepted()
        self.response(type="message", role="assistant", content=[{"text": "working"}])
        self.log.read("codex", self.path)
        self.assertEqual(set(self.log.pending), {("call", 0), ("call", 1)})
        self.event("task_complete", turn_id="turn-sample")
        self.assertEqual(self.log.read("codex", self.path), {})
        self.assertFalse(self.log.pending)
        self.assertEqual(self.log.rows("crew", "Crew"), [])

    def test_async_question_expires_when_its_turn_is_aborted(self):
        self.call(ASYNC)
        self.accepted()
        self.event("turn_aborted", reason="interrupted")
        self.log.read("codex", self.path)
        self.assertFalse(self.log.pending)

    def test_interrupt_notice_kept_as_user_text_also_expires_the_question(self):
        self.call(ASYNC)
        self.accepted()
        self.user("<turn_aborted>\nThe user interrupted the previous turn on purpose.")
        self.log.read("codex", self.path)
        self.assertFalse(self.log.pending)

    def test_async_question_expires_on_a_new_user_turn_and_new_questions_still_list(self):
        self.call(ASYNC)
        self.accepted()
        self.user("继续做下一单")
        self.log.read("codex", self.path)
        self.assertFalse(self.log.pending)
        self.call(ASYNC, call_id="next")
        self.accepted("next")
        self.user("<environment_context>\n  <cwd>/tmp</cwd>")
        self.log.read("codex", self.path)
        self.assertEqual(set(self.log.pending), {("next", 0), ("next", 1)})
        self.assertEqual(len(self.log.rows("crew", "Crew")), 2)

    def test_claude_question_expires_when_the_turn_is_interrupted(self):
        self.ask_claude()
        self.append(dict(type="user", toolUseResult={}, message=dict(content=[dict(type="text", text="[Request interrupted by user]")])))
        self.log.read("claude", self.path)
        self.assertFalse(self.log.pending)

    def test_claude_question_expires_when_the_turn_ends_or_a_new_prompt_arrives(self):
        self.ask_claude()
        self.append(dict(type="system", subtype="turn_duration", durationMs=1000))
        self.log.read("claude", self.path)
        self.assertFalse(self.log.pending)
        self.ask_claude()
        self.append(dict(type="user", message=dict(content="下一单")))
        self.log.read("claude", self.path)
        self.assertFalse(self.log.pending)

    def test_plan_output_and_rotation(self):
        self.call(PLAN)
        self.response(type="function_call_output", call_id="call", output='{"answers":{"a":{"answers":["One"]}}}')
        self.log.read("codex", self.path)
        self.assertEqual(list(self.log.pending), [("call", 1)])
        self.path.rename(self.path.with_suffix(".old"))
        self.path.touch()
        self.log.read("codex", self.path)
        self.assertFalse(self.log.pending)

    def test_unchanged_partial_is_not_reopened_and_truncate_regrow_drops_old_questions(self):
        self.call(ASYNC)
        self.log.read("codex", self.path)
        with self.path.open("ab") as f:
            f.write(b'{"partial":')
        self.log.read("codex", self.path)
        with unittest.mock.patch.object(Path, "open", side_effect=AssertionError("unchanged log reopened")):
            self.assertEqual(self.log.read("codex", self.path), {})
        old = self.path.stat()
        self.path.write_text(" " * (old.st_size + 1) + "\n")
        self.call(PLAN)
        self.log.read("codex", self.path)
        self.assertEqual(self.path.stat().st_ino, old.st_ino)
        self.assertEqual([q["tool"] for q in self.log.pending.values()], [PLAN, PLAN])
        self.path.write_bytes(b"")
        self.log.read("codex", self.path)
        self.assertFalse(self.log.pending)

    def test_plan_single_menu_and_recorded_answer(self):
        menu = ("Question 1/1 (1 unanswered)\n First?\n\n › 1. One  Description\n"
                "   2. None of the above  Add notes\n tab to add notes | enter to submit answer | esc to interrupt")
        self.assertTrue(plan_panel(menu, "First?", ["One"]))
        self.assertFalse(plan_panel(menu, "First?", ["On"]))
        q = dict(tool=PLAN, question="First?", options=["One"], call_id="call", index=0)
        panel = Mock(screen=AsyncMock(return_value=menu), key=AsyncMock())
        self.assertTrue(asyncio.run(delivery.select(panel, q, "1")))
        panel.key.assert_awaited_once_with("1")
        self.assertTrue(delivery.verified({("call", 0): (q, ["One"])}, q, "One"))
        self.assertFalse(delivery.verified({}, q, "One"))

    def test_claude_ack_matches_tool_call_and_chosen_value(self):
        def event(role, **block):
            self.append(dict(type=role, message=dict(content=[block]), toolUseResult=dict(answers={"Tree?": "Oak"})))
        event("assistant", type="tool_use", name="AskUserQuestion", id="tool", input=dict(questions=[
            dict(question="Tree?", options=[{"label": "Oak"}])]))
        event("assistant", type="text", text="Still working")
        event("user", type="tool_result", tool_use_id="other")
        self.log.read("claude", self.path)
        question, = self.log.rows("crew", "Crew")
        event("user", type="tool_result", tool_use_id="tool")
        replies = self.log.read("claude", self.path)
        self.assertTrue(delivery.verified(replies, question, "Oak"))
        self.assertFalse(delivery.verified(replies, question, "Pine"))
        self.assertFalse(self.log.pending)

    def test_visible_panel_or_manual_fallback_reads_iterm_once(self):
        member = MemberTranscript({"root": self.path.parent})
        member.questions.logs["crew"] = self.log
        member.iterm_question = Mock(return_value=None)
        row = dict(name="Crew", backend="iterm", iterm="tab")
        state = {"current": (1000, "waiting")}
        def read():
            return member.waiting_question("crew", row, ("claude", self.path), state)
        self.assertTrue(read()[0]["terminal_only"])
        self.assertEqual(read()[0]["question"], "Crew在终端里等你定")
        member.iterm_question.assert_called_once_with("tab")
        state["current"] = (2000, "idle")
        self.assertFalse(read())
        state["current"] = (3000, "waiting")
        member.iterm_question.return_value = ("Tree?", ["Oak", "Pine"], False)
        self.assertEqual(read()[0]["options"], ["Oak", "Pine"])
        self.assertEqual(member.iterm_question.call_count, 2)
        state["current"] = (4000, "busy")
        self.assertEqual(read()[0]["question"], "Tree?")
        acknowledged = [({"question": "Tree?"}, "Oak")]
        self.assertFalse(member.waiting_question("crew", row, ("claude", self.path), state, replies=acknowledged))
        self.assertEqual(member.iterm_question.call_count, 2)

    def test_short_iterm_window_must_identify_exactly_one_pane(self):
        ctrl = delivery.members.fleet_import.ITermControl
        sessions = [SimpleNamespace(session_id="abcd1234-one")]
        app = SimpleNamespace(terminal_windows=[SimpleNamespace(tabs=[SimpleNamespace(sessions=sessions)])])
        self.assertEqual(ctrl(app).registered_session_id("abcd1234"), "abcd1234-one")
        sessions.append(SimpleNamespace(session_id="abcd1234-two"))
        with self.assertRaises(delivery.members.fleet_import.ImportErrorDetail):
            ctrl(app).registered_session_id("abcd1234")

    def test_pending_question_growth_reads_only_the_new_line(self):
        from unittest.mock import patch
        self.call(ASYNC)
        for _ in range(40):
            self.event("agent_message", message="x" * 200)
        self.log.read("codex", self.path)
        self.event("agent_message", message="tail")
        read = []
        real = Path.open
        target = self.path

        def wrap(self, *args, **kwargs):
            handle = real(self, *args, **kwargs)
            mode = args[0] if args else kwargs.get("mode", "r")
            if self != target or "b" not in str(mode):
                return handle

            class Count:
                def __init__(self, raw):
                    self.raw = raw
                    self.n = 0

                def read(self, size=-1):
                    data = self.raw.read(size)
                    self.n += len(data)
                    return data

                def readline(self, size=-1):
                    data = self.raw.readline(size)
                    self.n += len(data)
                    return data

                def seek(self, *a, **k):
                    return self.raw.seek(*a, **k)

                def tell(self):
                    return self.raw.tell()

                def fileno(self):
                    return self.raw.fileno()

                def close(self):
                    read.append(self.n)
                    return self.raw.close()

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    self.close()

            return Count(handle)

        with patch.object(Path, "open", wrap):
            self.assertEqual(self.log.read("codex", self.path), {})
        self.assertGreater(sum(read), 0)
        self.assertLess(sum(read), 800)

    def test_adding_a_member_rereads_only_that_log(self):
        from unittest.mock import patch
        root = self.path.parent

        def make(name):
            path = root / name
            path.write_text(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "function_call", "name": ASYNC, "call_id": "c",
                    "arguments": json.dumps({"questions": [{"question": "Q?", "options": ["A"]}]}),
                },
            }) + "\n" + ("x" * 3000) + "\n", encoding="utf-8")
            return path

        files = {key: ("claude", make(key + ".jsonl")) for key in ("one", "two", "three")}
        table_path = root / "fleet-table.json"

        def dump(keys):
            rows = {key: {"name": key, "backend": "tmux", "session": key, "vendor": "claude"} for key in keys}
            table_path.write_text(json.dumps(rows), encoding="utf-8")

        def probe(row, key, *args, **kwargs):
            return files[key]

        dump(["one", "two"])
        member = MemberTranscript({"root": str(root), "fleet_table": str(table_path)}, probe=probe)
        member.pending_questions()
        dump(["one", "two", "three"])
        opened = []
        real = Path.open

        def wrap(self, *args, **kwargs):
            opened.append(self)
            return real(self, *args, **kwargs)

        with patch.object(Path, "open", wrap):
            member.pending_questions()
        names = {path.name for path in opened}
        self.assertIn("three.jsonl", names)
        self.assertNotIn("one.jsonl", names)
        self.assertNotIn("two.jsonl", names)

    def test_only_select_inside_the_matching_live_menu(self):
        code = "Tree?\n  › 1. Oak\n    2. Pine\n    3. Other\n enter submit   ⇧→ main prompt"
        self.assertTrue(codex_panel(code, "Tree?", ["Oak", "Pine"]))
        self.assertFalse(codex_panel(code + "\n› Write something", "Tree?", ["Oak", "Pine"]))
        claude = "──────\n ☐ Tree\nTree?\n❯ 1. Oak\n  2. Pine\n  3. Type something.\n──────\nEnter to select · Esc to cancel"
        self.assertEqual(claude_panel(claude), ("Tree?", ["Oak", "Pine"], False))
        panel = Mock(screen=AsyncMock(return_value=code), key=AsyncMock())
        q = dict(tool=ASYNC, question="Tree?", options=["Oak", "Pine"])
        self.assertTrue(asyncio.run(delivery.select(panel, q, "2")))
        panel.key.assert_awaited_once_with("2")
        panel.key.reset_mock()
        self.assertFalse(asyncio.run(delivery.select(panel, dict(q, question="Wrong?"), "1")))
        panel.key.assert_not_awaited()
