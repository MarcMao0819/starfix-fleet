import http.client
import io
import json
import os
import struct
import subprocess
import sys
import time
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from datetime import datetime, timezone
from contextlib import nullcontext

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
from sessions.iterm_process import _session_from_args
from sessions import member_transcript as members
from sessions.member_activity import MemberActivity


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def agy_test_worker(db_path, fault):
    import sqlite3
    copy = members.agy_reader.copy_file

    def copy_during_write(source, dest):
        copy(source, dest)
        if source == Path(db_path):
            with sqlite3.connect(source) as writer:
                writer.execute("INSERT INTO steps DEFAULT VALUES")

    def fail_read(*args, **kwargs):
        raise AssertionError("测试消息正文", db_path)

    failure = (patch.object(members, "read_page", fail_read) if fault == "assertion" else
               patch.object(members.agy_reader, "copy_file", copy_during_write))
    with failure, patch.object(server.BoardProcesses, "list", return_value=[]):
        server.transcript_worker_main()


class TranscriptApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.table = root / "roster.json"
        self.table.write_text(json.dumps({
            "sample": {"backend": "tmux", "session": "pane", "vendor": "claude", "agent_session": "sample"},
            "pending": {"backend": "tmux", "import_token": ""},
            "unknown": {"vendor": "unsupported"},
        }))
        self.records = root / "records"
        self.old = self.records / "demo" / "sample.jsonl"
        self.old.parent.mkdir(parents=True)
        self.new = self.old.with_name("next.jsonl")
        for path, label in [(self.old, "old"), (self.new, "new")]:
            self.write(path, label + " before", label + " latest")
        self.live = None
        roots = patch.object(members.catalog, "roots", lambda: {"claude": self.records, "codex": root / "codex"})
        roots.start()
        self.addCleanup(roots.stop)
        self.paths = dict(root=root, fleet_table=self.table, demo=False)

        class Handler(server.Handler):
            paths = dict(self.paths, activator=root/"tasks.json", snapshot=root/"snapshot.txt", steward=root/"status.json")
            member_activity = SimpleNamespace(read=lambda _, **kwargs: ({}, False))
            deliveries = server.FileDeliveries()
            transcript = members.MemberTranscript(self.paths, lambda *_: self.live)

        self.handler = Handler
        self.transcript = Handler.transcript
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()

        def cleanup():
            httpd.shutdown()
            thread.join()
            httpd.server_close()

        self.addCleanup(cleanup)

    def test_board_publishes_sampled_iterm_idle_for_deferred_worker(self):
        root = self.paths["root"]
        (root / ".send-queue").mkdir()
        self.table.write_text(json.dumps({"pilot": {"backend": "iterm", "iterm": "sample-id", "vendor": "claude"}}))
        row = dict(backend="iterm", endpoint="sample-id", at=time.time_ns())
        states = [({"pilot": {"status": status}}, False) for status in ("busy", "idle", "idle", "idle")]
        rule = "─" * 50
        draft = [rule, "❯ draft", rule, "  ? for shortcuts"]
        empty = [rule, "❯ ", rule, "  ? for shortcuts"]
        with patch.object(self.handler.member_activity, "read", side_effect=states) as read, \
                patch.object(server._iterm_tabs, "peek_screen", side_effect=[draft, None, empty]), \
                patch.object(server._iterm_tabs, "screen", side_effect=AssertionError("new reader")):
            for index in range(len(states)):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
                try:
                    conn.request("GET", "/api/board")
                    response = conn.getresponse()
                    response.read()
                    self.assertEqual(response.status, 200)
                finally:
                    conn.close()
                signal = server.deferred_send.idle_signal(root, row)
                self.assertEqual(signal is not None, index == 3)
            self.assertEqual(read.call_count, 4)

    def test_disabled_desktop_members_never_open_the_provider(self):
        self.table.write_text(json.dumps({
            'codex': {'backend': 'codex-desktop', 'execution_location':'local', 'agent_session':'one'},
            'cursor': {'backend': 'cursor-desktop', 'execution_location':'local', 'agent_session':'two'},
        }))
        prefs = {'fleet.feature.codexDesktop': False, 'fleet.feature.cursorDesktop': False}
        providers = members.desktops.PROVIDERS
        with patch.object(server.fleet_features, 'choice', side_effect=lambda key: prefs.get('fleet.feature.' + key)), \
                patch.object(providers['codex'], 'read') as codex, patch.object(providers['cursor'], 'read') as cursor:
            self.assertEqual(self.transcript.entries()[0], {})
            self.transcript.page('member=codex')
            self.transcript.page('member=cursor')
            codex.assert_not_called()
            cursor.assert_not_called()
            prefs['fleet.feature.cursorDesktop'] = True
            self.assertEqual(set(self.transcript.entries()[0]), {'cursor'})

    def write(self, path, *texts):
        with path.open("a", encoding="utf-8") as file:
            for text in texts:
                file.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")

    def api(self, headers=None, **args):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", "/api/transcript?" + urlencode(args), headers=headers or {})
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if response.status != 403 else None
        finally:
            connection.close()

    def batch(self, items, headers=None, **params):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", "/api/transcripts?" + urlencode({"batch": json.dumps(items), **params}),
                               headers=headers or {})
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if response.status != 403 else None
        finally:
            connection.close()

    def test_tail_before_after_and_switch(self):
        status, last = self.api(member="sample", limit=1)
        self.assertEqual(status, 200)
        self.assertEqual(last["messages"][0]["text"], "old latest")
        status, older = self.api(member="sample", before=last["before"])
        self.assertEqual(status, 200)
        self.assertEqual(older["messages"][0]["text"], "old before")
        self.write(self.old, "appended")
        _, increment = self.api(member="sample", after=last["after"])
        self.assertEqual([m["text"] for m in increment["messages"]], ["appended"])
        self.live = ("claude", self.new)
        with patch.object(members, "PROBE_SECONDS", 0):
            self.transcript.cache.clear()
            _, switched = self.api(member="sample", after=increment["after"])
            self.assertEqual([m["type"] for m in switched["messages"]], ["notice", "text", "text"])
            self.assertEqual(switched["messages"][1]["text"], "new before")
            self.live = None
            _, unchanged = self.api(member="sample", after=switched["after"])
            self.assertEqual(unchanged["messages"], [])

    def test_file_deliveries_baseline_retry_version_and_history(self):
        file = self.old.parent / "sample.html"
        file.touch()
        def reply(time_text=None):
            row = {"type": "assistant", "message": {"role": "assistant", "content": str(file)}}
            if time_text:
                row["timestamp"] = time_text
            with self.old.open("a") as handle:
                handle.write(json.dumps(row) + "\n")

        def deliveries(tick=0):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            try:
                conn.request("GET", "/api/board?deliveries_after=" + str(tick))
                return json.load(conn.getresponse())["deliveries"]
            finally:
                conn.close()

        reply(stamp(1))
        reply()  # Cursor-style history with no timestamp
        _, initial = self.batch([{"member": "sample"}])
        first = initial["members"]["sample"]
        self.assertEqual(deliveries(), [])
        self.assertEqual(first["messages"][-1]["files"][0]["path"], str(file))
        reply()
        request = [{"member": "sample", "after": first["after"]}]
        _, new = self.batch(request)
        self.batch(request)
        self.assertEqual(len(deliveries()), 1)
        event = deliveries()[0]
        self.assertEqual((event["member"], event["path"]), ("sample", str(file)))
        reply()
        self.batch([{"member": "sample", "after": new["members"]["sample"]["after"]}])
        self.assertEqual(deliveries(event["tick"]), [])
        os.utime(file, ns=(1, 1))
        self.api(member="sample", before=new["members"]["sample"]["before"])
        self.batch([{"member": "sample"}])
        self.assertEqual(deliveries(event["tick"]), [])
        reply(stamp(time.time()))
        self.batch([{"member": "sample"}])
        self.assertEqual(len(deliveries(event["tick"])), 1)

    def test_batch_streamed_agy_reply_can_finish_with_a_file_link(self):
        from sessions.test_agy import assistant_step, conversation
        import sqlite3
        record = self.records / "stream.db"
        now = int(time.time()) + 1
        file = self.records / "final.pdf"
        file.touch()
        conversation(record, [(0, 15, 8, assistant_step("working", now, status=8))])
        self.live = ("agy", record)
        self.table.write_text(json.dumps({"sample": {"vendor": "agy"}}))
        with patch.object(members.catalog.sources, "agy_root", return_value=self.records):
            _, first = self.batch([{"member": "sample"}])
            initial = first["members"]["sample"]
            final_text = "finished " + str(file)
            with sqlite3.connect(record) as db:
                db.execute("UPDATE steps SET status=3,step_payload=?", (assistant_step(final_text, now),))
            request = [{"member": "sample", "after": initial["after"]}]
            _, second = self.batch(request)
            final = second["members"]["sample"]["messages"]
            self.assertEqual([(m["id"], m["text"]) for m in final], [(initial["messages"][0]["id"], final_text)])
            self.batch(request)
            self.assertEqual([event["path"] for event in self.handler.deliveries.since(0)], [str(file)])
            # A re-bound member can switch vendors while an agy reply is still open.
            self.live = ("claude", self.old)
            self.table.write_text(json.dumps({"sample": {"vendor": "claude"}}))
            _, rebound = self.batch(request)
            self.assertTrue(rebound["members"]["sample"]["switched"])

    def test_cursor_file_reported_between_launch_and_first_pull(self):
        from sessions.transcript import read_page
        record = self.old.with_name("cursor.jsonl")
        files = [self.old.with_name(name) for name in ("old.svg", "new.pdf")]
        for file in files:
            file.touch()
        def append(file):
            with record.open("a") as handle:
                handle.write(json.dumps({"role": "assistant", "message": {"content": str(file)}}) + "\n")

        append(files[0])
        events = server.FileDeliveries()
        with patch.object(server, "pinned_record", return_value=("cursor-agent", record)):
            events.baseline_cursor({"sample": {"vendor": "cursor"}})
        append(files[1])
        events.observe({"sample": read_page("cursor-agent", record)})
        self.assertEqual([event["path"] for event in events.since(0)], [str(files[1])])

    def test_script_sends_ride_along_with_the_batch(self):
        items = [{"member": "sample", "limit": 1}]
        self.assertNotIn("sends", self.batch(items)[1])                       # 没要就不带
        self.assertEqual(self.batch(items, sends_after="")[1]["sends"], {"after": "0", "events": []})
        server.send_feed.note(self.paths["root"], id="q-1", status="queued", to="sample", text="排着的一句", at=5, **{"from": ""})
        first = self.batch(items, sends_after="")[1]["sends"]                 # 头一回只给起点，不翻旧账
        self.assertEqual(first, {"after": "5", "events": []})
        server.send_feed.note(self.paths["root"], id="q-1", status="recalled", at=9, **{"from": "sample"})
        status, page = self.batch(items, sends_after=first["after"])
        self.assertEqual((status, page["sends"]), (200, {"after": "9", "events": [{"id": "q-1", "status": "recalled", "from": "sample"}]}))
        self.assertEqual(self.batch(items, sends_after="9")[1]["sends"]["events"], [])
        self.assertEqual(self.batch(items, sends_after="junk")[1]["sends"], {"after": "9", "events": []})

    def test_client_send_projects_on_cold_board_without_changing_transcripts(self):
        root = self.paths["root"]
        chat = dict(ts=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), to="Pilot", text="同一句", **{"from": "负责人"})
        rows = [dict(chat, deliveryId=ident, recipientKey="sample") for ident in ("say-one", "say-two")]
        (root / "owner-chat.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [*rows, chat]))
        items = [{"member": "sample", "limit": 1}]
        _, baseline = self.batch(items)
        first = dict(id="say-one", status="delivered", source="client", to="sample")
        second = dict(id="say-two", status="queued", source="client", to="sample", text="同一句")
        server.send_feed.note(root, at=5, **first)
        server.send_feed.note(root, at=9, **second)

        def snapshot():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            try:
                conn.request("GET", "/api/board")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                return json.load(response)
            finally:
                conn.close()

        expected = [dict(rows[0], deliveryStatus="delivered"), dict(rows[1], deliveryStatus="queued"), chat]
        self.assertEqual(snapshot()["chat"], expected)
        with patch.object(server.board, "_CHAT_CACHE", {}), patch.object(server.send_feed, "_seen", {}):
            self.assertEqual(snapshot()["chat"], expected)
        status, batch = self.batch(items, sends_after="0")
        self.assertEqual(status, 200)
        self.assertEqual(batch.pop("sends"), {"after": "9", "events": [first, second]})
        self.assertEqual(batch, baseline)
        self.assertNotIn("sends", snapshot())

    def test_query_validation_empty_and_local_host(self):
        for query in ({}, {"member": "sample", "limit": 0}, {"member": "sample", "after": "junk"},
                      {"member": "sample", "before": "a", "after": "b"}):
            self.assertEqual(self.api(**query)[0], 400)
        for member in ("missing", "unknown", "pending"):
            status, empty = self.api(member=member)
            self.assertEqual(status, 200)
            self.assertEqual(empty["messages"], [])
            self.assertTrue(empty["reason"])
        self.assertEqual(self.api({"Host": "outside.invalid"}, member="sample")[0], 403)
        self.paths["demo"] = True
        _, demo = self.api(member="sample")
        self.assertEqual(demo["messages"], [])

    def test_settings_follow_the_record_even_without_new_messages(self):
        _, initial = self.api(member="sample")
        self.assertEqual(initial["settings"]["can"], {"model": False, "effort": False, "handoff": True})
        self.assertNotIn("why_handoff", initial["settings"])
        self.assertIsNone(initial["settings"]["model"])
        self.assertEqual(initial["settings"]["why"],
                         "Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开。"
                         "Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开")
        with self.old.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"type": "api-request", "params": {
                "model": "sample-model", "output_config": {"effort": "low"}}}) + "\n")
        _, updated = self.api(member="sample", after=initial["after"])
        self.assertEqual(updated["messages"], [])
        self.assertEqual(updated["settings"]["model"], "sample-model")
        self.assertEqual(updated["settings"]["effort"], "low")
        _, missing = self.api(member="missing")
        self.assertFalse(missing["settings"]["can"]["handoff"])

    def test_codex_and_cursor_settings_are_read_only(self):
        rows = json.loads(self.table.read_text())
        rows.update({"other": {"vendor": "codex"}, "next": {"vendor": "cursor"}})
        self.table.write_text(json.dumps(rows))
        record = self.old.with_name("turn.jsonl")
        record.write_text(json.dumps({"type": "turn_context", "payload": {
            "model": "sample-model", "effort": "high"}}) + "\n")
        self.live = ("codex", record)
        _, codex = self.api(member="other")
        self.assertEqual(codex["settings"], {
            "model": "sample-model", "effort": "high",
            "can": {"model": False, "effort": False, "handoff": False},
            "why_handoff": "这类会话交接管家管不了",
            "why": "要在它自己的窗口里用 /model 选",
        })
        self.live = ("cursor-agent", record)
        _, cursor = self.api(member="next")
        self.assertEqual(cursor["settings"], {**codex["settings"], "model": None, "effort": None})
        # When a roster Claude member switches live to Codex with no matched record yet,
        # the real active_record resolver sets live_vendor='codex' so settings_payload reports Codex's hint.
        started = time.strftime(members.catalog.LSTART, time.localtime(time.time() - 10))
        synth_procs = SimpleNamespace(
            list=lambda: [
                members.fleet_import.Process(101, 101, 101, "ttys001", started, "codex", "codex"),
                members.fleet_import.Process(102, 102, 102, "ttys002", started, "claude", "claude --resume sample"),
            ],
            files=lambda _pid: (str(self.paths["root"]), []),
        )
        with patch.object(self.transcript, "probe", members.active_record), \
                patch.object(self.transcript, "processes", synth_procs), \
                patch.object(self.transcript, "tmux", {"pane": "ttys001", "other-pane": "ttys002"}), \
                patch.object(members, "process_codex_home", return_value=self.paths["root"] / "isolated-codex"):
            self.transcript.cache.clear()
            _, live_empty = self.api(member="sample")
            self.assertEqual(live_empty["settings"]["why"], "要在它自己的窗口里用 /model 选")

    def test_auto_handoff_supports_any_deliverable_terminal_and_cli(self):
        window = str(uuid.uuid4())
        rows = {
            "claude": {"backend": "iterm", "cmd": "claude --resume sample", "iterm": window},
            "short": {"backend": "iterm", "vendor": "claude", "iterm": window[:8]},
            "invalid": {"backend": "iterm", "vendor": "claude", "iterm": "x" * len(window)},
            "unknown": {"backend": "iterm", "iterm": window},
            "tmux_agy": {"backend": "tmux", "vendor": "agy", "session": "sec"},
            "tmux_codex": {"backend": "tmux", "vendor": "codex", "session": "crew"},
            "wez_cursor": {"backend": "wezterm", "vendor": "cursor"},
            "desktop": {"backend": "codex-desktop", "vendor": "codex"},
        }
        for vendor in ("codex", "cursor", "agy", "glm", "minimax"):
            rows[vendor] = {"backend": "iterm", "vendor": vendor, "iterm": window}
        self.table.write_text(json.dumps(rows))
        result = self.batch([{"member": key} for key in rows])[1]["members"]
        allowed = {"claude", "short", "tmux_agy", "tmux_codex", "wez_cursor", "codex", "cursor", "agy", "glm", "minimax"}
        for key, page in result.items():
            with self.subTest(member=key):
                self.assertIs(page["settings"]["can"]["handoff"], key in allowed)
                if key not in allowed:
                    self.assertEqual(page["settings"]["why_handoff"], "这类会话交接管家管不了")
        self.table.unlink()
        _, page = self.api(member="claude")
        self.assertIs(page["settings"]["can"]["handoff"], False)
        self.assertEqual(page["settings"]["why_handoff"], "这类会话交接管家管不了")

    def test_foreground_process_open_record_and_ambiguous_tab(self):
        Process = members.fleet_import.Process
        process = SimpleNamespace(
            list=lambda: [Process(1, 1, 1, "pane-a", "", "claude", "claude --resume sample"),
                          Process(2, 2, 1, "pane-a", "", "claude", "claude"),
                          Process(3, 3, 3, "pane-b", "", "claude", "claude")],
            files=lambda pid: (None, [str(self.new if pid == 1 else self.old)]),
        )
        tmux = SimpleNamespace(call=lambda *args: SimpleNamespace(returncode=0,
                               stdout="1|/dev/pane-a\n0|/dev/pane-b\n"))
        self.assertEqual(members.active_record({"backend": "tmux"}, "sample", process, tmux),
                         ("claude", self.new))
        tmux.call = lambda *args: SimpleNamespace(returncode=0, stdout="1|/dev/pane-a\n1|/dev/pane-b\n")
        self.assertIsNone(members.active_record({"backend": "tmux"}, "sample", process, tmux))

    def test_iterm_tab_prefix_has_to_name_one_tty(self):
        process_type = members.fleet_import.Process
        process = SimpleNamespace(
            list=lambda: [process_type(1, 0, 0, "??", "", "iTerm2", "iTerm2"),
                          process_type(2, 2, 2, "pane-a", "", "claude", "claude")],
            files=lambda pid: (None, [str(self.new)]),
        )
        row = {"backend": "iterm", "iterm": "abcdabcd"}
        tabs = [("abcdabcd-first", "pane-a"), ("unrelated", "pane-b")]
        with patch.object(members, "process_iterm_session", return_value=None), \
             patch.object(members._iterm_tabs, "peek", return_value=(tabs, False)):
            self.assertEqual(members.active_record(row, "sample", process), ("claude", self.new))
            tabs.append(("abcdabcd-second", "pane-b"))
            self.assertIsNone(members.active_record(row, "sample", process))

    def registry(self, pid, session, status, started):
        sessions = self.records.parent / "sessions"
        sessions.mkdir(exist_ok=True)
        (sessions / f"{pid}.json").write_text(json.dumps({
            "pid": pid, "sessionId": session, "status": status, "statusUpdatedAt": 1,
            "procStart": time.strftime(members.catalog.LSTART, time.gmtime(started))}))

    def test_claude_follows_the_conversation_after_clear(self):
        # The command line still names the conversation the process has left; its own record names the current one.
        current = self.old.with_name("current.jsonl")
        self.write(current, "after clear")
        started = int(time.time()) - 60
        Process = members.fleet_import.Process
        process = SimpleNamespace(
            list=lambda: [Process(7, 7, 7, "pane-a", time.strftime(members.catalog.LSTART, time.localtime(started)),
                                  "claude", "claude --resume sample")],
            files=lambda pid: (None, [str(self.old)]),
        )
        tmux = SimpleNamespace(call=lambda *args: SimpleNamespace(returncode=0, stdout="1|/dev/pane-a\n"))
        self.assertEqual(members.active_record({"backend": "tmux"}, "sample", process, tmux), ("claude", self.old))
        self.registry(7, "current", "idle", started)
        self.assertEqual(members.active_record({"backend": "tmux"}, "sample", process, tmux), ("claude", current))

    def test_board_finds_each_members_conversation_now(self):
        # One lookup for the whole roster: tab -> terminal -> Claude process -> the conversation it is on now.
        started = int(time.time()) - 60
        Process = members.fleet_import.Process
        when = time.strftime(members.catalog.LSTART, time.localtime(started))
        procs = [Process(1, 0, 0, "??", "", "iTerm2", "iTerm2"),
                 Process(7, 7, 7, "pane-a", when, "claude", "claude --resume sample"),
                 Process(8, 8, 8, "pane-c", when, "claude", "claude")]
        self.registry(7, "after-clear", "busy", started)
        self.registry(8, "tmux-one", "idle", started)
        table = {"lead": {"backend": "iterm", "iterm": "abcdabcd", "agent_session": "sample"},
                 "gone": {"backend": "iterm", "iterm": "ffffffff", "agent_session": "after-clear"},
                 "side": {"backend": "tmux", "session": "side"}, "_meta": {}}
        processes = SimpleNamespace(list=lambda: procs)
        probe = MemberActivity()
        tmux = SimpleNamespace(sample=lambda _: nullcontext(({"side": ("%1", "pane-c")}, None)))
        # The tmux pane inherited the same iTerm environment. Its own registered pane still wins.
        with patch.object(members, "process_iterm_session", return_value="abcdabcd-first"), \
             patch.object(members._iterm_tabs, "peek", return_value=((), True)) as supplement, \
             patch.object(members._iterm_tabs, "screen", return_value=None):
            expected = {"lead": {"status": "busy", "since": 0, "pid": 7},
                        "side": {"status": "idle", "since": 0, "pid": 8}}
            self.assertEqual(probe.read(table, processes, tmux), (expected, True))
            supplement.assert_called_once()
            supplement.reset_mock()
            del table["gone"]
            self.assertEqual(probe.read(table, processes, tmux), (expected, False))
            supplement.assert_not_called()

    def test_iterm_probe_does_not_block_and_kills_the_timed_out_process(self):
        cache = members.ITermTabs()
        spawned = []
        def start_fixture():
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
            spawned.append(proc)
            return proc

        with patch.object(members, "start_tab_reader", side_effect=start_fixture) as start, \
             patch.object(members, "TAB_TIMEOUT", .5):
            started = time.monotonic()
            self.assertEqual(cache.get(), (None, True))
            self.assertLess(time.monotonic() - started, 0.2)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and cache.peek() != ((), True):
                time.sleep(.01)
            self.assertEqual(cache.get(), ((), True))
            start.assert_called_once()
            self.assertEqual(spawned[0].returncode, -9)

    def test_periodic_lookups_cache_failures_until_the_next_interval(self):
        probe = members.PeriodicProbe()
        with patch.object(members.time, "monotonic", return_value=100) as clock:
            lookup = Mock(side_effect=OSError)
            self.assertEqual(probe.read(lookup, []), [])
            clock.return_value += 60
            self.assertEqual(probe.read(lookup, []), [])
            lookup.assert_called_once()
            clock.return_value += 5
            self.assertEqual(probe.read(lambda: ["fresh"], []), ["fresh"])

    def test_resolved_tmux_probe_uses_one_process_and_the_fleet_socket(self):
        for socket, expected in [("/tmp/test socket", ["-S", "/tmp/test socket"]), ("", ["-L", "fleet"])]:
            with patch.dict(os.environ, {"FLEET_TMUX": "/test bin/tmux", "FLEET_TMUX_SOCKET": socket}), \
                 patch.object(members.fleet_import, "command", return_value=SimpleNamespace(
                     stdout="sample|1|1|/dev/ttys123\nother|1|0|/dev/ttys124\n", returncode=0)) as run:
                probe = members.BoardTmux()
                self.assertEqual(probe.active_ttys("sample"), {"ttys123"})
                self.assertFalse(probe.active_ttys("other"))
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][:5], ["/test bin/tmux", *expected, "-u", "list-panes"])
                self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_foreground_agents_are_classified_once_per_process_snapshot(self):
        processes = members.BoardProcesses()
        proc = members.fleet_import.Process
        agent = proc(10, 4, 4, "tty", "", "codex", "codex")
        daemon = proc(11, 3, 0, "??", "", "shell", "shell")
        with patch.object(processes.source, "list", side_effect=[[agent, daemon], [daemon]]), \
             patch.object(members.time, "monotonic", return_value=100) as clock, \
             patch.object(members, "process_iterm_session", return_value="tab") as tab_lookup, \
             patch.object(members.fleet_import, "agent_args", wraps=members.fleet_import.agent_args) as args:
            self.assertEqual(processes.agents(need_tabs=False), ({10: "codex"}, []))
            tab_lookup.assert_not_called()
            for _ in range(4):
                self.assertEqual(processes.agents()[0], {10: "codex"})
            tab_lookup.assert_called_once_with(10)
            clock.return_value += members.PROCESS_SECONDS
            self.assertEqual(processes.agents(), ({}, []))
            args.assert_called_once_with(agent)

    def test_background_batch_never_refreshes_tabs(self):
        self.table.write_text(json.dumps({"sample": {"iterm": "tab", "backend": "iterm"}}))
        self.handler.worker = SimpleNamespace(ask=lambda *args: {"members": {}})
        with patch.object(members._iterm_tabs, "get", return_value=([], False)) as refresh:
            self.assertEqual(self.batch([{"member": "sample"}])[0], 200)
            self.assertEqual(self.batch([{"member": "sample"}], viewing="other")[0], 200)
            refresh.assert_not_called()
            self.assertEqual(self.batch([{"member": "sample"}], viewing="sample")[0], 200)
            refresh.assert_called_once()

    def test_script_errors_and_timeouts_explain_single_and_batch_failures(self):
        self.handler.worker = Mock()
        for error, status, text in ((RuntimeError("worker died"), 500, "读取失败"),
                                    (RuntimeError("worker timeout"), 504, "超时")):
            self.handler.worker.ask.side_effect = error
            for fetch in (lambda: self.api(member="sample"), lambda: self.batch([{"member": "sample"}])):
                actual, payload = fetch()
                self.assertEqual(actual, status)
                self.assertIn(text, payload["reason"])

    def test_tab_worker_reuses_one_pid_and_close_reaps_it(self):
        cache = members.ITermTabs()
        self.addCleanup(cache.close)
        code = "import os,sys; [print('[%d]' % os.getpid(), flush=True) for _ in sys.stdin]"
        with patch.object(members, "start_tab_reader", side_effect=lambda: subprocess.Popen(
                [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                start_new_session=True)) as start:
            cache.refresh()
            proc = cache.proc
            self.assertEqual(cache.peek(), ([proc.pid], False))
            cache.refresh()
            start.assert_called_once()
            cache.close()
            self.assertIsNotNone(proc.returncode)

    def test_process_arguments_only_supply_the_valid_iterm_environment_entry(self):
        session = str(uuid.UUID(int=1)).encode()
        argv = struct.pack("=i", 2) + b"/path/to/agent\0\0agent\0ITERM_SESSION_ID=misleading\0"
        environment = b"OTHER=one\0ITERM_SESSION_ID=w0t1p0:" + session + b"\0\0"
        self.assertEqual(_session_from_args(argv + environment), session.decode())
        self.assertIsNone(_session_from_args(argv + b"OTHER=ITERM_SESSION_ID=w0t1p0:" + session + b"\0\0"))

    def test_activity_while_working(self):
        path = self.old.with_name("working.jsonl")
        with path.open("w", encoding="utf-8") as file:
            for row in ({"type": "user", "timestamp": stamp(1_000_000_000),
                         "message": {"role": "user", "content": "do it"}},
                        {"type": "assistant", "timestamp": stamp(1_000_000_004),
                         "message": {"id": "r1", "role": "assistant", "usage": {"output_tokens": 70},
                                     "content": [{"type": "text", "text": "on it"}]}}):
                file.write(json.dumps(row) + "\n")
        self.live = ("claude", path)
        _, idle = self.api(member="sample")
        self.assertNotIn("activity", idle, "no record of the process: say nothing")
        self.transcript.cache.clear()
        self.registry(os.getpid(), "working", "busy", time.time())
        _, busy = self.api(member="sample")
        self.assertEqual(busy["activity"], {"working": True, "since": 1_000_000_000.0, "tokens": 70})
        self.registry(os.getpid(), "working", "idle", time.time())
        _, done = self.api(member="sample", after=busy["after"])
        self.assertEqual(done["activity"], {"working": False, "since": None, "tokens": None})

    def test_two_members_append_partial_and_replace_between_polls(self):
        rows = {key: {"backend": "iterm", "cmd": "claude", "agent_session": key}
                for key in ("sample", "next")}
        self.table.write_text(json.dumps(rows))
        def pull(last=None):
            items = [{"member": key, "after": last[key]["after"] if last else None} for key in rows]
            return self.batch(items)[1]["members"]
        def texts(pages, key):
            return [m["text"] for m in pages[key]["messages"] if m["type"] == "text"]
        first = pull()
        tail = json.dumps({"type": "user", "message": {"role": "user", "content": "finished"}}).encode()
        with self.old.open("ab") as handle:
            handle.write(tail[:-3])
        self.write(self.new, "append 1")
        partial = pull(first)
        self.assertEqual(texts(partial, "sample"), [])
        self.assertEqual(texts(partial, "next"), ["append 1"])
        with self.old.open("ab") as handle:
            handle.write(tail[-3:] + b"\n")
        self.write(self.new, "append 2")
        done = pull(partial)
        self.assertEqual(texts(done, "sample"), ["finished"])
        self.assertEqual(texts(done, "next"), ["append 2"])
        self.assertEqual(texts(pull(done), "sample"), [])

        # Same inode regrows beyond its old cursor before the next poll.
        inode = self.old.stat().st_ino
        self.old.write_bytes(b"")
        self.write(self.old, "reused inode" * 60, "fresh")
        self.assertEqual(self.old.stat().st_ino, inode)
        replacement = self.new.with_suffix(".replacement")
        self.write(replacement, "new inode")
        replacement.replace(self.new)
        reset = pull(done)
        for key, expected in [("sample", ["reused inode" * 60, "fresh"]), ("next", ["new inode"])]:
            self.assertTrue(reset[key]["switched"])
            self.assertEqual(texts(reset, key), expected)
            self.assertEqual(reset[key]["messages"][0]["type"], "notice")
        self.assertTrue(pull(done)["sample"]["switched"], "a second client still has the old cursor")
        self.assertFalse(pull(reset)["sample"]["messages"])
        self.old.write_bytes(b"")
        short = pull(reset)
        self.assertTrue(short["sample"]["switched"])
        self.write(self.old, "after truncation")
        self.assertEqual(texts(pull(short), "sample"), ["after truncation"])

    def test_history_and_current_metadata_use_separate_offsets(self):
        first = self.api(member="sample")[1]
        with self.old.open("a") as f:
            print(json.dumps({"type": "api-request", "params": {"model": "fresh"}}), file=f)
        self.write(self.old, "new")
        history = self.api(member="sample", before=first["before"])[1]
        self.assertEqual(history["settings"]["model"], "fresh")
        increment = self.batch([{"member": "sample", "after": first["after"]}])[1]["members"]["sample"]
        self.assertEqual([m["text"] for m in increment["messages"]], ["new"])
        self.assertEqual(increment["settings"]["model"], "fresh")
        self.old.write_bytes(b"")
        self.write(self.old, "other conversation")
        reset = self.api(member="sample", after=increment["after"])[1]
        self.assertTrue(reset["switched"])
        self.assertIsNone(reset["settings"]["model"])

    def test_member_lookup_error_keeps_cursor_for_batch_and_single_retry(self):
        after = self.api(member="sample")[1]["after"]
        with patch.object(self.transcript, "record", side_effect=RuntimeError("读取中断")):
            status, batch = self.batch([{"member": "sample", "after": after}, {"member": "pending"}])
            single, page = self.api(member="sample", after=after)
        self.assertEqual((status, single), (200, 200))
        self.assertEqual(batch["members"]["sample"], page)
        self.assertEqual(page["reason"], "成员的会话记录暂时不可读")
        self.assertEqual(page["after"], after)
        self.assertEqual(batch["members"]["pending"]["reason"], "成员未登记")

    def start_agy_worker(self, fault="snapshot", stderr=None):
        from sessions.test_agy import conversation
        root = self.table.parent
        db = root / ".gemini" / "antigravity-cli" / "conversations" / "writing.db"
        db.parent.mkdir(parents=True)
        conversation(db, [])
        self.records.rename(root / "projects")
        self.table.write_text(json.dumps({
            "writing": {"vendor": "agy", "agent_session": "writing"},
            "sample": {"vendor": "claude", "agent_session": "sample"},
        }))
        self.handler.paths.update(root=str(root), fleet_table=str(self.table))
        self.handler.worker = worker = server.TranscriptWorker()
        self.addCleanup(worker.close)
        script = "import sys, test_transcript_api as t; t.agy_test_worker(*sys.argv[1:])"
        worker.proc = subprocess.Popen(
            [sys.executable, "-c", script, str(db), fault], cwd=Path(__file__).parent,
            env=dict(os.environ, HOME=str(root), CLAUDE_CONFIG_DIR=str(root)),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, text=True)
        return worker

    def assert_repeated_agy_batch_isolated(self, worker):
        proc = worker.proc
        for _ in range(2):
            status, batch = self.batch([{"member": "sample"}, {"member": "writing"}])
            self.assertEqual(status, 200)
            self.assertEqual(batch["members"]["writing"]["reason"], "成员的会话记录暂时不可读")
            self.assertEqual(batch["members"]["sample"]["messages"][-1]["text"], "old latest")
            self.assertEqual(worker.retry_after, 0)
            self.assertIs(worker.proc, proc)
            self.assertIsNone(proc.poll())

    def test_repeated_agy_batch_errors_keep_worker_alive_without_cooldown(self):
        self.assert_repeated_agy_batch_isolated(self.start_agy_worker())

    def test_unexpected_agy_error_logs_only_type_and_location_once(self):
        log = self.table.parent / "worker.log"
        with log.open("w") as stderr:
            worker = self.start_agy_worker("assertion", stderr)
        self.assert_repeated_agy_batch_isolated(worker)
        self.assertRegex(log.read_text(), r"\A成员会话读取异常 AssertionError test_transcript_api\.py:\d+ fail_read\n\Z")

    def test_read_diagnostic_ignores_known_errors_and_expires_per_site(self):
        import sqlite3
        errors = [OSError(), sqlite3.OperationalError(), AssertionError(), TypeError(), KeyError(), AssertionError()]
        with patch.object(self.transcript, "one", side_effect=errors), \
                patch.object(members, "READ_DIAGNOSTIC_LIMIT", 2), \
                patch.object(members, "time") as clock, patch.object(sys, "stderr", io.StringIO()) as log:
            for now in (0, 1, 2, 3, 4, 63):
                clock.monotonic.return_value = now
                self.assertEqual(self.transcript.page("member=sample")["reason"], "成员的会话记录暂时不可读")
        self.assertEqual([line.split()[1] for line in log.getvalue().splitlines()],
                         ["AssertionError", "TypeError", "AssertionError"])

    def test_changing_agy_snapshot_does_not_interrupt_other_members_or_worker(self):
        worker = self.start_agy_worker()
        proc = worker.proc
        status, batch = self.batch([{"member": "writing"}, {"member": "sample"}])
        followup, page = self.api(member="sample", limit=1)
        self.assertEqual((status, followup), (200, 200))
        failed = batch["members"]["writing"]
        self.assertEqual(failed["reason"], "成员的会话记录暂时不可读")
        self.assertEqual(failed["messages"], [])
        self.assertEqual(failed["pending"], [])
        self.assertEqual(batch["members"]["sample"]["messages"][-1]["text"], "old latest")
        self.assertEqual(page["messages"][0]["text"], "old latest")
        self.assertEqual(self.api(member="writing")[1]["reason"], failed["reason"])
        self.assertIs(worker.proc, proc)
        self.assertIsNone(proc.poll())
        self.assertEqual(worker.retry_after, 0)

    def test_worker_history_uses_same_generation_as_batch_after_truncation(self):
        config = self.table.parent / "claude"
        path = config / "projects" / "project" / "sample.jsonl"
        path.parent.mkdir(parents=True)
        self.table.write_text(json.dumps({"sample": {"vendor": "claude", "agent_session": "sample"}}))
        self.write(path, "a long old message " * 10)
        self.handler.paths.update(root=str(self.table.parent), fleet_table=str(self.table))
        self.handler.worker = worker = server.TranscriptWorker()
        self.addCleanup(worker.close)
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config)}):
            _, old = self.batch([{"member": "sample"}])
            after = old["members"]["sample"]["after"]
            path.write_bytes(b"")
            self.write(path, "one", "two", "three")
            _, new = self.batch([{"member": "sample", "after": after, "limit": 1}])
            page = new["members"]["sample"]
            self.assertTrue(page["switched"])
            status, earlier = self.api(member="sample", before=page["before"])
            self.assertEqual(status, 200)
            self.assertEqual([m["text"] for m in earlier["messages"]], ["one", "two"])
            self.assertEqual(self.api(member="sample", after=page["after"])[1]["messages"], [])

    def test_questions_worker_reuses_board_panes_processes_and_open_files(self):
        root = self.table.parent
        record = root / "sessions" / f"rollout-fixture-{uuid.uuid4()}.jsonl"
        record.parent.mkdir()
        call = {"type": "function_call", "call_id": "one", "name": "request_user_input",
                "arguments": json.dumps({"questions": [{"id": "choice", "question": "Proceed?"}]})}
        record.write_text(json.dumps({"type": "response_item", "payload": call}) + "\n")
        self.table.write_text(json.dumps({"direct": {"backend": "tmux", "cmd": "unset NO_COLOR; exec codex"}}))
        proc = members.fleet_import.Process(42, 42, 42, "tty-test", "", "codex", "codex")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.agents.return_value = ({42: "codex"}, [])
        processes.open_files.return_value = {42: (None, [str(record)])}
        worker = server.TranscriptWorker(processes)
        self.addCleanup(worker.close)
        paths = {"root": str(root), "fleet_table": str(self.table)}
        with patch.dict(os.environ, {"CODEX_HOME": str(root), "CLAUDE_CONFIG_DIR": str(root / "claude")}):
            for _ in range(2):
                question, = worker.ask("questions", paths, pane_ttys={"direct": "tty-test"})
                self.assertEqual((question["asker_key"], question["question"]), ("direct", "Proceed?"))
        processes.list.assert_called_once_with()
        processes.open_files.assert_called_once_with(pids=[42], timeout=10)

    def test_worker_returns_a_batch_outside_this_process(self):
        worker = server.TranscriptWorker()
        self.addCleanup(worker.close)
        status_query = urlencode({"batch": json.dumps([{"member": "sample", "limit": 1}], ensure_ascii=False)})
        payload = worker.ask(status_query, {"root": str(self.paths["root"]), "demo": True, "fleet_table": None})
        self.assertEqual(payload["members"]["sample"]["messages"], [])
        self.assertTrue(worker.proc and worker.proc.poll() is None)

    def test_batch_returns_each_member_and_reads_only_the_new_tail(self):
        blob = (json.dumps({"type": "user", "message": {"role": "user", "content": "旧" * 40}}) + "\n").encode()
        self.old.write_bytes(blob * 4000)
        other = self.old.with_name("other.jsonl")
        self.write(other, "另一位")
        rows = json.loads(self.table.read_text())
        rows["other"] = {"backend": "tmux", "session": "other", "vendor": "claude", "agent_session": "other"}
        self.table.write_text(json.dumps(rows))
        self.live = None

        def probe(row, key, *_args):
            if key == "other":
                return ("claude", other)
            return ("claude", self.old)

        self.transcript.probe = probe
        self.transcript.cache.clear()
        status, first = self.batch([{"member": "sample", "limit": 1}, {"member": "other"}])
        self.assertEqual(status, 200)
        self.assertEqual(first["members"]["sample"]["messages"][0]["text"], "旧" * 40)
        self.assertEqual(first["members"]["other"]["messages"][0]["text"], "另一位")
        self.write(self.old, "新的一句")
        import sessions.transcript as transcript
        read = []
        real_open = open

        def spy(path, mode="rb", *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            if os.path.realpath(path) == os.path.realpath(self.old):
                for name in ("read", "readline"):
                    original = getattr(handle, name)

                    def counted(*a, _original=original, **k):
                        data = _original(*a, **k)
                        read.append(len(data) if isinstance(data, (bytes, str)) else 0)
                        return data

                    setattr(handle, name, counted)
            return handle

        transcript.open = spy
        try:
            status, second = self.batch([
                {"member": "sample", "after": first["members"]["sample"]["after"]},
                {"member": "other", "after": first["members"]["other"]["after"]},
                {"member": "unknown"},
            ])
        finally:
            del transcript.open
        self.assertEqual(status, 200)
        self.assertEqual([item["text"] for item in second["members"]["sample"]["messages"]], ["新的一句"])
        self.assertEqual(second["members"]["other"]["messages"], [])
        self.assertTrue(second["members"]["unknown"]["reason"])
        self.assertGreater(self.old.stat().st_size, 500_000)
        self.assertLess(sum(read), self.old.stat().st_size / 2)
        self.assertEqual(self.batch([])[0], 400)
        self.assertEqual(self.batch([{"member": "sample"}] * 33)[0], 400)
        self.assertEqual(self.batch([{"member": "sample", "after": "坏的"}],)[0], 200)
        self.assertEqual(self.batch([{"member": "sample"}], {"Host": "outside.invalid"})[0], 403)
        self.paths["demo"] = True
        _, demo = self.batch([{"member": "sample"}])
        self.assertEqual(demo["members"]["sample"]["messages"], [])

    def test_terminal_question_is_listed_without_an_open_member_page(self):
        root = self.table.parent
        record = root / "sessions" / f"rollout-fixture-{uuid.uuid4()}.jsonl"
        record.parent.mkdir()
        call = {"type": "function_call", "call_id": "one", "name": "request_user_input",
                "arguments": json.dumps({"questions": [{"id": "choice", "question": "Proceed?"}]})}
        record.write_text(json.dumps({"type": "response_item", "payload": call}) + "\n")
        row = {"backend": "tmux", "cmd": "unset NO_COLOR; exec codex"}
        self.table.write_text(json.dumps({"direct": row}))
        proc = members.fleet_import.Process(42, 42, 42, "tty-test", "", "codex", "codex")
        processes = Mock()
        processes.list.return_value = [proc]
        processes.agents.return_value = ({42: "codex"}, [])
        processes.open_files.return_value = {42: (None, [str(record)])}
        worker = server.TranscriptWorker(processes)
        self.addCleanup(worker.close)
        board = server.BoardQuestions(worker, {"root": str(root), "fleet_table": str(self.table)})
        self.addCleanup(board.close)
        table = {"direct": row}
        with patch.dict(os.environ, {"CODEX_HOME": str(root), "CLAUDE_CONFIG_DIR": str(root / "claude")}), \
                patch.object(server._iterm_tabs, "peek", return_value=None):
            self.assertEqual(board.snapshot(table, {"direct": "tty-test"}), [])
            self.assertIsNotNone(board.future)
            board.future.result(timeout=5)
            listed = board.snapshot(table, {"direct": "tty-test"})
        self.assertEqual([(q["asker_key"], q["question"]) for q in listed], [("direct", "Proceed?")])

    def test_question_scan_does_not_reread_an_unchanged_record(self):
        root = self.table.parent
        record = root / "sessions" / f"rollout-fixture-{uuid.uuid4()}.jsonl"
        record.parent.mkdir()
        call = {"type": "function_call", "call_id": "one", "name": "request_user_input",
                "arguments": json.dumps({"questions": [{"id": "choice", "question": "Proceed?"}]})}
        record.write_text(json.dumps({"type": "response_item", "payload": call}) + "\n")
        self.table.write_text(json.dumps({
            "direct": {"backend": "tmux", "session": "pane", "vendor": "codex", "agent_session": "direct"},
        }))

        def probe(row, key, *_args, **_kwargs):
            return ("codex", record) if key == "direct" else None

        self.transcript.probe = probe
        self.transcript.cache.clear()
        with patch.object(members, "claude_status_rows", return_value={}), \
                patch.dict(os.environ, {"CODEX_HOME": str(root), "CLAUDE_CONFIG_DIR": str(root / "claude")}):
            first = self.transcript.pending_questions()
            self.assertEqual([q["question"] for q in first], ["Proceed?"])
            opened = []
            real_open = Path.open

            def counting(path, *args, **kwargs):
                if os.path.realpath(path) == os.path.realpath(record):
                    opened.append(path.name)
                return real_open(path, *args, **kwargs)

            with patch.object(Path, "open", counting):
                second = self.transcript.pending_questions()
        self.assertEqual(opened, [])
        self.assertEqual([q["question"] for q in second], ["Proceed?"])

