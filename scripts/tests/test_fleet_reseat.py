import asyncio
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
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
