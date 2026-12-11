import json
import tempfile
import unittest
from pathlib import Path

from sessions import gemini_reader


def line(row):
    return json.dumps(row, ensure_ascii=False) + "\n"


class GeminiTests(unittest.TestCase):
    def test_finished_chat_is_idle_and_skips_hidden_thoughts(self):
        with tempfile.TemporaryDirectory() as directory:
            chats = Path(directory) / "work" / "chats"
            chats.mkdir(parents=True)
            path = chats / "session-sample-sesample.jsonl"
            path.write_text("".join([
                line({"sessionId": "sesample", "projectHash": "work"}),
                line({"id": "u1", "type": "user", "content": [{"text": "请看这一段"}]}),
                line({"id": "g1", "type": "gemini", "model": "sample-model",
                      "content": [{"text": "内部思考", "thought": True}, {"text": "看过了"}],
                      "tokens": {"total": 3}}),
            ]), encoding="utf-8")
            self.assertEqual(gemini_reader.log_file("sesample", directory), path)
            self.assertEqual([item["text"] for item in gemini_reader.messages_of(path)], ["请看这一段", "看过了"])
            self.assertEqual(gemini_reader.activity_for("sesample", path)["status"], "idle")
            self.assertEqual(gemini_reader.settings_of(path)["model"], "sample-model")

    def test_an_open_reply_is_busy_and_an_approval_is_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session-sample-sesample.jsonl"
            path.write_text(line({"id": "u1", "type": "user", "content": "接着做"}), encoding="utf-8")
            self.assertEqual(gemini_reader.activity_for("sesample", path)["status"], "busy")
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line({"id": "g1", "type": "gemini", "content": [{"text": "要改这个文件吗"}],
                                   "toolCalls": [{"id": "call-sample", "name": "edit", "status": "awaiting_approval"}]}))
            self.assertEqual(gemini_reader.activity_for("sesample", path)["status"], "waiting")
            msgs = gemini_reader.messages_of(path)
            msgs[0]["text"] = "mutated"
            self.assertEqual(gemini_reader.messages_of(path)[0]["text"], "接着做")
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line({"id": "g2", "type": "gemini", "content": [{"text": "已改完"}],
                                   "tokens": {"input": 120, "cached": 30, "total": 180},
                                   "toolCalls": [{"id": "call-sample", "name": "edit", "status": "completed"}]}))
            self.assertEqual(gemini_reader.activity_for("sesample", path)["status"], "idle")
            self.assertEqual(gemini_reader.pending_questions_of(path), [])
            self.assertEqual(gemini_reader.context_of(path), {"used": 150, "window": None})

    def test_n03_tool_calls_streaming_revision_and_queue_settlement(self):
        import time
        from datetime import datetime, timezone
        t0 = datetime.fromtimestamp(1_000_000_000, timezone.utc).isoformat()
        t1 = datetime.fromtimestamp(1_000_000_001, timezone.utc).isoformat()
        import fleet_recall
        from sessions import member_transcript as members
        from sessions.transcript import read_page

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "session-sample-sesample.jsonl"
            path.write_text("".join([
                line({"sessionId": "sesample", "projectHash": "work"}),
                line({"id": "u1", "type": "user", "timestamp": t0, "content": "先检查配置"}),
                line({"id": "g1", "type": "gemini", "timestamp": t1,
                      "content": [{"text": "正在查看…"}],
                      "toolCalls": [{"id": "c1", "name": "read_file", "args": {"file_path": "cfg.toml"},
                                     "status": "executing"}]}),
            ]), encoding="utf-8")

            p1 = read_page("gemini", path)
            self.assertEqual([m["role"] for m in p1["messages"]], ["user", "assistant", "tool"])
            self.assertEqual(p1["messages"][2]["tool"]["status"], "pending")
            self.assertIn("~", p1["after"])

            # Simulate in-place update of streaming Gemini turn (text extended + tool completed)
            path.write_text("".join([
                line({"sessionId": "sesample", "projectHash": "work"}),
                line({"id": "u1", "type": "user", "timestamp": t0, "content": "先检查配置"}),
                line({"id": "g1", "type": "gemini", "timestamp": t1,
                      "content": [{"text": "正在查看…已确认无误"}],
                      "tokens": {"input": 50, "total": 60},
                      "toolCalls": [{"id": "c1", "name": "read_file", "args": {"file_path": "cfg.toml"},
                                     "status": "completed", "resultDisplay": "mode = fast"}]}),
            ]), encoding="utf-8")

            p2 = read_page("gemini", path, after=p1["after"])
            self.assertEqual(len(p2["messages"]), 2)
            self.assertTrue(all(m.get("revised") for m in p2["messages"]))
            self.assertEqual(p2["messages"][0]["text"], "正在查看…已确认无误")
            self.assertEqual(p2["messages"][1]["tool"]["status"], "ok")
            self.assertEqual(p2["messages"][1]["tool"]["preview"], "mode = fast")

            # Verify .send-queue settlement for gemini member once queued message appears in log
            table_file = root / "fleet-table.json"
            table_file.write_text(json.dumps({
                "gem-crew": {"name": "双子舰员", "vendor": "gemini", "backend": "tmux",
                             "session": "gem-pane", "agent_session": "sesample"}
            }, ensure_ascii=False), encoding="utf-8")
            qdir = root / ".send-queue"
            qdir.mkdir()
            sent_ns = int(time.time_ns())
            (qdir / "req-gem-1.json").write_text(json.dumps({
                "id": "req-gem-1", "backend": "tmux", "target": "gem-pane",
                "recipientKey": "gem-crew", "cli": "gemini", "status": "queued",
                "text": "继续推进下一项", "at": sent_ns,
            }, ensure_ascii=False), encoding="utf-8")

            with path.open("a", encoding="utf-8") as handle:
                handle.write(line({
                    "id": "u2", "type": "user",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "content": "继续推进下一项",
                }))

            mt = members.MemberTranscript(
                {"root": str(root), "fleet_table": str(table_file)},
                probe=lambda _row, _key, *_a, **_kw: ("gemini", path, "sesample"),
            )
            res = mt.page("member=gem-crew")
            self.assertEqual(res["pending"], [])
            settled = json.loads((qdir / "req-gem-1.json").read_text(encoding="utf-8"))
            self.assertEqual(settled["status"], "delivered")

    def test_n03_timeless_old_message_repeat_settle_and_zcode_shared_db(self):
        import os
        import sqlite3
        import time
        from unittest.mock import patch
        import fleet_recall
        from sessions import member_transcript as members, zcode_reader

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            row = {"backend": "tmux", "session": "seat-a", "vendor": "cursor", "cwd": str(home)}
            # 1) Timeless older Cursor user line does not settle a newer queued send when unrelated reply appends
            cursor_log = home / "cursor.jsonl"
            cursor_log.write_text(
                json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "旧同文消息"}]}}) + "\n",
                encoding="utf-8",
            )
            os.utime(cursor_log, (time.time() - 86_400,) * 2)
            fleet_recall.save(home, {
                "id": "q-timeless-old", "at": time.time_ns() - 2_000_000_000, "status": "queued",
                "backend": "tmux", "target": "seat-a", "recipientKey": "seat-a",
                "cli": "cursor-agent", "text": "旧同文消息", "socket": "", "source": "client",
            })
            with cursor_log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"role": "assistant", "message": {"content": "新助手回复"}}) + "\n")
            members.MemberTranscript({"root": str(home)}).settle_other_taken(
                "seat-a", row, cursor_log, "cursor-agent", statuses={"seat-a": {"status": "busy"}}
            )
            self.assertEqual(fleet_recall.load(home, "q-timeless-old")["status"], "queued")

            # Timeless user line appended after pre-enqueue logMark DOES settle once
            st = cursor_log.stat()
            fleet_recall.save(home, {
                "id": "q-timeless-marked", "at": time.time_ns() - 1_000_000_000, "status": "queued",
                "backend": "tmux", "target": "seat-a", "recipientKey": "seat-a",
                "cli": "cursor-agent", "text": "带书签无时间新句", "socket": "", "source": "client",
                "logMark": {"path": str(cursor_log.resolve()), "dev": st.st_dev, "ino": st.st_ino, "offset": st.st_size},
            })
            with cursor_log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"role": "user", "message": {"content": "带书签无时间新句"}}) + "\n")
            members.MemberTranscript({"root": str(home)}).settle_other_taken(
                "seat-a", row, cursor_log, "cursor-agent", statuses={"seat-a": {"status": "busy"}}
            )
            self.assertEqual(fleet_recall.load(home, "q-timeless-marked")["status"], "delivered")

            # 2) One user event settles only one identical receipt across fresh MemberTranscript instances
            rep_log = home / "repeat.jsonl"
            for i in range(2):
                fleet_recall.save(home, {
                    "id": f"q-rep-{i}", "at": time.time_ns() - (4 - i) * 1_000_000_000, "status": "queued",
                    "backend": "tmux", "target": "seat-rep", "recipientKey": "seat-rep",
                    "cli": "cursor-agent", "text": "重复同一句", "socket": "", "source": "client",
                })
            rep_log.write_text(
                json.dumps({"role": "user", "timestamp": time.time(), "message": {"content": "重复同一句"}}) + "\n",
                encoding="utf-8",
            )
            for _ in range(2):
                members.MemberTranscript({"root": str(home)}).settle_other_taken(
                    "seat-rep", {"backend": "tmux", "session": "seat-rep", "vendor": "cursor"},
                    rep_log, "cursor-agent", statuses={"seat-rep": {"status": "busy"}}
                )
            self.assertEqual(
                [fleet_recall.load(home, f"q-rep-{i}")["status"] for i in range(2)],
                ["delivered", "queued"],
            )

            # 3) ZCode shared SQLite DB settles current session even when history_ids lists an older session
            zdb = home / "zcode.db"
            now_ms = int(time.time() * 1000)
            with sqlite3.connect(zdb) as conn:
                conn.executescript(
                    "create table session(id text primary key, directory text);"
                    "create table message(id text primary key, session_id text, sequence int, data text);"
                    "create table part(id text primary key, message_id text, session_id text, sequence int, data text);"
                )
                for sid in ("old", "current"):
                    conn.execute("insert into session values(?, ?)", (sid, str(home)))
                    conn.execute(
                        "insert into message values(?, ?, 1, ?)",
                        ("m-" + sid, sid, json.dumps({"role": "user", "semantics": {"origin": "real_user"}, "time": {"created": now_ms}})),
                    )
                    conn.execute(
                        "insert into part values(?, ?, ?, 1, ?)",
                        ("p-" + sid, "m-" + sid, sid, json.dumps({"type": "text", "text": "zcode-" + sid})),
                    )
            hist = home / ".tmux-sessions" / "seat-a.json"
            hist.parent.mkdir(exist_ok=True)
            hist.write_text(json.dumps(["old"]), encoding="utf-8")
            fleet_recall.save(home, {
                "id": "q-zcode", "at": time.time_ns() - 2_000_000_000, "status": "queued",
                "backend": "tmux", "target": "seat-a", "recipientKey": "seat-a",
                "cli": "zcode", "text": "zcode-current", "socket": "", "source": "client",
            })
            with patch.object(zcode_reader, "database_path", return_value=zdb):
                members.MemberTranscript({"root": str(home)}).settle_other_taken(
                    "seat-a", dict(row, vendor="zcode"), zdb, "zcode", "current",
                    statuses={"seat-a": {"status": "busy"}},
                )
            self.assertEqual(fleet_recall.load(home, "q-zcode")["status"], "delivered")

    def test_text_arriving_after_tool_keeps_the_tool_message_id(self):
        from datetime import datetime, timezone
        from sessions.transcript import read_page
        t0 = datetime.fromtimestamp(1_700_000_020, timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session-sample-stable.jsonl"
            path.write_text("".join([
                line({"id": "u1", "type": "user", "timestamp": t0, "content": "查状态"}),
                line({"id": "g1", "type": "gemini", "timestamp": t0,
                      "thoughts": [{"subject": "分析", "description": "先看文件内容"}],
                      "toolCalls": [{"id": "tc-1", "name": "read_file", "args": {"file_path": "a.py"}, "status": "executing"}]}),
            ]), encoding="utf-8")
            p1 = read_page("gemini", path)
            tool_msg_1 = next(m for m in p1["messages"] if m["type"] == "tool")
            self.assertNotIn("thinking", {m["type"] for m in p1["messages"]})

            path.write_text("".join([
                line({"id": "u1", "type": "user", "timestamp": t0, "content": "查状态"}),
                line({"id": "g1", "type": "gemini", "timestamp": t0,
                      "thoughts": [{"subject": "分析", "description": "先看文件内容"}],
                      "content": [{"text": "内部思考", "thought": True}, {"text": "看完了"}],
                      "tokens": {"input": 20, "total": 30},
                      "toolCalls": [{"id": "tc-1", "name": "read_file", "args": {"file_path": "a.py"},
                                     "status": "completed", "resultDisplay": "ok"}]}),
            ]), encoding="utf-8")
            p2 = read_page("gemini", path, after=p1["after"])
            by_type = {m["type"]: m for m in p2["messages"]}
            self.assertEqual(set(by_type), {"text", "tool"})
            self.assertEqual(by_type["tool"]["id"], tool_msg_1["id"])
            self.assertTrue(by_type["tool"].get("revised"))
            self.assertEqual(by_type["tool"]["tool"]["status"], "ok")
            self.assertEqual(by_type["tool"]["tool"]["preview"], "ok")
            self.assertNotEqual(by_type["text"]["id"], tool_msg_1["id"])
            self.assertEqual(by_type["text"]["text"], "看完了")
            self.assertFalse(by_type["text"].get("revised"))
            p3 = read_page("gemini", path, after=p2["after"])
            self.assertEqual(p3["messages"], [])


if __name__ == "__main__":
    unittest.main()
