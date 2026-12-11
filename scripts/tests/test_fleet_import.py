import asyncio
import json
import os
import shlex
import tempfile
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

spec = importlib.util.spec_from_file_location("fleet_import", Path(__file__).resolve().parents[1] / "fleet-import.py")
fleet = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fleet
spec.loader.exec_module(fleet)


class FakeTerm:
    def __init__(self, rows):
        self.rows = rows

    async def terminals(self, only=None):
        for row in self.rows:
            if only is None or row.iterm == only:
                yield row


class FakeProcesses:
    def __init__(self, rows, files=None):
        self.rows = rows
        self.paths = files or {}

    def list(self):
        return self.rows

    def files(self, pid):
        return "/example/work", self.paths.get(pid, [])

    def open_files(self):
        return {pid: self.files(pid) for pid in self.paths}


def proc(pid, command, tty=None):
    return fleet.Process(pid, pid, pid, tty or f"ttys{pid}", "start", command.split()[0], command)


class ScanTest(unittest.TestCase):
    def test_codex_import_keeps_desktop_tool_overrides_and_glm_profile(self):
        from lib.codex_config import DISABLED_DESKTOP_TOOLS

        for profile in ([], ["-p", "glm"]):
            with self.subTest(profile=profile):
                options = [*profile, *DISABLED_DESKTOP_TOOLS,
                           "-c", "plugins.Tool-1_a.b@Store_2-x.y.enabled=true"]
                row = dict(vendor="codex", session="sample", args=["resume", "--last", *options])
                expected = ["codex", "resume", "sample", *options]
                self.assertTrue(fleet.ordinary_launch(row))
                self.assertEqual(shlex.split(fleet.resume_command("codex", ["codex"], row["args"], "sample")),
                                 expected)
                with patch.dict(os.environ):
                    os.environ.pop("CODEX_HOME", None)
                    self.assertEqual(shlex.split(fleet.catalog_resume("codex", "sample", args=row["args"])),
                                     expected)
                self.assertFalse(fleet.ordinary_launch({**row, "args": [*options, "-c", "unrelated=true"]}))
                self.assertEqual(fleet.resume_command("codex", ["codex"], ["--", *options], "sample"),
                                 "codex resume sample")

    def test_codex_import_rejects_empty_plugin_name_and_source_segments(self):
        for key in (
            "plugins.a..b@c",
            "plugins..x@y",
            "plugins.x@..y",
            "plugins.x@y..z",
            "plugins.x.@y",
            "plugins.x@y.",
        ):
            args = ["-c", f"{key}.enabled=false"]
            row = dict(vendor="codex", session="sample", args=args)
            with self.subTest(key=key):
                self.assertFalse(fleet.ordinary_launch(row))
                self.assertEqual(fleet.resume_command("codex", ["codex"], args, "sample"), "codex resume sample")

    def test_scan_names_commands_and_sessions(self):
        rollout_id = "-".join(["aaaaaaaa", "aaaa", "bbbb", "cccc", "dddddddddddd"])
        processes = FakeProcesses([
            proc(1, "claude --resume explicit --model small"),
            proc(2, "claude"),
            proc(3, "codex resume codex-id"),
            proc(4, "codex"),
            proc(5, "agy"),
            proc(6, "bash -c claude"),
            proc(7, "agy --conversation=agy-id"),
            proc(8, "/example/Python /example/claude --resume demo-smoke"),
            proc(9, "codex app-server"),
        ], {2: [str(Path.home() / ".claude/projects/example/open-id.jsonl")],
            4: [str(Path.home() / ".codex/sessions/demo" / f"rollout-demo-{rollout_id}.jsonl")]})
        terminals = FakeTerm([fleet.Terminal(f"iterm-{i}", f"/dev/ttys{i}", f"Label {i}", []) for i in range(1, 10)])
        rows = asyncio.run(fleet.scan(terminals, processes))
        self.assertEqual([row["session"] for row in rows], ["explicit", "open-id", "codex-id", rollout_id, None, "agy-id", "demo-smoke"])
        self.assertEqual(rows[0]["cmd"], "claude --resume explicit --model small")
        self.assertEqual(rows[0]["cwd"], "/example/work")
        self.assertTrue(rows[4]["session_reason"])
        self.assertEqual(fleet.plan(rows)[5]["cmd"], "agy --conversation agy-id")

    def test_process_table_keeps_the_whole_program_path(self):
        width = fleet.os.pathconf("/", "PC_PATH_MAX")
        path = b"/Example/Sample App.app/Contents/MacOS/Sample"
        table = b"header\n" + b"\n".join((
            b"   7     1     7      0 ??       Sun Nov 15 11:56:50 2026     " +
            path.ljust(width) + b" " + path + b" --flag",
            b"   9     7     9      9 ttys001  Mon Nov 23 18:47:58 2026     " +
            b"claude".ljust(width) + b" claude --resume demo",
            b"  11     7    11      0 ??       Mon Nov 23 18:47:59 2026     " +
            b"".ljust(width) + b" missing executable",
        ))
        with patch.object(fleet.subprocess, "run", return_value=SimpleNamespace(stdout=table)):
            rows = fleet.Processes().list()
        self.assertEqual([(row.pid, row.ppid, row.tty, row.started, row.executable, row.cmd) for row in rows], [
            (7, 1, "??", "Sun Nov 15 11:56:50 2026", "/Example/Sample App.app/Contents/MacOS/Sample",
             "/Example/Sample App.app/Contents/MacOS/Sample --flag"),
            (9, 7, "ttys001", "Mon Nov 23 18:47:58 2026", "claude", "claude --resume demo"),
        ])
        self.assertTrue(rows[1].active)

    def test_session_shell_is_the_one_group_leader_iTerm_started_under_login(self):
        login = fleet.Process(1, 1, 42, "ttys7", "start", "/usr/bin/login", "login -pf demo", 0)
        shell = fleet.Process(7, 7, 42, "ttys7", "start", "zsh", "-zsh", 1)
        agent = fleet.Process(42, 42, 42, "ttys7", "start", "claude", "claude --resume demo", 7)
        nested = fleet.Process(8, 8, 42, "ttys7", "start", "zsh", "zsh", 7)
        self.assertIs(fleet.session_shell([login, shell, agent], "ttys7"), shell)
        self.assertIs(fleet.session_shell([login, shell, nested, agent], "ttys7"), shell)
        # A shell another program started, a non-shell leader, a second leader, or no login proves nothing.
        self.assertIsNone(fleet.session_shell([login, nested], "ttys7"))
        self.assertIsNone(fleet.session_shell([shell, agent], "ttys7"))
        self.assertIsNone(fleet.session_shell([login, fleet.Process(9, 9, 42, "ttys7", "start", "sleep", "sleep 9", 1)], "ttys7"))
        second = fleet.Process(10, 10, 42, "ttys7", "start", "bash", "-bash", 1)
        self.assertIsNone(fleet.session_shell([login, shell, second], "ttys7"))
        self.assertIsNone(fleet.session_shell([login, shell], "ttys8"))

    def test_old_table_joins_by_prefix_and_session(self):
        scanned = [
            {"iterm": "AABBCCDD-full", "name": "one", "session": None, "live": True},
            {"iterm": "fresh", "name": "two", "session": "s2", "live": True},
            {"iterm": "moved", "name": "three", "session": "another", "live": True},
        ]
        rows = fleet.from_table({
            "a": {"name": "Older 1", "iterm": "aabbccdd", "session": "historical", "cmd": "old"},
            "b": {"name": "Older 2", "iterm": "moved", "session": "s2"},
            "c": {"name": "Absent", "iterm": "gone"},
        }, scanned)
        self.assertEqual([row["name"] for row in rows], ["Older 1", "Older 2", "three", "Absent"])
        self.assertEqual(rows[0]["legacy_session"], "historical")
        self.assertIsNone(rows[0]["session"])
        self.assertEqual(rows[1]["iterm"], "fresh")
        self.assertFalse(rows[3]["live"])

    def test_plan_unique_keys_and_environment_defaults(self):
        base = {"vendor": "claude", "name": "Demo", "cwd": "/example", "live": True, "env_known": True,
                "session": "abc", "launch": ["claude"], "args": ["--resume=abc", "--model", "small"]}
        rows = fleet.plan([base, {**base, "env_names": ["EXTRA_TOKEN"]}, {**base, "session": None},
                           {**base, "env_known": False}, {**base, "name": "舰员甲"}], {"demo"})
        self.assertEqual([row["key"] for row in rows[:4]], ["demo-2", "demo-3", "demo-4", "demo-5"])
        self.assertRegex(rows[-1]["key"], r"^claude-[a-f0-9]{8}$")
        self.assertEqual([row["action"] for row in rows], ["takeover", "register", "register", "register", "takeover"])
        self.assertEqual(rows[0]["cmd"], "claude --resume abc --model small")
        self.assertIn("EXTRA_TOKEN", rows[1]["reason"])
        self.assertEqual(rows[-1]["role"], "crew")
        self.assertIsNone(rows[-1]["captain"])

    def test_plan_defaults_secretary_and_marks_one_main_captain(self):
        def row(name, session):
            return {"vendor": "claude", "name": name, "cwd": "/example", "live": True, "env_known": True,
                    "session": session, "launch": ["claude"], "args": [], "iterm": session, "foreground": True,
                    "process_count": 1, "original_cmd": "claude", "cmd": "claude"}

        rows = fleet.plan([
            row("书记", "s1"), row("舰队书记", "s2"), row("Secretary", "s3"), row("SeCrEtArY", "s4"),
            row("主舰长", "s5"), row("生产主舰长", "s6"), row("别的舰长", "s7"), row("书记员", "s8"),
        ])
        self.assertEqual([item["role"] for item in rows], [
            "secretary", "secretary", "secretary", "secretary", "captain", "captain", "captain", "captain",
        ])
        self.assertEqual([item.get("main", False) for item in rows], [
            False, False, False, False, True, False, False, False,
        ])
        again = fleet.plan([row("主舰长", "s9")], {"lead": {"role": "captain", "main": True, "name": "已有"}})
        self.assertNotIn("main", again[0])
        legacy = fleet.plan([row("主舰长", "s10")], {"captain": {"name": "旧舰长", "main": True}})
        self.assertNotIn("main", legacy[0])


