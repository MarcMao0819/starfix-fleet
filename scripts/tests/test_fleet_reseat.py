import asyncio
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("reseat_fleet_import", SCRIPTS / "fleet-import.py")
fleet = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fleet
spec.loader.exec_module(fleet)
import fleet_reseat as seat
import fleet_iterm_reseat as iterm
from fleet_roster import read_table, save_table


class MovedWindowTests(unittest.TestCase):
    def test_publish_full_live_id_and_restore_exact_original_on_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "fleet-table.json"
            full = str(uuid4()).upper()
            old = {"iterm": full[:8], "backend": "iterm"}
            path.write_text(json.dumps({"member": old}))
            store = seat.move.ExistingMember(path, "member", old, root / "stage", read_table, save_table)
            row = dict(iterm=full, vendor="claude", session=str(uuid4()), cwd=temp, seat="pro", resume_argv=["claude"])
            store.add(row, "test")
            store.remove("member", "test")
            self.assertEqual(read_table(path)[0]["member"], old)
            store.finish("member", "test")
            migrated = read_table(path)[0]["member"]
            self.assertEqual(migrated["moved_from_iterm"], full)
            self.assertNotIn("iterm", migrated)
            store.remove("member", "test")
            self.assertEqual(read_table(path)[0]["member"], old)


class ReseatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.root / "fleet-table.json"
        self.sid = str(uuid4())
        self.argv = ["claude", "--resume", self.sid, "-n", "sample name", "--model", "fixture[1m]",
                     "--effort", "low", "--permission-mode", "auto"]
        self.old = dict(seat="pro", vendor="claude", backend="tmux", cwd=str(self.root),
                        agent_session=self.sid, resume_argv=self.argv, moved_from_iterm=str(uuid4()))
        self.path.write_text(json.dumps({"member": self.old, "other": {"name": "unchanged"}}))
        self.record = self.root / "session.jsonl"
        self.turn("fixture")
        self.args = SimpleNamespace(key="member", seat="main", model=None, max_context=None, wait=1)
        self.tools = SimpleNamespace(load_session=Mock(), Tmux=Mock())
        self.identity = ("1", "$7", "%8", str(self.root / "socket"), 1234, "started")
        stack.enter_context(patch.object(seat.move.session_binding, "pane_session", return_value=self.sid))
        stack.enter_context(patch.object(seat.move, "record", return_value=self.record))
        stack.enter_context(patch.object(seat, "source", return_value=(self.identity, True)))
        self.wait = stack.enter_context(patch.object(seat.move, "wait_tmux_prompt", new_callable=AsyncMock))
        self.exit = stack.enter_context(patch.object(seat, "exit_source", new_callable=AsyncMock))
        stack.enter_context(patch.object(seat, "exited", return_value=True))
        self.boot = stack.enter_context(patch.object(seat.move, "resume_one", new_callable=AsyncMock))
        stack.enter_context(patch.dict(os.environ, CTX_SNAPSHOT_DIR=str(self.root / "hud"),
                                       FLEET_HOME=str(self.root), TMUX_TMPDIR=str(self.root)))
        self.boot.side_effect = self.confirm

    def turn(self, model):
        entries = [{"type": "permission-mode", "permissionMode": "auto"},
                   {"type": "api-request", "params": {"model": model, "output_config": {"effort": "low"}}},
                   {"type": "assistant", "message": {"usage": {"input_tokens": 15, "cache_read_input_tokens": 200}}}]
        self.record.write_text("".join(json.dumps(e) + "\n" for e in entries))

    async def confirm(self, tools, key, row, table, tmp, *, after_ack):
        self.assertEqual(read_table(self.path)[0]["member"], self.old)
        self.turn(row["resume_argv"][6].removesuffix("[1m]"))
        after_ack({**row, "session": self.sid})

    async def run_seat(self):
        return await seat.reseat(self.tools, self.path, self.root, self.args)

    async def test_seat_only_keeps_every_argument_and_unrelated_member(self):
        self.assertEqual((await self.run_seat())[0], "OK")
        table = read_table(self.path)[0]
        self.assertEqual(table["member"]["resume_argv"], self.argv)
        self.assertEqual(table["member"]["moved_from_iterm"], self.old["moved_from_iterm"])
        self.assertEqual(table["member"]["seat"], "main")
        self.assertEqual(table["other"], {"name": "unchanged"})

    async def test_override_without_suffix_changes_only_model_value(self):
        self.args.model = "claude-example"
        self.assertEqual((await self.run_seat())[0], "OK")
        changed = read_table(self.path)[0]["member"]["resume_argv"]
        self.assertEqual(changed, [*self.argv[:6], "claude-example", *self.argv[7:]])
        self.assertEqual(seat.with_model(changed, "next[1m]")[6], "next[1m]")

    async def test_failed_ack_restores_original_seat_without_publishing_target(self):
        self.args.model = "alternate"
        self.boot.side_effect = [ValueError("验收失败"), "RESUMED"]
        verdict, detail = await self.run_seat()
        self.assertEqual(verdict, "FAILED")
        self.assertIn("已按原座位续回", detail)
        self.assertEqual(self.boot.await_args_list[1].args[2], self.old)
        self.assertEqual(read_table(self.path)[0]["member"], self.old)

    async def test_failed_restore_reports_both_stages(self):
        self.boot.side_effect = [ValueError("验收失败"), ValueError("原程序无法启动")]
        verdict, detail = await self.run_seat()
        self.assertEqual(verdict, "FAILED")
        self.assertIn("验收失败", detail)
        self.assertIn("原程序无法启动", detail)
        self.assertNotIn("已按原座位续回", detail)

    async def test_background_and_timeout_do_not_exit_or_relaunch(self):
        for failure in (seat.move.BackgroundTask("原标签挂着后台任务"), asyncio.TimeoutError()):
            self.wait.side_effect = failure
            verdict, detail = await self.run_seat()
            self.assertEqual(verdict, "SKIP_BUSY")
            self.assertIn("后台任务" if isinstance(failure, seat.move.BackgroundTask) else "未空闲", detail)
        self.exit.assert_not_awaited()
        self.boot.assert_not_awaited()
        self.assertEqual(read_table(self.path)[0]["member"], self.old)

    async def test_size_limit_uses_current_bound_snapshot_else_record_and_allows_equality(self):
        row = dict(record_path=str(self.record), key="member", session=self.sid)
        hud = self.root / "hud/by-tmux/socket__8.json"
        hud.parent.mkdir(parents=True)
        member = self.root / "ctx-snapshot/by-member/member.json"
        member.parent.mkdir(parents=True)
        stamp = self.record.stat().st_mtime + 1
        snapshot = dict(session_id=self.sid, updated_at=stamp, member_key="member",
                        context_window={"current_usage":{"input_tokens": 123, "cache_creation_input_tokens": 10}})
        member.write_text(json.dumps(snapshot))
        self.assertEqual(seat.context_tokens(row, self.identity[3], "%8", self.root), 133)
        hud.write_text(json.dumps({**snapshot, "updated_at":stamp+1, "tmux_pane":"%8",
                                   "tmux_socket":self.identity[3], "context_window":{
                                       "context_window_size":1000, "used_percentage":50}}))
        self.assertEqual(seat.context_tokens(row, self.identity[3], "%8", self.root), 500)
        self.args.max_context = 499
        self.assertEqual((await self.run_seat())[0], "SKIP_BIG")
        self.exit.assert_not_awaited()
        member.write_text(json.dumps({**snapshot, "session_id":str(uuid4())}))
        hud.write_text(json.dumps({**snapshot, "tmux_pane":"%8", "tmux_socket":"/another/socket"}))
        self.assertEqual(seat.context_tokens(row, self.identity[3], "%8", self.root), 215)
        self.args.max_context = 215
        self.assertEqual((await self.run_seat())[0], "OK")

    async def test_already_and_missing_leave_original_alone(self):
        self.args.seat = "pro"
        self.assertEqual((await self.run_seat())[0], "ALREADY")
        self.args.key = "other"
        self.assertEqual((await self.run_seat())[0], "NOT_FOUND")
        self.exit.assert_not_awaited()


class ITermBindingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "fleet-table.json"
        self.tab = str(uuid4()).upper()
        self.cid = str(uuid4())
        self.saved = dict(backend="iterm", vendor="claude", iterm=self.tab, agent_session=self.cid,
                          cwd=str(self.root), seat="main")
        self.path.write_text(json.dumps({"member": self.saved}))
        self.args = SimpleNamespace(key="member", seat="pro", model=None, max_context=None, wait=0)

    def test_binding_reason_wants_full_ids_and_an_absolute_folder(self):
        self.assertIsNone(iterm.binding_reason(self.saved))
        self.assertIsNone(iterm.binding_reason(dict(self.saved, agent_session=None, session=self.cid)))
        self.assertIsNone(iterm.binding_reason(dict(self.saved, iterm=self.tab.lower())))
        for change in (dict(iterm=self.tab[:8]), dict(agent_session=None), dict(agent_session=self.cid, import_token="x"),
                       dict(cwd="relative"), dict(cwd=None)):
            with self.subTest(change=change):
                self.assertEqual(iterm.binding_reason(dict(self.saved, **change)), "binding_required")

    def test_run_refuses_an_incomplete_iterm_binding_before_touching_iterm(self):
        tools = SimpleNamespace(with_iterm=Mock(), ITermControl=fleet.ITermControl)
        for change in (dict(iterm=self.tab[:8]), dict(agent_session=None), dict(cwd="relative"), dict(import_token="x")):
            with self.subTest(change=change):
                self.path.write_text(json.dumps({"member": dict(self.saved, **change)}))
                result = seat.run(tools, self.path, self.root, self.args)
                self.assertEqual((result.code, result.reason), ("NOT_FOUND", "member_missing") if "import_token" in change
                                 else ("UNSUPPORTED", "binding_required"))
        tools.with_iterm.assert_not_called()
        self.path.write_text(json.dumps({"member": dict(self.saved, vendor="codex")}))
        self.assertEqual(seat.run(tools, self.path, self.root, self.args).reason, "not_claude")
        tools.with_iterm.assert_not_called()

    def test_run_switches_a_complete_iterm_binding_and_records_recovery(self):
        terminal = object()
        tools = SimpleNamespace(with_iterm=lambda operation, adapter: asyncio.run(operation(terminal)),
                                ITermControl=fleet.ITermControl)
        for outcome in (iterm.Result("OK", "已在原标签核实同一会话与目标座位", "pro"),
                        iterm.Result("FAILED", "目标座位启动失败", "main", "startup_failed", "restored_original")):
            with self.subTest(outcome=outcome), patch.object(iterm, "switch", AsyncMock(return_value=outcome)) as switch:
                self.assertEqual(seat.run(tools, self.path, self.root, self.args), outcome)
                switch.assert_awaited_once_with(tools, terminal, self.path, self.saved, self.args)
        self.assertEqual(read_table(self.path)[0]["member"], self.saved)
        with patch.object(iterm, "switch", AsyncMock(return_value=iterm.Result(
                "FAILED", "验收失败", "main", "recovery_failed", "unverified"))):
            seat.run(tools, self.path, self.root, self.args)
        self.assertTrue(read_table(self.path)[0]["member"]["reseat_unverified"])
        self.args.seat = "main"
        with patch.object(iterm, "switch", AsyncMock(return_value=iterm.Result("ALREADY", "成员已在目标座位", "main"))):
            seat.run(tools, self.path, self.root, self.args)
        self.assertNotIn("reseat_unverified", read_table(self.path)[0]["member"])

    def test_tmux_members_keep_the_tmux_path(self):
        saved = dict(backend="tmux", vendor="claude", agent_session=self.cid, resume_argv=["claude", "--resume", self.cid])
        self.path.write_text(json.dumps({"member": saved}))
        tools = SimpleNamespace(with_iterm=Mock(), ITermControl=fleet.ITermControl)
        with patch.object(seat, "tmux_reseat", AsyncMock(return_value=iterm.Result("ALREADY", "成员已在目标座位", "main"))) as tmux:
            self.assertEqual(seat.run(tools, self.path, self.root, self.args).code, "ALREADY")
            tmux.assert_awaited_once_with(tools, self.path, self.root, self.args)
        tools.with_iterm.assert_not_called()


class SwitchIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "fleet-table.json"
        self.tab, self.cid = str(uuid4()).upper(), str(uuid4())
        self.saved = dict(backend="iterm", vendor="claude", iterm=self.tab, agent_session=self.cid,
                          cwd=str(self.root), seat="main")
        self.path.write_text(json.dumps({"member": self.saved}))
        self.args = SimpleNamespace(key="member", seat="pro", model=None, max_context=None, wait=0)
        self.panes = [object()]
        self.terminal = SimpleNamespace(
            registered_session_id=Mock(return_value=self.tab),
            session=Mock(return_value=SimpleNamespace(tab=SimpleNamespace(all_sessions=self.panes))),
            source=AsyncMock(return_value="/dev/ttys7"), send=AsyncMock())
        self.row = dict(vendor="claude", session=self.cid, cwd=str(self.root), pid=42, started="start", tty="ttys7",
                        foreground=True, env_names=[], iterm=self.tab, cmd="claude")
        self.tools = SimpleNamespace(Processes=lambda: SimpleNamespace(list=lambda: []), terminal_tty=fleet.terminal_tty,
                                     ImportErrorDetail=fleet.ImportErrorDetail, scan=AsyncMock(return_value=[self.row]),
                                     session_shell=fleet.session_shell, same_iterm=fleet.same_iterm, send=AsyncMock())

    async def switch(self, saved=None):
        return await iterm.switch_bound(self.tools, self.terminal, self.path, saved or self.saved, self.args)

    async def test_foreground_agent_must_be_child_of_the_shell_iterm_started(self):
        login = fleet.Process(1, 1, 42, "ttys7", "start", "/usr/bin/login", "login -pf demo", 0)
        shell = fleet.Process(7, 7, 42, "ttys7", "start", "zsh", "-zsh", 1)
        agent = fleet.Process(42, 42, 42, "ttys7", "start", "claude", "claude --resume x", 7)
        nested = fleet.Process(8, 8, 42, "ttys7", "start", "zsh", "zsh", 7)
        for procs in ([], [shell, agent], [login, agent], [login, nested, fleet.Process(42, 42, 42, "ttys7", "start", "claude", "claude", 8)],
                      [login, shell, fleet.Process(42, 42, 42, "ttys7", "later", "claude", "claude", 7)]):
            with self.subTest(procs=[p.pid for p in procs]):
                self.tools.Processes = lambda procs=procs: SimpleNamespace(list=lambda: procs)
                result = await self.switch()
                self.assertEqual((result.code, result.reason), ("UNSUPPORTED", "binding_required"))
        self.terminal.send.assert_not_awaited()
        # With iTerm's shell, its child Claude and the scan agreeing, identity passes and the profile is checked next.
        self.tools.Processes = lambda: SimpleNamespace(list=lambda: [login, shell, agent])
        with patch.object(iterm.move, "record", return_value=self.root / "record.jsonl"), \
             patch.object(iterm.move, "source_profile", side_effect=iterm.move.ProUnavailable):
            self.assertEqual((await self.switch()).reason, "pro_unavailable")

    async def test_conversation_folder_or_tab_mismatch_refuses_without_input(self):
        self.tools.scan.return_value = [dict(self.row, session=str(uuid4()))]
        self.assertEqual((await self.switch()).reason, "binding_changed")
        self.tools.scan.return_value = [dict(self.row, cwd="/elsewhere")]
        self.assertEqual((await self.switch()).reason, "binding_changed")
        self.tools.scan.return_value = [self.row]
        self.assertEqual((await self.switch(dict(self.saved, cwd="/elsewhere"))).reason, "binding_changed")
        self.assertEqual((await self.switch(dict(self.saved, agent_session=None))).reason, "binding_changed")
        self.panes.append(object())
        self.terminal.source.reset_mock()
        self.assertEqual((await self.switch()).reason, "binding_required")
        self.terminal.source.assert_not_awaited()
        self.terminal.send.assert_not_awaited()
        self.assertEqual(read_table(self.path)[0]["member"], self.saved)


CLAUDE = "/opt/agents/claude"
IDLE = "────────\n❯ \n────────"
UNPROVED = "启动会话号与当前记录不同：启动会话号是旧号，但找不到它换到当前号的记录"
UNIDENTIFIED = "同一工作目录里还有一个会话，编号无法确认。请在原程序中关闭它再试。"
TASK_MENU = ("\x00❯\x001.\x00Exit\x00and\x00stop\x00tasks\n"
             "  2. Move to background and exit\n"
             "\x00\x00\x003.\x00Stay\n"
             " Enter to confirm · Esc to cancel")
TRUST_NO = (" Claude Code'll be able to read, edit, and execute files here. This is your\n"
            " home folder, so Yes lasts for this session only.\n"
            "\x00❯\x00No,\x00exit\n"
            "  Yes,\x00I\x00trust\x00this\x00folder\n"
            " enter to confirm · esc to cancel\n")
TRUST_YES = TRUST_NO.replace("❯\x00No", " \x00No").replace("  Yes,", " ❯\x00Yes,")


def process(pid, ppid, tty, argv, *, started="start", active=False, executable=None):
    return fleet.Process(pid, pid, pid if active else 0, tty, started,
                         executable or argv[0], shlex.join(argv), ppid)


def chain(tty, login_pid, shell_pid, agent_pid, argv, *, agent_started="start",
          shell_active=False, agent_active=False, agent_ppid=None):
    rows = [process(login_pid, 0, tty, ["login", "-pf", "demo"], executable="/usr/bin/login"),
            process(shell_pid, login_pid, tty, ["-zsh"], executable="/bin/zsh", active=shell_active)]
    if agent_pid is not None:
        rows.append(process(agent_pid, shell_pid if agent_ppid is None else agent_ppid, tty, argv,
                            started=agent_started, active=agent_active, executable=argv[0]))
    return rows


