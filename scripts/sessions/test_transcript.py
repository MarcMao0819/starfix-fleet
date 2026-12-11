import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from sessions.transcript import CHUNK, LiveLog, codex_taken, context, iso_ns, queue_taken, read_page, reverse_lines, session_settings, turn


def claude(role, *parts, **extra):
    return {"type": role, "timestamp": "sample-time", "message": {"role": role, "content": list(parts)}, **extra}


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def text(body):
    return {"type": "text", "text": body}


def codex(kind, **payload):
    return {"type": "response_item", "payload": {"type": kind, **payload}}


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "conversation.jsonl"

    def write(self, *rows, path=None):
        with (path or self.path).open("ab") as file:
            for row in rows:
                file.write(row if isinstance(row, bytes) else json.dumps(row).encode() + b"\n")

    def test_numeric_timestamp_survives_the_message_response(self):
        nanos = 1_800_000_000_123_999_999
        self.write(claude("user", text("hello"), timestamp=nanos))
        row, = read_page("claude", self.path)["messages"]
        self.assertEqual(row["time"], str(nanos))

    def test_simple_reader_ids_and_times_survive_tail_limits(self):
        self.write({"type": "user/message", "time": 1_800_000_000, "data": {"content": "one"}},
                   {"type": "assistant/message", "time": 1_800_000_300, "data": {"content": "two"}})
        rows = read_page("dsh", self.path)["messages"]
        self.assertEqual([row["time"] for row in rows], [1_800_000_000, 1_800_000_300])
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertEqual(read_page("dsh", self.path, limit=1)["messages"][0]["id"], rows[1]["id"])

    def test_turn_in_progress_start_and_output(self):
        began = 1_000_000_000.0
        def said(message, tokens, *parts):
            return {"type": "assistant", "timestamp": stamp(began + 5),
                    "message": {"role": "assistant", "id": message, "content": list(parts),
                                "usage": {"output_tokens": tokens}}}
        self.write(
            claude("user", text("earlier")), said("old", 900, text("done")),
            {**claude("user", text("go")), "timestamp": stamp(began)},
            # One reply is recorded block by block; the latest row has its count so far.
            said("first", 40, text("looking")), said("first", 70, {"type": "tool_use", "name": "Read", "id": "r"}),
            claude("user", {"type": "tool_result", "tool_use_id": "r", "content": "ok"}),
            said("second", 30, text("found")),
        )
        self.assertEqual(turn("claude", self.path), {"since": began, "tokens": 100})
        self.assertIsNone(turn("codex", self.path))

    def test_message_typed_mid_turn_shows_but_keeps_the_turn(self):
        began = 1_000_000_000.0
        def queued(prompt, kind="human", mode="prompt"):
            return {"type": "attachment", "timestamp": stamp(began + 9),
                    "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": mode,
                                   "origin": {"kind": kind}}}
        self.write(
            {**claude("user", text("go")), "timestamp": stamp(began)},
            claude("assistant", text("working")),
            queued("also this"),
            queued([text("[Image #1] look"), {"type": "image", "source": {}}]),
            queued("<task-notification>done</task-notification>", kind="task-notification", mode="task-notification"),
        )
        messages = read_page("claude", self.path)["messages"]
        self.assertEqual([(m["role"], m["text"]) for m in messages],
                         [("user", "go"), ("assistant", "working"), ("user", "also this"), ("user", "[Image #1] look")])
        self.assertNotIn("queued", messages[0])
        self.assertTrue(messages[2].get("queued"))
        self.assertTrue(messages[3].get("queued"))
        self.assertEqual(turn("claude", self.path)["since"], began)

    def test_queued_attachment_stays_queued_until_claude_takes_it(self):
        def queued(prompt, at):
            return {"type": "attachment", "timestamp": at,
                    "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": "prompt",
                                   "origin": {"kind": "human"}}}
        def op(operation, content, at):
            return {"type": "queue-operation", "timestamp": at, "operation": operation,
                    "content": content, "reason": "absorbed_mid_turn" if operation == "remove" else ""}
        self.write(
            op("enqueue", "同一句", stamp(100)),
            op("dequeue", "", stamp(110)),
            queued("同一句", stamp(200)),
            op("enqueue", "同一句", stamp(200)),
            queued("已经收走", stamp(300)),
            op("enqueue", "已经收走", stamp(300)),
            op("remove", "已经收走", stamp(310)),
        )
        messages = read_page("claude", self.path)["messages"]
        by_text = {message["text"]: message for message in messages}
        self.assertTrue(by_text["同一句"].get("queued"))
        self.assertNotIn("queued", by_text["已经收走"])

    def test_context_after_the_latest_request(self):
        def reply(**usage):
            return {"type": "assistant", "message": {"role": "assistant", "content": [], "usage": usage}}
        self.write(
            reply(input_tokens=5, cache_read_input_tokens=100),
            reply(input_tokens=2, cache_creation_input_tokens=400, cache_read_input_tokens=147969, output_tokens=16),
            {**reply(input_tokens=9, cache_read_input_tokens=999999), "isSidechain": True},
            reply(input_tokens=0, output_tokens=0),
        )
        self.assertEqual(context("claude", self.path), {"used": 148371, "window": None})
        rollout = self.path.with_name("rollout.jsonl")
        def counted(used, window):
            return {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "last_token_usage": {"input_tokens": used, "output_tokens": 5}, "model_context_window": window}}}
        self.write(counted(100, 1000), counted(39881, 828400), {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
                   path=rollout)
        self.assertEqual(context("codex", rollout), {"used": 39881, "window": 828400})
        self.assertIsNone(context("cursor-agent", rollout))

    def test_claude_settings_use_latest_complete_main_request(self):
        def request(model, output, **extra):
            return {"type": "api-request", "params": {"model": model, "output_config": output}, **extra}

        self.write(request("old-model", {"effort": "high"}), request("new-model", {}),
                   request("subagent-model", {"effort": "low"}, isSidechain=True), b"malformed\n",
                   json.dumps(request("partial", {"effort": "max"})).encode())
        self.assertEqual(session_settings("claude", self.path), {"model": "new-model", "effort": None})
        with self.path.open("ab") as file:
            file.write(b"\n")
        self.assertEqual(session_settings("claude", self.path), {"model": "partial", "effort": "max"})

    def test_codex_settings_pass_through_reported_values(self):
        self.write({"type": "turn_context", "payload": {"model": "latest", "effort": "provider-specific"}},
                   {"type": "response_item", "payload": {"model": "unrelated", "effort": "low"}})
        self.assertEqual(session_settings("codex", self.path), {"model": "latest", "effort": "provider-specific"})
        self.write({"type": "turn_context", "payload": {"model": 3, "effort": None}})
        for vendor in ("codex", "cursor-agent"):
            self.assertEqual(session_settings(vendor, self.path), {"model": None, "effort": None})

    def test_claude_visibility_and_tools(self):
        self.write(
            claude("user", text("<system-reminder>hidden</system-reminder>\n  Hello **star**\n")),
            claude("user", text("metadata"), isMeta=True),
            claude("assistant", text("side conversation"), isSidechain=True),
            claude("assistant", text(" **Ready** "), {"type": "thinking", "thinking": "private"},
                   {"type": "tool_use", "name": "Read", "id": "read", "input": {"file_path": "sample.md"}},
                   {"type": "tool_use", "name": "Agent", "id": "agent"}),
            b"malformed\n",
            claude("user", {"type": "tool_result", "tool_use_id": "read", "is_error": True,
                            "content": "\n".join(f"sample-{n}" for n in range(15))},
                   {"type": "tool_result", "tool_use_id": "agent", "content": "delegated"},
                   text(" "), {**text("synthetic"), "synthetic": True}),
        )
        messages = read_page("claude", self.path)["messages"]
        self.assertEqual([(m["role"], m["type"], m["text"]) for m in messages],
                         [("user", "text", "\n  Hello **star**\n"), ("assistant", "text", " **Ready** "),
                          ("tool", "tool_call", ""), ("tool", "tool_result", "")])
        call, result = [m["tool"] for m in messages[-2:]]
        self.assertEqual(call["summary"], "读文件 sample.md")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["call_id"], call["call_id"])
        self.assertIn("sample-7", result["preview"])
        self.assertNotIn("sample-8", result["preview"])
        self.assertEqual(read_page("claude", self.path, limit=1)["messages"], messages[-1:])

    def test_codex_visibility_and_partial_append(self):
        self.write(
            {"type": "event_msg", "payload": {"type": "user_message", "message": "Duplicate"}},
            codex("message", role="user", content=[{"type": "input_text", "text": "Start"}]),
            codex("message", role="user", content=[{"type": "input_text", "text": "<subagent_notification>internal</subagent_notification>"}]),
            codex("message", role="developer", content=[text("instruction")]),
            codex("reasoning", encrypted_content="sealed"),
            codex("function_call", name="functions__exec_command", call_id="run", arguments='{"cmd":"pwd"}'),
            codex("function_call_output", call_id="run", output="Process exited with code 5\nSynthetic"),
            codex("custom_tool_call", name="wait_agent", call_id="wait", input="{}"),
            codex("custom_tool_call_output", call_id="wait", output="internal update"),
            b'{"type":"response_item",',
        )
        first = read_page("codex", self.path)
        self.assertEqual([m["type"] for m in first["messages"]], ["text", "tool_call", "tool_result"])
        self.assertEqual(first["messages"][-1]["tool"]["status"], "failed")
        self.assertEqual(first["messages"][1]["tool"]["summary"], "跑命令 pwd")
        with self.path.open("ab") as file:
            file.write(b'"payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Done"}]}}\n')
        second = read_page("codex", self.path, after=first["after"])
        self.assertEqual([m["text"] for m in second["messages"]], ["Done"])
        self.assertEqual(read_page("codex", self.path, after=second["after"])["messages"], [])

    def test_live_tool_result_reuses_previous_call_and_unchanged_poll_reads_no_bytes(self):
        log = LiveLog()
        self.write(codex("function_call", name="exec_command", call_id="run", arguments='{"cmd":"pwd"}'))
        first, _, _ = log.read("codex", self.path, None, None, 80, None)
        self.write(codex("function_call_output", call_id="run", output="done"))
        with patch("sessions.transcript.reverse_lines", wraps=reverse_lines) as scans:
            second, _, _ = log.read("codex", self.path, first["after"], None, 80, None)
            self.assertTrue(all(call.kwargs.get("aligned") for call in scans.call_args_list))
        self.assertEqual(second["messages"][0]["tool"]["summary"], "跑命令 pwd")
        with patch("sessions.transcript.open", wraps=open) as opened:
            # Assert on actual I/O even for a file that ends partway through the next line.
            with open(self.path, "ab") as f:
                f.write(b'{"type":')
            log.read("codex", self.path, second["after"], None, 80, None)
            real = open(self.path, "rb")
            opened.return_value = real
            with patch.object(real, "read", side_effect=AssertionError("unexpected read")), \
                 patch.object(real, "readline", side_effect=AssertionError("unexpected readline")):
                same, _, _ = log.read("codex", self.path, second["after"], None, 80, None)
            self.assertFalse(same["messages"])
            self.assertEqual(same["after"], second["after"])

    def test_byte_pages_across_multi_block_and_large_lines(self):
        def values(page):
            return [m["text"] for m in page["messages"]]
        giant = "海" * CHUNK
        self.write(claude("user", text(giant)), b"broken\n", claude("assistant", text("A"), text("B"), text("C")))
        last = read_page("claude", self.path, limit=2)
        self.assertEqual(values(last), ["B", "C"])
        older = read_page("claude", self.path, before=last["before"], limit=1)
        self.assertEqual(values(older), ["A"])
        oldest = read_page("claude", self.path, before=older["before"], limit=1)
        self.assertEqual(values(oldest), [giant])
        self.assertIsNone(oldest["before"])
        self.write(claude("user", text("D"), text("E"), text("F")))
        increment = read_page("claude", self.path, after=last["after"], limit=1)
        next_page = read_page("claude", self.path, after=increment["after"], limit=2)
        self.assertEqual(values(increment) + values(next_page), ["D", "E", "F"])

    def test_tail_does_not_read_large_older_prefix(self):
        raw = b"old\n" * CHUNK + b"recent\n"
        with io.BytesIO(raw) as handle:
            self.assertEqual(next(reverse_lines(handle, len(raw))), (len(raw) - 7, b"recent"))
            self.assertEqual(handle.tell(), len(raw))

    def test_switch(self):
        self.write(claude("user", text("old")))
        old = read_page("claude", self.path)
        newer = self.path.with_name("new.jsonl")
        self.write(claude("user", text("new")), path=newer)
        result = read_page("claude", newer, after=old["after"])
        self.assertTrue(result["switched"])
        self.assertEqual([m["type"] for m in result["messages"]], ["notice", "text"])
        self.assertEqual(read_page("claude", newer, after=result["after"])["messages"], [])

    def test_empty_unsupported_and_cursor(self):
        self.path.touch()
        self.assertFalse(read_page("claude", self.path)["messages"])
        with self.assertRaisesRegex(ValueError, "暂不支持"):
            read_page("other", self.path)
        with self.assertRaisesRegex(ValueError, "游标"):
            read_page("claude", self.path, after="bad")
        self.write({"role": "user", "message": {"content": [{"type": "text", "text": "Cursor sample"}]}})
        self.assertEqual(read_page("cursor-agent", self.path)["messages"][0]["text"], "Cursor sample")


    def test_plain_reasoning_is_kept_and_ciphertext_is_skipped(self):
        self.write(
            codex("reasoning", encrypted_content="sealed", summary=[{"type": "summary_text", "text": "仍是密文"}]),
            codex("reasoning", content=[{"type": "reasoning_text", "text": "先看这一步"}]),
            codex("reasoning", content="再看一句"),
        )
        messages = read_page("codex", self.path)["messages"]
        self.assertEqual([(item["type"], item["text"]) for item in messages],
                         [("thinking", "先看这一步"), ("thinking", "再看一句")])

    def test_codex_turn_reports_thinking_then_a_tool_and_its_output_tokens(self):
        began = 1_700_000_000.0

        def event(seconds, kind, **payload):
            return {"type": "event_msg", "timestamp": stamp(seconds), "payload": {"type": kind, **payload}}

        self.write(
            event(began - 10, "token_count", info={"total_token_usage": {"output_tokens": 10}}),
            event(began, "task_started"),
            codex("reasoning", encrypted_content="sealed"),
        )
        thinking, _, _ = LiveLog().read("codex", self.path, None, None, 20, None)
        self.assertEqual(thinking["activity"], {
            "working": True, "since": began, "tokens": None, "action": "thinking", "verb": "思考中…",
        })
        self.assertNotIn("thinking", [item["type"] for item in thinking["messages"]])
        self.write(
            codex("function_call", name="functions.exec_command", call_id="run", arguments='{"cmd":"pwd"}'),
            event(began + 4, "token_count", info={"total_token_usage": {"output_tokens": 18}}),
        )
        working, _, _ = LiveLog().read("codex", self.path, None, None, 20, None)
        self.assertEqual(working["activity"], {
            "working": True, "since": began, "tokens": 8, "action": "shell", "verb": "跑命令…",
        })
        self.write(event(began + 6, "task_complete"))
        idle, _, _ = LiveLog().read("codex", self.path, None, None, 20, None)
        self.assertEqual(idle["activity"], {"working": False, "since": None, "tokens": None})

    def test_cursor_tools_close_when_a_later_record_arrives(self):
        def turn(role, *parts):
            return {"role": role, "message": {"content": list(parts)}}

        def tool(name, **args):
            return {"type": "tool_use", "name": name, "input": args}

        self.write(
            turn("assistant", tool("Shell", command="echo sample")),
            turn("assistant", tool("Read", path="notes.md")),
            turn("assistant", {"type": "text", "text": "看过了"}),
            {"type": "turn_ended", "status": "success"},
            turn("user", {"type": "text", "text": "再来"}),
            turn("assistant", tool("Grep", pattern="sample", path=".")),
        )
        tools = [item["tool"] for item in read_page("cursor-agent", self.path)["messages"]
                 if item["type"] == "tool_call"]
        self.assertEqual([item["status"] for item in tools], ["ok", "ok", "pending"])
        self.assertEqual(tools[0]["summary"], "跑命令 echo sample")
        failed = self.path.with_name("failed.jsonl")
        self.write(turn("assistant", tool("Shell", command="false")),
                   {"type": "turn_ended", "status": "error"}, path=failed)
        self.assertEqual(read_page("cursor-agent", failed)["messages"][0]["tool"]["status"], "failed")

    def test_cursor_log_supplies_the_model_and_the_open_turn(self):
        chat = self.path.parent / "seat-sample"
        chat.mkdir()
        record = chat / "seat-sample.jsonl"
        self.write({"role": "user", "message": {"content": [text("开始")]}}, path=record)
        logs = self.path.parent / "cursor-logs"
        logs.mkdir()
        rows = [
            {"type": "start", "ts": 1700000100, "model": "fixture-4.7-high", "chat": "seat-sample", "name": "seat"},
            {"type": "tool", "ts": 1700000110, "tool": "readToolCall", "chat": "seat-sample", "name": "seat",
             "usage": {"outputTokens": 320}},
        ]
        (logs / "seat.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                                         encoding="utf-8")
        with patch.dict(os.environ, {"FLEET_CURSOR_LOG_DIR": str(logs)}):
            page, _, settings = LiveLog().read("cursor-agent", record, None, None, 20, None)
        self.assertEqual(settings, {"model": "fixture-4.7-high", "effort": None})
        self.assertEqual(page["activity"], {
            "working": True, "since": 1700000100.0, "tokens": 320, "action": "reading", "verb": "读文件…",
        })
        with (logs / "seat.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "result", "ts": 1700000120, "chat": "seat-sample", "ok": True,
                                     "usage": {"outputTokens": 400}}, ensure_ascii=False) + "\n")
        with patch.dict(os.environ, {"FLEET_CURSOR_LOG_DIR": str(logs)}):
            done, _, settings = LiveLog().read("cursor-agent", record, None, None, 20, None)
        self.assertEqual(done["activity"], {"working": False, "since": None, "tokens": None})
        self.assertEqual(settings["model"], "fixture-4.7-high")

    def test_queue_cache_skips_unchanged_files_and_rereads_when_they_change(self):
        def ops(*texts):
            rows = []
            for body in texts:
                rows.append({"type": "queue-operation", "operation": "enqueue", "content": body, "timestamp": stamp(1)})
                rows.append({"type": "queue-operation", "operation": "dequeue", "timestamp": stamp(2)})
                rows.append({"type": "user", "timestamp": stamp(3),
                             "message": {"role": "user", "content": [text(body)]}})
            return rows

        waiting = self.path.with_name("waiting.jsonl")
        self.write({"type": "queue-operation", "operation": "enqueue", "content": "还在队列里", "timestamp": stamp(1)},
                   path=waiting)
        self.assertEqual(queue_taken(waiting), [])

        self.write(*ops("第一句"))
        self.assertEqual([body for _, body in queue_taken(self.path)], ["第一句"])
        with patch.object(Path, "open", side_effect=AssertionError("unchanged file must not be opened")):
            self.assertEqual([body for _, body in queue_taken(self.path)], ["第一句"])
            self.assertEqual(queue_taken(waiting), [])

        self.write(*ops("第二句"))
        self.assertEqual([body for _, body in queue_taken(self.path)], ["第一句", "第二句"])

        other = self.path.with_name("other.jsonl")
        self.write(*ops("另一份"), path=other)
        self.assertEqual([body for _, body in queue_taken(other)], ["另一份"])
        with patch.object(Path, "open", side_effect=AssertionError("cached files must not be opened")):
            self.assertEqual([body for _, body in queue_taken(self.path)], ["第一句", "第二句"])
            self.assertEqual([body for _, body in queue_taken(other)], ["另一份"])

        self.path.write_bytes(b"")
        self.write(*ops("改写后"))
        self.assertEqual([body for _, body in queue_taken(self.path)], ["改写后"])

        codex = self.path.with_name("codex.jsonl")
        self.write({"type": "event_msg", "timestamp": stamp(3),
                    "payload": {"type": "user_message", "message": "你好"}}, path=codex)
        self.assertEqual([body for _, body in codex_taken(codex)], ["你好"])
        with patch.object(Path, "open", side_effect=AssertionError("unchanged codex log must not be opened")):
            self.assertEqual([body for _, body in codex_taken(codex)], ["你好"])
        self.write({"type": "event_msg", "timestamp": stamp(4),
                    "payload": {"type": "user_message", "message": "又来一句"}}, path=codex)
        self.assertEqual([body for _, body in codex_taken(codex)], ["你好", "又来一句"])

    def test_popall_is_not_taken_until_a_later_user_message(self):
        def op(operation, content, at):
            row = {"type": "queue-operation", "operation": operation, "timestamp": stamp(at)}
            if content:
                row["content"] = content
            return row

        def said(body, at):
            return {"type": "user", "timestamp": stamp(at),
                    "message": {"role": "user", "content": [text(body)]}}

        held = self.path.with_name("held.jsonl")
        self.write(op("enqueue", "拖回来的一句", 10), op("popAll", "拖回来的一句", 12), path=held)
        self.assertEqual(queue_taken(held), [])

        sent = self.path.with_name("sent.jsonl")
        self.write(op("enqueue", "拖回来的一句", 10), op("popAll", "拖回来的一句", 12),
                   said("拖回来的一句", 20), path=sent)
        self.assertEqual(queue_taken(sent), [(iso_ns(stamp(20)), "拖回来的一句")])

        gone = self.path.with_name("gone.jsonl")
        self.write(op("enqueue", "照旧收走", 10), op("dequeue", "", 12), path=gone)
        self.assertEqual(queue_taken(gone), [])
        followed = self.path.with_name("followed.jsonl")
        self.write(op("enqueue", "照旧收走", 10), op("dequeue", "", 12), said("照旧收走", 13), path=followed)
        self.assertEqual([body for _, body in queue_taken(followed)], ["照旧收走"])

        longer = self.path.with_name("longer.jsonl")
        self.write(op("enqueue", "拖回来的一句", 10), op("popAll", "拖回来的一句", 12),
                   said("先看这句\n拖回来的一句", 20), path=longer)
        self.assertEqual([body for _, body in queue_taken(longer)], ["拖回来的一句"])

        short = self.path.with_name("short.jsonl")
        self.write(op("enqueue", "好", 10), op("popAll", "好", 12),
                   said("好了这版能看清", 20), path=short)
        self.assertEqual(queue_taken(short), [])

        prompt = self.path.with_name("prompt.jsonl")
        self.write(op("enqueue", "拖回来的一句", 10), op("popAll", "拖回来的一句", 12),
                   {"type": "attachment", "timestamp": stamp(14),
                    "attachment": {"type": "queued_command", "prompt": "拖回来的一句", "commandMode": "prompt",
                                   "origin": {"kind": "human"}}},
                   path=prompt)
        self.assertEqual(queue_taken(prompt), [])

    def test_dequeue_follows_the_next_user_line_not_the_oldest_enqueue(self):
        def op(operation, content, at):
            row = {"type": "queue-operation", "operation": operation, "timestamp": stamp(at)}
            if content:
                row["content"] = content
            return row

        def said(body, at):
            return {"type": "user", "timestamp": stamp(at),
                    "message": {"role": "user", "content": [text(body)]}}

        stale = "陈旧入队还没被弹出"
        real = "紧跟出队的这句才算送到"
        log = self.path.with_name("stale-dequeue.jsonl")
        self.write(op("enqueue", stale, 10), op("enqueue", real, 11), op("dequeue", "", 12), path=log)
        self.assertEqual(queue_taken(log), [])
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(said(real, 13), ensure_ascii=False) + "\n")
        self.assertEqual([body for _, body in queue_taken(log)], [real])