class FakeControl(FakeTerm):
    def __init__(self, processes, tty="ttys1"):
        super().__init__([fleet.Terminal("term1", f"/dev/{tty}", "Owner", [])])
        self.tty = tty
        self.processes = processes
        self.sent = []
        self.titles = []
        self.close = AsyncMock()

    def session(self, sid):
        assert sid == "term1"
        return SimpleNamespace(async_close=self.close)

    async def source(self, sid):
        assert sid == "term1"
        return f"/dev/{self.tty}"

    async def screen(self, sid):
        return "❯ "

    async def send(self, sid, text):
        assert sid == "term1"
        self.sent.append(text)
        self.processes.rows = [
            proc(10, "zsh", self.tty),
        ] if text == "/exit\r" else [proc(1, "claude --resume sample", self.tty)]

    async def title_format(self, sid):
        return ""

    async def title(self, sid, title, literal=True):
        assert sid == "term1"
        self.titles.append(title)


class FakeTmux:
    def __init__(self, processes, fail=False):
        self.processes = processes
        self.fail = fail
        self.up_keys = []
        self.stopped = []
        self.running = {}

    def session(self, key):
        return self.running.get(key)

    def owned(self, key, token):
        return ("$1", "ttys9") if self.running.get(key) == token else None

    def up(self, key, token):
        assert not any(p.pid == 1 for p in self.processes.list())
        self.up_keys.append(key)
        self.running[key] = token
        self.processes.rows.append(proc(9, "claude --resume sample"))
        if self.fail:
            raise fleet.ImportErrorDetail("假 tmux 启动失败")

    def stop(self, key, token):
        self.stopped.append(key)
        self.assert_token(key, token)
        del self.running[key]
        self.processes.rows = [p for p in self.processes.rows if p.pid != 9]

    def assert_token(self, key, token):
        assert self.running[key] == token

    def prompt(self, key, token, vendor):
        self.assert_token(key, token)
        return "ttys9"