class ITermCauseTests(unittest.TestCase):
    """Cleared sessions and another member's unidentified Claude on the iTerm reseat path."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "fleet-table.json"
        self.record = self.root / "session.jsonl"
        self.tab, self.other = str(uuid4()).upper(), str(uuid4()).upper()
        self.sid, self.old = str(uuid4()), str(uuid4())
        entries = [{"type": "permission-mode", "permissionMode": "auto"},
                   {"type": "api-request", "params": {"model": "haiku", "output_config": {"effort": "low"}}},
                   {"type": "assistant", "message": {"model": "haiku"}}]
        self.record.write_text("".join(json.dumps(row) + "\n" for row in entries))
        self.saved = dict(backend="iterm", vendor="claude", iterm=self.tab, agent_session=self.sid,
                          cwd=str(self.root), seat="pro")
        self.args = SimpleNamespace(key="member", seat="main", model=None, max_context=None, wait=0)
        self.captured = {}
        clean = os.environ.copy()
        for name in ("STEWARD_DATA_DIR", "FLEET_TABLE", "FLEET_HOME", "TMUX", "TMUX_PANE",
                     "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            clean.pop(name, None)
        clean.update(FLEET_HOME=str(self.root), HOME=str(self.root), TMPDIR=str(self.root),
                     FLEET_TEST_ISOLATED="1")
        patcher = patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stamp(self, moment):
        text = "%a %b %d %H:%M:%S %Y"
        return (time.strftime(text, time.localtime(moment)), time.strftime(text, time.gmtime(moment)))

    def write_status(self, proc_start, *, pid=42, session=None, recorded_pid=None):
        directory = self.root / ".claude" / "sessions"
        directory.mkdir(parents=True, exist_ok=True)
        payload = {"pid": pid if recorded_pid is None else recorded_pid,
                   "sessionId": self.sid if session is None else session, "procStart": proc_start,
                   "status": "idle"}
        (directory / f"{pid}.json").write_text(json.dumps(payload))
        seat.move.catalog._claude_session_cache.clear()

    def write_steward(self, session):
        data = self.root / "steward" / "data"
        data.mkdir(parents=True, exist_ok=True)
        (data / "state-member.json").write_text(json.dumps({"key": "member", "session_id": session}))

    def drive(self, *, session, proved=False, foreign=None, started=None, dialog=None, initial=IDLE,
              new_status="valid", original="pro"):
        new_start, new_utc = self.stamp(1790000030)
        default_start, utc = self.stamp(1790000000)
        if started is None:
            started = default_start
            if session == self.sid:
                self.write_status(utc)
        boot = [CLAUDE, "--resume", session, "--model", "haiku", "--effort", "low",
                "--permission-mode", "auto"]
        table = {"member": self.saved}
        if foreign and foreign != "stray":
            table["secretary"] = dict(backend="iterm", vendor="claude", iterm=self.other,
                                      agent_session=str(uuid4()), cwd=str(self.root), seat="main")
            if foreign == "tmux":
                table["secretary"].update(backend="tmux", session="secretary")
            if foreign == "codex":
                table["secretary"]["vendor"] = "codex"
            if foreign == "duplicate":
                table["third"] = dict(table["secretary"], agent_session=str(uuid4()))
            if foreign in ("stale", "conflict"):
                table["secretary"]["agent_session"] = self.old
        self.path.write_text(json.dumps(table))
        if proved:
            folder = self.root / ".tmux-sessions"
            folder.mkdir()
            (folder / "member.json").write_text(json.dumps([self.old, self.sid]))
        phase = {"name": "live"}
        board = {"screen": initial, "reads": 0, "frames": []}
        self.sent = []
        self.trust_reads = []
        record, work = str(self.record), self.saved["cwd"]

        def snapshot():
            if phase["name"] == "shell":
                own = chain("ttys7", 1, 7, None, boot, shell_active=True)
            elif phase["name"] == "up":
                own = chain("ttys7", 1, 7, board["pid"], board["argv"],
                            agent_started=new_start, agent_active=not board.get("lost"))
            else:
                own = chain("ttys7", 1, 7, 42, boot, agent_started=started, agent_active=True)
            if foreign == "idle":
                extra = chain("ttys8", 2, 8, 99, [CLAUDE], shell_active=True)
            elif foreign == "reuse" and phase["name"] != "live":
                extra = chain("ttys9", 3, 9, 99, [CLAUDE], agent_started=new_start, agent_active=True)
            elif foreign:
                extra = chain("ttys8", 2, 8, 99, [CLAUDE], agent_active=True)
            else:
                extra = []
            return own + extra

        class Processes:
            def list(self):
                return snapshot()

            def open_files(self, pid=None, *, pids=None, timeout=10):
                return {item.pid: self.files(item.pid) for item in snapshot()}

            def files(processes, pid):
                if ((pid == 42 and foreign in ("stale", "conflict"))
                        or (pid == 43 and new_status == "conflict")):
                    other = seat.move.catalog.roots()["claude"] / "demo" / (self.old + ".jsonl")
                    return work, [str(other)]
                return work, [record] if pid in (42, 43, 44) else []

        class TextScreen:
            def __init__(self, text):
                self.lines = text.split("\n")
                self.number_of_lines = len(self.lines)

            def line(self, index):
                text = self.lines[index]
                return SimpleNamespace(string=text, string_at=text.__getitem__, style_at=lambda _: None)

        async def contents():
            board["reads"] += 1
            if board["reads"] == 2 and dialog == "draft":
                return TextScreen(IDLE.replace("❯ ", "❯ 草稿"))
            if board["frames"]:
                frame = board["frames"].pop(0)
                if frame is None:
                    phase["name"] = "shell"
                    return TextScreen("$ ")
                return TextScreen(frame)
            if phase["name"] == "shell" and dialog == "screen-error":
                raise OSError("退出后暂时无法读屏")
            if board["screen"] == TASK_MENU and dialog == "tasks-tty":
                board["moved"] = True
            if board["screen"] == TASK_MENU and dialog == "tasks-repaint":
                board["screen"] = TASK_MENU.replace("Stay", "Delete")
                return TextScreen(TASK_MENU)
            if board["reads"] == {"removed": 1, "removed-late": 2}.get(foreign):
                table.pop("secretary")
                self.path.write_text(json.dumps(table))
            left = board.get("late_left")
            if left:
                board["late_left"] = left - 1
                self.trust_reads.append("no")
                return TextScreen(TRUST_NO)
            if "late_left" in board:
                self.trust_reads.append("yes")
            return TextScreen(board["screen"])

        def pane():
            return SimpleNamespace(tab=SimpleNamespace(all_sessions=[object()]),
                                   async_get_screen_contents=contents)

        panes = {self.tab: pane(), self.other: pane()}
        if dialog == "no-tab":
            panes[self.tab].tab = None

        def registered_session_id(saved):
            if saved in panes:
                return saved
            raise fleet.ImportErrorDetail("无法唯一确认登记的 iTerm2 窗格")

        def session(tab):
            try:
                return panes[tab]
            except KeyError:
                raise fleet.ImportErrorDetail("原 iTerm2 会话已不在") from None

        async def source(tab):
            if tab == self.tab:
                if dialog == "detach":
                    panes[tab].tab = None
                return "/dev/ttys9" if board.get("moved") else "/dev/ttys7"
            if tab == self.other:
                return "/dev/ttys8"
            raise fleet.ImportErrorDetail("无终端")

        async def send(tab, text):
            self.sent.append(text)
            if text.startswith("/exit"):
                if dialog == "exit-uncertain":
                    raise OSError("退出请求回执丢失")
                if dialog == "exit-history":
                    board["frames"] = ["Enter to confirm\n之前的 Exit and stop tasks\n❯ /exit", None]
                elif dialog in ("tasks-transition", "tasks-closing", "tasks-second-frame"):
                    if dialog == "tasks-transition":
                        board["frames"] = [TASK_MENU.splitlines()[0]]
                    elif dialog == "tasks-second-frame":
                        board["frames"] = [TASK_MENU, "重绘中"]
                    board["screen"] = TASK_MENU
                elif dialog == "tasks-other":
                    board["screen"] = ("之前的 Exit and stop tasks 和 Stay\n❯ 1. Continue\n"
                                       "  2. Cancel\n  3. Delete\nEnter to confirm · Esc to cancel")
                elif dialog in ("tasks", "tasks-tty", "tasks-repaint"):
                    board["screen"] = TASK_MENU
                else:
                    phase["name"] = "shell"
                    if dialog == "shell-history":
                        board["screen"] = TASK_MENU + "\n$ "
            elif text == "3":
                if dialog in ("tasks-transition", "tasks-closing"):
                    board["frames"] = ["Exit and stop tasks", "关闭中"]
                board["screen"] = IDLE
            elif "--iterm-plan" in text:
                phase["name"] = "up"
                path = Path(shlex.split(text)[-1])
                plan = json.loads(path.read_text())
                path.unlink()
                pid = board.get("pid", 42) + 1
                board.update(screen=IDLE, seat=plan["seat"], argv=plan["argv"], pid=pid)
                if new_status not in ("late", "late-stale", "missing", "conflict"):
                    self.write_status(utc if new_status == "stale" else new_utc, pid=pid,
                                      recorded_pid=99 if new_status == "wrong-pid" else pid,
                                      session=self.old if new_status == "wrong-id" else self.sid)
                    if new_status == "bad":
                        (self.root / ".claude/sessions/43.json").write_text("{")
                if dialog == "workspace-history":
                    board["frames"] = ["home folder 和 Yes, I trust this folder\n正在启动"] * 2
                elif dialog == "trust-history":
                    board["screen"] = ("说明 home folder 可选 No, exit 或 Yes, I trust this folder\n"
                                       "❯ 1. Allow\n  2. Reject\nEnter to confirm · Esc to cancel")
                elif dialog and dialog.startswith("trust"):
                    board["screen"] = TRUST_NO
                    if dialog == "trust-scrollback":
                        board["screen"] = "❯ /exit\n❯ shell\n" + TRUST_NO
                    elif dialog == "trust-drawing":
                        board["frames"] = [TRUST_NO.partition("❯")[0]] * 2
                    elif dialog == "trust-second-frame":
                        board["frames"] = [TRUST_NO, TRUST_NO, "重绘中"]
            elif text == "\x1b[B" and dialog != "trust-stuck":
                board["screen"] = TRUST_YES
                if new_status == "late-stale":
                    self.write_status(utc, pid=board["pid"])
                if dialog == "trust-late":
                    board["late_left"] = 2
                elif dialog == "trust-down":
                    board["frames"] = ["重绘中"]
                elif dialog == "trust-second-frame":
                    board["frames"] = [TRUST_YES, "重绘中"]
                elif dialog == "trust-scrollback":
                    board["screen"] = "❯ /exit\n" + TRUST_YES
                elif dialog == "trust-mixed":
                    board["screen"] = "❯ Yes, I trust this folder\n" + TRUST_NO
                elif dialog == "trust-tty":
                    board["moved"] = True
                elif dialog == "trust-roster":
                    table["member"] = dict(self.saved, iterm=self.other)
                    self.path.write_text(json.dumps(table))
                elif dialog == "trust-foreground":
                    board["lost"] = True
            elif text == "\r":
                if new_status == "late":
                    self.write_status(new_utc, pid=board["pid"])
                if dialog == "trust-rollback" and board["seat"] != original:
                    phase["name"] = "shell"
                board["screen"] = IDLE

        row = dict(vendor="claude", session=self.sid, cwd=work, pid=42, started=started,
                   tty="ttys7", foreground=True, env_names=[], iterm=self.tab, cmd=shlex.join(boot))

        async def scan(terminal, processes, only=None):
            if phase["name"] == "shell":
                return []
            if phase["name"] == "up":
                return await fleet.scan(terminal, processes, only)
            if foreign in ("stale", "conflict"):
                return await fleet.scan(terminal, processes, only)
            return [row]

        async def terminals(only=None):
            yield fleet.Terminal(self.tab, "ttys7", "demo", [])

        def profile(pid, vendor, *, resolve_executable=False):
            if pid in (43, 44):
                return board["argv"], board["seat"]
            return list(boot), original

        real_resume = iterm.move.resume_profile

        def resume(*args, **kwargs):
            argv, permissions = real_resume(*args, **kwargs)
            if proved:
                self.write_status(utc)
            self.captured["argv"] = list(argv)
            self.captured["origin"] = kwargs.get("origin")
            return argv, permissions

        terminal = SimpleNamespace(registered_session_id=registered_session_id, session=session,
                                   source=source, terminals=terminals, send=AsyncMock(side_effect=send))
        tools = SimpleNamespace(
            Processes=lambda: Processes(), with_iterm=lambda operation, adapter: asyncio.run(operation(terminal)),
            ITermControl=fleet.ITermControl, terminal_tty=fleet.terminal_tty,
            ImportErrorDetail=fleet.ImportErrorDetail, scan=scan, session_shell=fleet.session_shell,
            same_iterm=fleet.same_iterm, is_shell=fleet.is_shell, alive=fleet.alive, until=fleet.until,
            load_session=lambda item: None, session_processes=fleet.session_processes,
            agent_args=fleet.agent_args, file_session=fleet.file_session)

        # 只推进换座轮询的时钟，保留事件循环和进程时间核验。
        elapsed = 0

        async def advance(seconds):
            nonlocal elapsed
            elapsed += seconds
            await asyncio.sleep(0)

        with patch.object(iterm, "time", SimpleNamespace(monotonic=lambda: elapsed)), \
             patch.object(iterm, "asyncio", SimpleNamespace(sleep=advance, CancelledError=asyncio.CancelledError)), \
             patch.object(iterm.move, "record", return_value=self.record), \
             patch.object(iterm.move, "source_profile", profile), \
             patch.object(iterm.move, "resume_profile", resume):
            result = seat.run(tools, self.path, self.root, self.args)
        return result, table.get("secretary")

    def test_proved_clear_resumes_the_current_session(self):
        result, _ = self.drive(session=self.old, proved=True)
        self.assertEqual(result.code, "OK", result.detail)
        self.assertEqual(self.captured["argv"][:3], [CLAUDE, "--resume", self.sid])
        self.assertNotIn(self.old, self.captured["argv"])
        self.assertTrue(callable(self.captured["origin"]))
        member = read_table(self.path)[0]["member"]
        self.assertEqual(member["seat"], "main")
        self.assertEqual(member["agent_session"], self.sid)

    def test_claude_status_file_accepts_a_cleared_launch_without_a_journal(self):
        started, proc_start = self.stamp(1790000000)
        self.write_status(proc_start)
        result, _ = self.drive(session=self.old, started=started)
        self.assertEqual(result.code, "OK", result.detail)
        self.assertEqual(self.captured["argv"][:3], [CLAUDE, "--resume", self.sid])
        self.assertNotIn(self.old, self.captured["argv"])

    def test_status_file_accepts_a_clear_while_the_steward_state_is_stale(self):
        started, proc_start = self.stamp(1790000000)
        self.write_status(proc_start)
        self.write_steward(self.old)
        result, _ = self.drive(session=self.old, started=started)
        self.assertEqual(result.code, "OK", result.detail)
        self.assertNotIn(self.old, self.captured["argv"])

    def test_status_file_miss_keeps_the_original_origin_error(self):
        started, proc_start = self.stamp(1790000000)
        wrong_start = self.stamp(1790000060)[1]
        cases = {
            "other session": dict(proc_start=proc_start, session=self.old),
            "wrong pid": dict(proc_start=proc_start, recorded_pid=99),
            "wrong start": dict(proc_start=wrong_start),
            "missing": None,
        }
        for name, status in cases.items():
            with self.subTest(name=name):
                path = self.root / ".claude" / "sessions" / "42.json"
                path.unlink(missing_ok=True)
                if status:
                    self.write_status(**status)
                result, _ = self.drive(session=self.old, started=started)
                self.assertEqual(result.detail, "座位验收失败：ValueError " + UNPROVED)
                self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_stale_steward_still_refuses_when_the_status_file_does_not_prove(self):
        started, proc_start = self.stamp(1790000000)
        self.write_status(proc_start, session=self.old)
        self.write_steward(self.old)
        result, _ = self.drive(session=self.old, started=started)
        self.assertEqual(result.detail, "座位验收失败：ValueError 启动会话号与当前记录不同：交接管家记录的当前会话号与名册不同")
        self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_move_origin_ignores_the_claude_status_file(self):
        _, proc_start = self.stamp(1790000000)
        self.write_status(proc_start)
        self.path.write_text(json.dumps({"member": self.saved}))
        store = seat.move.ExistingMember(self.path, "member", self.saved, None, read_table, save_table)
        with self.assertRaisesRegex(ValueError, "找不到它换到当前号的记录"):
            seat.move.launch_origin(store, self.sid)(self.old)

    def test_unproved_clear_stays_failed_and_names_the_cause(self):
        result, _ = self.drive(session=self.old, proved=False)
        self.assertEqual((result.code, result.reason), ("FAILED", "verification_failed"))
        self.assertEqual(result.detail, "座位验收失败：ValueError " + UNPROVED)
        self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_other_members_foreground_claude_does_not_block(self):
        result, secretary = self.drive(session=self.sid, foreign="member")
        self.assertEqual(result.code, "OK", result.detail)
        table = read_table(self.path)[0]
        self.assertEqual(table["member"]["seat"], "main")
        self.assertEqual(table["secretary"], secretary)

    def test_stale_instance_or_conflicting_open_record_refuses_before_exit(self):
        started, utc = self.stamp(1790000000)
        for kind in ("stale", "expired", "conflict", "wrong-pid", "missing", "bad"):
            with self.subTest(kind=kind):
                self.write_status(self.stamp(1789999940)[1] if kind in ("stale", "expired") else utc,
                                  recorded_pid=99 if kind == "wrong-pid" else 42)
                path = self.root / ".claude/sessions/42.json"
                if kind == "missing":
                    path.unlink()
                if kind == "bad":
                    path.write_text("{")
                result, _ = self.drive(session=self.sid, started=started, foreign=kind)
                self.assertEqual(self.sent, [])
                self.assertEqual(result.code, "FAILED")
                self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_unverified_other_registration_is_not_a_foreground_exemption(self):
        for kind in ("tmux", "codex", "duplicate"):
            with self.subTest(kind=kind):
                result, _ = self.drive(session=self.sid, foreign=kind)
                self.assertEqual(self.sent, [])
                self.assertEqual(result.code, "FAILED")
                self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_other_registration_disappearing_while_idle_blocks_exit(self):
        result, _ = self.drive(session=self.sid, foreign="removed")
        self.assertEqual(self.sent, [])
        self.assertEqual(result.code, "FAILED")
        self.assertEqual(read_table(self.path)[0], {"member": self.saved})

    def test_reused_foreign_pid_after_exit_blocks_both_launches(self):
        result, _ = self.drive(session=self.sid, foreign="reuse")
        self.assertEqual(self.sent, ["/exit\r"])
        self.assertEqual(result.code, "FAILED")
        self.assert_unverified(result)

    def test_uncertain_exit_preserves_cause_and_does_not_relaunch(self):
        result, _ = self.drive(session=self.sid, dialog="exit-uncertain")
        self.assertEqual(result.detail, "座位验收失败：OSError 退出请求回执丢失")
        self.assertEqual(self.sent, ["/exit\r"])
        self.assert_unverified(result)

    def assert_unverified(self, result):
        self.assertEqual((result.seat, result.recovery), (None, "unverified"))
        self.assertEqual(read_table(self.path)[0]["member"], dict(self.saved, reseat_unverified=True))

    def test_holder_disappears_during_final_idle_read(self):
        result, _ = self.drive(session=self.sid, foreign="removed-late")
        self.assertEqual(self.sent, [])
        self.assertEqual(result.code, "FAILED")
        self.assertEqual(read_table(self.path)[0], {"member": self.saved})

    def test_missing_tab_before_and_during_verification(self):
        for dialog, code, reason in (("no-tab", "UNSUPPORTED", "binding_required"),
                                     ("detach", "FAILED", "binding_changed")):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                self.assertEqual((result.code, result.reason), (code, reason))
                self.assertEqual(self.sent, [])
                self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_unproved_unidentified_claude_still_blocks(self):
        for kind in ("stray", "idle"):
            with self.subTest(kind=kind):
                result, secretary = self.drive(session=self.sid, foreign=kind)
                self.assertEqual((result.code, result.reason), ("FAILED", "verification_failed"))
                self.assertEqual(result.detail, "座位验收失败：ImportErrorDetail " + UNIDENTIFIED)
                self.assertEqual(read_table(self.path)[0]["member"], self.saved)
                if secretary:
                    self.assertEqual(read_table(self.path)[0]["secretary"], secretary)

    def test_generic_iterm_wrapper_reports_the_original_cause(self):
        self.path.write_text(json.dumps({"member": self.saved}))

        def with_iterm(operation, adapter):
            try:
                raise ValueError("启动会话号与当前记录不同")
            except ValueError as error:
                raise fleet.ImportErrorDetail(
                    "无法完成 iTerm2 操作，请确认 iTerm2 已运行并开启 Python API（ValueError）") from error

        tools = SimpleNamespace(with_iterm=with_iterm, ITermControl=fleet.ITermControl)
        result = seat.run(tools, self.path, self.root, self.args)
        self.assertEqual(result.detail, "座位验收失败：ValueError 启动会话号与当前记录不同")
        self.assertEqual((result.code, result.reason), ("FAILED", "verification_failed"))

    def test_scheduled_task_menu_stays_and_does_not_relaunch(self):
        result, _ = self.drive(session=self.sid, dialog="tasks")
        self.assertEqual((result.code, result.reason, result.seat),
                         ("SKIP_BUSY", "scheduled_task", "pro"))
        self.assertEqual(result.detail, "原会话挂着定时任务，请先记下并删掉，换完再重建")
        self.assertEqual(self.sent.count("/exit\r"), 1)
        self.assertIn("3", self.sent)
        self.assertNotIn("1", self.sent)
        self.assertNotIn("2", self.sent)
        self.assertFalse(any("member_launch" in text for text in self.sent))
        self.assertEqual(read_table(self.path)[0]["member"]["seat"], "pro")

    def test_unrelated_menu_changed_menu_or_moved_terminal_never_gets_three(self):
        for dialog in ("tasks-other", "tasks-repaint", "tasks-tty"):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                self.assertEqual(self.sent, ["/exit\r"])
                self.assertEqual(result.code, "FAILED")
                self.assert_unverified(result)

    def test_exit_ignores_older_confirmation_and_partial_menu_frames(self):
        for dialog in ("exit-history", "tasks-transition", "tasks-closing", "tasks-second-frame"):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                tasks = dialog.startswith("tasks")
                expected = ("SKIP_BUSY", "pro", "scheduled_task") if tasks else ("OK", "main", None)
                self.assertEqual((result.code, result.seat, result.reason), expected)
                self.assertEqual(self.sent.count("3"), int(tasks))
                self.assertEqual(result.recovery, "none")
                self.assertEqual(read_table(self.path)[0]["member"], dict(self.saved, seat=result.seat))

    def test_normal_exit_needs_no_screen_and_never_types_three_into_the_shell(self):
        for dialog in ("shell-history", "screen-error"):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                self.assertNotIn("3", self.sent)
                self.assertEqual((result.code, result.seat, result.recovery), ("OK", "main", "none"))
                self.assertEqual(read_table(self.path)[0]["member"]["seat"], "main")

    def test_home_trust_enters_only_after_the_cursor_is_on_yes(self):
        result, _ = self.drive(session=self.sid, dialog="trust")
        self.assertEqual(result.code, "OK", result.detail)
        self.assertEqual(self.sent.count("/exit\r"), 1)
        self.assertEqual(sum("member_launch" in text for text in self.sent), 1)
        arrow = self.sent.index("\x1b[B")
        enter = self.sent.index("\r")
        self.assertLess(arrow, enter)
        self.assertEqual(self.sent.count("\r"), 1)

    def test_home_trust_enters_when_the_cursor_arrives_on_the_third_read(self):
        result, _ = self.drive(session=self.sid, dialog="trust-late")
        self.assertEqual(result.code, "OK", result.detail)
        self.assertEqual(self.trust_reads[:3], ["no", "no", "yes"])
        arrow = self.sent.index("\x1b[B")
        enter = self.sent.index("\r")
        self.assertLess(arrow, enter)
        self.assertEqual(self.sent.count("\r"), 1)
        self.assertEqual(sum("member_launch" in text for text in self.sent), 1)

    def test_home_trust_ignores_history_and_waits_for_complete_frames(self):
        for dialog in ("trust-scrollback", "trust-drawing", "trust-down", "trust-second-frame"):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                self.assertEqual((result.code, result.seat), ("OK", "main"), result.detail)
                self.assertEqual(self.sent[2:], ["\x1b[B", "\r"])

    def test_workspace_skips_home_trust_history_during_startup(self):
        folder = self.root / "workspace"
        folder.mkdir()
        self.saved["cwd"] = str(folder)
        result, _ = self.drive(session=self.sid, dialog="workspace-history")
        self.assertEqual((result.code, result.seat), ("OK", "main"), result.detail)
        self.assertEqual(self.sent[2:], [])

    def test_home_trust_can_precede_first_session_file(self):
        result, _ = self.drive(session=self.sid, dialog="trust", new_status="late")
        self.assertEqual((result.code, result.seat), ("OK", "main"), result.detail)
        self.assertEqual(self.sent[2:], ["\x1b[B", "\r"])

    def test_stale_status_appearing_after_down_blocks_enter(self):
        result, _ = self.drive(session=self.sid, dialog="trust", new_status="late-stale")
        self.assertEqual(self.sent[2:], ["\x1b[B"])
        self.assertEqual((result.code, result.reason), ("FAILED", "binding_changed"))
        self.assert_unverified(result)

    def test_home_trust_refuses_invalid_evidence_and_requires_status_at_idle(self):
        for kind in ("missing", "conflict", "bad", "wrong-id", "wrong-pid", "stale"):
            with self.subTest(status=kind):
                result, _ = self.drive(session=self.sid, dialog="trust", new_status=kind)
                self.assertEqual(self.sent[2:], ["\x1b[B", "\r"] if kind == "missing" else [])
                self.assertEqual(result.code, "FAILED")
                self.assert_unverified(result)

    def test_home_trust_is_separate_for_rollback(self):
        result, _ = self.drive(session=self.sid, dialog="trust-rollback")
        self.assertEqual((result.code, result.reason, result.seat, result.recovery),
                         ("FAILED", "startup_failed", "pro", "restored_original"))
        self.assertEqual(self.sent[2:4], ["\x1b[B", "\r"])
        self.assertEqual(self.sent[5:], ["\x1b[B", "\r"])
        self.assertEqual(read_table(self.path)[0]["member"], self.saved)

    def test_home_trust_does_not_enter_when_the_cursor_stays_put(self):
        result, _ = self.drive(session=self.sid, dialog="trust-stuck")
        self.assertEqual((result.code, result.reason), ("FAILED", "startup_failed"))
        self.assertIn("\x1b[B", self.sent)
        self.assertNotIn("\r", self.sent)
        self.assertEqual(self.sent.count("/exit\r"), 1)
        self.assertEqual(sum("member_launch" in text for text in self.sent), 1)
        self.assertEqual((result.seat, result.recovery), (None, "unverified"))
        self.assertEqual(read_table(self.path)[0]["member"], dict(self.saved, reseat_unverified=True))

    def test_trust_requires_the_current_prompt_and_only_its_own_cursor(self):
        for dialog in ("trust-history", "trust-mixed"):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                self.assertEqual(self.sent.count("\x1b[B"), int(dialog == "trust-mixed"))
                self.assertNotIn("\r", self.sent)
                self.assertEqual(result.code, "FAILED")

    def test_retry_cannot_verify_a_seat_still_at_trust(self):
        self.saved.update(seat="main", reseat_unverified=True)
        self.args.seat = "pro"
        result, _ = self.drive(session=self.sid, initial=TRUST_NO)
        self.assertEqual((result.code, result.seat, result.recovery), ("SKIP_BUSY", None, "unverified"))
        self.assertEqual(self.sent, [])
        self.assertEqual(read_table(self.path)[0]["member"], self.saved)

        result, _ = self.drive(session=self.sid)
        self.assertEqual((result.code, result.seat), ("ALREADY", "pro"))
        self.assertEqual(self.sent, [])
        self.assertNotIn("reseat_unverified", read_table(self.path)[0]["member"])

    def test_trust_rechecks_terminal_roster_and_foreground_after_down(self):
        for dialog in ("trust-tty", "trust-roster", "trust-foreground"):
            with self.subTest(dialog=dialog):
                result, _ = self.drive(session=self.sid, dialog=dialog)
                self.assertEqual(self.sent.count("\x1b[B"), 1)
                self.assertNotIn("\r", self.sent)
                self.assertEqual(result.code, "FAILED")
                if dialog == "trust-roster":
                    self.assertEqual(read_table(self.path)[0]["member"], dict(self.saved, iterm=self.other))
                    self.assertEqual((result.seat, result.recovery), (None, "unverified"))
                else:
                    self.assert_unverified(result)

    def test_pending_retries_never_report_unpublished_seats(self):
        self.saved.update(seat="main", reseat_unverified=True)
        for dialog, code, reason in (("draft", "SKIP_BUSY", "draft"),
                                     ("unknown", "FAILED", "verification_failed"),
                                     ("large", "SKIP_BIG", None),
                                     ("pro", "FAILED", "pro_unavailable"),
                                     ("tasks", "SKIP_BUSY", "scheduled_task")):
            with self.subTest(dialog=dialog):
                self.args.max_context = 10 if dialog in ("unknown", "large") else None
                self.args.seat = "pro" if dialog == "pro" else "main"
                usage = {"used": 11} if dialog == "large" else None
                with patch.object(seat.move.transcript, "context", return_value=usage), \
                     patch.object(seat.move, "pro_token", side_effect=ValueError):
                    result, _ = self.drive(session=self.sid, dialog=dialog,
                                           original="main" if dialog == "pro" else "pro")
                self.assertEqual((result.code, result.reason), (code, reason))
                self.assert_unverified(result)
                self.assertEqual(self.sent, ["/exit\r", "3"] if dialog == "tasks" else [])
