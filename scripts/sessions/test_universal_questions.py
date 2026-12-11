# -*- coding: utf-8 -*-
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from sessions import agy_reader, gemini_reader, opencode_reader, transcript
from sessions.terminal_questions import MemberQuestions
from sessions.test_agy import conversation, proto_bytes, proto_varint


class UniversalQuestionsAndContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_agy_ask_question_and_waiting_approval_surface_in_unified_questions(self):
        db = self.root / "agy-sec.db"
        ask_payload = proto_bytes(141, proto_bytes(1, "是否继续合并当前分支？"))
        approval_payload = proto_bytes(5, proto_bytes(4, proto_bytes(2, "run_command")))
        conversation(db, [
            (0, agy_reader.ASK_QUESTION, agy_reader.WAITING, ask_payload),
            (1, agy_reader.TOOL_RESULT, agy_reader.WAITING, approval_payload),
            (2, agy_reader.ASK_QUESTION, 3, proto_bytes(141, proto_bytes(1, "已答完的问题"))),
        ])
        mq = MemberQuestions()
        rows, replies = mq.read("sec", "书记", "agy", db)
        self.assertEqual(replies, {})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["question"], "是否继续合并当前分支？")
        self.assertEqual(rows[0]["asker_key"], "sec")
        self.assertEqual(rows[0]["who"], "书记")
        self.assertTrue(rows[0]["qid"].startswith("terminal-"))
        self.assertTrue(rows[0]["terminal_only"])
        self.assertIn("run_command", rows[1]["question"])

    def test_opencode_pending_question_surfaces_with_options(self):
        db = self.root / "opencode.db"
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT, time_busy INTEGER, time_idle INTEGER, idle_outcome TEXT, time_updated INTEGER, model TEXT)")
            conn.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, time_created INTEGER, data TEXT)")
            payload = {
                "content": [{
                    "type": "tool",
                    "id": "call-oc-1",
                    "name": "question",
                    "state": {
                        "status": "running",
                        "input": {
                            "questions": [{
                                "question": "选择发布渠道？",
                                "options": [{"label": "局域网"}, {"label": "本地"}],
                            }]
                        },
                    },
                }]
            }
            conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?)",
                         ("m1", "sess-oc", "assistant", 1700000000, json.dumps(payload, ensure_ascii=False)))
        mq = MemberQuestions()
        rows, _ = mq.read("oc", "舰员丙", "opencode", db, session="sess-oc")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["question"], "选择发布渠道？")
        self.assertEqual(rows[0]["options"], ["局域网", "本地"])
        self.assertEqual(rows[0]["asker_key"], "oc")

    def test_gemini_waiting_approval_and_exact_context_usage(self):
        log = self.root / "session-gem.jsonl"
        entries = [
            {"sessionId": "gem-1"},
            {
                "id": "u1", "type": "user", "timestamp": None,
                "content": "检查构建",
            },
            {
                "id": "g1", "type": "gemini", "timestamp": None,
                "model": "gemini-3.1-pro",
                "tokens": {"input": 4200, "cached": 1800, "output": 500},
                "toolCalls": [
                    {"id": "tc1", "name": "run_shell_command", "status": "awaiting_approval"},
                    {"id": "tc2", "name": "read_file", "status": "completed"},
                ],
            },
        ]
        log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
        self.assertEqual(transcript.context("gemini", log), {"used": 6000, "window": None})
        mq = MemberQuestions()
        rows, _ = mq.read("gem", "舰员丁", "gemini", log)
        self.assertEqual(len(rows), 1)
        self.assertIn("run_shell_command", rows[0]["question"])
        self.assertEqual(rows[0]["asker_key"], "gem")


if __name__ == "__main__":
    unittest.main()
