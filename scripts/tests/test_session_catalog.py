import importlib.util
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

IMPORTER = Path(__file__).resolve().parents[1] / "fleet-import.py"
spec = importlib.util.spec_from_file_location("session_catalog_importer", IMPORTER)
fleet = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fleet
spec.loader.exec_module(fleet)


def process(pid, cmd, tty="??", ppid=0, executable=None):
    return fleet.Process(pid, pid, pid, tty, "started", executable or cmd.split()[0], cmd, ppid)


class Processes:
    def __init__(self, rows=(), files=None):
        self.rows = rows
        self.files_by_pid = files or {}

    def list(self):
        return self.rows

    def open_files(self):
        return self.files_by_pid

    def files(self, pid):
        return self.files_by_pid.get(pid, (None, []))


class Store:
    def __init__(self):
        self.calls = []

    def add(self, row, token):
        self.calls.append(("add", row["key"], row["cmd"]))

    def remove(self, key, token):
        self.calls.append(("remove", key))

    def finish(self, key, token):
        self.calls.append(("finish", key))


class Tmux:
    def __init__(self, processes, session):
        self.processes = processes
        self.session_id = session
        self.up_calls = []
        self.stopped = []

    def session(self, key):
        return None

    def up(self, key, token):
        self.up_calls.append(key)
        self.processes.rows = [process(8, f"claude --resume {self.session_id}", tty="ttys8")]

    def owned(self, key, token):
        return ("$0", "/dev/ttys8") if self.up_calls else None

    def stop(self, key, token):
        self.stopped.append(key)

    def prompt(self, key, token, vendor):
        return "ttys8"


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.work = self.home / "sample"
        self.work.mkdir()
        self.env = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.home / "claude"),
                    "CODEX_HOME": str(self.home / "codex"), "FLEET_HOME": str(self.home),
                    "HOME": str(self.home), "XDG_DATA_HOME": str(self.home / "local-data"),
                    "FLEET_TABLE": str(self.home / "fleet-table.json"), "ITERM2_COOKIE": ""}
        context = patch.dict(os.environ, self.env)
        context.start()
        self.addCleanup(context.stop)
        self.now = fleet.time.time()

    def write(self, vendor, sid, origin, messages=(), age=300):
        directory = fleet.catalog.roots()[vendor] / "sample"
        directory.mkdir(parents=True, exist_ok=True)
        record = directory / (f"rollout-sample-{sid}.jsonl" if vendor == "codex" else f"{sid}.jsonl")
        if vendor == "codex":
            rows = [{"type": "session_meta", "payload": {"id": sid, "cwd": str(self.work), "originator": origin}}]
            for text in messages:
                rows.extend([
                    {"type": "response_item", "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": text}]}},
                    {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
                ])
        else:
            rows = [{"type": "file-history-snapshot", "sessionId": sid, "cwd": str(self.work), "entrypoint": origin}]
            for text in messages:
                rows.append({"type": "user", "message": {"content": text}})
        record.write_text("{the bad line\nnull\n" + "\n".join(map(json.dumps, rows)), encoding="utf-8")
        os.utime(record, (self.now - age, self.now - age))
        return record

    def catalog(self, **kwargs):
        return {row["session"]: row for row in fleet.session_rows(processes=kwargs.pop("processes", Processes()),
                                                                now=self.now, **kwargs)}

    def test_desktop_registers_without_wait_takeover_or_terminal(self):
        import uuid
        sid = str(uuid.uuid4())
        raw = dict(source="codex-desktop", vendor="codex", name="sample", session=sid, cwd=str(self.work),
                   location="desktop", live=True, role="captain")
        row = fleet.plan([raw])[0]
        self.assertEqual(row["action"], "desktop")
        for forbidden in ("takeover", "resume", "register"):
            self.assertEqual(fleet.apply([{**row, "action": forbidden}])[0]["status"], "SKIP")
        with patch.object(fleet, "with_iterm", side_effect=AssertionError), patch.object(fleet, "Tmux", side_effect=AssertionError):
            self.assertEqual(fleet.run_apply([row], False, None)[0]["status"], "OK")
        member = json.loads((self.home / "fleet-table.json").read_text())[row["key"]]
        self.assertEqual((member["backend"], member["agent_session"]), ("codex-desktop", sid))
        self.assertNotIn("iterm", member)
        self.assertEqual(fleet.plan([raw], {row["key"]:member})[0]["action"], "wait")

    def test_catalog_titles_entry_filters_and_empty(self):
        first = ("借还测试 " * 25).strip()
        self.write("claude", "demo-claude", "cli", (
            [{"type": "tool_result", "content": "tool output"}],
            "<local-command-stdout>action</local-command-stdout>",
            [{"type": "text", "text": "\n" + first}], "second turn",
        ))
        self.write("codex", "demo-desktop", "Codex Desktop", ("Synthetic request", "Second synthetic request"))
        self.write("claude", "demo-sdk", "sdk-cli", ("Scheduled synthetic record",))
        self.write("codex", "demo-exec", "codex_exec", ("Synthetic headless record",))
        self.write("codex", "demo-empty", "codex-tui")
        self.write("codex", "demo-older", "codex-tui", age=8 * 86400)  # 非端口

        rows = self.catalog()
        self.assertEqual(set(rows), {"demo-claude", "demo-desktop", "demo-empty"})
        self.assertEqual((rows["demo-claude"]["entry_type"], rows["demo-claude"]["turns"]), ("cli", 2))
        self.assertEqual(rows["demo-claude"]["title"], first[:60])
        self.assertEqual(rows["demo-desktop"]["entry_type"], "desktop")
        self.assertEqual(rows["demo-desktop"]["cwd"], str(self.work))
        self.assertEqual(rows["demo-desktop"]["turns"], 2)
        self.assertEqual((rows["demo-empty"]["title"], rows["demo-empty"]["turns"]), ("尚无对话", 0))
        self.assertEqual(set(self.catalog(days=10, include_all=True)), set(rows) | {
            "demo-older", "demo-sdk", "demo-exec",
        })

    def test_live_by_file_argument_and_recent_clock(self):
        opened = self.write("codex", "demo-open-file", "Codex Desktop")
        self.write("claude", "demo-process-arg", "cli")
        self.write("codex", "demo-recent", "codex-tui", age=119)
        self.write("codex", "demo-old", "codex-tui", age=121)
        procs = Processes([
            process(1, "codex app-server", ppid=2),
            process(2, "desktop", executable="/Example/Codex.app/Contents/MacOS/Codex"),
            process(3, "claude --resume demo-process-arg", tty="ttys3", ppid=4),
            process(4, "terminal", executable="/Example/Terminal.app/Contents/MacOS/Terminal"),
        ], {1: (str(self.work), [str(opened)])})
        rows = self.catalog(processes=procs)
        self.assertEqual((rows["demo-open-file"]["location"], rows["demo-open-file"]["pid"]), ("desktop", 1))
        self.assertEqual((rows["demo-process-arg"]["location"], rows["demo-process-arg"]["pid"]), ("terminal", 3))
        self.assertEqual(rows["demo-recent"]["location"], "recent")
        self.assertFalse(rows["demo-old"]["live"])
        listed = [row["live"] for row in fleet.session_rows(processes=procs, now=self.now)]
        self.assertEqual(listed, [True, True, True, False])  # what is open now is listed first

    def register(self, pid, sid, name=None, moment=1795653845, status=None, updated=None):
        """A Claude Code process record: the conversation this process is on now."""
        stamp = "%a %b %d %H:%M:%S %Y"
        directory = fleet.catalog.roots()["claude"].parent / "sessions"
        directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": pid, "sessionId": sid, "name": name,
            "procStart": fleet.time.strftime(stamp, fleet.time.gmtime(moment)),
        }
        if status is not None:
            payload["status"] = status
        if updated is not None:
            payload["statusUpdatedAt"] = updated
        (directory / f"{pid}.json").write_text(json.dumps(payload), encoding="utf-8")
        return fleet.time.strftime(stamp, fleet.time.localtime(1795653845))

    def test_cleared_claude_is_on_its_current_conversation(self):
        self.write("claude", "demo-before", "cli")
        self.write("claude", "demo-after", "cli")
        started = self.register(3, "demo-after", "Synthetic lead")
        cleared = fleet.Process(3, 3, 3, "ttys3", started, "claude", "claude --resume demo-before --model small", 4)
        terminal = process(4, "iTerm2", executable="/Example/iTerm.app/Contents/MacOS/iTerm2")
        # Something it started itself, with an earlier pid: not a second place where the conversation is open.
        helper = process(2, "python server.py --db /example/demo-after/scratch", ppid=3)
        procs = Processes([helper, cleared, terminal], {3: (str(self.work), [])})
        rows = self.catalog(processes=procs)
        after, before = rows["demo-after"], rows["demo-before"]
        self.assertEqual((after["location"], after["pid"], after["name"]), ("iterm", 3, "Synthetic lead"))
        self.assertEqual(fleet.plan([after])[0]["action"], "wait")
        self.assertEqual((before["live"], before["name"]), (False, "sample"))
        self.assertIsNone(fleet.session_in_use(before, procs))
        self.assertIn("iTerm2", fleet.session_in_use(after, procs))

        tab = fleet.Terminal("example-tab", "/dev/ttys3", "✳ node", [])

        class Tabs:
            async def terminals(self, only=None):
                yield tab

        found = fleet.asyncio.run(fleet.scan(Tabs(), procs))[0]
        self.assertEqual((found["session"], found["name"], found["tab_name"]), ("demo-after", "Synthetic lead", "✳ node"))
        self.assertEqual(fleet.plan([found])[0]["cmd"], "claude --resume demo-after --model small")
        with patch.object(fleet, "scan_iterm_available", return_value=[found]):
            linked = fleet.plan([self.catalog(processes=procs, link_iterm=True)["demo-after"]])[0]
            procs.rows = [*procs.rows, process(5, "viewer /example/demo-after.txt")]  # not started by it
            elsewhere = fleet.plan([self.catalog(processes=procs, link_iterm=True)["demo-after"]])[0]
        self.assertEqual((linked["action"], linked["iterm"], linked["name"]), ("register", "example-tab", "Synthetic lead"))
        self.assertTrue(linked["move_reason"])
        self.assertEqual(elsewhere["action"], "wait")

    def test_claude_activity_trusts_pid_and_start_and_keeps_current_shape(self):
        started = self.register(3, "demo-after", status="busy", updated=1_700_000_123_000)
        live = fleet.Process(3, 3, 3, "ttys3", started, "claude", "claude --resume demo-before", 0)
        stale_started = self.register(9, "demo-stale", status="busy", updated=1_700_000_999_000, moment=1795650000)
        stale = fleet.Process(9, 9, 9, "ttys9", stale_started, "claude", "claude", 0)
        self.register(4, "demo-shell", status="shell", updated=1_700_000_200_000)
        shell_started = fleet.time.strftime("%a %b %d %H:%M:%S %Y", fleet.time.localtime(1795653845))
        shell = fleet.Process(4, 4, 4, "ttys4", shell_started, "claude", "claude", 0)
        found = fleet.catalog.claude_activity({3: live, 4: shell, 9: stale})
        self.assertEqual(found["demo-after"], {"status": "busy", "since": 1700000123, "pid": 3})
        self.assertEqual(found["demo-shell"]["status"], "shell")
        self.assertNotIn("demo-stale", found)
        self.assertEqual(fleet.catalog.claude_current({3: live})[3][0], "demo-after")

    def test_process_record_of_another_process_is_ignored(self):
        self.write("claude", "demo-before", "cli")
        self.write("claude", "demo-after", "cli")
        started = self.register(3, "demo-after", "Synthetic lead", moment=1795650000)
        reused = fleet.Process(3, 3, 3, "ttys3", started, "claude", "claude --resume demo-before", 0)
        rows = self.catalog(processes=Processes([reused], {3: (str(self.work), [])}))
        self.assertEqual((rows["demo-before"]["pid"], rows["demo-before"]["name"]), (3, "sample"))
        self.assertFalse(rows["demo-after"]["live"])

    def test_iterm_is_optional_and_match_uses_session_identity(self):
        self.write("claude", "demo-tab-sid", "cli")
        proc = process(3, "claude --resume demo-tab-sid", tty="ttys3", ppid=4)
        procs = Processes([proc, process(4, "iTerm2")], {3: (str(self.work), [])})
        unlinked = self.catalog(processes=procs)["demo-tab-sid"]
        self.assertEqual((unlinked["location"], fleet.plan([unlinked])[0]["action"]), ("iterm", "wait"))
        pinned = {"vendor": "claude", "name": "Synthetic tab", "tab_name": "Synthetic tab",
                  "iterm": "example-tab", "foreground": True, "live": True, "process_count": 1,
                  "session": "demo-tab-sid", "cwd": str(self.work), "pid": 3, "env_known": True,
                  "env_names": ["SAMPLE_OPTION"], "args": ["--resume", "demo-tab-sid"], "launch": ["claude"],
                  "cmd": "claude --resume demo-tab-sid"}
        with patch.object(fleet, "scan_iterm_available", return_value=[pinned]):
            linked = self.catalog(processes=procs, link_iterm=True)["demo-tab-sid"]
        plan = fleet.plan([linked])[0]
        self.assertEqual(plan["action"], "register")
        self.assertEqual(plan["iterm"], "example-tab")
        self.assertIn("额外设置", plan["move_reason"])
        self.assertEqual(fleet.plan([plan])[0]["original_cmd"], pinned["cmd"])
        with patch.object(fleet, "scan_iterm_available", side_effect=fleet.ImportErrorDetail("Permission unavailable")):
            denied = self.catalog(processes=procs, link_iterm=True)["demo-tab-sid"]
        self.assertEqual(denied["link_reason"], "Permission unavailable")

    def test_apply_rechecks_open_elsewhere_and_resumes_closed(self):
        self.write("claude", "demo-resume", "cli")
        row = fleet.plan([self.catalog()["demo-resume"]])[0]
        self.assertEqual(row["action"], "resume")
        processes = Processes([process(9, "claude --resume demo-resume", tty="ttys9")])
        store = Store()
        tmux = Tmux(processes, "demo-resume")

        def apply():
            return fleet.apply([row], store=store, resume=lambda item: fleet.resume_closed(item, processes, store, tmux))[0]

        skipped = apply()
        self.assertEqual(skipped["status"], "SKIP")
        self.assertIn("其他终端", skipped["reason"])
        self.assertEqual(store.calls, [])
        processes.rows = []
        done = apply()
        self.assertEqual(done["status"], "OK")
        self.assertEqual(tmux.up_calls, [row["key"]])
        self.assertEqual(store.calls[0][:2], ("add", row["key"]))
        self.assertEqual(shlex.split(store.calls[0][2]), ["env", "CLAUDE_CONFIG_DIR=" + self.env["CLAUDE_CONFIG_DIR"],
                                                        "claude", "--resume", "demo-resume"])
        self.assertEqual(store.calls[1], ("finish", row["key"]))

    def test_resume_rolls_back_when_other_location_opens_during_start(self):
        self.write("claude", "demo-race", "cli")
        row = fleet.plan([self.catalog()["demo-race"]])[0]
        processes = Processes()
        store = Store()
        tmux = Tmux(processes, "demo-race")
        normal_up = tmux.up

        def race(key, token):
            normal_up(key, token)
            processes.rows.append(process(11, "claude --resume demo-race", tty="ttys11"))

        tmux.up = race
        result = fleet.apply([row], store=store,
                             resume=lambda item: fleet.resume_closed(item, processes, store, tmux))[0]
        self.assertEqual(result["status"], "ERR")
        self.assertEqual(tmux.stopped, [row["key"]])
        self.assertEqual(store.calls[-1], ("remove", row["key"]))

    def test_apply_rechecks_a_plan_waiting_for_the_original_program(self):
        self.write("claude", "demo-wait", "cli")
        processes = Processes([process(9, "claude --resume demo-wait", tty="ttys9")])
        row = fleet.plan([self.catalog(processes=processes)["demo-wait"]])[0]
        self.assertEqual(row["action"], "wait")
        store = Store()
        tmux = Tmux(processes, "demo-wait")
        apply = lambda: fleet.apply([row], store=store,
                                    resume=lambda item: fleet.resume_closed(item, processes, store, tmux))[0]
        self.assertEqual(apply()["status"], "SKIP")
        processes.rows = []
        self.assertEqual(apply()["status"], "OK")

    def test_session_scan_cli_and_legacy_table(self):
        self.write("claude", "old-table-sid", "cli", ("Synthetic title",))
        result = subprocess.run([sys.executable, IMPORTER, "scan", "--sessions", "--days", "7", "--json"],
                                env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)[0]["title"], "Synthetic title")
        table = self.home / "example-table.json"
        table.write_text(json.dumps({"captain": {"name": "Synthetic Lead", "session": "old-table-sid"},
                                     "missing": {"iterm": "missing-tab"}}), encoding="utf-8")
        rows = list(fleet.table_sessions(fleet.read_json(table)))
        self.assertEqual((rows[0]["name"], rows[0]["role"], rows[0]["session"]),
                         ("Synthetic Lead", "captain", "old-table-sid"))
        self.assertEqual(rows[1]["location"], "unmatched")

    def test_import_keeps_display_label_through_scan_plan_and_registration(self):
        sid = "fixture-minimax"
        record = self.write("codex", sid, "cli")
        with record.open("a") as handle:
            handle.write("\n" + json.dumps({"type": "turn_context", "payload": {"model": "MiniMax-M2.5"}}))
        args = [sys.executable, IMPORTER]
        result = subprocess.run([*args, "scan", "--sessions", "--json"], env=self.env,
                                capture_output=True, text=True, check=True)
        row = next(row for row in json.loads(result.stdout) if row.get("session") == sid)
        self.assertEqual((row["vendor"], row["display_vendor"]), ("codex", "MiniMax M2.5"))
        plan = subprocess.run([*args, "plan", "-", "--json"], env=self.env, input=json.dumps([row]),
                              capture_output=True, text=True, check=True)
        member, = json.loads(plan.stdout)
        self.assertEqual(member["display_vendor"], row["display_vendor"])
        self.assertIn("codex resume", member["cmd"])
        fleet.Store().add(member, token="fixture-import")
        table = json.loads((self.home / "fleet-table.json").read_text())
        self.assertEqual(table[member["key"]]["display_vendor"], "MiniMax M2.5")
        self.assertEqual(table[member["key"]]["vendor"], "codex")

    def test_optional_providers_and_immutable_databases(self):
        sources = fleet.catalog.sources
        slug = self.work.as_posix().strip("/").replace("/", "-")
        transcript = sources.cursor_root() / slug / "agent-transcripts/demo-cursor/demo-cursor.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"role": "user", "message": {"content": [
            {"type": "text", "text": "<user_query>First Cursor request</user_query>"},
        ]}}) + "\n", encoding="utf-8")
        os.utime(transcript, (self.now - 300, self.now - 300))

        opencode = sources.opencode_database()
        opencode.parent.mkdir(parents=True)
        con = sqlite3.connect(opencode)
        try:
            con.executescript("""
                CREATE TABLE session (id, directory, time_updated, parent_id);
                CREATE TABLE message (id, session_id, time_created, data);
                CREATE TABLE part (id, message_id, time_created, data);
            """)
            modified = int((self.now - 300) * 1000)
            con.executemany("INSERT INTO session VALUES (?, ?, ?, ?)", [
                ("ses_demo", str(self.work), modified, None),
                ("ses_child", str(self.work), modified, "ses_demo"),
            ])
            con.execute("INSERT INTO message VALUES (?, ?, ?, ?)",
                        ("msg_demo", "ses_demo", 0, '{"role":"user"}'))
            con.execute("INSERT INTO part VALUES (?, ?, ?, ?)",
                        ("part_demo", "msg_demo", 0, '{"type":"text","text":"First OpenCode request"}'))
            con.commit()
        finally:
            con.close()

        agy = sources.agy_root() / "sample-index.db"
        agy.parent.mkdir(parents=True)
        con = sqlite3.connect(agy)
        try:
            con.executescript("""
                CREATE TABLE conversation_summaries
                    (conversation_id, workspace_uris, last_modified_time, parent_conversation_id);
                CREATE TABLE conversations_fts (conversation_id, chunk_index, user_body, user_step_byte_offsets);
            """)
            con.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                        ("demo-agy", json.dumps([self.work.as_uri()]),
                         datetime.fromtimestamp(self.now - 300).isoformat(), None))
            con.execute("INSERT INTO conversations_fts VALUES (?, ?, ?, ?)",
                        ("demo-agy", 0, "First agy request", "[0]"))
            con.commit()
        finally:
            con.close()

        rows = self.catalog()
        self.assertEqual(set(rows), {"demo-cursor", "ses_demo", "demo-agy"})
        for sid, flag, title in (("demo-cursor", "--resume", "First Cursor request"),
                                 ("ses_demo", "--session", "First OpenCode request"),
                                 ("demo-agy", "--conversation", "First agy request")):
            row = rows[sid]
            self.assertEqual((row["title"], row["cwd"], row["turns"]), (title, str(self.work), 1))
            self.assertEqual(fleet.load_session(row)["session"], sid)
            plan = fleet.plan([row])[0]
            self.assertEqual((plan["action"], shlex.split(plan["cmd"])[-2:]), ("resume", [flag, sid]))
        self.assertIn("ses_child", self.catalog(include_all=True))
        self.assertEqual(sorted(p.suffix for p in opencode.parent.iterdir()), [".db"])
        self.assertEqual(sorted(p.suffix for p in agy.parent.iterdir()), [".db"])

    def test_cursor_folder_uses_unique_real_directory(self):
        base = self.home.as_posix().strip("/").replace("/", "-")
        hidden = self.home / ".example-folder"
        hidden.mkdir()
        self.assertEqual(fleet.catalog.sources.cursor_directory(base + "-example-folder"), hidden)
        (self.home / "example-folder").mkdir()
        self.assertIsNone(fleet.catalog.sources.cursor_directory(base + "-example-folder"))

    def test_claude_session_readers_skip_dead_pid_files_and_refresh_on_edit(self):
        started = self.register(3, "demo-live", status="busy", updated=1_700_000_100_000)
        for dead_pid in range(500, 520):
            self.register(dead_pid, f"dead-{dead_pid}", status="busy", updated=1_700_000_050_000)
        live = fleet.Process(3, 3, 3, "ttys3", started, "claude", "claude", 0)
        # First poll caches 3.json without opening 500..519.json
        opened = []
        real_read = Path.read_text

        def spy_read(path, *args, **kwargs):
            opened.append(path.name)
            return real_read(path, *args, **kwargs)

        fleet.catalog._claude_session_cache.clear()
        with patch.object(Path, "read_text", spy_read):
            self.assertEqual(fleet.catalog.claude_current({3: live})[3][0], "demo-live")
            self.assertEqual(fleet.catalog.claude_activity({3: live})["demo-live"]["status"], "busy")
            # Second poll with unchanged 3.json hits stat cache: zero additional file reads
            self.assertEqual(fleet.catalog.claude_activity({3: live})["demo-live"]["status"], "busy")
        self.assertEqual(opened, ["3.json"])

        # Updating 3.json invalidates stat cache immediately
        self.register(3, "demo-live", status="idle", updated=1_700_000_200_000)
        self.assertEqual(fleet.catalog.claude_activity({3: live})["demo-live"]["status"], "idle")


if __name__ == "__main__":
    unittest.main()
