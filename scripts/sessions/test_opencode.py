import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sessions import member_transcript, opencode_reader
from sessions import member_activity as activity
from sessions.agents import AGENTS, SEND_NOTE
from sessions.transcript import read_page, session_settings


SID = "sample-session"
OTHER = "other-session"


def build(path, busy, idle, outcome=None, question=None, extra=None):
    path = Path(path)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE session_v2 (id text, directory text, model text, time_busy integer, "
        "time_idle integer, idle_outcome text, time_updated integer)")
    connection.execute(
        "CREATE TABLE session_message (id text, session_id text, type text, time_created integer, data text)")
    model = json.dumps({"id": "sample-model", "providerID": "sample", "variant": "high"})
    connection.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?)",
                       (SID, "work", model, busy, idle, outcome, busy or idle or 0))
    if extra:
        connection.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?)",
                           (OTHER, "work", model, None, 1, "succeeded", 1))
    user = json.dumps({"text": "请看这一段"})
    content = [{"type": "text", "text": "看过了"}]
    if question:
        content.append({"type": "tool", "name": "question", "id": "ask-1",
                        "state": {"status": question, "input": {}}})
    connection.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                       ("user-1", SID, "user", 1000, user))
    connection.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                       ("note-1", SID, "system", 1500, json.dumps({"text": "内部提醒"})))
    connection.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                       ("reply-1", SID, "assistant", 2000, json.dumps({"content": content})))
    connection.commit()
    connection.close()


def build_standard_v1_db(path, work_dir):
    path = Path(path)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE session (id text primary key, directory text, parent_id text, "
        "time_created integer, time_updated integer)")
    conn.execute(
        "CREATE TABLE message (id text primary key, session_id text, time_created integer, data text)")
    conn.execute(
        "CREATE TABLE part (id text primary key, message_id text, session_id text, "
        "time_created integer, data text)")
    conn.execute("INSERT INTO session VALUES (?,?,?,?,?)",
                 ("ses_main", str(work_dir), None, 1_763_000_000_000, 1_763_000_050_000))
    conn.execute("INSERT INTO session VALUES (?,?,?,?,?)",
                 ("ses_child", str(work_dir), "ses_main", 1_763_000_010_000, 1_763_000_060_000))

    # User message with injected system reminder + synthetic attachment part + 0 column clock
    conn.execute("INSERT INTO message VALUES (?,?,?,?)", (
        "msg_u1", "ses_main", 0,
        json.dumps({"role": "user", "time": {"created": 1_763_000_005_000}}),
    ))
    conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
        "part_u1_syn", "msg_u1", "ses_main", 1,
        json.dumps({"type": "text", "synthetic": True, "text": "Read the following file: /tmp/secret"}),
    ))
    conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
        "part_u1_txt", "msg_u1", "ses_main", 2,
        json.dumps({"type": "text", "text": "<system-reminder>内部注入</system-reminder>帮我查一下目录"}),
    ))

    # Compaction summary message that must stay hidden
    conn.execute("INSERT INTO message VALUES (?,?,?,?)", (
        "msg_sum", "ses_main", 1_763_000_010_000,
        json.dumps({"role": "assistant", "summary": True, "mode": "compaction"}),
    ))
    conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
        "part_sum", "msg_sum", "ses_main", 3,
        json.dumps({"type": "text", "text": "会话压缩摘要不应显示"}),
    ))

    # Assistant message with reasoning + completed bash tool (`tool`/`callID`) + text + tokens
    conn.execute("INSERT INTO message VALUES (?,?,?,?)", (
        "msg_a1", "ses_main", 1_763_000_020_000,
        json.dumps({
            "role": "assistant",
            "modelID": "claude-sonnet-4-5",
            "variant": "high",
            "finish": "stop",
            "time": {"created": 1_763_000_020_000, "completed": 1_763_000_025_000},
            "tokens": {"input": 1200, "output": 80, "reasoning": 20, "cache": {"read": 300, "write": 0}},
            "model": {"id": "claude-sonnet-4-5", "limit": {"context": 200_000}},
        }),
    ))
    conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
        "part_a1_think", "msg_a1", "ses_main", 10,
        json.dumps({"type": "reasoning", "text": "先列出工作区文件"}),
    ))
    conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
        "part_a1_tool", "msg_a1", "ses_main", 11,
        json.dumps({
            "type": "tool",
            "tool": "bash",
            "callID": "call_ls_1",
            "state": {
                "status": "completed",
                "input": {"command": "ls -la"},
                "output": "README.md\nsrc/\n",
            },
        }),
    ))
    conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
        "part_a1_txt", "msg_a1", "ses_main", 12,
        json.dumps({"type": "text", "text": "目录里有 README.md 和 src/。"}),
    ))
    conn.commit()
    conn.close()


class OpenCodeReadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.db = self.root / "opencode.db"
        build(self.db, busy=50, idle=40)
        self.names = {path.name for path in self.root.iterdir()}

    def test_page_reads_user_and_model_and_keeps_the_original(self):
        page = read_page("opencode", self.db, session=SID, limit=10)
        texts = [(item["role"], item["text"]) for item in page["messages"] if item["type"] == "text"]
        self.assertEqual(texts, [("user", "请看这一段"), ("assistant", "看过了")])
        self.assertEqual(session_settings("opencode", self.db, session=SID),
                         {"model": "sample-model", "effort": "high"})
        self.assertEqual({path.name for path in self.root.iterdir()}, self.names)

    def test_busy_idle_and_waiting(self):
        self.assertEqual(opencode_reader.activity_for(SID, self.db)["status"], "busy")
        build(self.db, busy=40, idle=50, outcome="succeeded")
        self.assertEqual(opencode_reader.activity_for(SID, self.db)["status"], "idle")
        build(self.db, busy=50, idle=40, question="running")
        self.assertEqual(opencode_reader.activity_for(SID, self.db)["status"], "waiting")

    def test_member_uses_the_session_flag_and_does_not_guess_two_sessions(self):
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "opencode",
                                             "opencode run -s " + SID)
        processes = Mock()
        processes.list.return_value = [proc]
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "opencode"}}
        with patch.object(opencode_reader, "database_path", return_value=self.db), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"]["status"], "busy")
        processes.open_files.assert_not_called()
        build(self.db, busy=50, idle=40, extra=True)
        plain = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "opencode", "opencode")
        processes.list.return_value = [plain]
        processes.open_files.return_value = {1: ("work", [])}
        with patch.object(opencode_reader, "database_path", return_value=self.db), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"):
            self.assertEqual(probe.read(table, processes)[0], {})

    def test_known_agents_keep_their_resume_flags(self):
        self.assertEqual(AGENTS["claude"].resume, frozenset({"--resume", "-r"}))
        self.assertEqual(AGENTS["codex"].resume, frozenset({"resume"}))
        self.assertEqual(AGENTS["cursor-agent"].resume, frozenset({"--resume"}))
        self.assertIn("排队", SEND_NOTE)

    def test_standard_v1_schema_filters_synthetic_parts_and_emits_tools_and_reasoning(self):
        work_dir = self.root / "proj"
        work_dir.mkdir()
        v1_db = self.root / "opencode_v1.db"
        build_standard_v1_db(v1_db, work_dir)

        self.assertTrue(opencode_reader.has_session(v1_db, "ses_main"))
        self.assertFalse(opencode_reader.has_session(v1_db, "ses_missing"))
        # Subagent child session (parent_id='ses_main') must not pollute directory root lookup
        self.assertEqual(opencode_reader.sessions_in(v1_db, str(work_dir) + "/"), ["ses_main"])
        self.assertEqual(session_settings("opencode", v1_db, session="ses_main"),
                         {"model": "claude-sonnet-4-5", "effort": "high"})
        self.assertEqual(opencode_reader.context_of(v1_db, "ses_main"),
                         {"used": 1500, "window": 200_000, "model": "claude-sonnet-4-5"})
        self.assertEqual(opencode_reader.activity_for("ses_main", v1_db)["status"], "idle")

        page = read_page("opencode", v1_db, session="ses_main", limit=20)
        summary = [(m["role"], m["type"], m["text"], m.get("tool", {}).get("status"), m.get("tool", {}).get("preview"))
                   for m in page["messages"]]
        self.assertEqual(summary, [
            ("user", "text", "帮我查一下目录", None, None),
            ("assistant", "thinking", "先列出工作区文件", None, None),
            ("tool", "tool_call", "", "pending", ""),
            ("tool", "tool_result", "", "ok", "README.md\nsrc/"),
            ("assistant", "text", "目录里有 README.md 和 src/。", None, None),
        ])
        # Fallback data.time.created prevents bogus 1970-01-01 timestamps when time_created == 0
        self.assertTrue(page["messages"][0]["time"].startswith("2025-"))

        # Add an unfinished question tool call in standard v1 schema
        conn = sqlite3.connect(v1_db)
        conn.execute("INSERT INTO message VALUES (?,?,?,?)", (
            "msg_a2", "ses_main", 1_763_000_030_000,
            json.dumps({"role": "assistant", "time": {"created": 1_763_000_030_000}}),
        ))
        conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
            "part_q1", "msg_a2", "ses_main", 20,
            json.dumps({
                "type": "tool",
                "tool": "question",
                "callID": "call_q_1",
                "state": {
                    "status": "running",
                    "input": {"questions": [{"question": "确认继续？", "options": [{"label": "继续"}, {"label": "取消"}]}]},
                },
            }),
        ))
        conn.commit()
        conn.close()
        self.assertEqual(opencode_reader.activity_for("ses_main", v1_db)["status"], "waiting")
        questions = opencode_reader.pending_questions_of(v1_db, "ses_main")
        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]["call_id"], "call_q_1")
        self.assertEqual(questions[0]["question"], "确认继续？")
        self.assertEqual(questions[0]["options"], ["继续", "取消"])

    def test_streaming_and_out_of_order_tools_advance_cleanly_through_member_transcript(self):
        work_dir = self.root / "stream-proj"
        work_dir.mkdir()
        db = self.root / "stream.db"
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE session (id text primary key, directory text, parent_id text, "
            "time_created integer, time_updated integer)")
        conn.execute(
            "CREATE TABLE message (id text primary key, session_id text, time_created integer, data text)")
        conn.execute(
            "CREATE TABLE part (id text primary key, message_id text, session_id text, "
            "time_created integer, data text)")
        conn.execute("INSERT INTO session VALUES (?,?,?,?,?)",
                     ("ses_stream", str(work_dir), None, 1_763_000_000_000, 1_763_000_001_000))
        conn.execute("INSERT INTO message VALUES (?,?,?,?)",
                     ("m_u", "ses_stream", 1_763_000_001_000, json.dumps({"role": "user"})))
        conn.execute("INSERT INTO part VALUES (?,?,?,?,?)",
                     ("p_u", "m_u", "ses_stream", 1, json.dumps({"type": "text", "text": "开始检查"})))
        # Open assistant step (time.completed omitted) streaming its first 2 chars
        conn.execute("INSERT INTO message VALUES (?,?,?,?)", (
            "m_a", "ses_stream", 1_763_000_002_000,
            json.dumps({"role": "assistant", "time": {"created": 1_763_000_002_000}}),
        ))
        conn.execute("INSERT INTO part VALUES (?,?,?,?,?)",
                     ("p_a1", "m_a", "ses_stream", 2, json.dumps({"type": "text", "text": "正在"})))
        conn.commit()

        fleet_home = self.root / "fleet-home"
        fleet_home.mkdir()
        table = {"oc": {"backend": "tmux", "session": "oc", "vendor": "opencode",
                        "cmd": "opencode", "cwd": str(work_dir), "agent_session": "ses_stream"}}
        (fleet_home / "fleet-table.json").write_text(json.dumps(table), encoding="utf-8")
        mt = member_transcript.MemberTranscript(
            {"root": str(fleet_home)},
            probe=lambda *_a, **_k: ("opencode", db.resolve(), "ses_stream"),
        )

        # Poll 1: initial open step
        p1 = mt.one(table, "oc", None, None, 50)
        self.assertEqual([(m["type"], m["text"]) for m in p1["messages"]],
                         [("text", "开始检查"), ("text", "正在")])
        self.assertTrue(p1["activity"]["working"])
        self.assertIn("~", p1["after"])

        # Poll 2: streamed text grows + two parallel pending tools appear on the SAME assistant step
        conn.execute("UPDATE part SET data = ? WHERE id = 'p_a1'",
                     (json.dumps({"type": "text", "text": "正在并行检查两个文件…"}),))
        conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
            "p_t1", "m_a", "ses_stream", 3,
            json.dumps({"type": "tool", "tool": "read", "callID": "c1",
                        "state": {"status": "running", "input": {"filePath": "a.py"}}}),
        ))
        conn.execute("INSERT INTO part VALUES (?,?,?,?,?)", (
            "p_t2", "m_a", "ses_stream", 4,
            json.dumps({"type": "tool", "tool": "read", "callID": "c2",
                        "state": {"status": "running", "input": {"filePath": "b.py"}}}),
        ))
        conn.commit()
        p2 = mt.one(table, "oc", p1["after"], None, 50)
        self.assertEqual([(m["type"], m["text"], m.get("revised"), m.get("tool", {}).get("call_id"))
                          for m in p2["messages"]], [
            ("text", "正在并行检查两个文件…", True, None),
            ("tool_call", "", None, "c1"),
            ("tool_call", "", None, "c2"),
        ])

        # Poll 3: second tool finishes BEFORE first tool
        conn.execute("UPDATE part SET data = ? WHERE id = 'p_t2'", (
            json.dumps({"type": "tool", "tool": "read", "callID": "c2",
                        "state": {"status": "completed", "input": {"filePath": "b.py"}, "output": "ok-b"}}),
        ))
        conn.commit()
        p3 = mt.one(table, "oc", p2["after"], None, 50)
        self.assertEqual([(m["type"], m.get("tool", {}).get("call_id"), m.get("tool", {}).get("status"))
                          for m in p3["messages"]], [
            ("tool_result", "c2", "ok"),
        ])

        # Poll 4: first tool errors, final text part appended, and assistant step closes
        conn.execute("UPDATE part SET data = ? WHERE id = 'p_t1'", (
            json.dumps({"type": "tool", "tool": "read", "callID": "c1",
                        "state": {"status": "error", "input": {"filePath": "a.py"}, "error": "missing a.py"}}),
        ))
        conn.execute("INSERT INTO part VALUES (?,?,?,?,?)",
                     ("p_a2", "m_a", "ses_stream", 5, json.dumps({"type": "text", "text": "检查完毕。"})))
        conn.execute("UPDATE message SET data = ? WHERE id = 'm_a'", (
            json.dumps({"role": "assistant", "finish": "stop",
                        "time": {"created": 1_763_000_002_000, "completed": 1_763_000_009_000}}),
        ))
        conn.commit()
        p4 = mt.one(table, "oc", p3["after"], None, 50)
        self.assertEqual([(m["type"], m["text"], m.get("tool", {}).get("call_id"), m.get("tool", {}).get("status"))
                          for m in p4["messages"]], [
            ("tool_result", "", "c1", "failed"),
            ("text", "检查完毕。", None, None),
        ])
        self.assertFalse(p4["activity"]["working"])
        self.assertNotIn("~", p4["after"])

        # Poll 5: idle steady-state emits nothing
        p5 = mt.one(table, "oc", p4["after"], None, 50)
        self.assertEqual(p5["messages"], [])
        conn.close()

    def test_shared_database_session_switch_triggers_notice(self):
        build(self.db, busy=None, idle=50, outcome="succeeded", extra=True)
        conn = sqlite3.connect(self.db)
        for idx in range(5):
            conn.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                         (f"other-{idx}", OTHER, "user" if idx % 2 == 0 else "assistant", 3000 + idx,
                          json.dumps({"text": f"新会话第 {idx} 句"} if idx % 2 == 0
                                     else {"content": [{"type": "text", "text": f"回复 {idx}"}]})))
        conn.commit()
        conn.close()

        first = read_page("opencode", self.db, session=SID, limit=20)
        switched = read_page("opencode", self.db, after=first["after"], session=OTHER, limit=20)
        self.assertTrue(switched["switched"])
        self.assertEqual(switched["messages"][0]["type"], "notice")
        self.assertEqual(switched["messages"][0]["text"], "从这里起是新的一段对话")

    def test_unbound_opencode_member_resolves_by_cwd_reads_context_and_settles_queued_send(self):
        import fleet_recall
        work_dir = self.root / "member-cwd"
        work_dir.mkdir()
        v1_db = self.root / "member_oc.db"
        build_standard_v1_db(v1_db, work_dir)

        fleet_home = self.root / "home-cwd"
        fleet_home.mkdir()
        # Member registered via Starfix default ("cmd": "opencode", no --session, no agent_session)
        row = {"backend": "tmux", "session": "oc-crew", "vendor": "opencode",
               "cmd": "opencode", "cwd": str(work_dir)}
        table = {"oc-crew": row}
        (fleet_home / "fleet-table.json").write_text(json.dumps(table), encoding="utf-8")

        # Queue a send before the user message timestamp (1_763_000_005_000 ms)
        queue_dir = fleet_home / ".send-queue"
        queue_dir.mkdir()
        (queue_dir / "q-oc-1.json").write_text(json.dumps({
            "id": "q-oc-1", "backend": "tmux", "target": "oc-crew", "cli": "opencode",
            "socket": "", "recipientKey": "oc-crew",
            "text": "帮我查一下目录", "source": "client",
            "at": 1_763_000_004_500_000_000, "status": "queued",
        }), encoding="utf-8")

        started = time.strftime(activity.catalog.LSTART, time.localtime(1_763_000_000))
        proc = member_transcript.fleet_import.Process(
            42, 1, 42, "ttys009", started, "opencode", "opencode")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.files.return_value = (str(work_dir), [str(v1_db)])

        with patch.object(opencode_reader, "database_path", return_value=v1_db), \
             patch.dict("os.environ", {"FLEET_TMUX_SOCKET": ""}, clear=False):
            mt = member_transcript.MemberTranscript({"root": str(fleet_home)})
            page = mt.one(table, "oc-crew", None, None, 50, processes=processes, tmux={"oc-crew": "ttys009"})
            self.assertEqual(page["context"], {"used": 1500, "window": 200_000, "model": "claude-sonnet-4-5"})
            self.assertEqual(page["settings"]["model"], "claude-sonnet-4-5")
            self.assertEqual(page["pending"], [])
            self.assertEqual(fleet_recall.load(fleet_home, "q-oc-1")["status"], "delivered")

            # After the process exits and cache expires, opencode_cwd_record still resolves history
            mt_closed = member_transcript.MemberTranscript({"root": str(fleet_home)}, probe=lambda *_a, **_k: None)
            closed_page = mt_closed.one(table, "oc-crew", None, None, 50)
            self.assertEqual(closed_page["messages"][0]["text"], "帮我查一下目录")

            # Legacy row storing session ID under "session" keeps 2-tuple pinned_record and resolves session on page
            legacy_row = {"backend": "iterm", "iterm": "00000001", "vendor": "opencode", "session": "ses_main"}
            self.assertEqual(member_transcript.pinned_record(legacy_row),
                             ("opencode", v1_db.resolve()))
            legacy_page = mt_closed.one({"legacy": legacy_row}, "legacy", None, None, 50)
            self.assertEqual(legacy_page["messages"][0]["text"], "帮我查一下目录")

    def test_opencode_db_signature_cache_skips_temp_copy_and_cursor_tail_skips_prefix(self):
        import os
        import shutil
        from sessions import transcript as tx

        # 1. OpenCode DB signature cache skips shutil.copyfile on unchanged DB, refreshes on commit
        first_page = read_page("opencode", self.db, session=SID, limit=10)
        _ = opencode_reader.activity_for(SID, self.db)
        _ = session_settings("opencode", self.db, session=SID)
        with patch.object(shutil, "copyfile", wraps=shutil.copyfile) as copied:
            second_page = read_page("opencode", self.db, session=SID, limit=10)
            act = opencode_reader.activity_for(SID, self.db)
            cfg = session_settings("opencode", self.db, session=SID)
            self.assertEqual(copied.call_count, 0)
        self.assertEqual(first_page, second_page)
        self.assertEqual(act["status"], "busy")
        self.assertEqual(cfg, {"model": "sample-model", "effort": "high"})

        # In-place SQLite UPDATE (same file size) increments SQLite header change counter and invalidates cache
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE session_v2 SET time_busy=10, time_idle=90, idle_outcome='succeeded' WHERE id=?", (SID,))
        conn.commit()
        conn.close()
        self.assertEqual(opencode_reader.activity_for(SID, self.db)["status"], "idle")

        # 2. Cursor finish_cursor_tools scans only from earliest tool_call offset, not byte 0
        cur_log = self.root / "cursor_large.jsonl"
        with cur_log.open("w", encoding="utf-8") as handle:
            for idx in range(1500):
                handle.write(json.dumps({
                    "role": "user",
                    "message": {"role": "user", "content": f"历史填充 {idx} " + "x" * 180},
                }, ensure_ascii=False) + "\n")
            handle.write(json.dumps({
                "role": "assistant",
                "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "t-ok", "name": "read", "input": {"path": "a.py"}},
                ]},
            }, ensure_ascii=False) + "\n")
            handle.write(json.dumps({
                "role": "assistant",
                "message": {"role": "assistant", "content": "读取成功"},
            }, ensure_ascii=False) + "\n")
            handle.write(json.dumps({
                "role": "assistant",
                "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "t-err", "name": "bash", "input": {"command": "false"}},
                ]},
            }, ensure_ascii=False) + "\n")
            handle.write(json.dumps({"type": "turn_ended", "status": "error"}) + "\n")
            handle.write(json.dumps({
                "role": "assistant",
                "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "t-pend", "name": "read", "input": {"path": "b.py"}},
                ]},
            }, ensure_ascii=False) + "\n")

        bytes_read = [0]
        real_open = open

        def counting_open(file, mode="r", *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            if os.path.realpath(file) == os.path.realpath(cur_log) and "b" in mode:
                for attr in ("read", "readline"):
                    orig = getattr(handle, attr)

                    def wrapped(*a, _orig=orig, **kw):
                        chunk = _orig(*a, **kw)
                        if isinstance(chunk, (bytes, bytearray)):
                            bytes_read[0] += len(chunk)
                        return chunk

                    setattr(handle, attr, wrapped)
            return handle

        with patch("builtins.open", side_effect=counting_open):
            page = tx.read_page("cursor-agent", cur_log, limit=6)
        statuses = [
            (m["tool"]["call_id"], m["tool"]["status"])
            for m in page["messages"] if m["type"] == "tool_call"
        ]
        self.assertEqual(statuses, [("t-ok", "ok"), ("t-err", "failed"), ("t-pend", "pending")])
        self.assertLess(bytes_read[0], cur_log.stat().st_size // 2)

        # Incremental after-poll with a newly finished tool reads only the appended tail, not byte 0
        with cur_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "role": "assistant",
                "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "t-inc", "name": "read", "input": {"path": "c.py"}},
                ]},
            }, ensure_ascii=False) + "\n")
            handle.write(json.dumps({
                "role": "assistant",
                "message": {"role": "assistant", "content": "增量完成"},
            }, ensure_ascii=False) + "\n")
        bytes_read[0] = 0
        with patch("builtins.open", side_effect=counting_open):
            inc_page = tx.read_page("cursor-agent", cur_log, after=page["after"], limit=10)
        inc_statuses = [
            (m["tool"]["call_id"], m["tool"]["status"])
            for m in inc_page["messages"] if m["type"] == "tool_call"
        ]
        self.assertEqual(inc_statuses, [("t-inc", "ok")])
        self.assertLess(bytes_read[0], cur_log.stat().st_size // 4)

    def test_opencode_connect_uses_desktop_snapshot_for_large_wal_database(self):
        large_db = self.root / "large_oc.db"
        writer = sqlite3.connect(large_db)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute(
                "CREATE TABLE session_v2 (id text, directory text, model text, time_busy integer, "
                "time_idle integer, idle_outcome text, time_updated integer, pad blob)")
            writer.execute(
                "CREATE TABLE session_message (id text, session_id text, type text, time_created integer, data text)")
            writer.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?)",
                           (SID, "work", json.dumps({"id": "m1"}), 100, 90, None, 100, b"x" * 5_600_000))
            writer.commit()
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.assertGreater(large_db.stat().st_size, 5 * 1024 * 1024)

            writer.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                           ("u-wal", SID, "user", 1000, json.dumps({"text": "大库未checkpoint写入"})))
            writer.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                           ("a-wal", SID, "assistant", 2000,
                            json.dumps({"content": [{"type": "text", "text": "快照可见"}]})))
            writer.commit()

            page = read_page("opencode", large_db, session=SID, limit=10)
            self.assertEqual([(m["role"], m["text"]) for m in page["messages"]],
                             [("user", "大库未checkpoint写入"), ("assistant", "快照可见")])
            with opencode_reader.connect(large_db) as ro_conn:
                db_file = ro_conn.execute("PRAGMA database_list").fetchone()[2]
                self.assertNotEqual(Path(db_file).resolve(), large_db.resolve())
                self.assertEqual(ro_conn.execute("PRAGMA query_only").fetchone()[0], 1)
        finally:
            writer.close()

    def test_two_opencode_windows_in_same_cwd_keep_own_explicit_sessions_and_receipts(self):
        import fleet_recall

        shared_dir = self.root / "shared-cwd"
        shared_dir.mkdir()
        db = self.root / "dual_oc.db"
        now_ms = int(time.time() * 1000)
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE session_v2(id text, directory text, time_created int, time_updated int, model text)")
            conn.execute("CREATE TABLE session_message(id text, session_id text, type text, time_created int, data text)")
            for idx, sid in enumerate(("seat-a-own", "seat-b-own")):
                ts = now_ms - 60_000 * (2 - idx)
                conn.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?)", (sid, str(shared_dir), ts, ts, "{}"))
                conn.execute(
                    "INSERT INTO session_message VALUES (?,?,?,?,?)",
                    (f"m{idx}", sid, "user", now_ms, json.dumps({"text": f"only-{sid}"})),
                )

        started = time.strftime(member_transcript.catalog.LSTART, time.localtime((now_ms - 125_000) / 1000))
        ps = Mock()
        ps.list.return_value = [
            member_transcript.fleet_import.Process(
                100 + idx, 100 + idx, 100 + idx, f"ttys00{idx}", started, "opencode", f"opencode --session {sid}"
            )
            for idx, sid in ((1, "seat-a-own"), (2, "seat-b-own"))
        ]
        members = {
            key: {
                "backend": "tmux", "vendor": "opencode", "session": key,
                "cmd": f"opencode --session {key}-own", "cwd": str(shared_dir), "agent_session": f"{key}-own",
            }
            for key in ("seat-a", "seat-b")
        }
        fleet_home = self.root / "dual-home"
        fleet_home.mkdir()
        fleet_recall.save(fleet_home, {
            "id": "q-seat-a", "at": time.time_ns() - 3_000_000_000, "status": "queued",
            "backend": "tmux", "target": "seat-a", "recipientKey": "seat-a",
            "cli": "opencode", "text": "only-seat-b-own", "socket": "", "source": "client",
        })
        tmux_map = {"seat-a": "ttys001", "seat-b": "ttys002"}
        with patch.object(opencode_reader, "database_path", return_value=db), \
             patch.object(member_transcript.catalog.sources, "opencode_database", return_value=db), \
             patch.dict("os.environ", {"FLEET_TMUX_SOCKET": ""}, clear=False):
            rec_a = member_transcript.active_record(members["seat-a"], "seat-a", processes=ps, tmux=tmux_map)
            rec_b = member_transcript.active_record(members["seat-b"], "seat-b", processes=ps, tmux=tmux_map)
            self.assertEqual(rec_a[-1], "seat-a-own")
            self.assertEqual(rec_b[-1], "seat-b-own")
            reader = member_transcript.MemberTranscript({"root": str(fleet_home)})
            page_a = reader.one(members, "seat-a", None, None, 50, processes=ps, tmux=tmux_map)
            page_b = reader.one(members, "seat-b", None, None, 50, processes=ps, tmux=tmux_map)
            self.assertEqual([m["text"] for m in page_a["messages"]], ["only-seat-a-own"])
            self.assertEqual([m["text"] for m in page_b["messages"]], ["only-seat-b-own"])
            self.assertEqual(fleet_recall.load(fleet_home, "q-seat-a")["status"], "queued")

    def test_transient_snapshot_failure_is_not_cached_across_opencode_queries(self):
        scratch = self.root / "temporarily-absent-tempdir"
        with patch.object(tempfile, "tempdir", str(scratch)):
            self.assertFalse(opencode_reader.has_session(self.db, SID))
            self.assertEqual(opencode_reader.sessions_in(self.db, "work"), [])
            self.assertIsNone(opencode_reader.activity_for(SID, self.db))
            self.assertEqual(opencode_reader.settings_of(self.db, SID), {"model": None, "effort": None})
            scratch.mkdir()
            self.assertTrue(opencode_reader.has_session(self.db, SID))
            self.assertEqual(opencode_reader.sessions_in(self.db, "work"), [SID])
            self.assertEqual(opencode_reader.activity_for(SID, self.db)["status"], "busy")
            self.assertEqual(opencode_reader.settings_of(self.db, SID), {"model": "sample-model", "effort": "high"})


if __name__ == "__main__":
    unittest.main()