class DeliveredFileTests(unittest.TestCase):
    def test_only_visible_assistant_text_reports_a_local_regular_document(self):
        from unittest.mock import patch
        import os
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}):
            root = Path(tmp).resolve()
            file = root / "Final (一).HTML"
            file.touch()
            draft = root / "draft.src.html"
            draft.touch()
            executable = root / "run.png"
            executable.touch(mode=0o755)
            script = root / "run.sh"
            script.touch()
            alias = root / "alias.html"
            alias.symlink_to(script)
            (root / "folder.pdf").mkdir()
            raw = str(root / "second file.svg")
            Path(raw).touch()
            displayed = f"📄 [open](<~/{file.name}>)，{raw}。"
            rejected = (f"`{root}/absent.pdf` {script} {executable} {alias} {root}/folder.pdf "
                        f"https://example.invalid{draft} //example.invalid{draft} file://{draft}")
            for vendor, rows in {
                "claude": [claude("assistant", {"type": "tool_use", "name": "Write",
                                                "input": {"file_path": str(draft)}}),
                           claude("user", text(str(draft))), claude("assistant", text(displayed + " " + rejected))],
                "codex": [codex("message", role="assistant", content=displayed)],
                "cursor-agent": [{"role": "assistant", "message": {"content": displayed}}],
            }.items():
                record = root / "session.jsonl"
                record.write_text("".join(json.dumps(row) + "\n" for row in rows))
                messages = read_page(vendor, record)["messages"]
                found = [f for msg in messages for f in msg.get("files", [])]
                self.assertEqual([f["path"] for f in found], [str(file), raw], vendor)
                self.assertEqual(displayed[found[0]["start"]:found[0]["end"]], f"[open](<~/{file.name}>)")


    def test_cursor_same_line_multi_tool_pagination_and_explicit_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            multi = root / "multi.jsonl"
            multi.write_text(json.dumps({
                "role": "assistant",
                "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a.py"}},
                    {"type": "tool_use", "id": "t2", "name": "read", "input": {"path": "b.py"}},
                ]},
            }) + "\n", encoding="utf-8")
            p1 = read_page("cursor-agent", multi, after=True, limit=1)
            self.assertEqual([(m["type"], m["tool"]["call_id"], m["tool"]["status"]) for m in p1["messages"]],
                             [("tool_call", "t1", "pending")])
            p2 = read_page("cursor-agent", multi, after=p1["after"], limit=1)
            self.assertEqual([(m["type"], m["tool"]["call_id"], m["tool"]["status"]) for m in p2["messages"]],
                             [("tool_call", "t2", "pending")])
            with multi.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"role": "assistant", "message": {"content": "都读完了"}}) + "\n")
            p3 = read_page("cursor-agent", multi, after=p2["after"], limit=10)
            self.assertEqual([(m["type"], m["text"]) for m in p3["messages"]], [("text", "都读完了")])
            full = read_page("cursor-agent", multi)
            self.assertEqual(
                [(m["type"], m.get("tool", {}).get("call_id"), m.get("tool", {}).get("status")) for m in full["messages"]],
                [("tool_call", "t1", "ok"), ("tool_call", "t2", "ok"), ("text", None, None)],
            )

            explicit = root / "explicit.jsonl"
            explicit.write_text(json.dumps({
                "role": "assistant",
                "message": {"content": [{"type": "tool_use", "id": "c-fail", "name": "bash", "input": {"command": "exit 1"}}]},
            }) + "\n", encoding="utf-8")
            e1 = read_page("cursor-agent", explicit)
            self.assertEqual(e1["messages"][0]["tool"]["status"], "pending")
            with explicit.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "role": "user",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "c-fail", "is_error": True, "content": "boom"}]},
                }) + "\n")
                handle.write(json.dumps({"role": "assistant", "message": {"content": "执行失败了"}}) + "\n")
            e2 = read_page("cursor-agent", explicit, after=e1["after"])
            results = [m for m in e2["messages"] if m["type"] == "tool_result"]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["tool"]["status"], "failed")
            self.assertIn("boom", results[0]["tool"]["preview"])
            full = read_page("cursor-agent", explicit)
            self.assertEqual(full["messages"][0]["tool"]["status"], "failed")

    def test_claude_taken_handles_direct_user_turns_and_deduplicates_dequeue_plus_user(self):
        from sessions.transcript import claude_taken
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "claude-direct.jsonl"
            log.write_text(
                json.dumps({"type": "queue-operation", "operation": "enqueue", "content": "same", "timestamp": stamp(10)}) + "\n"
                + json.dumps({"type": "queue-operation", "operation": "dequeue", "timestamp": stamp(11)}) + "\n"
                + json.dumps({"type": "user", "timestamp": stamp(12), "message": {"role": "user", "content": [text("same")]}}) + "\n"
                + json.dumps({"type": "user", "timestamp": stamp(20), "message": {"role": "user", "content": [text("direct only")]}}) + "\n",
                encoding="utf-8",
            )
            # dequeue + user for "same" collapses into one occurrence; direct user turn is also emitted.
            self.assertEqual(
                claude_taken(log),
                [(iso_ns(stamp(12)), "same"), (iso_ns(stamp(20)), "direct only")],
            )
            # queue_taken preserves its queue-operation-only semantics.
            self.assertEqual(queue_taken(log), [(iso_ns(stamp(11)), "same")])


if __name__ == "__main__":
    unittest.main()