class PrivateTakeoverTmux(fleet.Tmux):
    def __init__(self, processes):
        self.processes = processes

    def pane_pid(self, key):
        result = self.call("display-message", "-p", "-t", f"={key}:", "#{pane_pid}")
        return int(result.stdout) if result.returncode == 0 else None

    def up(self, key, token):
        self.call("new-session", "-d", "-s", key, "-e", f"FLEET_IMPORT_TOKEN={token}",
                  "/bin/sleep", "60").check_returncode()
        self.pid = self.pane_pid(key)
        self.processes.rows.append(proc(self.pid, "claude --resume sample",
                                        fleet.terminal_tty(self.owned(key, token)[1])))


class ApplyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        env = patch.dict(os.environ, {"FLEET_HOME": str(self.home), "FLEET_TABLE": str(self.home / "fleet-table.json")})
        env.start()
        self.addCleanup(env.stop)
        self.processes = FakeProcesses([proc(1, "claude --resume sample"),
                                        fleet.Process(10, 10, 1, "ttys1", "start", "zsh", "zsh")])
        self.terminal = FakeControl(self.processes)
        self.store = fleet.Store()
        self.tmux = FakeTmux(self.processes)

    def plan(self):
        return fleet.plan(asyncio.run(fleet.scan(self.terminal, self.processes)))

    def apply(self, rows):
        return fleet.apply(rows, store=self.store, move=lambda row: asyncio.run(
            fleet.takeover(row, self.terminal, self.processes, self.store, self.tmux)))

    def table(self):
        path = self.home / "fleet-table.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def test_dry_run_and_register(self):
        rows = self.plan()
        self.assertEqual(fleet.apply(rows, dry_run=True)[0]["status"], "SKIP")
        self.assertEqual(self.table(), {})
        rows[0]["action"] = "register"
        self.assertEqual(self.apply(rows)[0]["status"], "OK")
        self.assertEqual(self.table()["owner"]["backend"], "iterm")
        self.assertEqual(self.table()["owner"]["iterm"], "term1")
        self.assertEqual(self.terminal.sent, [])

    def test_takeover(self):
        self.assertEqual(self.apply(self.plan())[0]["status"], "OK")
        self.assertEqual(self.terminal.sent, ["/exit\r"])
        self.assertEqual(self.terminal.titles, ["Owner · 已移到软件"])
        row = self.table()["owner"]
        self.assertEqual(row["backend"], "tmux")
        self.assertEqual(row["agent_session"], "sample")
        self.assertNotIn("import_token", row)

    def registered_takeover(self, table, *, ack=None, progress=lambda _: None):
        import fleet_move as move

        original = {"role": "crew", "backend": "iterm", "iterm": "term1"}
        table.write_text(json.dumps({"owner": original}))
        store = move.ExistingMember(table, "owner", original, table.with_suffix(".stage"),
                                    lambda path: (json.loads(path.read_text()), None),
                                    lambda path, rows, _: path.write_text(json.dumps(rows)))
        row = self.plan()[0]
        argv = ["claude", "--resume", row["session"]]
        row.update(record_path=str(self.home / "sample.jsonl"), resume_argv=argv, seat="main", permissions={})
        with patch.object(fleet.os, "kill", side_effect=ProcessLookupError), \
             patch.object(move, "source_idle", AsyncMock()), patch.object(move, "accepted", AsyncMock(return_value=0)), \
             patch.object(move, "ask_ack", AsyncMock(side_effect=ack)), patch.object(move, "source_profile", return_value=(argv, "main")), \
             patch.object(move, "resume_profile", return_value=(argv, {})), patch.object(move, "launcher", return_value=argv):
            asyncio.run(fleet.takeover(row, self.terminal, self.processes, store, self.tmux, progress, registered=True))

    def test_registered_takeover_preflights_audit_before_typing_exit(self):
        audit = self.home / ".audit/kill.log"
        audit.mkdir(parents=True)
        table = self.home / "fleet-table.json"
        with self.assertRaisesRegex(fleet.ImportErrorDetail, "审计"):
            self.registered_takeover(table)
        self.terminal.close.assert_not_awaited()
        self.assertEqual(self.table(), {"owner": {"role": "crew", "backend": "iterm", "iterm": "term1"}})
        self.assertEqual((self.terminal.sent, self.tmux.up_keys), ([], []), "iTerm input and tmux starts")
        self.assertFalse(table.with_suffix(".stage").exists())

    def test_registered_takeover_keeps_live_destination_on_late_shared_audit_failure(self):
        socket = patch.dict(os.environ, {"FLEET_TMUX_SOCKET": str(self.home / "move.sock")})
        socket.start()
        self.addCleanup(socket.stop)
        self.terminal = FakeControl(self.processes, tty="ttys999")
        self.processes.rows = [proc(1, "claude --resume sample", "ttys999"),
                               fleet.Process(10, 10, 1, "ttys999", "start", "zsh", "zsh")]
        self.tmux = PrivateTakeoverTmux(self.processes)
        self.addCleanup(self.tmux.call, "kill-server")  # Only this test's socket.
        audit = self.home / ".audit/kill.log"
        progress = []

        def block_audit(*_):
            self.assertEqual(self.tmux.pane_pid("owner"), self.tmux.pid)
            audit.parent.mkdir(exist_ok=True)
            audit.unlink(missing_ok=True)
            audit.mkdir()

        error = None
        with patch.object(fleet, "record_tmux_stop", wraps=fleet.record_tmux_stop) as rollback_audit:
            try:
                self.registered_takeover(self.home / "fleet-table.json", ack=block_audit, progress=progress.append)
            except fleet.ImportErrorDetail as failure:
                error = str(failure)
        self.terminal.close.assert_not_awaited()
        self.assertTrue(audit.is_dir(), error)
        self.assertEqual(self.terminal.sent, ["/exit\r"])
        self.assertEqual(self.tmux.pane_pid("owner"), self.tmux.pid)
        rollback_audit.assert_called_once_with([self.tmux.pid], fleet.__file__, "kill-session", member="owner")
        owner = self.table()["owner"]
        warnings = [line for line in progress if "警告" in line]
        self.assertEqual((owner["backend"], owner.get("session"), error, len(warnings)),
                         ("tmux", "owner", None, 1), "live destination's registration, error and warnings")

    def test_registered_takeover_audits_before_closing_the_original_terminal(self):
        root = self.home / "registered"
        root.mkdir()
        table = root / "members.json"
        log = root / ".audit/kill.log"
        observed = []

        def receive_close(**_):
            observed.extend(log.read_text().splitlines() if log.exists() else [])
            self.assertEqual(json.loads(table.read_text())["owner"]["backend"], "tmux")

        self.terminal.close.side_effect = receive_close
        self.registered_takeover(table)
        self.terminal.close.assert_awaited_once_with(force=True)
        self.assertEqual(len(observed), 1, "audit must exist at entry to async_close")
        audit = json.loads(observed[0])
        self.assertEqual((audit["script"], audit["member"], audit["pids"], audit["signal"], audit["signal_source"],
                          audit["action"]), ("fleet-import.py", "owner", [10], "unknown", "iterm", "close-session"))
        self.assertNotIn("term1", observed[0])
        self.assertEqual((self.home / ".audit/kill.log").read_bytes(), b"")

    def test_registered_takeover_rolls_back_when_the_audit_is_unwritable(self):
        root = self.home / "registered"
        root.mkdir()
        table = root / "members.json"

        def block_iterm_audit(*_):
            log = root / ".audit/kill.log"
            log.parent.mkdir(exist_ok=True)
            log.unlink(missing_ok=True)
            log.mkdir()

        with self.assertRaisesRegex(fleet.ImportErrorDetail, "审计"):
            self.registered_takeover(table, ack=block_iterm_audit)
        self.terminal.close.assert_not_awaited()
        self.assertEqual(self.tmux.stopped, ["owner"])
        self.assertEqual(json.loads(table.read_text())["owner"]["backend"], "iterm")
        self.assertEqual(self.terminal.sent, ["/exit\r", "cd /example/work && claude --resume sample\r"])

    def test_rollback_and_continue_next_member(self):
        self.tmux.fail = True
        first = self.plan()[0]
        second = {**first, "key": "other", "iterm": "other-tab", "action": "register", "session": None}
        result = self.apply([first, second])
        self.assertEqual([row["status"] for row in result], ["ERR", "OK"])
        self.assertIn("已回滚", result[0]["reason"])
        self.assertEqual(self.tmux.stopped, ["owner"])
        self.assertEqual(self.terminal.sent, ["/exit\r", "cd /example/work && claude --resume sample\r"])
        self.assertEqual(list(self.table()), ["other"])

    def test_duplicate_and_unknown_identity_prevent_input(self):
        base = list(self.processes.rows)
        for other in ("claude --resume sample", "claude"):
            self.processes.rows = [*base, proc(6, other)]
            result = self.apply(self.plan())[0]
            self.assertEqual(result["status"], "ERR")
            self.assertEqual(self.terminal.sent, [])
            self.assertEqual(self.tmux.up_keys, [])
            self.assertEqual(self.table(), {})

    def test_session_race_after_exit_prevents_tmux(self):
        send = self.terminal.send

        async def raced_send(sid, text):
            await send(sid, text)
            self.processes.rows.append(proc(6, "claude --resume sample"))

        self.terminal.send = raced_send
        async def check_once(predicate, timeout):
            return predicate()

        with patch.object(fleet, "until", check_once):
            result = self.apply(self.plan())[0]
        self.assertEqual(result["status"], "ERR")
        self.assertIn("仍在另一进程", result["reason"])
        self.assertEqual(self.tmux.up_keys, [])
        self.assertEqual(self.terminal.sent, ["/exit\r"])
        self.assertEqual(self.table(), {})

    def test_environment_requires_file_before_input(self):
        self.terminal.rows = [fleet.Terminal("term1", "/dev/ttys1", "Owner", ["ACCOUNT_TOKEN"])]
        rows = self.plan()
        self.assertEqual(rows[0]["action"], "register")
        rows[0]["action"] = "takeover"
        self.assertIn("env_file", self.apply(rows)[0]["reason"])
        self.assertEqual(self.terminal.sent, [])
        env_file = self.home / "env"
        # This file intentionally has no readable format. Only tmux interprets its contents.
        env_file.touch(mode=0o600)
        rows[0]["env_file"] = str(env_file)
        self.assertEqual(self.apply(rows)[0]["status"], "OK")
        self.assertEqual(self.table()["owner"]["env_file"], str(env_file))


