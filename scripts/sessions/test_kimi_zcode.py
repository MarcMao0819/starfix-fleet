import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from sessions import kimi_reader, screen_guess, zcode_reader


class KimiTests(unittest.TestCase):
    def test_page_keeps_the_person_and_the_model_and_skips_injected_text(self):
        with tempfile.TemporaryDirectory() as directory:
            wire = Path(directory) / "wire.jsonl"
            rows = [
                {"type": "turn.prompt", "input": [{"type": "text", "text": "请看这一段"}], "origin": {"kind": "user"}},
                {"type": "context.append_message", "role": "user", "content": "内部提醒", "origin": {"kind": "injection"}},
                {"type": "context.append_loop_event", "event": {"type": "content.part",
                 "part": {"type": "think", "text": "内部思考"}}},
                {"type": "context.append_loop_event", "event": {"type": "content.part",
                 "part": {"type": "text", "text": "看过了"}}},
                {"type": "TurnEnd"},
            ]
            wire.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            messages = kimi_reader.messages_of(wire)
            self.assertEqual([item["text"] for item in messages], ["请看这一段", "看过了"])
            self.assertEqual(kimi_reader.activity_for("session-sample", wire, directory)["status"], "idle")

    def test_an_open_turn_is_busy_and_a_question_is_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            wire = Path(directory) / "wire.jsonl"
            wire.write_text(json.dumps({"type": "TurnBegin", "user_input": "接着做"}) + "\n", encoding="utf-8")
            self.assertEqual(kimi_reader.activity_for("session-sample", wire, directory)["status"], "busy")
            with wire.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": "QuestionRequest", "payload": {"questions": []}}) + "\n")
            self.assertEqual(kimi_reader.activity_for("session-sample", wire, directory)["status"], "waiting")


