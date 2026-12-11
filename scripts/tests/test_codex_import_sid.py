"""A Codex member that ran /new keeps its launch argument; fleet-import reads the conversation it writes now.

Scan, the move identity check and the takeover rescan all take the id from live_session().
The launch id is only the origin: move-to-tmux still needs this member's records linking it
to the current id (MOVE-ORIGIN), and refuses anything it cannot verify.
"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("fleet_import", SCRIPTS / "fleet-import.py")
fleet = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fleet
spec.loader.exec_module(fleet)
import fleet_move as move
from fleet_roster import read_table, save_table

KEY = "member"
# A private stand-in path. Nothing here runs it; it only names the program in a process row.
CODEX = "/opt/stand-in/codex"
PID = 987654


class Processes:
    def __init__(self, rows, files):
        self.rows, self.open_files = rows, files

    def list(self):
        return self.rows

    def files(self, pid):
        return "/example/work", self.open_files.get(pid, [])


class Terminal:
    def __init__(self):
        self.rows = [fleet.Terminal("tab-one", "/dev/ttys7", "Codex member", [])]

    async def terminals(self, only=None):
        for row in self.rows:
            if only is None or row.iterm == only:
                yield row

    def registered_session_id(self, sid):
        return sid


class CodexCurrentSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.codex = self.root / "fleet", self.root / "codex"
        for folder in (self.home, self.codex / "sessions", self.codex / "thread-writer-locks"):
            folder.mkdir(parents=True)
        env = {name: value for name, value in os.environ.items()
               if name not in ("TMUX", "TMUX_PANE", "FLEET_TABLE", "STEWARD_DATA_DIR")}
        env.update(FLEET_HOME=str(self.home), CODEX_HOME=str(self.codex))
        for patcher in (patch.dict(os.environ, env, clear=True),
                        patch("sessions.iterm_process.process_codex_home", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.old, self.new, self.other = (str(uuid4()) for _ in range(3))
        self.table = self.home / "fleet-table.json"

    def rollout(self, sid):
        path = self.codex / "sessions" / ("rollout-stand-in-" + sid + ".jsonl")
        path.write_text(json.dumps({"type": "turn_context", "payload": {
            "model": "current", "effort": "high", "approval_policy": "on-request",
            "sandbox_policy": {"type": "workspace-write"}}}) + "\n")
        return str(path)

    def lock(self, sid):
        path = self.codex / "thread-writer-locks" / (sid + ".lock")
        path.touch()
        return str(path)

    def processes(self, argv, files):
        command = " ".join(argv)
        return Processes([fleet.Process(PID, PID, PID, "ttys7", "start", argv[0], command)], {PID: files})

    def roster(self, session=None, **others):
        row = {"backend": "iterm", "iterm": "tab-one", "vendor": "codex",
               "agent_session": self.new if session is None else session}
        if session == "":
            del row["agent_session"]
        self.table.write_text(json.dumps({KEY: row, **others}))

    def steward(self, current, *changes):
        data = self.home / "steward" / "data"
        data.mkdir(parents=True, exist_ok=True)
        (data / ("state-" + KEY + ".json")).write_text(json.dumps(
            {"key": KEY, "phase": "IDLE", "session_id": current, "cycle": None}))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (data / "steward.log").open("a") as log:
            for event, old, new in changes:
                log.write("%s [%s] %s %s\n" % (stamp, KEY, event, json.dumps({"new": new[:8], "old": old[:8]})))

    def scan(self, processes):
        return asyncio.run(fleet.scan(Terminal(), processes, "tab-one"))

    def move(self, argv, files):
        """The real scan and move(); the takeover stub rescans and runs the real verify_source()."""
        processes = self.processes(argv, files)
        handed = {}

        async def takeover(row, terminal, processes, store, tmux, progress, *, registered):
            again = await fleet.scan(terminal, processes, row["iterm"])
            fleet.verify_source(row, again[0])
            handed.update(row)

        async def idle(*args):
            return None

        tools = SimpleNamespace(Processes=lambda: processes, scan=fleet.scan, resume_command=fleet.resume_command,
                                codex_writers=fleet.codex_writers, load_session=lambda row: None, takeover=takeover)
        table, _ = read_table(self.table)
        store = move.ExistingMember(self.table, KEY, table[KEY], self.home / "stage.json", read_table, save_table)
        with patch.object(move, "source_idle", idle), patch.object(move, "source_profile", return_value=(list(argv), "codex")):
            asyncio.run(move.move(tools, Terminal(), store, None, 0))
        return handed

    def current(self):
        return [self.lock(self.new), self.rollout(self.new)]

    # Regression: started with resume A, /new to B, roster B.
    def test_scan_reports_the_conversation_codex_writes_after_new(self):
        self.rollout(self.old)
        rows = self.scan(self.processes([CODEX, "resume", self.old], self.current()))
        self.assertEqual([row["session"] for row in rows], [self.new])

    def test_move_after_new_resumes_the_current_id(self):
        self.rollout(self.old)
        self.roster()
        self.steward(self.new, ("CLEARED", self.old, self.new), ("ROSTER_SYNCED", self.old, self.new))
        row = self.move([CODEX, "resume", self.old, "-m", "old"], self.current())
        self.assertEqual(row["session"], self.new)
        self.assertEqual(row["resume_argv"][:3], [CODEX, "resume", self.new])
        self.assertEqual(row["cmd"], fleet.resume_command("codex", [CODEX], ["resume", self.old, "-m", "old"], self.new))
        self.assertNotIn(self.old, row["resume_argv"])

    def test_same_launch_and_writer_id_moves_without_records(self):
        self.roster()
        row = self.move([CODEX, "resume", self.new], self.current())
        self.assertEqual(row["resume_argv"][:3], [CODEX, "resume", self.new])

    def test_lock_before_the_first_rollout_still_names_the_conversation(self):
        rows = self.scan(self.processes([CODEX, "resume", self.old], [self.lock(self.new)]))
        self.assertEqual([row["session"] for row in rows], [self.new])

    def test_conflicting_writer_evidence_names_no_session(self):
        for files in ([self.lock(self.new), self.rollout(self.other)],
                      [self.lock(self.new), self.lock(self.other)]):
            with self.subTest(files=[Path(name).name[:20] for name in files]):
                rows = self.scan(self.processes([CODEX, "resume", self.new], files))
                self.assertEqual([row["session"] for row in rows], [None])

    def test_unverified_moves_are_refused(self):
        argv = [CODEX, "resume", self.old]
        cases = {
            "chain broken": (lambda: (self.roster(), self.steward(self.new, ("CLEARED", self.old, self.other))),
                             self.current, "找不到它换到当前号的记录"),
            "writer evidence conflicts": (lambda: self.roster(),
                                          lambda: [self.lock(self.new), self.rollout(self.other)], "登记与当前代理身份不一致"),
            "current id held by another member": (
                lambda: (self.roster(other={"backend": "tmux", "session": "other", "agent_session": self.new}),
                         self.steward(self.new, ("CLEARED", self.old, self.new))), self.current, "已登记在 other 名下"),
            "steward state names another id": (lambda: (self.roster(), self.steward(self.other, ("CLEARED", self.old, self.new))),
                                               self.current, "与名册不同"),
            "roster without a session and no chain": (lambda: self.roster(session=""), self.current,
                                                      "名册登记的不是当前会话号"),
        }
        for name, (arrange, files, reason) in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.home / "steward", ignore_errors=True)
                arrange()
                with self.assertRaisesRegex(ValueError, reason):
                    self.move(argv, files())

    def test_roster_without_a_session_never_resumes_the_launch_id(self):
        # The launch id still has its own record, so the old path could resume it.
        self.rollout(self.old)
        self.roster(session="")
        self.steward(self.new, ("CLEARED", self.old, self.new))
        with self.assertRaisesRegex(ValueError, "名册登记的不是当前会话号"):
            self.move([CODEX, "resume", self.old], self.current())

    # No writer evidence: the scan keeps the launch id, so only the roster can confirm it.
    def test_no_writer_evidence_and_no_roster_id_is_refused(self):
        self.rollout(self.old)
        self.roster(session="")
        self.assertEqual([row["session"] for row in self.scan(self.processes([CODEX, "resume", self.old], []))],
                         [self.old])
        with self.assertRaisesRegex(ValueError, "读不到 Codex 的写入记录，名册也没登记会话号，无法确认当前会话"):
            self.move([CODEX, "resume", self.old], [])

    def test_no_writer_evidence_with_the_roster_naming_the_launch_id_moves(self):
        self.rollout(self.old)
        self.roster(session=self.old)
        row = self.move([CODEX, "resume", self.old], [])
        self.assertEqual(row["resume_argv"][:3], [CODEX, "resume", self.old])


if __name__ == "__main__":
    unittest.main()
