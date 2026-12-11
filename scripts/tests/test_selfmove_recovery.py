"""Registered moves against a private tmux server and an in-memory iTerm tab."""
import asyncio
from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_fleet_import import FakeControl, FakeProcesses, PrivateTakeoverTmux, fleet, proc
import fleet_move as move

SOURCE_PID = 41001
RESTORE_PID = 41002
SESSION = "sample"
LOADING = "正在加载原对话"
IDLE = "────────\n❯ \n────────"

spec = importlib.util.spec_from_file_location("selfmove_member", fleet.SCRIPTS / "fleet-member.py")
member = importlib.util.module_from_spec(spec)
spec.loader.exec_module(member)


class Clock:
    def __init__(self):
        self.now = 0
        self.tick = lambda: None

    def monotonic(self):
        return self.now

    async def sleep(self, delay):
        self.now += 1
        self.tick()
        await asyncio.sleep(0)


class OriginalTab(FakeControl):
    def __init__(self, processes, clock):
        super().__init__(processes, tty="ttys999")
        self.clock = clock
        self.restored_at = None
        self.restored_process = None
        self.prompt_after = 0
        self.prompt = IDLE
        self.restore_reads = 0

    async def send(self, sid, text):
        assert sid == "term1"
        self.sent.append(text)
        if text == "/exit\r":
            self.processes.rows = [proc(10, "zsh", self.tty)]
        else:
            self.restored_at = self.clock.now
            self.processes.rows = [self.restored_process]

    def session(self, sid):
        session = super().session(sid)
        session.async_get_screen_contents = self.contents
        return session

    async def contents(self):
        self.restore_reads += 1
        lines = self.prompt if self.clock.now - self.restored_at >= self.prompt_after else LOADING
        rows = [SimpleNamespace(string=line, string_at=line.__getitem__, style_at=lambda _: None)
                for line in lines.splitlines()]
        return SimpleNamespace(number_of_lines=len(rows), line=rows.__getitem__)


class Destination(PrivateTakeoverTmux):
    def __init__(self, processes, clock):
        super().__init__(processes)
        self.clock = clock
        self.screen = IDLE
        self.prompt_after = None

    def up(self, key, token):
        super().up(key, token)
        tty = self.owned(key, token)[1]

        def paint(screen):
            with open(tty, "wb", buffering=0) as out:
                out.write(("\x1b[2J\x1b[H" + screen + "\n").encode())

        def tick():
            if self.prompt_after is not None and self.clock.now == self.prompt_after:
                paint(IDLE)

        paint(self.screen)
        self.clock.tick = tick

    def stop(self, key, token):
        super().stop(key, token)
        self.clock.tick = lambda: None
        self.processes.rows = [row for row in self.processes.rows if row.pid != self.pid]


class SelfMoveRecoveryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.table = home / "fleet-table.json"
        self.original = {"role": "crew", "backend": "iterm", "iterm": "term1",
                         "vendor": "claude", "agent_session": SESSION, "name": "Fixture"}
        self.table.write_text(json.dumps({"fixture": self.original}))
        self.record = home / "sample.jsonl"
        self.record.touch()
        self.argv = ["/fixture/bin/claude", "--resume", SESSION]
        self.clock = Clock()
        shell = fleet.Process(10, 10, SOURCE_PID, "ttys999", "start", "zsh", "zsh")
        self.processes = FakeProcesses([proc(SOURCE_PID, " ".join(self.argv), shell.tty), shell])
        self.terminal = OriginalTab(self.processes, self.clock)
        self.tmux = Destination(self.processes, self.clock)
        stack.enter_context(patch.dict(os.environ, {
            "FLEET_HOME": str(home), "FLEET_TABLE": str(self.table), "FLEET_TMUX_SOCKET": str(home / "m"),
            "CLAUDE_CONFIG_DIR": str(home / "c"),
        }))
        self.addCleanup(self.tmux.call, "kill-server")
        self.report = Mock(return_value=SimpleNamespace(returncode=0))
        real_command = fleet.command

        def command(args, **options):
            if Path(args[1]).name == "local-say.py":
                return self.report(args, **options)
            return real_command(args, **options)

        self.ack = AsyncMock()
        for obj, field, value in [
            (member, "importer", lambda: fleet),
            (fleet, "Processes", lambda: self.processes),
            (fleet, "Tmux", lambda: self.tmux),
            (fleet, "with_iterm", lambda run, _: asyncio.run(run(self.terminal))),
            (fleet, "os", SimpleNamespace(**{**vars(os), "kill": Mock(side_effect=ProcessLookupError)})),
            (fleet, "load_session", Mock()),
            (fleet, "command", command),
            (move, "record", Mock(return_value=self.record)),
            (move, "source_idle", AsyncMock()),
            (move, "source_profile", Mock(return_value=(self.argv, "main"))),
            (move, "resume_profile", Mock(return_value=(self.argv, {}))),
            (move, "ask_ack", self.ack),
        ]:
            stack.enter_context(patch.object(obj, field, value))
        stack.enter_context(patch.object(self.terminal, "registered_session_id", lambda sid: sid, create=True))
        virtual_asyncio = SimpleNamespace(**{**vars(asyncio), "sleep": self.clock.sleep})
        for obj in (fleet, move):
            stack.enter_context(patch.object(obj, "time", self.clock))
            stack.enter_context(patch.object(obj, "asyncio", virtual_asyncio))
        self.restore_process(SESSION)

    def restore_process(self, session):
        started = "Fri Dec 04 00:00:00 2026"
        running = proc(RESTORE_PID, " ".join(self.argv), self.terminal.tty)
        self.terminal.restored_process = replace(running, started=started)
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions" / f"{RESTORE_PID}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": RESTORE_PID, "procStart": "Thu Dec 03 16:00:00 2026",
                                    "sessionId": session, "status": "idle"}))

    def run_move(self, wait=300):
        output = io.StringIO()
        with patch.object(sys, "argv", ["fleet-member.py", "move-to-tmux", "fixture", "--wait", str(wait)]), \
                redirect_stdout(output):
            code = member.main()
        return code, output.getvalue()

    def assert_restored_roster(self):
        self.assertEqual(json.loads(self.table.read_text()), {"fixture": self.original})
        self.assertEqual(len(self.terminal.sent), 2, self.terminal.sent)
        self.assertEqual(self.terminal.sent[0], "/exit\r")
        self.assertIn("member_launch.py", self.terminal.sent[1])
        self.terminal.close.assert_not_awaited()

    def assert_unconfirmed(self, wait=300):
        self.ack.side_effect = ValueError("仿真验收失败")
        code, output = self.run_move(wait)
        self.assertEqual(code, 1, output)
        self.assertIn("原标签续回未确认，需人工", output)
        self.assertNotIn("已回滚", output)
        self.report.assert_called_once()
        self.assertIn("负责人", self.report.call_args.args[0])
        self.assertIn("原标签续回未确认，需人工", self.report.call_args.args[0][-1])
        self.assert_restored_roster()
        self.assertEqual(self.clock.now - self.terminal.restored_at, max(180, wait))

    def test_slow_prompt_at_120_seconds_moves_even_with_small_wait(self):
        self.tmux.screen = LOADING
        self.tmux.prompt_after = 120
        code, output = self.run_move(1)
        self.assertEqual(code, 0, output)
        self.assertIn("OK move-to-tmux fixture TMUX-OK", output)
        self.assertEqual(json.loads(self.table.read_text())["fixture"]["backend"], "tmux")
        self.terminal.close.assert_awaited_once_with(force=True)

    def test_caller_can_wait_longer_than_the_floor(self):
        self.tmux.screen = LOADING
        self.tmux.prompt_after = 140
        code, output = self.run_move(150)
        self.assertEqual(code, 0, output)

    def test_loading_timeout_explains_the_wait(self):
        self.tmux.screen = LOADING
        code, output = self.run_move(125)
        self.assertEqual(code, 1, output)
        self.assertIn("续回仍在加载，已等 125 秒", output)
        self.assert_restored_roster()

    def test_draft_refuses_immediately_then_rolls_back(self):
        self.tmux.screen = IDLE.replace("❯ ", "❯ 钩子留下的草稿")
        code, output = self.run_move()
        self.assertEqual(code, 1, output)
        self.assertIn("DRAFT_PRESENT", output)
        self.assertEqual(self.terminal.restored_at, 0)
        self.ack.assert_not_awaited()
        self.assert_restored_roster()

    def test_launcher_with_the_right_id_is_not_a_restored_agent(self):
        self.terminal.restored_process = proc(RESTORE_PID, "python3 member_launch.py main claude --resume sample",
                                              self.terminal.tty)
        self.assert_unconfirmed()
        self.assertEqual(self.terminal.restore_reads, 0)

    def test_running_agent_without_a_composer_needs_help(self):
        self.terminal.prompt = LOADING
        self.assert_unconfirmed(20)

    def test_running_agent_with_a_draft_needs_help(self):
        self.terminal.prompt = IDLE.replace("❯ ", "❯ 人工草稿")
        self.assert_unconfirmed(20)

    def test_current_session_must_match_even_if_launch_argv_matches(self):
        self.restore_process("other")
        self.assert_unconfirmed()

    def test_recovered_agent_is_checked_before_reporting_rollback(self):
        self.ack.side_effect = ValueError("仿真验收失败")
        self.terminal.prompt_after = 60
        code, output = self.run_move()
        self.assertEqual(code, 1, output)
        self.assertIn("已回滚", output)
        self.assertGreater(self.terminal.restore_reads, 0)
        self.assertEqual(self.clock.now - self.terminal.restored_at, 60)
        self.assert_restored_roster()
        self.assertEqual(fleet.catalog.claude_current({RESTORE_PID: self.terminal.restored_process})[RESTORE_PID][0],
                         SESSION)
        self.report.assert_not_called()