class ZCodeTests(unittest.TestCase):
    def build(self, finished=True, waiting=False, model_key="modelId"):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Path(self.directory.name) / "db.sqlite"
        connection = sqlite3.connect(self.db)
        connection.executescript("""
            CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT);
            CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, sequence INTEGER, data TEXT);
            CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, sequence INTEGER, data TEXT);
        """)
        completed = {"created": 1, "completed": 2} if finished else {"created": 1}
        connection.execute("INSERT INTO session VALUES ('sess-sample', 'work')")
        connection.execute("INSERT INTO message VALUES ('m-user', 'sess-sample', 1, ?)",
                           (json.dumps({"role": "user", "semantics": {"origin": "real_user"}}),))
        connection.execute("INSERT INTO part VALUES ('p-user', 'm-user', 'sess-sample', 1, ?)",
                           (json.dumps({"type": "text", "text": "请看这一段"}),))
        connection.execute("INSERT INTO message VALUES ('m-model', 'sess-sample', 2, ?)",
                           (json.dumps({"role": "assistant", "time": completed, model_key: "sample-model"}),))
        connection.execute("INSERT INTO part VALUES ('p-model', 'm-model', 'sess-sample', 1, ?)",
                           (json.dumps({"type": "text", "text": "看过了"}),))
        if waiting:
            connection.execute("INSERT INTO part VALUES ('p-ask', 'm-model', 'sess-sample', 2, ?)",
                               (json.dumps({"type": "tool", "tool": "question", "callID": "call-sample",
                                            "state": {"status": "running"}}),))
        connection.commit()
        connection.close()

    def tearDown(self):
        if getattr(self, "directory", None):
            self.directory.cleanup()

    def test_finished_session_is_idle_and_the_page_shows_both_sides(self):
        self.build()
        self.assertEqual(zcode_reader.activity_for("sess-sample", self.db)["status"], "idle")
        texts = [item["text"] for item in zcode_reader.messages_of(self.db, "sess-sample")]
        self.assertEqual(texts, ["请看这一段", "看过了"])
        self.assertEqual(zcode_reader.settings_of(self.db, "sess-sample")["model"], "sample-model")

    def test_model_field_uses_the_stored_spelling(self):
        self.build(model_key="modelID")
        self.assertEqual(zcode_reader.settings_of(self.db, "sess-sample")["model"], "sample-model")

    def test_unfinished_reply_is_busy_and_a_question_is_waiting(self):
        self.build(finished=False, waiting=True)
        self.assertEqual(zcode_reader.activity_for("sess-sample", self.db)["status"], "waiting")
        items = zcode_reader.messages_of(self.db, "sess-sample")
        self.assertEqual([m["role"] for m in items], ["user", "assistant", "tool"])
        items[2]["tool"]["name"] = "tampered"
        self.assertEqual(zcode_reader.messages_of(self.db, "sess-sample")[2]["tool"]["name"], "question")

    def test_uncheckpointed_wal_turns_and_session_import_are_visible_live(self):
        from datetime import datetime, timezone
        import fleet_session_sources as sources

        self.directory = tempfile.TemporaryDirectory()
        db = Path(self.directory.name) / "db.sqlite"
        writer = sqlite3.connect(db)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.executescript("""
                CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT);
                CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, sequence INTEGER, data TEXT);
                CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, sequence INTEGER, data TEXT);
            """)
            writer.execute("INSERT INTO session VALUES ('sess-wal', '/tmp/work')")
            writer.execute("INSERT INTO message VALUES ('m1', 'sess-wal', 1, ?)",
                           (json.dumps({"role": "user", "semantics": {"origin": "real_user"}}),))
            writer.execute("INSERT INTO part VALUES ('p1', 'm1', 'sess-wal', 1, ?)",
                           (json.dumps({"type": "text", "text": "WAL 首轮提问"}),))
            writer.execute("INSERT INTO message VALUES ('m2', 'sess-wal', 2, ?)",
                           (json.dumps({"role": "assistant", "time": {"created": 10}, "modelID": "wal-model"}),))
            writer.execute("INSERT INTO part VALUES ('p2', 'm2', 'sess-wal', 1, ?)",
                           (json.dumps({"type": "text", "text": "正在流式写入"}),))
            writer.commit()

            self.assertTrue(zcode_reader.has_session(db, "sess-wal"))
            self.assertEqual(zcode_reader.activity_for("sess-wal", db), {"status": "busy"})
            self.assertEqual([m["text"] for m in zcode_reader.messages_of(db, "sess-wal")],
                             ["WAL 首轮提问", "正在流式写入"])
            self.assertEqual(zcode_reader.settings_of(db, "sess-wal")["model"], "wal-model")

            # Follow-up WAL commit in the same open writer transitions busy -> idle immediately.
            writer.execute("UPDATE message SET data = ? WHERE id = 'm2'",
                           (json.dumps({"role": "assistant", "time": {"created": 10, "completed": 12},
                                        "modelID": "wal-model"}),))
            writer.commit()
            self.assertEqual(zcode_reader.activity_for("sess-wal", db), {"status": "idle"})
        finally:
            writer.close()

        oc_db = Path(self.directory.name) / "opencode.db"
        oc_writer = sqlite3.connect(oc_db)
        try:
            oc_writer.execute("PRAGMA journal_mode=WAL")
            oc_writer.execute("PRAGMA wal_autocheckpoint=0")
            oc_writer.executescript("""
                CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, time_updated INTEGER, parent_id TEXT);
                CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
                CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, time_created INTEGER, data TEXT);
            """)
            oc_writer.execute("INSERT INTO session VALUES ('ses-wal', '/tmp/oc', 1700000000000, NULL)")
            oc_writer.execute("INSERT INTO message VALUES ('msg-1', 'ses-wal', 1, ?)",
                              (json.dumps({"role": "user"}),))
            oc_writer.execute("INSERT INTO part VALUES ('prt-1', 'msg-1', 1, ?)",
                              (json.dumps({"type": "text", "text": "未刷盘会话导入"}),))
            oc_writer.commit()
            rows = list(sources.opencode_rows(oc_db, None, None, lambda items: items[0]["text"] if items else ""))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["session"], "ses-wal")
            self.assertEqual(rows[0]["title"], "未刷盘会话导入")
        finally:
            oc_writer.close()

        agy_db = Path(self.directory.name) / "conversation_summaries.db"
        agy_writer = sqlite3.connect(agy_db)
        try:
            agy_writer.execute("PRAGMA journal_mode=WAL")
            agy_writer.execute("PRAGMA wal_autocheckpoint=0")
            agy_writer.executescript("""
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT, workspace_uris TEXT, last_modified_time TEXT, parent_conversation_id TEXT
                );
                CREATE TABLE conversations_fts (
                    conversation_id TEXT, chunk_index TEXT, user_body TEXT, user_step_byte_offsets TEXT
                );
            """)
            stamp = datetime.fromtimestamp(1700000000, tz=timezone.utc).isoformat()
            agy_writer.execute("INSERT INTO conversation_summaries VALUES ('agy-wal', '[\"file:///tmp/agy\"]', ?, NULL)",
                               (stamp,))
            agy_writer.execute("INSERT INTO conversations_fts VALUES ('agy-wal', '0', '未刷盘 agy 摘要', '[0]')")
            agy_writer.commit()
            agy_found = list(sources.agy_rows(agy_db, None, None, lambda text: text.strip()))
            self.assertEqual(len(agy_found), 1)
            self.assertEqual(agy_found[0]["session"], "agy-wal")
            self.assertEqual(agy_found[0]["title"], "未刷盘 agy 摘要")
        finally:
            agy_writer.close()

    def test_n13_kimi_coalesces_streamed_chunks_and_tracks_tools_and_zcode_revises_parts(self):
        from sessions.transcript import read_page

        with tempfile.TemporaryDirectory() as directory:
            wire = Path(directory) / "wire.jsonl"
            rows = [
                {"type": "turn.prompt", "input": [{"type": "text", "text": "开始检查"}], "origin": {"kind": "user"}},
                {"type": "context.append_loop_event", "event": {"type": "content.part", "part": {"type": "text", "text": "正在"}}},
                {"type": "context.append_loop_event", "event": {"type": "content.part", "part": {"type": "text", "text": "读取配置"}}},
                {"type": "ToolCall", "payload": {"id": "tc-1", "function": {"name": "read_file"}}},
                {"type": "ToolResult", "payload": {"tool_call_id": "tc-1", "return_value": {"output": "ok = true"}}},
                {"type": "context.append_loop_event", "event": {"type": "content.part", "part": {"type": "text", "text": "已完成"}}},
                {"type": "TurnEnd"},
            ]
            wire.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            msgs = kimi_reader.messages_of(wire)
            self.assertEqual([(m["role"], m["text"]) for m in msgs], [
                ("user", "开始检查"),
                ("assistant", "正在读取配置"),
                ("tool", "read_file"),
                ("assistant", "已完成"),
            ])
            self.assertEqual(msgs[2]["tool"]["status"], "ok")
            self.assertEqual(msgs[2]["tool"]["preview"], "ok = true")

        self.build(finished=False, waiting=True)
        p1 = read_page("zcode", self.db, session="sess-sample")
        self.assertEqual(p1["messages"][2]["tool"]["status"], "pending")

        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE part SET data = ? WHERE id = 'p-ask'",
                     (json.dumps({"type": "tool", "tool": "question", "callID": "call-sample",
                                  "state": {"status": "completed", "output": "已选方案 A"}}),))
        conn.execute("INSERT INTO part VALUES ('p-final', 'm-model', 'sess-sample', 3, ?)",
                     (json.dumps({"type": "text", "text": "按方案 A 继续"}),))
        conn.commit()
        conn.close()

        p2 = read_page("zcode", self.db, session="sess-sample", after=p1["after"])
        self.assertEqual(len(p2["messages"]), 2)
        self.assertTrue(p2["messages"][0].get("revised"))
        self.assertEqual(p2["messages"][0]["tool"]["status"], "ok")
        self.assertEqual(p2["messages"][0]["tool"]["preview"], "已选方案 A")
        self.assertEqual(p2["messages"][1]["text"], "按方案 A 继续")


class ScreenGuessTests(unittest.TestCase):
    def test_a_cancel_hint_is_busy_and_a_prompt_is_idle(self):
        self.assertEqual(screen_guess.guess("正在写\nesc to cancel"), "busy")
        self.assertEqual(screen_guess.guess("做完了\n❯ "), "idle")
        self.assertIsNone(screen_guess.guess(""))


if __name__ == "__main__":
    unittest.main()