class FakeSession:
    def __init__(self, sid, tty, pid):
        self.session_id = self.name = sid
        self.variables = {"tty": tty, "pid": pid}
        self.tab = None

    async def async_get_variable(self, name):
        return self.variables.get(name)


class FakeTab:
    def __init__(self, session):
        self.sessions = [session]
        session.tab = self

    async def async_get_variable(self, name):
        return None


def iterm_app(*facts):
    """iTerm sessions as (id, tty variable, pid variable), one pane per tab."""
    return SimpleNamespace(terminal_windows=[SimpleNamespace(tabs=[FakeTab(FakeSession(*fact)) for fact in facts])])


class RestoredTabTtyTest(unittest.TestCase):
    """A tab iTerm restored reports an empty tty; its login pid names the terminal in one process table."""

    def setUp(self):
        self.rows = [proc(501, "login -fp member", "ttys004"), proc(601, "claude --resume first-turn", "ttys004"),
                     proc(502, "login -fp member", "ttys005")]
        listed = patch.object(fleet.Processes, "list", side_effect=lambda: list(self.rows))
        self.ps = listed.start()
        self.addCleanup(listed.stop)

    def scan(self, app, only=None):
        rows = asyncio.run(fleet.scan(fleet.ITermRead(app), FakeProcesses(self.rows), only))
        return [(row["iterm"], row["tty"], row["session"]) for row in rows]

    def test_tab_with_tty_is_read_directly(self):
        app = iterm_app(("live", "/dev/ttys004", None))
        self.assertEqual(self.scan(app), [("live", "ttys004", "first-turn")])
        self.assertEqual(fleet.terminal_tty(asyncio.run(fleet.ITermControl(app).source("live"))), "ttys004")
        self.ps.assert_not_called()

    def test_restored_tab_is_found_by_its_login_pid(self):
        for pid in ("501", 501):
            with self.subTest(pid=pid):
                app = iterm_app(("restored", "", pid), ("idle", None, "502"))
                self.assertEqual(self.scan(app), [("restored", "ttys004", "first-turn")])
                self.assertEqual(self.scan(app, "restored"), [("restored", "ttys004", "first-turn")])
                self.assertEqual(fleet.terminal_tty(asyncio.run(fleet.ITermControl(app).source("restored"))), "ttys004")

    def test_tab_without_tty_or_usable_login_pid_is_skipped_with_a_reason(self):
        for pid in (None, "", "0", "1", "not-a-pid", True, "999"):
            with self.subTest(pid=pid):
                app = iterm_app(("bare", "", pid), ("restored", "", "501"))
                self.assertEqual(self.scan(app), [("restored", "ttys004", "first-turn")])
                with self.assertRaisesRegex(fleet.ImportErrorDetail, "没有 tty"):
                    self.scan(app, "bare")
                with self.assertRaisesRegex(fleet.ImportErrorDetail, "没有 tty"):
                    asyncio.run(fleet.ITermControl(app).source("bare"))

    def test_two_sessions_claiming_one_terminal_are_both_dropped(self):
        for app in (iterm_app(("direct", "/dev/ttys004", None), ("restored", "", "501")),
                    iterm_app(("restored", "", "501"), ("again", "", "501"))):
            self.assertEqual(self.scan(app), [])
            for sid in [tab.sessions[0].session_id for tab in app.terminal_windows[0].tabs]:
                with self.subTest(sid=sid), self.assertRaisesRegex(fleet.ImportErrorDetail, "没有 tty"):
                    asyncio.run(fleet.ITermControl(app).source(sid))


if __name__ == "__main__":
    unittest.main()
