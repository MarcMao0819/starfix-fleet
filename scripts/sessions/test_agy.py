import json
import sqlite3
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from sessions import agy_reader, member_transcript
from sessions import member_activity as activity
from sessions.transcript import context, read_page, session_settings


SID = str(uuid.uuid4())


def recent_stamp():
    moment = datetime.fromtimestamp(time.time() - 3600, timezone.utc).replace(microsecond=0)
    return moment.isoformat()


def varint(value):
    out = bytearray()
    while True:
        piece = value & 0x7F
        value >>= 7
        if value:
            out.append(piece | 0x80)
        else:
            out.append(piece)
            return bytes(out)


def proto_varint(field, value):
    return varint((field << 3) | 0) + varint(value)


def proto_bytes(field, raw):
    if isinstance(raw, str):
        raw = raw.encode()
    return varint((field << 3) | 2) + varint(len(raw)) + raw


def stamp(seconds):
    return proto_bytes(1, proto_varint(1, seconds) + proto_varint(2, 0))


def user_step(text, seconds=1_700_000_000):
    body = proto_bytes(19, proto_bytes(2, text))
    return proto_varint(1, 14) + proto_varint(4, 3) + proto_bytes(5, stamp(seconds)) + body


def assistant_step(text, seconds, calls=(), thinking=None, response_id=None, status=3):
    parts = proto_bytes(1, text) if text else b""
    if thinking:
        parts += proto_bytes(3, thinking)
    if response_id:
        parts += proto_bytes(6, response_id)
    for call_id, name, args in calls:
        call = proto_bytes(1, call_id) + proto_bytes(2, name) + proto_bytes(3, args)
        parts += proto_bytes(7, call)
    body = proto_bytes(20, parts)
    return proto_varint(1, 15) + proto_varint(4, status) + proto_bytes(5, stamp(seconds)) + body


def tool_step(call_id, name, seconds, body="", status=3):
    info = proto_bytes(1, call_id) + proto_bytes(2, name)
    meta = stamp(seconds) + proto_bytes(4, info)
    out = proto_bytes(140, proto_bytes(2, proto_bytes(1, body))) if body else b""
    return proto_varint(1, 132) + proto_varint(4, status) + proto_bytes(5, meta) + out


def usage_blob(response_id, fresh_in, cache_in, total_out=0, thinking_out=0, visible_out=0):
    raw = b""
    if fresh_in:
        raw += proto_varint(2, fresh_in)
    if total_out:
        raw += proto_varint(3, total_out)
    if cache_in:
        raw += proto_varint(5, cache_in)
    if response_id:
        raw += proto_bytes(7, response_id)
    if thinking_out:
        raw += proto_varint(9, thinking_out)
    if visible_out:
        raw += proto_varint(10, visible_out)
    return raw


def reminder(text):
    return proto_varint(1, 101) + proto_varint(4, 3) + proto_bytes(114, proto_bytes(1, text))


def generation(model, display, usage=None):
    inner = proto_bytes(19, model) + proto_bytes(21, display)
    if usage is not None:
        inner += proto_bytes(4, usage)
    return proto_bytes(1, inner)


def conversation(path, steps, meta=None):
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE steps (idx integer primary key, step_type integer NOT NULL DEFAULT 0, "
        "status integer NOT NULL DEFAULT 0, step_payload blob)")
    connection.execute(
        "CREATE TABLE gen_metadata (idx integer primary key, data blob, size integer NOT NULL DEFAULT 0)")
    connection.executemany("INSERT INTO steps VALUES (?,?,?,?)", steps)
    if meta is not None:
        rows = meta if isinstance(meta, list) else [meta]
        connection.executemany(
            "INSERT INTO gen_metadata VALUES (?, ?, 0)",
            [(idx, blob) for idx, blob in enumerate(rows)],
        )
    connection.commit()
    connection.close()


def summaries(path, status, when=None, idle=0, step_count=None):
    if when is None:
        when = recent_stamp()
    connection = sqlite3.connect(path)
    if step_count is not None:
        connection.execute("DROP TABLE IF EXISTS conversation_summaries")
        connection.execute(
            "CREATE TABLE conversation_summaries (conversation_id text primary key, status text NOT NULL, "
            "not_fully_idle numeric NOT NULL, last_modified_time datetime NOT NULL, "
            "step_count integer NOT NULL DEFAULT 0)")
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
            (SID, status, idle, when, step_count),
        )
    else:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id text primary key, status text NOT NULL, "
            "not_fully_idle numeric NOT NULL, last_modified_time datetime NOT NULL)")
        connection.execute("DELETE FROM conversation_summaries")
        connection.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?)", (SID, status, idle, when))
    connection.commit()
    connection.close()


class AgyReadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.conversations = self.root / "conversations"
        self.conversations.mkdir()
        self.db = self.conversations / (SID + ".db")
        conversation(self.db, [
            (0, 14, 3, user_step("请看这一段", 1_700_000_000)),
            (1, 101, 3, reminder("内部提醒")),
            (2, 15, 3, assistant_step("先读一下", 1_700_000_005, [("call-1", "read_file", '{"path":"sample.txt"}')])),
            (3, 15, 3, assistant_step("看过了", 1_700_000_008)),
        ], generation("sample-model", "Sample (High)"))
        self.summary = self.root / "conversation_summaries.db"
        summaries(self.summary, "CASCADE_RUN_STATUS_RUNNING", idle=1)
        self.names = {path.name for path in self.conversations.iterdir()}

    def test_snapshot_backs_off_until_copy_is_stable(self):
        copy = agy_reader._copy_snapshot
        attempts = iter((False, False, True))

        def changing(path, dest):
            return next(attempts) and copy(path, dest)

        with patch.object(agy_reader, "_copy_snapshot", changing), patch("time.sleep") as sleep:
            with agy_reader.snapshot(self.db) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM steps").fetchone()[0], 4)
        delays = [call.args[0] for call in sleep.call_args_list]
        self.assertEqual(len(delays), 2)
        self.assertTrue(0 < delays[0] < delays[1])
        self.assertLess(sum(delays), 1)

    def test_page_reads_user_and_model_and_leaves_the_original_untouched(self):
        page = read_page("agy", self.db, limit=10)
        self.assertEqual([(item["role"], item["text"]) for item in page["messages"] if item["type"] == "text"],
                         [("user", "请看这一段"), ("assistant", "先读一下"), ("assistant", "看过了")])
        tool = next(item for item in page["messages"] if item["type"] == "tool_call")
        self.assertEqual(tool["tool"]["summary"], "读文件 sample.txt")
        self.assertNotIn("内部提醒", [item["text"] for item in page["messages"]])
        self.assertEqual(session_settings("agy", self.db), {"model": "sample-model", "effort": "high"})
        self.assertEqual({path.name for path in self.conversations.iterdir()}, self.names)
        latest = read_page("agy", self.db, limit=1)
        self.assertEqual(latest["messages"][0]["text"], "看过了")
        self.assertTrue(latest["has_more"])
        older = read_page("agy", self.db, before=latest["before"], limit=10)
        self.assertEqual(older["messages"][0]["text"], "请看这一段")
        empty = read_page("agy", self.db, after=latest["after"])
        self.assertEqual(empty["messages"], [])

    def test_open_step_cursor_stays_on_the_last_piece_until_the_reply_arrives(self):
        self.db.unlink()
        conversation(self.db, [
            (0, 14, 3, user_step("看一下", 1_700_000_300)),
            (1, 15, 8, assistant_step("", 1_700_000_310, thinking="先想一下")),
        ])
        first = read_page("agy", self.db, limit=10)
        self.assertEqual(
            [item["text"] for item in first["messages"] if item["type"] == "thinking"],
            ["先想一下"],
        )
        _, step, sub = first["after"].rsplit(":", 2)
        self.assertEqual((int(step), int(sub)), (1, 0))
        connection = sqlite3.connect(self.db)
        connection.execute(
            "UPDATE steps SET step_payload = ? WHERE idx = 1",
            (assistant_step("正文到了", 1_700_000_310, thinking="先想一下"),),
        )
        connection.commit()
        connection.close()
        second = read_page("agy", self.db, after=first["after"], limit=10)
        self.assertEqual([item["text"] for item in second["messages"]], ["正文到了"])

    def test_poll_delivers_in_place_reply_edits_without_starving_the_next_step(self):
        self.db.unlink()
        def reply(text, status):
            return assistant_step(text, 1_700_000_311, status=status)

        conversation(self.db, [(1, 15, 8, reply("开头", 8))])
        page = read_page("agy", self.db, limit=1)
        identity = page["messages"][0]["id"]
        for text, status in [("开头变长", 8), ("完成的正文", 3)]:
            quiet = read_page("agy", self.db, after=page["after"], limit=1)
            self.assertEqual(quiet["messages"], [])
            with sqlite3.connect(self.db) as db:
                db.execute("UPDATE steps SET status=?, step_payload=? WHERE idx=1", (status, reply(text, status)))
                if status == 3:
                    db.execute("INSERT INTO steps VALUES (2, 14, 3, ?)", (user_step("下一句"),))
            page = read_page("agy", self.db, after=quiet["after"], limit=1)
            self.assertEqual([(m["id"], m["text"]) for m in page["messages"]], [(identity, text)])
        self.assertTrue(page["has_more"])
        tail = read_page("agy", self.db, after=page["after"], limit=1)
        self.assertEqual([m["text"] for m in tail["messages"]], ["下一句"])
        self.assertEqual(read_page("agy", self.db, after=tail["after"])["messages"], [])

    def test_older_open_step_does_not_pin_the_cursor_behind_a_finished_tail(self):
        self.db.unlink()
        conversation(self.db, [
            (0, 14, 3, user_step("先说", 1_700_000_400)),
            (1, 132, 2, tool_step("c1", "run_command", 1_700_000_410, "", status=2)),
            (2, 15, 3, assistant_step("后面这句", 1_700_000_420)),
        ])
        page = read_page("agy", self.db, limit=10)
        _, step, sub = page["after"].rsplit(":", 2)
        self.assertEqual((int(step), int(sub)), (3, -1))
        self.assertEqual(read_page("agy", self.db, after=page["after"], limit=10)["messages"], [])

    def test_thinking_only_step_is_marked_as_thinking_not_reply(self):
        self.db.unlink()
        conversation(self.db, [
            (0, 15, 3, assistant_step("", 1_700_000_002,
                                      calls=[("call-1", "read_file", '{"path":"a.txt"}')],
                                      thinking="先看文件")),
        ])
        page = read_page("agy", self.db, limit=10)
        kinds = [(item["role"], item["type"], item["text"]) for item in page["messages"]]
        self.assertEqual(kinds, [
            ("assistant", "thinking", "先看文件"),
            ("tool", "tool_call", ""),
        ])

    def test_thinking_and_reply_are_both_preserved_separately(self):
        self.db.unlink()
        conversation(self.db, [
            (0, 15, 3, assistant_step("看过了", 1_700_000_001, thinking="内部思考")),
        ])
        page = read_page("agy", self.db, limit=10)
        kinds = [(item["role"], item["type"], item["text"]) for item in page["messages"]]
        self.assertEqual(kinds, [
            ("assistant", "thinking", "内部思考"),
            ("assistant", "text", "看过了"),
        ])

    def test_live_activity_running_tool_and_context_usage(self):
        self.db.unlink()
        conversation(self.db, [
            (0, 14, 3, user_step("上一轮", 1_700_000_000)),
            (1, 15, 3, assistant_step("上轮答复", 1_700_000_010, response_id="resp-old")),
            (2, 14, 3, user_step("跑一下测试", 1_700_000_100)),
            (3, 15, 3, assistant_step("", 1_700_000_105,
                                      calls=[("c-read", "read_file", '{"path":"a.py"}')],
                                      thinking="先看文件", response_id="resp-1")),
            (4, 132, 3, tool_step("c-read", "read_file", 1_700_000_106, "ok", status=3)),
            (5, 15, 3, assistant_step("", 1_700_000_110,
                                      calls=[("c-run", "run_command", '{"command":"pytest"}')],
                                      thinking="执行测试", response_id="resp-2")),
            (6, 132, 2, tool_step("c-run", "run_command", 1_700_000_112, "", status=2)),
        ], [
            generation("sample-model", "Sample (High)", usage_blob("resp-old", 1000, 2000, total_out=9000)),
            generation("sample-model", "Sample (High)", usage_blob("resp-1", 1500, 4000, total_out=600)),
            generation("sample-model", "Sample (High)", usage_blob("resp-2", 2000, 15_000, thinking_out=300, visible_out=800)),
        ])
        calls = {"n": 0}
        real_snapshot = agy_reader.snapshot

        def counting_snapshot(path):
            calls["n"] += 1
            return real_snapshot(path)

        with patch.object(agy_reader, "snapshot", counting_snapshot), \
             patch.object(agy_reader, "summary_file", return_value=self.root / "no-summary.db"):
            page = read_page("agy", self.db, limit=20)
            ctx = context("agy", self.db)
            again = read_page("agy", self.db, limit=20)
        self.assertEqual(page["activity"], {
            "working": True,
            "since": 1_700_000_100,
            "tokens": 1700,
            "action": "shell",
            "verb": "跑命令…",
        })
        self.assertEqual(ctx, {"used": 17_000, "window": None})
        self.assertEqual(again["activity"], page["activity"])
        self.assertEqual(calls["n"], 1)

    def test_live_activity_thinking_step(self):
        self.db.unlink()
        conversation(self.db, [
            (0, 14, 3, user_step("帮我看结构", 1_700_000_200)),
            (1, 15, 3, assistant_step("", 1_700_000_205,
                                      calls=[("c-read", "read_file", '{"path":"b.py"}')],
                                      response_id="resp-a")),
            (2, 132, 3, tool_step("c-read", "read_file", 1_700_000_206, "content", status=3)),
            (3, 15, 2, assistant_step("", 1_700_000_210, thinking="正在分析", status=2)),
        ], [
            generation("sample-model", "Sample (XHigh)", usage_blob("resp-a", 800, 3200, total_out=450)),
        ])
        with patch.object(agy_reader, "summary_file", return_value=self.root / "no-summary.db"):
            thinking_page = read_page("agy", self.db, limit=20)
            self.assertEqual(thinking_page["activity"], {
                "working": True,
                "since": 1_700_000_200,
                "tokens": 450,
                "action": "thinking",
                "verb": "思考中…",
            })
            conn = sqlite3.connect(self.db)
            conn.execute("UPDATE steps SET status = 3 WHERE idx = 3")
            conn.commit()
            conn.close()
            idle_page = read_page("agy", self.db, limit=20)
            self.assertEqual(idle_page["activity"], {"working": False, "since": None, "tokens": None})

    def test_run_status_and_waiting_step(self):
        running = agy_reader.activity_for(SID, self.db, self.summary)
        self.assertEqual(running["status"], "busy")
        self.assertIsInstance(running["since"], int)
        connection = sqlite3.connect(self.db)
        connection.execute("INSERT INTO steps VALUES (4, 15, 9, X'')")
        connection.commit()
        connection.close()
        self.assertEqual(agy_reader.activity_for(SID, self.db, self.summary)["status"], "waiting")
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
        self.assertEqual(agy_reader.activity_for(SID, self.root / "missing.db", self.summary)["status"], "idle")

    def test_conversation_reads_use_mtime_size_cache_including_wal(self):
        probe = activity.MemberActivity()
        calls = {"n": 0}
        real = agy_reader.inspect_steps

        def counting(path):
            calls["n"] += 1
            return real(path)

        with patch.object(agy_reader, "summary_file", return_value=self.summary), \
             patch.object(agy_reader, "inspect_steps", counting):
            first = probe.agy_status(SID, self.db)
            second = probe.agy_status(SID, self.db)
            self.assertEqual(first["status"], "busy")
            self.assertEqual(second["status"], "busy")
            self.assertEqual(calls["n"], 1)
            summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
            idle = probe.agy_status(SID, self.root / "missing.db")
            self.assertEqual(idle["status"], "idle")
            self.assertEqual(calls["n"], 1)
            # Writing to WAL changes the (mtime_ns, size) signature and refreshes immediately.
            connection = sqlite3.connect(self.db)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("INSERT INTO steps VALUES (4, 15, 2, X'')")
            connection.commit()
            try:
                busy = probe.agy_status(SID, self.db)
                self.assertEqual(busy["status"], "busy")
                self.assertEqual(calls["n"], 2)
                # Repeating while WAL is untouched hits the cache without rereading.
                again = probe.agy_status(SID, self.db)
                self.assertEqual(again["status"], "busy")
                self.assertEqual(calls["n"], 2)
            finally:
                connection.close()

    def test_stale_idle_summary_yields_to_open_or_waiting_conversation_steps(self):
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0, step_count=4)
        connection = sqlite3.connect(self.db)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("INSERT INTO steps VALUES (4, 132, 2, X'')")
        connection.commit()
        try:
            running = agy_reader.activity_for(SID, self.db, self.summary)
            self.assertEqual(running["status"], "busy")
            # Even when another conversation updates summary_file mtime, step_count mismatch still catches it.
            future = datetime.fromtimestamp(time.time() + 60, timezone.utc).replace(microsecond=0).isoformat()
            summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", when=future, idle=0, step_count=4)
            still_running = agy_reader.activity_for(SID, self.db, self.summary)
            self.assertEqual(still_running["status"], "busy")
            # Once the open step completes and summary matches, it settles back to idle.
            connection.execute("UPDATE steps SET status = 3 WHERE idx = 4")
            connection.commit()
            settled = agy_reader.activity_for(SID, self.db, self.summary)
            self.assertEqual(settled["status"], "idle")
        finally:
            connection.close()

    def test_parallel_steps_detect_earlier_open_and_waiting_steps(self):
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0, step_count=4)
        connection = sqlite3.connect(self.db)
        # Parallel batch: earlier step 4 is still running while higher-idx step 5 already finished.
        connection.execute("INSERT INTO steps VALUES (4, 132, 2, X'')")
        connection.execute("INSERT INTO steps VALUES (5, 132, 3, X'')")
        connection.commit()
        self.assertEqual(agy_reader.activity_for(SID, self.db, self.summary)["status"], "busy")
        # Waiting / unanswered ask-question wins over both running siblings and finished tail steps.
        connection.execute("INSERT INTO steps VALUES (6, 138, 2, X'')")
        connection.execute("INSERT INTO steps VALUES (7, 132, 3, X'')")
        connection.commit()
        self.assertEqual(agy_reader.activity_for(SID, self.db, self.summary)["status"], "waiting")
        connection.execute("UPDATE steps SET status = 3 WHERE idx = 6")
        connection.commit()
        self.assertEqual(agy_reader.activity_for(SID, self.db, self.summary)["status"], "busy")
        connection.execute("UPDATE steps SET status = 3 WHERE idx = 4")
        connection.commit()
        self.assertEqual(agy_reader.activity_for(SID, self.db, self.summary)["status"], "idle")
        connection.close()

    def test_four_digit_fractional_seconds_in_summary_timestamp(self):
        base = datetime(1999, 11, 27, 9, 19, 8, tzinfo=timezone.utc)
        expected = int(base.timestamp())
        for stamp_text in (
            "1999-11-27 09:19:08.3316+00:00",
            "1999-11-27 09:19:08.3+00:00",
            "1999-11-27T09:19:08.12345Z",
            "1999-11-27T09:19:08.123456789+00:00",
        ):
            with self.subTest(stamp=stamp_text):
                summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", when=stamp_text, idle=0)
                status, since = agy_reader.read_summary(self.summary, SID)
                self.assertEqual(status, "CASCADE_RUN_STATUS_IDLE")
                self.assertEqual(since, expected)
                result = agy_reader.activity_for(SID, self.root / "missing.db", self.summary)
                self.assertEqual(result, {"status": "idle", "since": expected})

    def test_launch_binary_is_agy_and_the_desktop_app_is_not(self):
        process = activity.fleet_import.Process
        cli = "/opt/homebrew/Caskroom/antigravity-cli/1.5.14/antigravity --conversation " + SID
        found = activity.fleet_import.agent_args(process(1, 1, 1, "ttys025", "", "antigravity", cli))
        self.assertEqual(found[0], "agy")
        self.assertEqual(activity.fleet_import.explicit_session("agy", found[2]), SID)
        desktop = "/Applications/Antigravity.app/Contents/MacOS/Antigravity"
        self.assertIsNone(activity.fleet_import.agent_args(
            process(1, 1, 1, "??", "", "Antigravity", desktop))[0])

    def test_member_follows_the_open_conversation(self):
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.db)])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"]["status"], "busy")
        other_id = str(uuid.uuid4())
        processes.open_files.return_value = {1: (None, [str(self.db), str(self.db.with_name(other_id + ".db"))])}
        other = self.db.with_name(other_id + ".db")
        other.write_bytes(self.db.read_bytes())
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"):
            self.assertEqual(probe.read(table, processes)[0], {})

    def test_idle_agy_without_open_db_handle_uses_roster_agent_session(self):
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        # Idle agy holds only the conversations directory, not the .db file handle.
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy", "agent_session": SID}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=None):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"]["status"], "idle")

    def test_idle_agy_without_open_db_handle_uses_command_conversation_flag(self):
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        cli = "/opt/homebrew/bin/agy --conversation " + SID
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", cli)
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=None):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"]["status"], "idle")

    def test_presence_lock_finds_the_conversation_without_a_roster_session(self):
        lock = self.root / "presence" / (SID + ".lock")
        lock.parent.mkdir()
        lock.write_bytes(b"")
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(lock)])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=None):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"]["status"], "busy")
        self.assertNotIn("basis", status["crew"])

    def test_closed_database_transcript_follows_the_presence_lock(self):
        lock = self.root / "presence" / (SID + ".lock")
        lock.parent.mkdir()
        lock.write_bytes(b"")
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.files.return_value = (None, [str(lock)])
        row = {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}
        tabs = [("00000001-full", "tty-a")]
        with patch("fleet_session_sources.agy_root", return_value=self.root):
            found = member_transcript.active_record(row, "crew", processes, local_tabs=tabs)
        self.assertEqual(found, ("agy", self.db.resolve()))

    def test_roster_without_a_session_uses_the_workspace_record(self):
        work = self.root / "work"
        work.mkdir()
        connection = sqlite3.connect(self.summary)
        connection.execute("DROP TABLE IF EXISTS conversation_summaries")
        connection.execute(
            "CREATE TABLE conversation_summaries (conversation_id text primary key, status text NOT NULL, "
            "not_fully_idle numeric NOT NULL, last_modified_time datetime NOT NULL, workspace_uris text)")
        older = str(uuid.uuid4())
        stale = datetime.fromtimestamp(0, timezone.utc).isoformat()
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
            (older, "CASCADE_RUN_STATUS_IDLE", 0, stale, json.dumps([work.as_uri()])),
        )
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
            (SID, "CASCADE_RUN_STATUS_RUNNING", 1, recent_stamp(), json.dumps([work.as_uri()])),
        )
        connection.commit()
        connection.close()
        row = {"backend": "iterm", "iterm": "00000001", "cmd": "agy", "cwd": str(work)}
        with patch("fleet_session_sources.agy_root", return_value=self.root):
            found = member_transcript.pinned_record(row)
        self.assertEqual(found, ("agy", self.db.resolve()))

    def test_workspace_and_recent_activity_find_the_conversation(self):
        work = self.root / "work"
        work.mkdir()
        connection = sqlite3.connect(self.summary)
        connection.execute("DROP TABLE IF EXISTS conversation_summaries")
        connection.execute(
            "CREATE TABLE conversation_summaries (conversation_id text primary key, status text NOT NULL, "
            "not_fully_idle numeric NOT NULL, last_modified_time datetime NOT NULL, workspace_uris text)")
        older = str(uuid.uuid4())
        stale = datetime.fromtimestamp(0, timezone.utc).isoformat()
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
            (older, "CASCADE_RUN_STATUS_IDLE", 0, stale, json.dumps([work.as_uri()])),
        )
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
            (SID, "CASCADE_RUN_STATUS_RUNNING", 1, recent_stamp(), json.dumps([work.as_uri()])),
        )
        connection.commit()
        connection.close()
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (str(work), [])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=None):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"]["status"], "busy")
        self.assertNotIn("basis", status["crew"])

    def test_screen_running_is_busy_and_file_access_is_waiting(self):
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        rule = "─" * 60
        running = [rule, "> Running", rule, "? for shortcutsauto · Gemini 4 Neon · high"]
        access = [rule, "> Allow access to this file?", rule, "? for shortcutsauto · Gemini 4 Neon · high"]
        for label, lines, expected in (
            ("running", running, "busy"),
            ("access", access, "waiting"),
        ):
            with self.subTest(label=label):
                with patch("fleet_session_sources.agy_root", return_value=self.root), \
                     patch.object(activity.catalog, "roots", return_value=roots), \
                     patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
                     patch.object(activity._iterm_tabs, "screen", return_value=lines):
                    status, _ = probe.read(table, processes)
                self.assertEqual(status["crew"], {"status": expected, "basis": "screen"})

    def test_idle_agy_without_handle_or_session_id_falls_back_to_screen(self):
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        table = {"crew": {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        rule = "─" * 60
        idle_lines = [rule, ">", rule, "? for shortcutsaccept-edits · Gemini 4 Neon · high"]
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=idle_lines):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["crew"], {"status": "idle", "basis": "screen"})

    def test_agy_permission_dialog_without_open_db_handle_is_waiting(self):
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        dialog_lines = [
            "─" * 60,
            " Run command: sleep 20 && echo done",
            " Do you want to proceed?",
            " > 1. Yes, run command",
            "   2. No",
            " Esc to cancel · Enter to confirm",
        ]
        trust_lines = [
            " Do you trust the files in this folder?",
            " > 1. Yes, I trust this folder",
            "   2. No",
        ]
        boxed_lines = [
            "╭" + "─" * 58 + "╮",
            "│ Run command?                                             │",
            "│ > Yes, run command                                       │",
            "│   No                                                     │",
            "╰" + "─" * 58 + "╯",
        ]
        ruled_lines = [
            "Do you want to proceed?",
            "─" * 60,
            "> 1. Yes, run command",
            "  2. No",
            "─" * 60,
            "Esc to cancel · Enter to confirm",
        ]
        for label, row, screen_lines in [
            ("screen-only-permission", {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}, dialog_lines),
            ("roster-idle-overridden-by-permission", {"backend": "iterm", "iterm": "00000001", "cmd": "agy", "agent_session": SID}, dialog_lines),
            ("trust-prompt", {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}, trust_lines),
            ("boxed-permission", {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}, boxed_lines),
            ("ruled-permission", {"backend": "iterm", "iterm": "00000001", "cmd": "agy"}, ruled_lines),
        ]:
            with self.subTest(label=label):
                with patch("fleet_session_sources.agy_root", return_value=self.root), \
                     patch.object(activity.catalog, "roots", return_value=roots), \
                     patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
                     patch.object(activity._iterm_tabs, "screen", return_value=screen_lines):
                    status, _ = probe.read({"crew": row}, processes)
                self.assertEqual(status["crew"], {"status": "waiting", "basis": "screen"})

    def test_stale_summary_busy_uses_current_turn_user_input_since(self):
        old_ts = 1_700_000_000
        turn_ts = 1_700_003_900
        old_stamp = datetime.fromtimestamp(old_ts, timezone.utc).isoformat()
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", when=old_stamp, idle=0, step_count=4)
        connection = sqlite3.connect(self.db)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("INSERT INTO steps VALUES (4, 14, 3, ?)", (user_step("新一轮指令", turn_ts),))
        connection.execute("INSERT INTO steps VALUES (5, 132, 2, X'')")
        connection.commit()
        try:
            running = agy_reader.activity_for(SID, self.db, self.summary)
            self.assertEqual(running, {"status": "busy", "since": turn_ts})
            connection.execute("INSERT INTO steps VALUES (6, 138, 2, X'')")
            connection.commit()
            waiting = agy_reader.activity_for(SID, self.db, self.summary)
            self.assertEqual(waiting, {"status": "waiting", "since": turn_ts})
            connection.execute("UPDATE steps SET status = 3 WHERE idx IN (5, 6)")
            connection.commit()
            settled = agy_reader.activity_for(SID, self.db, self.summary)
            self.assertEqual(settled, {"status": "idle", "since": old_ts})
        finally:
            connection.close()

    def test_live_presence_lock_beats_stale_idle_roster_session(self):
        old_sid = str(uuid.uuid4())
        old_db = self.conversations / (old_sid + ".db")
        conversation(old_db, [(0, 14, 3, user_step("旧会话", 1_700_000_000))])
        connection = sqlite3.connect(self.summary)
        connection.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?,?,?,?)",
            (old_sid, "CASCADE_RUN_STATUS_IDLE", 0, recent_stamp()),
        )
        connection.commit()
        connection.close()
        lock = self.root / "presence" / (SID + ".lock")
        lock.parent.mkdir(exist_ok=True)
        lock.write_bytes(b"")
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(lock)])}
        table = {"sec": {"role": "secretary", "backend": "iterm", "iterm": "00000001", "cmd": "agy", "agent_session": old_sid}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=None):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["sec"]["status"], "busy")

    def test_live_working_screen_overrides_stale_idle_summary_even_with_draft_text(self):
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        table = {"sec": {"role": "secretary", "backend": "iterm", "iterm": "00000001", "cmd": "agy", "agent_session": SID}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        rule = "─" * 60
        working_with_draft = [
            "⠋ Thinking…",
            rule,
            "> Type your message or @path/to/file",
            rule,
            "esc to cancel · ? for shortcuts · auto · Gemini 4 Neon · high",
        ]
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots), \
             patch.object(member_transcript, "process_iterm_session", return_value="00000001-full"), \
             patch.object(activity._iterm_tabs, "screen", return_value=working_with_draft):
            status, _ = probe.read(table, processes)
        self.assertEqual(status["sec"], {"status": "busy", "basis": "screen"})

    def test_live_tmux_busy_screen_overrides_stale_idle_summary(self):
        from contextlib import nullcontext
        summaries(self.summary, "CASCADE_RUN_STATUS_IDLE", idle=0)
        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc = activity.fleet_import.Process(1, 1, 1, "tty-a", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.open_files.return_value = {1: (None, [str(self.conversations)])}
        table = {"sec": {"role": "secretary", "backend": "tmux", "session": "sec", "cmd": "agy", "agent_session": SID}}
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        tmux = Mock()
        tmux.inventory_ok = True
        tmux.sample.return_value = nullcontext(({"sec": ("%1", "tty-a")}, lambda panes: {"%1": "busy"}))
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots):
            status, _ = probe.read(table, processes, tmux)
        self.assertEqual(status["sec"], {"status": "busy", "basis": "screen"})

    def test_pending_questions_share_conversation_cache_and_refresh_on_wal_write(self):
        ask_payload = proto_bytes(5, stamp(1_700_000_500)) + proto_bytes(141, proto_bytes(1, "确认继续部署？"))
        self.db.unlink()
        conversation(self.db, [
            (0, 14, 3, user_step("开始", 1_700_000_400)),
            (1, 138, 2, ask_payload),
        ], generation("sample-model", "Sample (High)"))
        calls = {"n": 0}
        real_snapshot = agy_reader.snapshot

        def counting_snapshot(path):
            calls["n"] += 1
            return real_snapshot(path)

        with patch.object(agy_reader, "snapshot", counting_snapshot), \
             patch.object(agy_reader, "summary_file", return_value=self.root / "no-summary.db"):
            read_page("agy", self.db, limit=10)
            first = agy_reader.pending_questions_of(self.db)
            first[0]["options"].append("mutated")
            second = agy_reader.pending_questions_of(self.db)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0]["question"], "确认继续部署？")
            self.assertEqual(second[0]["options"], [])

            writer = sqlite3.connect(self.db)
            try:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("UPDATE steps SET status = 3 WHERE idx = 1")
                writer.commit()
                self.assertEqual(agy_reader.pending_questions_of(self.db), [])
                self.assertEqual(calls["n"], 2)
            finally:
                writer.close()

    def test_conversation_cache_concurrent_eviction_and_lookup_is_thread_safe(self):
        import threading
        dbs = []
        for idx in range(24):
            db_path = self.conversations / f"conc-{idx}.db"
            conversation(db_path, [(0, 14, 3, user_step(f"并发消息 {idx}", 1_700_000_000 + idx))])
            dbs.append(db_path)

        errors = []

        def worker(tid):
            try:
                for step in range(40):
                    target = dbs[(tid * 7 + step) % len(dbs)]
                    msgs = agy_reader.messages_of(target)
                    _ = agy_reader.conversation_remembered(target)
                    if not msgs or not msgs[0]["text"].startswith("并发消息 "):
                        errors.append(f"unexpected messages: {msgs}")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(len(agy_reader._conversation_cache), 16)

    def test_unbound_agy_in_shared_cwd_excludes_neighbor_registered_session(self):
        from contextlib import nullcontext
        shared = self.root / "shared-work"
        shared.mkdir()
        neighbor_sid = str(uuid.uuid4())
        neighbor_db = self.conversations / (neighbor_sid + ".db")
        conversation(neighbor_db, [(0, 14, 3, user_step("邻居消息", 1_700_000_200))])

        conn = sqlite3.connect(self.summary)
        conn.execute("DROP TABLE IF EXISTS conversation_summaries")
        conn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
            "last_modified_time TEXT, workspace_uris TEXT)"
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            (SID, "CASCADE_RUN_STATUS_IDLE", 0,
             datetime.fromtimestamp(1_700_000_100, timezone.utc).isoformat(),
             json.dumps(["file://" + str(shared)])),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            (neighbor_sid, "CASCADE_RUN_STATUS_RUNNING", 1,
             datetime.fromtimestamp(1_700_000_200, timezone.utc).isoformat(),
             json.dumps(["file://" + str(shared)])),
        )
        conn.commit()
        conn.close()

        probe = activity.MemberActivity()
        started = time.strftime(activity.catalog.LSTART, time.localtime(time.time() - 5))
        proc_a = activity.fleet_import.Process(10, 10, 10, "tty-a", started, "agy", "agy")
        proc_b = activity.fleet_import.Process(11, 11, 11, "tty-b", started, "agy", "agy")
        processes = Mock()
        processes.list.return_value = [proc_a, proc_b]
        processes.open_files.return_value = {10: (str(shared), []), 11: (str(shared), [str(neighbor_db)])}
        processes.files.side_effect = lambda pid: {10: (str(shared), []), 11: (str(shared), [str(neighbor_db)])}[pid]
        table = {
            "pilot-a": {"role": "crew", "backend": "tmux", "session": "pane-a", "vendor": "agy", "cwd": str(shared)},
            "pilot-b": {"role": "crew", "backend": "tmux", "session": "pane-b", "vendor": "agy", "cwd": str(shared),
                        "agent_session": neighbor_sid},
        }
        tmux = Mock()
        tmux.inventory_ok = True
        tmux.sample.return_value = nullcontext(
            ({"pane-a": ("%1", "tty-a"), "pane-b": ("%2", "tty-b")}, lambda panes: {}))
        roots = {"claude": self.root / "projects", "codex": self.root / "codex"}
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity.catalog, "roots", return_value=roots):
            status, _ = probe.read(table, processes, tmux)
        # Unbound pilot-a must ignore neighbor's registered neighbor_sid (busy) and resolve to its own SID (idle).
        self.assertEqual(status["pilot-a"]["status"], "idle")
        self.assertEqual(status["pilot-b"]["status"], "busy")

        # MemberTranscript must likewise exclude neighbor_sid when resolving unbound pilot-a.
        fleet_home = self.root / "fleet"
        fleet_home.mkdir()
        table_path = fleet_home / "fleet-table.json"
        table_path.write_text(json.dumps(table), encoding="utf-8")
        reader = member_transcript.MemberTranscript({"root": str(fleet_home), "fleet_table": str(table_path)})
        with patch("fleet_session_sources.agy_root", return_value=self.root), \
             patch.object(activity, "_agy_workspaces", {}):
            rec = reader.record("pilot-a", table["pilot-a"], processes, {"pane-a": "tty-a"},
                                exclude_agy={neighbor_sid})
        self.assertEqual(rec, ("agy", self.db.resolve()))


if __name__ == "__main__":
    unittest.main()
