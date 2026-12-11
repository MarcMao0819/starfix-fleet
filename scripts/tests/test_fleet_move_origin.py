"""move-to-tmux treats the launch argument's session id as the member's origin.

A member started with an old id and later cleared keeps that id in its process
arguments while the roster names the current one. The move resumes the current id
only when this member's own clear records link the two; otherwise it refuses as before.
"""
import asyncio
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
import fleet_move as move
from fleet_roster import read_table, save_table
from lib.codex_config import DISABLED_DESKTOP_TOOLS

KEY = "member"
CLAUDE = "/opt/agents/claude"
CODEX = "/opt/agents/codex"
REFUSED = "启动会话号与当前记录不同"


class LaunchOriginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = {name: value for name, value in os.environ.items()
               if name not in ("TMUX", "TMUX_PANE", "FLEET_TABLE", "STEWARD_DATA_DIR")}
        env["FLEET_HOME"] = str(self.home)
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.old, self.new, self.other = (str(uuid4()) for _ in range(3))
        self.table = self.home / "fleet-table.json"
        self.record = self.home / "record.jsonl"

    def transcript(self, vendor):
        if vendor == "claude":
            rows = [{"type": "permission-mode", "permissionMode": "auto"},
                    {"type": "api-request", "params": {"model": "haiku", "output_config": {"effort": "low"}}}]
        else:
            rows = [{"type": "turn_context", "payload": {
                "model": "current", "effort": "high", "approval_policy": "on-request",
                "sandbox_policy": {"type": "workspace-write"}}}]
        self.record.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def roster(self, vendor="claude", session=None, **others):
        row = {"backend": "iterm", "iterm": "tab-one", "vendor": vendor,
               "agent_session": self.new if session is None else session}
        if session == "":
            del row["agent_session"]
        self.table.write_text(json.dumps({KEY: row, **others}))

    def journal(self, *ids):
        folder = self.home / ".tmux-sessions"
        folder.mkdir(exist_ok=True)
        (folder / (KEY + ".json")).write_text(json.dumps(list(ids)))

    def steward(self, current, *changes, key=KEY):
        data = self.home / "steward" / "data"
        data.mkdir(parents=True, exist_ok=True)
        (data / ("state-" + key + ".json")).write_text(json.dumps(
            {"key": key, "phase": "IDLE", "session_id": current, "cycle": None}))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (data / "steward.log").open("a") as log:
            for event, old, new in changes:
                fields = json.dumps({"new": new[:8], "old": old[:8]}, ensure_ascii=False, sort_keys=True)
                log.write("%s [%s] %s %s\n" % (stamp, key, event, fields))

    def forget(self):
        for name in (".tmux-sessions", "steward"):
            shutil.rmtree(self.home / name, ignore_errors=True)

    def move(self, argv, vendor="claude"):
        """Run the real move() up to the takeover with this process argv and the current id live."""
        self.transcript(vendor)
        source = {"vendor": vendor, "session": self.new, "pid": 4242, "started": "start", "cmd": " ".join(argv),
                  "launch": argv[:1], "args": argv[1:], "cwd": str(self.home), "iterm": "tab-one", "env_names": []}
        handed = {}

        async def scan(terminal, processes, sid):
            return [dict(source)]

        async def takeover(row, terminal, processes, store, tmux, progress, *, registered):
            handed.update(row)

        async def idle(*args):
            return None

        tools = SimpleNamespace(Processes=lambda: None, scan=scan, takeover=takeover,
                                resume_command=lambda vendor, launch, args, sid: " ".join([*launch, sid]),
                                load_session=lambda row: None)
        terminal = SimpleNamespace(registered_session_id=lambda sid: sid)
        table, _ = read_table(self.table)
        store = move.ExistingMember(self.table, KEY, table[KEY], self.home / "stage.json", read_table, save_table)
        with patch.object(move, "record", return_value=self.record), patch.object(move, "source_idle", idle), \
                patch.object(move, "source_profile", return_value=(list(argv), "codex" if vendor == "codex" else "main")):
            asyncio.run(move.move(tools, terminal, store, None, 0))
        return handed

    def assert_refused(self, argv, vendor="claude", reason="找不到它换到当前号的记录"):
        with self.assertRaisesRegex(ValueError, REFUSED + "：.*" + reason):
            self.move(argv, vendor)

    # Regression: the case found tonight.
    def test_claude_launched_with_old_id_and_cleared_moves_to_current_id(self):
        self.roster()
        self.journal(self.old, self.new)
        row = self.move([CLAUDE, "--resume", self.old, "--model", "haiku"])
        self.assertEqual(row["session"], self.new)
        self.assertEqual(row["resume_argv"][:3], [CLAUDE, "--resume", self.new])
        self.assertNotIn(self.old, row["resume_argv"])

    def test_codex_resume_word_follows_the_steward_handoffs(self):
        middle = str(uuid4())
        self.roster("codex")
        self.steward(self.new, ("CLEARED", self.old, middle), ("ROSTER_SYNCED", self.old, middle),
                     ("CLEARED", middle, self.new))
        self.steward(str(uuid4()), ("CLEARED", self.old, self.other), key="neighbour")
        row = self.move([CODEX, "resume", self.old, "-m", "old"], "codex")
        self.assertEqual(row["resume_argv"][:3], [CODEX, "resume", self.new])
        self.assertNotIn(self.old, row["resume_argv"])

    def test_move_codex_and_glm_to_tmux_keeps_the_desktop_tool_overrides(self):
        self.roster("codex")
        for profile in ([], ["-p", "glm"]):
            with self.subTest(profile=profile):
                row = self.move([CODEX, *profile, *DISABLED_DESKTOP_TOOLS], "codex")
                self.assertEqual(row["resume_argv"], [
                    CODEX, "resume", self.new, *profile, *DISABLED_DESKTOP_TOOLS,
                    "--model", "current", "-c", "model_reasoning_effort=high",
                    "--sandbox", "workspace-write", "--ask-for-approval", "on-request",
                ])

    def test_same_launch_and_roster_id_moves_without_any_record(self):
        self.roster()
        row = self.move([CLAUDE, "--resume", self.new, "--model", "haiku"])
        self.assertEqual(row["resume_argv"][:3], [CLAUDE, "--resume", self.new])

    def test_launch_id_missing_from_the_chain_is_refused(self):
        self.roster()
        self.journal(self.other, self.new)
        self.assert_refused([CLAUDE, "--resume", self.old])

    def test_broken_chain_is_refused(self):
        self.roster()
        self.journal(self.old, self.other)
        self.steward(self.new, ("CLEARED", self.old, self.other))
        self.assert_refused([CLAUDE, "--resume", self.old])

    def test_current_id_registered_by_another_member_is_refused(self):
        self.roster(other={"backend": "tmux", "session": "other", "agent_session": self.new})
        self.journal(self.old, self.new)
        self.assert_refused([CLAUDE, "--resume", self.old], reason="当前会话号已登记在 other 名下")

    def test_no_record_at_all_is_refused(self):
        self.roster()
        self.assert_refused([CLAUDE, "--resume", self.old])
        self.roster("codex")
        self.assert_refused([CODEX, "resume", self.old], "codex")

    def test_conflicting_or_ambiguous_records_are_refused(self):
        cases = {
            "steward state names another id": (lambda: (
                self.journal(self.old, self.new), self.steward(self.other)), "与名册不同"),
            "roster has no session": (lambda: (
                self.roster(session=""), self.journal(self.old, self.new)), "名册登记的不是当前会话号"),
            "chain moved on past the current id": (lambda: self.journal(self.old, self.new, self.other), None),
            "steward log forks from the launch id": (lambda: self.steward(
                self.new, ("CLEARED", self.old, self.other), ("CLEARED", self.old, self.new)), None),
            "steward log without a matching state": (lambda: self.steward(
                None, ("CLEARED", self.old, self.new)), None),
        }
        for name, (arrange, reason) in cases.items():
            with self.subTest(name):
                self.forget()
                self.roster()
                arrange()
                self.assert_refused([CLAUDE, "--resume", self.old], reason=reason or "找不到它换到当前号的记录")

    def test_other_callers_keep_refusing_a_different_launch_id(self):
        self.transcript("claude")
        self.journal(self.old, self.new)
        with self.assertRaisesRegex(ValueError, REFUSED):
            move.resume_profile("claude", [CLAUDE, "--resume", self.old], self.new, self.record)


if __name__ == "__main__":
    unittest.main()
