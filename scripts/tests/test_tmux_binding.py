import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from tmux import session_binding as binding


class BindingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.table = self.home / "fleet-table.json"
        self.old, self.second, self.third = [str(uuid4()) for _ in range(3)]
        self.row = {"backend": "tmux", "agent_session": self.old, "vendor": "claude",
                    "resume_argv": ["claude", "--resume", self.old, "--name", self.old]}
        self.roster = {"member": self.row, "another": {"name": "other"}}
        self.table.write_text(json.dumps(self.roster))
        self.env = patch.dict(os.environ, FLEET_HOME=str(self.home), FLEET_MEMBER_KEY="member",
                              FLEET_CLAUDE_RESUMED_FROM=self.old)
        self.env.start()
        self.addCleanup(self.env.stop)

    def clear(self, sid):
        binding.record_clear({"hook_event_name": "SessionStart", "source": "clear", "session_id": sid})

    def test_cold_restart_after_multiple_unobserved_clears(self):
        self.clear(self.second)
        self.clear(self.third)
        with patch.object(binding, "pane_session", return_value=None):
            row = binding.refresh(self.table, "member", self.row, None)
        self.assertEqual(row["agent_session"], self.third)
        self.assertEqual(row["resume_argv"], ["claude", "--resume", self.third, "--name", self.old])
        self.assertEqual(json.loads(self.table.read_bytes())["another"], self.roster["another"])

    def test_duplicate_owner_aborts_live_and_cold_rebind_without_writing(self):
        self.roster["another"]["agent_session"] = self.second.upper()
        original = json.dumps(self.roster).encode()
        self.table.write_bytes(original)
        self.clear(self.second)
        for live in (self.second, None):
            with patch.object(binding, "pane_session", return_value=live), self.assertRaisesRegex(ValueError, "another"):
                binding.refresh(self.table, "member", self.row, None)
            self.assertEqual(self.table.read_bytes(), original)
            self.assertFalse(self.table.with_suffix(".json.bak").exists())

    def test_unrelated_clear_history_cannot_change_new_registration(self):
        self.clear(self.second)
        self.row["resume_argv"][2] = self.row["agent_session"] = self.third
        self.table.write_text(json.dumps(self.roster))
        with patch.object(binding, "pane_session", return_value=None):
            self.assertEqual(binding.refresh(self.table, "member", self.row, None), self.row)
        self.assertFalse(self.table.with_suffix(".json.bak").exists())

    def test_join_rejects_reused_pane_id_on_restarted_server(self):
        socket = str(self.home / "socket")
        answer = SimpleNamespace(returncode=0, stdout=f"92|{socket}|member\n")
        tools = SimpleNamespace(Tmux=lambda: SimpleNamespace(call=lambda *args: answer))
        with patch.dict(os.environ, TMUX=f"{socket},91,0", TMUX_PANE="%0", FLEET_TMUX_SOCKET=socket):
            with self.assertRaisesRegex(ValueError, "无法核实调用 join"):
                binding.join_target(tools)

    def test_pro_errors_distinguish_invalid_command_and_unreadable_seat(self):
        launch = [sys.executable, str(SCRIPTS / "tmux/member_launch.py"), "pro", "claude"]
        for args, expected in [
            (["--session-id", self.old], "这个启动器只用于续接：要 claude --resume <会话号> 或 codex resume <会话号>"),
            (["--resume", self.old], "读不到座位凭据：~/.claude-pro-token"),
        ]:
            r = subprocess.run([*launch, *args], env={"HOME": str(self.home)}, text=True, capture_output=True)
            self.assertEqual((r.returncode, r.stdout, r.stderr.strip()), (1, "", expected))


class RebindTests(unittest.TestCase):
    """The universal steward follows an observed session id under the roster lock."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.table = self.home / "fleet-table.json"
        self.old, self.new, self.other = [str(uuid4()) for _ in range(3)]
        self.neighbour = {"name": "other", "backend": "tmux", "session": "other", "vendor": "agy",
                          "agent_session": self.other, "cwd": str(self.home / "ws-other")}

    def roster(self, argv):
        row = {"name": "member", "backend": "tmux", "session": "member", "vendor": "codex",
               "agent_session": self.old, "resume_argv": argv, "cwd": str(self.home / "ws-member")}
        return {"member": row, "other": dict(self.neighbour), "_handoff_percent": 80}

    def write(self, roster):
        self.table.write_text(json.dumps(roster, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def assert_rebind_row(self, moved, original, expected_argv, started):
        history = moved["session_history"]
        self.assertEqual(len(history), 1)
        segment = history[0]
        self.assertEqual(segment["agent_session"], original["agent_session"])
        self.assertEqual(segment["vendor"], original["vendor"])
        ended = datetime.fromisoformat(segment["ended_at"])
        self.assertIsNotNone(ended.utcoffset())
        self.assertLessEqual(started, ended)
        self.assertLessEqual(ended, datetime.now(timezone.utc))
        self.assertEqual(moved, dict(original, agent_session=self.new, resume_argv=expected_argv,
                                     cmd=shlex.join(expected_argv), session_history=history))

    def test_each_launch_form_follows_the_new_id_and_keeps_every_other_argument(self):
        forms = [
            ["claude", "--resume", self.old, "--name", self.old, "--verbose"],
            ["/opt/codex", "resume", self.old, "--profile", "night"],
            ["claude", "-r", self.old, "--model", "sonnet"],
            ["claude", "--resume=" + self.old, "--name", "seat"],
        ]
        for argv in forms:
            with self.subTest(argv=argv):
                row = {"name": "member", "backend": "tmux", "session": "member", "vendor": "claude",
                       "agent_session": self.old, "resume_argv": argv, "cmd": shlex.join(argv),
                       "cwd": str(self.home / "ws-member"), "handoff_percent": 70}
                roster = {"member": row, "other": dict(self.neighbour), "_handoff_percent": 80}
                self.write(roster)
                started = datetime.now(timezone.utc)
                self.assertEqual(binding.rebind(self.table, "member", self.old, self.new), "moved")
                saved = json.loads(self.table.read_text(encoding="utf-8"))
                expected = list(argv)
                offset = binding.session_argument(argv, self.old)
                expected[offset] = expected[offset].replace(self.old, self.new)
                self.assert_rebind_row(saved["member"], row, expected, started)
                self.assertEqual(saved["other"], self.neighbour)
                self.assertEqual(saved["_handoff_percent"], 80)
                self.assertEqual(json.loads(self.table.with_suffix(".json.bak").read_text(encoding="utf-8")), roster)

    def test_a_command_that_is_not_the_join_of_resume_argv_stays_as_written(self):
        argv = ["/opt/codex", "resume", self.old]
        roster = self.roster(argv)
        roster["member"]["cmd"] = "cd ws-member && " + shlex.join(argv)
        self.write(roster)
        self.assertEqual(binding.rebind(self.table, "member", self.old, self.new), "moved")
        saved = json.loads(self.table.read_text(encoding="utf-8"))["member"]
        self.assertEqual(saved["resume_argv"], ["/opt/codex", "resume", self.new])
        self.assertEqual(saved["cmd"], "cd ws-member && " + shlex.join(argv))

    def test_rebind_refuses_to_guess_and_names_why_without_writing(self):
        argv = ["/opt/codex", "resume", self.old]
        cases = [
            ("unchanged", {}, self.old),
            ("invalid", {}, ""),
            ("invalid", {}, "not an id"),
            ("invalid", {}, None),
            ("stale", {"agent_session": "rebound-by-captain"}, self.new),
            ("stale", {"import_token": "x"}, self.new),
            ("owned", {}, self.other),
            ("argv", {"resume_argv": ["/opt/codex", "resume", "somewhere-else"]}, self.new),
            ("argv", {"resume_argv": "/opt/codex resume " + self.old}, self.new),
            ("argv", {"resume_argv": ["/opt/codex", "resume", 7]}, self.new),
            ("unchanged", {"agent_session": ""}, self.new),
        ]
        for expected, changes, new in cases:
            with self.subTest(expected=expected, changes=changes):
                roster = self.roster(argv)
                roster["member"].update(changes)
                self.write(roster)
                before = self.table.read_bytes()
                self.assertEqual(binding.rebind(self.table, "member", self.old, new), expected)
                self.assertEqual(self.table.read_bytes(), before)
                self.assertFalse(self.table.with_suffix(".json.bak").exists())
        self.write(self.roster(argv))
        self.assertEqual(binding.rebind(self.table, "nobody", self.old, self.new), "stale")

    def test_rebind_waits_for_the_roster_lock_and_rereads_the_latest_table(self):
        roster = self.roster(["/opt/codex", "resume", self.old])
        self.write(roster)
        lock = self.table.with_suffix(".json.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = []
        worker = threading.Thread(target=lambda: result.append(
            binding.rebind(str(self.table), "member", self.old, self.new)))
        worker.start()
        try:
            time.sleep(0.3)
            self.assertEqual(result, [])
            roster["other"]["note"] = "captain edit while the steward waited"
            self.write(roster)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        worker.join(5)
        self.assertEqual(result, ["moved"])
        saved = json.loads(self.table.read_text(encoding="utf-8"))
        self.assertEqual(saved["member"]["agent_session"], self.new)
        self.assertEqual(saved["other"]["note"], "captain edit while the steward waited")
        self.assertEqual(saved["other"]["agent_session"], self.other)

    def test_empty_agy_requires_the_original_seat_and_a_fresh_record_under_lock(self):
        row = {"auto_handoff": True, "backend": "tmux", "session": "member", "cmd": "agy"}
        fingerprint = binding.agy_registration("member", row)
        def verify_locked():
            with self.table.with_suffix(".json.lock").open("a") as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        def adopt(confirm=verify_locked):
            return binding.bind_verified_agy(self.table, "member", self.old, self.new, fingerprint, confirm)
        for change, neighbour, expected in [
            ({"seat": "changed"}, self.neighbour, "stale"),
            ({"session": "other-pane"}, self.neighbour, "stale"),
            ({"backend": "iterm", "iterm": self.other}, self.neighbour, "stale"),
            ({"role": "secretary"}, self.neighbour, "stale"),
            ({"cmd": "claude"}, self.neighbour, "stale"),
            ({"agent_session": self.other}, self.neighbour, "stale"),
            ({}, dict(self.neighbour, session="member"), "owned"),
            ({}, dict(self.neighbour, agent_session=self.old), "owned"),
            ({}, dict(self.neighbour, agent_session=self.new.upper()), "owned"),
        ]:
            with self.subTest(change=change, expected=expected, neighbour=neighbour):
                self.write({"member": dict(row, **change), "other": neighbour})
                before = self.table.read_bytes()
                self.assertEqual(adopt(), expected)
                self.assertEqual(self.table.read_bytes(), before)
        self.write({"member": row, "other": self.neighbour})
        before = self.table.read_bytes()
        self.assertEqual(binding.rebind(self.table, "member", self.old, self.new), "unchanged")
        self.assertEqual(adopt(lambda: False), "stale")
        self.assertEqual(self.table.read_bytes(), before)
        self.assertEqual(adopt(), "moved")
        self.assertEqual(adopt(), "unchanged")
        self.assertEqual(json.loads(self.table.read_bytes()), {"member": dict(row, agent_session=self.new),
                                                              "other": self.neighbour})
        self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), before)

    def test_verified_empty_iterm_pins_existing_agy_launch_arguments(self):
        argv = ["agy", "--model", "synthetic"]
        row = dict(iterm=self.other, cmd=shlex.join(argv), resume_argv=argv, auto_handoff=True, agent_session="")
        self.write({"member": row})
        result = binding.bind_verified_agy(self.table, "member", self.old, self.new,
                                           binding.agy_registration("member", row), lambda: True)
        self.assertEqual(result, "moved")
        self.assertEqual(json.loads(self.table.read_bytes())["member"]["resume_argv"],
                         [*argv, "--conversation", self.new])
        self.assertEqual(binding.bind_verified_agy(self.table, "member", self.old, self.new,
                                                  binding.agy_registration("member", row), lambda: True), "unchanged")

    def test_first_binding_needs_an_empty_seat_and_a_confirmed_handoff_under_lock(self):
        old, new, third = "ses_old012", "ses_new034", "ses_other456"
        argv = ["opencode", "mini", "--standalone", "--model", "opencode-go/deepseek-v4.1-flash"]
        row = {"name": "member", "backend": "tmux", "session": "member", "vendor": "opencode",
               "auto_handoff": True, "role": "deputy", "resume_argv": argv, "cmd": shlex.join(argv),
               "cwd": str(self.home / "ws-member")}
        def verify_locked():
            with self.table.with_suffix(".json.lock").open("a") as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        def adopt(confirm=verify_locked, before=old, after=new):
            return binding.bind_first_session(self.table, "member", before, after, confirm)
        for change, neighbour, expected in [
            ({"agent_session": old}, self.neighbour, "stale"),
            ({"agent_session": old}, dict(self.neighbour, session="member"), "stale"),
            ({"agent_session": third}, self.neighbour, "stale"),
            ({"agent_session": self.other}, self.neighbour, "stale"),
            ({"import_token": "x"}, self.neighbour, "stale"),
            ({"resume_argv": ["opencode", "run"]}, self.neighbour, "argv"),
            ({}, dict(self.neighbour, session="member"), "owned"),
            ({}, dict(self.neighbour, agent_session=old), "owned"),
            ({}, dict(self.neighbour, agent_session=old.upper()), "owned"),
            ({}, dict(self.neighbour, agent_session=new.upper()), "owned"),
        ]:
            with self.subTest(change=change, expected=expected, neighbour=neighbour):
                self.write({"member": dict(row, **change), "other": neighbour})
                before_bytes = self.table.read_bytes()
                self.assertEqual(adopt(), expected)
                self.assertEqual(self.table.read_bytes(), before_bytes)
        self.write({"member": row, "other": self.neighbour})
        before_bytes = self.table.read_bytes()
        # The plain rebind keeps its contract: an empty row is nothing to move.
        self.assertEqual(binding.rebind(self.table, "member", old, new), "unchanged")
        self.assertEqual(binding.bind_first_session(self.table, "member", old, new, lambda: False), "stale")
        self.assertEqual(binding.bind_first_session(self.table, "member", old, new, None), "invalid")
        self.assertEqual(binding.bind_first_session(self.table, "member", "", new, lambda: True), "invalid")
        self.assertEqual(binding.bind_first_session(self.table, "member", old, "bad id", lambda: True), "invalid")
        self.assertEqual(binding.bind_first_session(self.table, "member", old, old, lambda: True), "unchanged")
        self.assertEqual(binding.bind_first_session(self.table, "nobody", old, new, lambda: True), "stale")
        self.assertEqual(self.table.read_bytes(), before_bytes)
        self.assertEqual(adopt(), "moved")
        pinned = [*argv, "--session", new]
        self.assertEqual(json.loads(self.table.read_bytes()),
                         {"member": dict(row, agent_session=new, resume_argv=pinned, cmd=shlex.join(pinned)),
                          "other": self.neighbour})
        self.assertEqual(adopt(), "unchanged")
        self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), before_bytes)

    def test_first_binding_rejects_old_fill_and_checks_guards_before_idempotent_return(self):
        old, new = "ses_old012", "ses_new034"
        argv = ["opencode", "mini", "--standalone", "--model", "opencode-go/deepseek-v4.1-flash"]
        row = {"name": "member", "backend": "tmux", "session": "member", "vendor": "opencode",
               "auto_handoff": True, "role": "deputy", "resume_argv": argv, "cmd": shlex.join(argv),
               "cwd": str(self.home / "ws-member")}
        legacy_row = {"name": "member", "backend": "iterm", "iterm": "term-member", "vendor": "opencode",
                      "auto_handoff": True, "role": "deputy", "cwd": str(self.home / "ws-member")}

        for member, neighbour, confirm_result, expected in [
            # Filled with old_sid while waiting for the lock: must refuse even when confirm=False or shared terminal.
            (dict(row, agent_session=old), self.neighbour, False, "stale"),
            (dict(row, agent_session=old), self.neighbour, True, "stale"),
            (dict(row, agent_session=old), dict(self.neighbour, session="member"), False, "stale"),
            (dict(row, agent_session=old), dict(self.neighbour, session="member"), True, "stale"),
            # Another member already owns old_sid (exact or case-insensitive): refuse under lock.
            (row, dict(self.neighbour, agent_session=old), True, "owned"),
            (row, dict(self.neighbour, agent_session=old.upper()), True, "owned"),
            # Idempotent same new_sid must still enforce ownership, shared terminal and confirm() before returning unchanged.
            (dict(row, agent_session=new), dict(self.neighbour, session="member"), False, "owned"),
            (dict(row, agent_session=new), dict(self.neighbour, session="member"), True, "owned"),
            (dict(row, agent_session=new), dict(self.neighbour, agent_session=old), True, "owned"),
            (dict(row, agent_session=new), self.neighbour, False, "stale"),
            (dict(row, agent_session=new), self.neighbour, True, "unchanged"),
            # Legacy iTerm row with session set (and no agent_session) is not an unbound or already-first-bound row.
            (dict(legacy_row, session=old), self.neighbour, True, "stale"),
            (dict(legacy_row, session=new), self.neighbour, True, "stale"),
        ]:
            with self.subTest(agent_session=member.get("agent_session"), legacy_session=member.get("session"),
                              neighbour_session=neighbour.get("session"),
                              neighbour_agent=neighbour.get("agent_session"),
                              confirm_result=confirm_result, expected=expected):
                self.write({"member": member, "other": neighbour})
                before_bytes = self.table.read_bytes()
                self.assertEqual(binding.bind_first_session(self.table, "member", old, new,
                                                            lambda ok=confirm_result: ok), expected)
                self.assertEqual(self.table.read_bytes(), before_bytes)

        # Plain rebind on a row already bound to old_sid keeps its ordinary move semantics.
        bound_argv = [*argv, "--session", old]
        bound_row = dict(row, agent_session=old, resume_argv=bound_argv, cmd=shlex.join(bound_argv))
        self.write({"member": bound_row, "other": self.neighbour})
        self.assertEqual(binding.rebind(self.table, "member", old, new), "moved")
        pinned = [*argv, "--session", new]
        saved = json.loads(self.table.read_bytes())
        self.assertEqual(saved["member"]["agent_session"], new)
        self.assertEqual(saved["member"]["resume_argv"], pinned)
        self.assertEqual(saved["member"]["cmd"], shlex.join(pinned))
        self.assertEqual(saved["other"], self.neighbour)

    def test_refresh_update_keeps_its_claude_only_contract(self):
        self.assertEqual(binding.session_argument(["claude", "--resume", self.old], self.old), 2)
        self.assertEqual(binding.session_argument(["codex", "resume", self.old, "-p", "x"], self.old), 2)
        self.assertEqual(binding.session_argument(["claude", "--resume=" + self.old], self.old), 1)
        self.assertEqual(binding.session_argument(["claude", "--resume", self.other], self.old), -1)
        self.assertEqual(binding.session_argument(["claude", "--name", self.old], self.old), -1)
        with self.assertRaises(ValueError):
            binding.replace_session(["claude", "--resume", self.other], self.old, self.new)
        table = {"member": {"backend": "tmux", "vendor": "claude", "agent_session": self.old,
                            "resume_argv": ["claude", "-r", self.old]}}
        with self.assertRaisesRegex(ValueError, "续接参数"):
            binding.update(table, "member", self.new)
        table["member"]["resume_argv"] = ["claude", "--resume", self.old, "--name", "seat"]
        self.assertTrue(binding.update(table, "member", self.new))
        self.assertEqual(table["member"]["resume_argv"], ["claude", "--resume", self.new, "--name", "seat"])

    def test_iterm_legacy_opencode_mini_rebind_pins_new_session(self):
        old, new = "ses_old012", "ses_new034"
        argv = ["opencode", "mini", "--standalone", "--model", "opencode-go/deepseek-v4.1-flash"]
        self.write({"member": {"backend": "iterm", "iterm": self.other, "session": old,
                               "vendor": "opencode", "resume_argv": argv, "cmd": shlex.join(argv)}})
        self.assertEqual(binding.rebind(self.table, "member", old, "invalid"), "invalid")
        self.assertEqual(binding.rebind(self.table, "member", old, new), "moved")
        row = json.loads(self.table.read_text())["member"]
        self.assertEqual((row["session"], row["agent_session"]), (new, new))
        self.assertEqual(row["resume_argv"], [*argv, "--session", new])
        self.assertEqual(row["cmd"], shlex.join(row["resume_argv"]))

    def test_two_resume_flags_cannot_rebind_one_member(self):
        self.write(self.roster(["codex", "resume", self.old, "--resume", self.other]))
        before = self.table.read_bytes()
        self.assertEqual(binding.rebind(self.table, "member", self.old, self.new), "argv")
        self.assertEqual(self.table.read_bytes(), before)

    def test_iterm_legacy_row_without_backend_keeps_both_session_fields(self):
        self.write({"member": {"iterm": self.other, "session": self.old}})
        self.assertEqual(binding.rebind(self.table, "member", self.old, self.new), "moved")
        row = json.loads(self.table.read_text())["member"]
        self.assertEqual((row["session"], row["agent_session"]), (self.new, self.new))

    def test_cursor_wrapper_validates_its_new_chat_before_rebinding(self):
        from unittest.mock import patch
        cwd = self.home / "cursor-test"
        cwd.mkdir()
        executable = self.home / "cursor-crew"
        executable.touch()
        argv = [str(executable), str(cwd), "--model", "auto", "--ask", "--new"]
        row = self.roster(argv)
        row["member"].update(vendor="cursor-agent", cwd=str(cwd))
        self.write(row)
        state = self.home / "fleet-data/crew/cursor-chats/cursor-test.json"
        state.parent.mkdir(parents=True)
        with patch("shutil.which", return_value=str(executable)), patch.object(Path, "home", return_value=self.home):
            for active, result in [(self.old, "argv"), (self.new, "moved")]:
                state.write_text(json.dumps({"cwd":str(cwd), "chat":active}))
                self.assertEqual(binding.rebind(self.table, "member", self.old, self.new), result)
        saved = json.loads(self.table.read_text())["member"]
        self.assertEqual(saved["agent_session"], self.new)
        self.assertEqual(saved["resume_argv"], argv[:-1])

    def test_every_vendor_resume_flag_is_followed_with_the_real_argument_shapes(self):
        from sessions.agents import AGENTS
        self.assertIn("--conversation", AGENTS["agy"].resume)
        for vendor, agent in AGENTS.items():
            for flag in sorted(agent.resume):
                with self.subTest(vendor=vendor, flag=flag):
                    argv = [vendor, flag, self.old, "--model", "m"]
                    self.assertEqual(binding.session_argument(argv, self.old), 2)
                    self.assertEqual(binding.session_argument([vendor, flag + "=" + self.old], self.old), 1)
                    self.assertEqual(binding.replace_session(argv, self.old, self.new),
                                     [vendor, flag, self.new, "--model", "m"])
        self.assertEqual(binding.session_argument(["agy", "--conversation", self.other], self.old), -1)

        # agy /clear archives the previous binding under the same roster lock.
        argv = ["agy", "--conversation", self.old, "--model", "gemini-3.1-pro"]
        roster = {"sec": {"name": "书记", "backend": "tmux", "vendor": "agy", "agent_session": self.old,
                          "resume_argv": argv, "cmd": shlex.join(argv), "cwd": str(self.home / "ws")},
                  "another": dict(self.neighbour)}
        self.write(roster)
        started = datetime.now(timezone.utc)
        self.assertEqual(binding.rebind(self.table, "sec", self.old, self.new), "moved")
        saved = json.loads(self.table.read_text(encoding="utf-8"))
        expected_argv = ["agy", "--conversation", self.new, "--model", "gemini-3.1-pro"]
        self.assert_rebind_row(saved["sec"], roster["sec"], expected_argv, started)
        self.assertEqual(saved["another"], self.neighbour)

        # A resume_argv that names some other id is refused by name and nothing is written.
        roster["sec"]["resume_argv"] = ["agy", "--resume", self.other]
        roster["sec"]["cmd"] = shlex.join(roster["sec"]["resume_argv"])
        self.write(roster)
        before = self.table.read_bytes()
        self.assertEqual(binding.rebind(self.table, "sec", self.old, self.new), "argv")
        self.assertEqual(self.table.read_bytes(), before)


@unittest.skipUnless(sys.platform == "darwin" and Path("/opt/homebrew/bin/tmux").is_file(), "requires macOS tmux")
class TmuxStartupTests(unittest.TestCase):
    def test_direct_start_cleans_new_server_and_panes_on_existing_server(self):
        inherited = """CLAUDECODE CLAUDE_CODE_CHILD_NOTES_DIR CLAUDE_CODE_CHILD_SESSION
            CLAUDE_CODE_ENTRYPOINT CLAUDE_CODE_EXECPATH CLAUDE_CODE_MESSAGING_SOCKET
            CLAUDE_CODE_MESSAGING_TOKEN CLAUDE_CODE_SESSION_ATTENDED CLAUDE_CODE_SESSION_ID
            CLAUDE_EFFORT CLAUDE_PID CLAUDECODE_EXTRA ANTHROPIC_TEST CODEX_TEST OPENAI_TEST CC_SEAT
            ITERM_SESSION_ID TERM_SESSION_ID""".split()
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            tmux = ["/opt/homebrew/bin/tmux", "-S", str(root / "sock")]
            env = dict.fromkeys(inherited, "inherited")
            env.update(HOME=str(root), FLEET_HOME=str(root), FLEET_TMUX_SOCKET=tmux[2], SHELL="/bin/sh",
                       LANG="en_US.UTF-8", PATH="/usr/bin:/bin:/usr/sbin:/sbin")

            def add(key, cmd, *options):
                subprocess.run([sys.executable, str(SCRIPTS / "fleet-member.py"), "add", "--key", key,
                                "--name", key, "--role", "captain", "--cmd", cmd, "--start", *options],
                               env=env, check=True, timeout=40)

            def global_names():
                lines = subprocess.check_output([*tmux, "show-environment", "-g"], env=env).splitlines()
                return {os.fsdecode(line.split(b"=", 1)[0]) for line in lines if b"=" in line}

            try:
                add("keeper", "exec /bin/sleep 120")
                self.assertFalse(set(inherited) & global_names())
                # Simulate a server started earlier by a different Claude session.
                for key in inherited:
                    subprocess.run([*tmux, "set-environment", "-g", key, "inherited"], env=env, check=True)
                settings = root / "environment"
                settings.touch(mode=0o600)
                settings.write_text("OPENAI_TEST=from-file\nDROP_ME=from-file\n")
                probe = root / "probe.py"
                probe.write_text(
                    "import json, os, time\nfrom pathlib import Path\n"
                    "Path('observed').write_text(json.dumps([sorted(os.environ), "
                    "os.getenv('OPENAI_TEST') == 'from-file', os.getenv('CC_SEAT') == 'pro']))\n"
                    "time.sleep(120)\n")
                add("probe", shlex.join(["env", "-u", "DROP_ME", "CC_SEAT=pro", sys.executable, str(probe)]),
                    "--env-file", str(settings))
                names, file_ok, seat_ok = json.loads((root / "captains/probe/observed").read_text())
                self.assertEqual(set(names) & set(inherited), {"OPENAI_TEST", "CC_SEAT"})
                self.assertNotIn("DROP_ME", names)
                self.assertTrue(file_ok and seat_ok)

                # Keep the fake Codex writer lock open on the actual pane process.
                sid = str(uuid4())
                writer = root / ".codex/thread-writer-locks" / (sid + ".lock")
                writer.parent.mkdir(parents=True)
                writer.touch()
                binary = root / "codex"
                binary.symlink_to("/bin/sh")
                bound_folder = root / "captains/bound"
                bound_folder.mkdir()
                (bound_folder / "first").write_text(f"exec 3<{shlex.quote(str(writer))}\nprintf '› \\n'\nread -r line\n")
                add("bound", shlex.join(["env", "-u", "NO_COLOR", str(binary), "first"]))
                bound = json.loads((root / "fleet-table.json").read_text())["bound"]
                self.assertEqual(bound.get("agent_session"), sid)
                self.assertEqual(bound["resume_argv"], [str(binary), "resume", sid])
                self.assertTrue(set(inherited) <= global_names())
            finally:
                subprocess.run([*tmux, "kill-server"], env=env, stderr=subprocess.DEVNULL)

    def test_mixed_start_on_disposable_socket(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            table = root / "fleet-table.json"
            env = dict(HOME=str(root), FLEET_HOME=str(root), FLEET_TMUX_SOCKET=str(root / "sock"),
                       SHELL="/bin/sh", LANG="en_US.UTF-8", PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
            command = ["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh")]
            records = root / ".codex/sessions"
            records.mkdir(parents=True)
            # sh reads a script named 'resume'; its argv and tty still go through real verification.
            binary = root / "codex"
            binary.symlink_to("/bin/sh")
            rows = {}
            for key, body in [("early", "echo fixture-failed >&2; exit 7"), ("ready", "printf '› \\n'; read -r input")]:
                sid = str(uuid4())
                cwd = root / key
                cwd.mkdir()
                (cwd / "resume").write_text(body + "\n")
                meta = {"type": "session_meta", "payload": {"id": sid, "cwd": str(cwd)}}
                (records / f"rollout-test-{sid}.jsonl").write_text(json.dumps(meta) + "\n")
                rows[key] = dict(backend="tmux", cwd=str(cwd), vendor="codex", seat="codex", agent_session=sid,
                                 resume_argv=[str(binary), "resume", sid])
            table.write_text(json.dumps(rows))
            try:
                result = subprocess.run([*command, "resume-all"], env=env, capture_output=True, text=True, timeout=80)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout.splitlines(), [
                    "FAIL early 成员 early 启动后退出（退出码 7）", "fixture-failed", "RESUMED ready", "失败 1 位",
                ])
                self.assertEqual(subprocess.check_output([*command, "ls"], env=env, text=True),
                                 "early\tdead\nready\talive\n")
            finally:
                subprocess.run([*command, "stop", "--all"], env=env, check=True)


class RestoreTests(unittest.TestCase):
    def test_module_imports_with_the_tmux_package(self):
        from tmux.member_restore import align, restore_member
        self.assertTrue(callable(align) and callable(restore_member))

    def test_other_vendor_resume_keeps_its_options_and_rejects_a_mismatch(self):
        from tmux.member_launch import recorded_resume
        sid = str(uuid4())
        argv = ["/tmp/agy", "--model", "sample", "--effort", "low", "--conversation", sid]
        self.assertTrue(recorded_resume(argv))
        self.assertFalse(recorded_resume(["/tmp/agy", "--resume", sid]))
        self.assertFalse(recorded_resume(["/tmp/claude", "--resume", sid]))
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp)
            binary = home / "agy"
            binary.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" > seen\n")
            binary.chmod(0o755)
            run = subprocess.run([sys.executable, str(SCRIPTS / "tmux/member_launch.py"), "",
                                  str(binary), "--model", "sample", "--effort", "low", "--conversation", sid],
                                 cwd=home, env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, text=True, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            seen = (home / "seen").read_text()
            self.assertIn("--model sample", seen)
            self.assertIn("--conversation " + sid, seen)
            rejected = subprocess.run([sys.executable, str(SCRIPTS / "tmux/member_launch.py"), "",
                                       str(binary), "--resume", sid],
                                      cwd=home, env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, text=True, capture_output=True)
            self.assertEqual(rejected.returncode, 1)
            self.assertNotIn("seen", rejected.stdout)

    def test_probe_error_is_not_a_dead_server_and_does_not_launch(self):
        from tmux import member_restore as restore
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp)
            binary = home / "tmux"
            binary.write_text("#!/bin/sh\necho 'license required' >&2\nexit 69\n")
            binary.chmod(0o755)
            sid = str(uuid4())
            table = home / "fleet-table.json"
            original = {"member": {"backend": "tmux", "vendor": "agy", "agent_session": sid,
                                   "cmd": "/tmp/agy --model sample", "cwd": str(home)}}
            table.write_text(json.dumps(original))
            (home / ".gemini/antigravity-cli/conversations").mkdir(parents=True)
            (home / ".gemini/antigravity-cli/conversations" / f"{sid}.db").write_bytes(b"")
            env = dict(os.environ, HOME=str(home), FLEET_HOME=str(home), FLEET_TMUX=str(binary),
                       FLEET_TMUX_SOCKET=str(home / "sock"), FLEET_TABLE=str(table))
            with patch.dict(os.environ, env):
                decision = restore.restore_member(table, "member", entry="app", home=home)
            self.assertEqual((decision.status, decision.reason), ("PROBE", "probe-error"))
            self.assertEqual(json.loads(table.read_text()), original)
            log = (home / "diagnostics/restore.log").read_text()
            self.assertIn('"entry": "app"', log)
            self.assertIn('"result": "PROBE"', log)
            self.assertNotIn("--model", log)
            self.assertNotIn("license", log)

    def test_stale_or_neighbor_journal_keeps_the_registration(self):
        from tmux import member_restore as restore
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp)
            old, newer, alien, other = [str(uuid4()) for _ in range(4)]
            table = home / "fleet-table.json"
            row = {"backend": "tmux", "vendor": "claude", "seat": "main", "agent_session": old,
                   "cwd": str(home), "resume_argv": ["/tmp/claude", "--resume", old],
                   "cmd": f"/tmp/claude --resume {old}"}
            table.write_text(json.dumps({"member": row, "neighbor": {"backend": "tmux", "agent_session": newer}}))
            journal = home / ".tmux-sessions/member.json"
            journal.parent.mkdir()
            journal.write_text(json.dumps([alien, other]))
            decision = restore.align(table, "member", home)
            self.assertEqual(decision.status, "PENDING")
            self.assertEqual(decision.reason, "journal-stale")
            self.assertEqual(json.loads(table.read_text())["member"]["agent_session"], old)
            journal.write_text(json.dumps([old, newer]))
            owned = restore.align(table, "member", home)
            self.assertEqual((owned.status, owned.reason), ("PENDING", "journal-neighbor"))
            self.assertEqual(json.loads(table.read_text())["member"]["agent_session"], old)

    def test_concurrent_roster_write_is_kept(self):
        from tmux import member_restore as restore
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp)
            old, new, concurrent = [str(uuid4()) for _ in range(3)]
            table = home / "fleet-table.json"
            argv = ["/tmp/claude", "--resume", old]
            table.write_text(json.dumps({"member": {"backend": "tmux", "vendor": "claude", "seat": "main",
                                                    "agent_session": old, "resume_argv": argv, "cmd": shlex.join(argv),
                                                    "cwd": str(home)}}))
            journal = home / ".tmux-sessions/member.json"
            journal.parent.mkdir()
            journal.write_text(json.dumps([old, new]))
            projects = home / ".claude/projects/demo"
            projects.mkdir(parents=True)
            (projects / f"{new}.jsonl").write_text("{}\n")
            lock = table.with_suffix(".json.lock").open("a")
            self.addCleanup(lock.close)
            fcntl.flock(lock, fcntl.LOCK_EX)
            box = {}

            def pending():
                box["decision"] = restore.align(table, "member", home)

            thread = threading.Thread(target=pending)
            thread.start()
            time.sleep(0.3)
            saved = {"backend": "tmux", "vendor": "claude", "seat": "main", "agent_session": concurrent,
                     "resume_argv": ["/tmp/claude", "--resume", concurrent], "cwd": str(home)}
            table.write_text(json.dumps({"member": saved}))
            fcntl.flock(lock, fcntl.LOCK_UN)
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual((box["decision"].status, box["decision"].reason), ("PENDING", "journal-stale"))
            self.assertEqual(json.loads(table.read_text())["member"]["agent_session"], concurrent)

    def test_app_and_cli_open_the_verified_session_and_a_rerun_keeps_it(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            self.addCleanup(subprocess.run, ["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                            env=self._env(home), stderr=subprocess.DEVNULL)
            dataset = self._dataset(home)
            (home / "fleet-table.json").write_text(json.dumps(dataset))
            app = self._run_app(home, dataset)
            self._assert_opened(home, app)
            pids = self._pids(home, [key for key, item in app.items() if item["status"] == "RESUMED"])
            again = self._run_app(home, dataset)
            self.assertEqual(self._pids(home, pids), pids)
            for key, item in again.items():
                if app[key]["status"] == "RESUMED":
                    self.assertEqual(item["status"], "ALIVE", key)
                    self.assertEqual(json.loads((home / "fleet-table.json").read_text())[key]["agent_session"], app[key]["session"])
            snapshot = json.dumps(dataset)
            subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                           env=self._env(home), stderr=subprocess.DEVNULL, check=False)
            (home / "fleet-table.json").write_text(snapshot)
            for marker in home.glob("opened-*"):
                marker.unlink()
            cli = self._run_cli(home)
            self._assert_opened(home, cli)
            self.assertEqual({key: item["session"] for key, item in app.items()},
                             {key: item["session"] for key, item in cli.items()})
            log = (home / "diagnostics/restore.log").read_text()
            self.assertIn('"entry": "app"', log)
            self.assertIn('"entry": "cli"', log)
            self.assertNotIn("--model", log)
            self.assertNotIn("--conversation", log)
            self.assertNotIn("FLEET_", log)

    def test_new_member_still_starts_from_its_command(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            script = home / "fresh.sh"
            script.write_text("#!/bin/sh\nprintf started > \"$FLEET_HOME/fresh-marker\"\nexec /bin/sleep 60\n")
            script.chmod(0o755)
            (home / "fleet-table.json").write_text(json.dumps({
                "fresh": {"backend": "tmux", "cmd": str(script), "cwd": str(home)}}))
            try:
                pending = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "fresh"],
                                         env=env, text=True, capture_output=True, timeout=20)
                self.assertIn("PENDING fresh no-signal", pending.stdout, pending.stderr)
                self.assertFalse((home / "fresh-marker").exists())
                started = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "up", "fresh"],
                                         env=env, text=True, capture_output=True, timeout=20)
                self.assertIn("UP fresh", started.stdout, started.stderr)
                self.assertEqual((home / "fresh-marker").read_text(), "started")
            finally:
                subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                               env=env, stderr=subprocess.DEVNULL)

    def test_prefixed_exec_and_cursor_chat_file_resume(self):
        prefix = "unset ITERM_SESSION_ID TERM_SESSION_ID; export COLORTERM=truecolor FORCE_COLOR=1; "
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            agy = self._marker_script(home / "bin/agy", home / "opened-agy-prod")
            opencode = self._marker_script(home / "bin/opencode", home / "opened-oc-prod")
            cursor = home / ".local/bin/cursor-crew"
            cursor.parent.mkdir(parents=True)
            cursor.write_text("#!/bin/sh\n"
                              "name=$(basename \"$1\")\n"
                              "state=\"$HOME/fleet-data/crew/cursor-chats/$name.json\"\n"
                              "sid=$(sed -n 's/.*\"chat\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p' \"$state\")\n"
                              "printf '%s\\n' \"$sid\" > \"$FLEET_HOME/opened-cursor-prod\"\n"
                              "sleep 120\n")
            cursor.chmod(0o755)
            agy_sid, open_sid, cursor_sid = [str(uuid4()) for _ in range(3)]
            conversations = home / ".gemini/antigravity-cli/conversations"
            conversations.mkdir(parents=True)
            (conversations / f"{agy_sid}.db").write_bytes(b"")
            for name in ("agy-ws", "open-ws", "cursor-ws"):
                (home / name).mkdir()
            chats = home / "fleet-data/crew/cursor-chats"
            chats.mkdir(parents=True)
            (chats / "cursor-ws.json").write_text(json.dumps({"chat": cursor_sid, "cwd": str(home / "cursor-ws")}))
            agy_cmd = prefix + "exec " + shlex.join([str(agy), "--model", "gemini-4-neon", "--effort", "xhigh"])
            open_cmd = prefix + "exec " + shlex.join([str(opencode), "--model", "sample"])
            cursor_cmd = prefix + "exec " + shlex.join([str(cursor), str(home / "cursor-ws"), "--model", "x"])
            (home / "fleet-table.json").write_text(json.dumps({
                "agy-prod": {"backend": "tmux", "vendor": "agy", "cwd": str(home / "agy-ws"),
                             "agent_session": agy_sid, "cmd": agy_cmd},
                "oc-prod": {"backend": "tmux", "vendor": "opencode", "cwd": str(home / "open-ws"),
                            "agent_session": open_sid, "cmd": open_cmd},
                "cursor-prod": {"backend": "tmux", "vendor": "cursor-agent", "cwd": str(home / "cursor-ws"),
                                "cmd": cursor_cmd},
            }))
            try:
                app = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "agy-prod"],
                                     env=env, text=True, capture_output=True, timeout=40)
                self.assertIn("RESUMED agy-prod", app.stdout, app.stderr)
                opened = (home / "opened-agy-prod").read_text()
                self.assertIn("--conversation", opened)
                self.assertIn("--model", opened)
                self.assertIn("gemini-4-neon", opened)
                self.assertNotIn("member_launch", "\n".join(self._commands(home, "agy-prod")))
                saved = json.loads((home / "fleet-table.json").read_text())
                self.assertTrue(saved["agy-prod"]["cmd"].startswith(prefix + "exec "))
                self.assertIn("--conversation", saved["agy-prod"]["cmd"])
                self.assertNotIn("resume_argv", saved["agy-prod"])
                cli = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "resume-all"],
                                     env=env, text=True, capture_output=True, timeout=60)
                self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
                self.assertIn("ALIVE agy-prod", cli.stdout)
                self.assertIn("RESUMED oc-prod", cli.stdout)
                self.assertIn("RESUMED cursor-prod", cli.stdout)
                self.assertIn("--session", (home / "opened-oc-prod").read_text())
                self.assertEqual((home / "opened-cursor-prod").read_text().strip(), cursor_sid)
                saved = json.loads((home / "fleet-table.json").read_text())
                self.assertTrue(saved["oc-prod"]["cmd"].startswith(prefix + "exec "))
                self.assertIn("--session", saved["oc-prod"]["cmd"])
                self.assertNotIn("resume_argv", saved["oc-prod"])
                self.assertTrue(saved["cursor-prod"]["cmd"].startswith(prefix + "exec "))
                self.assertNotIn("resume_argv", saved["cursor-prod"])
                self.assertEqual(saved["cursor-prod"]["agent_session"], cursor_sid)
            finally:
                subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                               env=env, stderr=subprocess.DEVNULL)

    def test_antigravity_cli_path_resumes_without_poisoning_the_roster(self):
        from tmux.member_launch import recorded_resume
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            binary = self._script(home / "Caskroom/antigravity-cli/current/antigravity")
            sid = str(uuid4())
            self.assertTrue(recorded_resume([str(binary), "--model", "sample", "--conversation", sid]))
            conversations = home / ".gemini/antigravity-cli/conversations"
            conversations.mkdir(parents=True)
            (conversations / f"{sid}.db").write_bytes(b"")
            (home / "ws").mkdir()
            cmd = shlex.join([str(binary), "--model", "sample"])
            (home / "fleet-table.json").write_text(json.dumps({
                "agy-path": {"backend": "tmux", "cwd": str(home / "ws"), "agent_session": sid, "cmd": cmd},
            }))
            try:
                started = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "agy-path"],
                                         env=env, text=True, capture_output=True, timeout=40)
                self.assertIn("RESUMED agy-path", started.stdout, started.stderr)
                self.assertIn("--conversation", (home / "opened-agy-path").read_text())
                saved = json.loads((home / "fleet-table.json").read_text())["agy-path"]
                self.assertEqual(saved["resume_argv"][0], str(binary))
                self.assertIn(sid, saved["resume_argv"])
                again = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "agy-path"],
                                       env=env, text=True, capture_output=True, timeout=40)
                self.assertIn("ALIVE agy-path", again.stdout, again.stderr)
            finally:
                subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                               env=env, stderr=subprocess.DEVNULL)

    def test_failed_launch_restores_the_fields_it_wrote(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            binary = home / "Caskroom/antigravity-cli/current/antigravity"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\nexit 1\n")
            binary.chmod(0o755)
            sid = str(uuid4())
            conversations = home / ".gemini/antigravity-cli/conversations"
            conversations.mkdir(parents=True)
            (conversations / f"{sid}.db").write_bytes(b"")
            (home / "ws").mkdir()
            original = {"backend": "tmux", "cwd": str(home / "ws"), "agent_session": sid,
                        "cmd": shlex.join([str(binary), "--model", "sample"])}
            (home / "fleet-table.json").write_text(json.dumps({"agy-path": original}))
            result = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "agy-path"],
                                    env=env, text=True, capture_output=True, timeout=40)
            self.assertIn("FAIL agy-path", result.stdout, result.stderr)
            self.assertEqual(json.loads((home / "fleet-table.json").read_text())["agy-path"], original)

    def test_probe_uses_the_known_tmux_when_path_is_thin(self):
        from tmux import member_restore as restore
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            os.environ.pop("FLEET_TMUX", None)
            binary = restore._tmux("has-session", "-t", "=none")[0]
        self.assertTrue(os.path.isabs(binary), binary)
        self.assertTrue(os.access(binary, os.X_OK), binary)

    def test_prefixed_tail_is_rewritten_only_when_it_is_already_canonical(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            binary = self._marker_script(home / "bin" / "agy", home / "opened-collide")
            decoy = home / "bin" / "agy-rules"
            decoy.mkdir()
            sid = str(uuid4())
            conversations = home / ".gemini/antigravity-cli/conversations"
            conversations.mkdir(parents=True)
            (conversations / f"{sid}.db").write_bytes(b"")
            (home / "ws").mkdir()
            tail = [str(binary), "--model", "m", "--add-dir", str(decoy)]
            collide = "export COLORTERM=truecolor; exec " + shlex.join(tail)
            (home / "fleet-table.json").write_text(json.dumps({
                "collide": {"backend": "tmux", "cwd": str(home / "ws"), "agent_session": sid, "cmd": collide},
            }))
            try:
                started = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "collide"],
                                         env=env, text=True, capture_output=True, timeout=40)
                self.assertIn("RESUMED collide", started.stdout, started.stderr)
                opened = (home / "opened-collide").read_text()
                self.assertEqual(opened.count("--model"), 1, opened)
                self.assertEqual(opened.count("--add-dir"), 1, opened)
                self.assertIn(str(decoy), opened)
                self.assertNotIn("/opt/homebrew/bin/agy", opened)
                saved = json.loads((home / "fleet-table.json").read_text())["collide"]["cmd"]
                self.assertTrue(saved.startswith("export COLORTERM=truecolor; exec "))
                self.assertEqual(saved.count("--model"), 1)
                self.assertEqual(saved.count(str(decoy)), 1)
            finally:
                subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                               env=env, stderr=subprocess.DEVNULL)
            tilde = "unset NO_COLOR; exec " + str(binary) + " --model m --add-dir ~/notes"
            (home / "fleet-table.json").write_text(json.dumps({
                "tilde": {"backend": "tmux", "cwd": str(home / "ws"), "agent_session": sid, "cmd": tilde},
            }))
            held = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "tilde"],
                                  env=env, text=True, capture_output=True, timeout=40)
            self.assertIn("PENDING tilde no-signal", held.stdout, held.stderr)
            self.assertEqual(json.loads((home / "fleet-table.json").read_text())["tilde"]["cmd"], tilde)
            self.assertFalse((home / "opened-tilde").exists())

    def test_prefixed_cursor_new_keeps_the_unset_prefix(self):
        prefix = "unset ITERM_SESSION_ID TERM_SESSION_ID SAMPLE_LIVE_BEARER_TOKEN; export COLORTERM=truecolor FORCE_COLOR=1; "
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            env["SAMPLE_LIVE_BEARER_TOKEN"] = "canary-not-a-token"
            work = home / "cursor-new"
            work.mkdir()
            cursor = home / ".local/bin/cursor-crew"
            cursor.parent.mkdir(parents=True)
            marker = home / "opened-cursor-new"
            cursor.write_text("#!/bin/sh\n"
                              "if [ -n \"$SAMPLE_LIVE_BEARER_TOKEN\" ]; then printf leaked > " + shlex.quote(str(marker))
                              + "; else printf clean > " + shlex.quote(str(marker)) + "; fi\n"
                              "printf '%s\\n' \"$0 $*\" >> " + shlex.quote(str(marker)) + "\n"
                              "sleep 120\n")
            cursor.chmod(0o755)
            sid = str(uuid4())
            chats = home / "fleet-data/crew/cursor-chats"
            chats.mkdir(parents=True)
            (chats / "cursor-new.json").write_text(json.dumps({"chat": sid, "cwd": str(work)}))
            cmd = prefix + "exec " + shlex.join([str(cursor), str(work), "--model", "x", "--new"])
            (home / "fleet-table.json").write_text(json.dumps({
                "cursor-new": {"backend": "tmux", "vendor": "cursor-agent", "cwd": str(work), "cmd": cmd},
            }))
            try:
                started = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "cursor-new"],
                                         env=env, text=True, capture_output=True, timeout=40)
                self.assertIn("RESUMED cursor-new", started.stdout, started.stderr)
                opened = marker.read_text()
                self.assertNotIn("leaked", opened)
                self.assertNotIn("canary-not-a-token", opened)
                self.assertNotIn("--new", opened)
                saved = json.loads((home / "fleet-table.json").read_text())["cursor-new"]
                self.assertTrue(saved["cmd"].startswith(prefix + "exec "))
                self.assertNotIn("--new", saved["cmd"])
                self.assertNotIn("resume_argv", saved)
                self.assertEqual(saved["agent_session"], sid)
            finally:
                subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "stop", "--all"],
                               env=env, stderr=subprocess.DEVNULL)

    def test_failed_session_change_restores_history(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp).resolve()
            env = self._env(home)
            binary = home / "bin" / "claude"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\nexit 1\n")
            binary.chmod(0o755)
            old, new = str(uuid4()), str(uuid4())
            projects = home / ".claude/projects/demo"
            projects.mkdir(parents=True)
            (projects / f"{new}.jsonl").write_text("{}\n")
            journal = home / ".tmux-sessions"
            journal.mkdir()
            (journal / "handoff.json").write_text(json.dumps([old, new]))
            (home / "ws").mkdir()
            argv = [str(binary), "--resume", old]
            history = [{"agent_session": "kept-earlier", "vendor": "claude", "ended_at": "earlier"}]
            original = {"backend": "tmux", "vendor": "claude", "seat": "main", "cwd": str(home / "ws"),
                        "agent_session": old, "resume_argv": argv, "cmd": shlex.join(argv),
                        "session_history": history}
            (home / "fleet-table.json").write_text(json.dumps({"handoff": original}))
            result = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", "handoff"],
                                    env=env, text=True, capture_output=True, timeout=40)
            self.assertIn("FAIL handoff", result.stdout, result.stderr)
            saved = json.loads((home / "fleet-table.json").read_text())["handoff"]
            self.assertEqual(saved["agent_session"], old)
            self.assertEqual(saved["resume_argv"], argv)
            self.assertEqual(saved["session_history"], history)

    def _env(self, home):
        tmux = shutil.which("tmux") or "/opt/homebrew/bin/tmux"
        return dict(HOME=str(home), FLEET_HOME=str(home), FLEET_TABLE=str(home / "fleet-table.json"),
                    FLEET_TMUX=tmux, FLEET_TMUX_SOCKET=str(home / "sock"), SHELL="/bin/sh", LANG="en_US.UTF-8",
                    PATH="/usr/bin:/bin")

    def _marker_script(self, path, marker):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nprintf '%s\\n' \"$0 $*\" > " + shlex.quote(str(marker)) + "\nsleep 120\n")
        path.chmod(0o755)
        return path

    def _script(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nprintf '%s\\n' \"$0 $*\" > \"$FLEET_HOME/opened-$FLEET_MEMBER_KEY\"\nsleep 120\n")
        path.chmod(0o755)
        return path

    def _dataset(self, home):
        claude = self._script(home / "bin/claude")
        agy = self._script(home / "bin/agy")
        cursor = home / ".local/bin/cursor-crew"
        cursor.parent.mkdir(parents=True)
        cursor.write_text("#!/bin/sh\n"
                          "name=$(basename \"$1\")\n"
                          "state=\"$HOME/fleet-data/crew/cursor-chats/$name.json\"\n"
                          "sid=$(sed -n 's/.*\"chat\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p' \"$state\")\n"
                          "printf '%s\\n' \"$sid\" > \"$FLEET_HOME/opened-$FLEET_MEMBER_KEY\"\n"
                          "sleep 120\n")
        cursor.chmod(0o755)
        old, new, signal, dark, member, neighbor, cursor_sid = [str(uuid4()) for _ in range(7)]
        projects = home / ".claude/projects/demo"
        projects.mkdir(parents=True)
        (projects / f"{new}.jsonl").write_text("{}\n")
        conversations = home / ".gemini/antigravity-cli/conversations"
        conversations.mkdir(parents=True)
        for sid in (signal, member, neighbor):
            (conversations / f"{sid}.db").write_bytes(b"")
        os.utime(conversations / f"{neighbor}.db", (time.time() + 10, time.time() + 10))
        journal = home / ".tmux-sessions"
        journal.mkdir()
        (journal / "handoff.json").write_text(json.dumps([old, new]))
        for name in ("handoff", "signal", "dark", "shared", "cursor-ws"):
            (home / name).mkdir()
        work = home / "cursor-ws"
        chats = home / "fleet-data/crew/cursor-chats"
        chats.mkdir(parents=True)
        (chats / "cursor-ws.json").write_text(json.dumps({"chat": cursor_sid, "cwd": str(work)}))
        decoy = home / ".cursor/projects/decoy/agent-transcripts/newer"
        decoy.mkdir(parents=True)
        (decoy / "newer.jsonl").write_text("{}\n")
        os.utime(decoy / "newer.jsonl", (time.time() + 20, time.time() + 20))
        handoff_argv = [str(claude), "--resume", old, "--model", "sample"]
        return {
            "handoff": {"backend": "tmux", "vendor": "claude", "seat": "main", "cwd": str(home / "handoff"),
                        "agent_session": old, "resume_argv": handoff_argv, "cmd": shlex.join(handoff_argv)},
            "signal": {"backend": "tmux", "vendor": "agy", "cwd": str(home / "signal"),
                       "agent_session": signal, "cmd": shlex.join([str(agy), "--model", "sample", "--effort", "low"])},
            "dark": {"backend": "tmux", "vendor": "agy", "cwd": str(home / "dark"),
                     "agent_session": dark, "cmd": shlex.join([str(agy), "--model", "sample"])},
            "member": {"backend": "tmux", "vendor": "agy", "cwd": str(home / "shared"),
                       "agent_session": member, "cmd": shlex.join([str(agy), "--model", "member"])},
            "neighbor": {"backend": "tmux", "vendor": "agy", "cwd": str(home / "shared"),
                         "agent_session": neighbor, "cmd": shlex.join([str(agy), "--model", "neighbor"])},
            "cursor": {"backend": "tmux", "vendor": "cursor-agent", "cwd": str(work), "agent_session": cursor_sid,
                       "cmd": shlex.join([str(cursor), str(work), "--model", "sample"])},
        }

    def _run_app(self, home, dataset):
        found = {}
        env = self._env(home)
        for key in dataset:
            result = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "restore", key],
                                    env=env, text=True, capture_output=True, timeout=30)
            found[key] = self._read_result(home, key, result.stdout)
        return found

    def _run_cli(self, home):
        result = subprocess.run(["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh"), "resume-all"],
                                env=self._env(home), text=True, capture_output=True, timeout=90)
        found = {}
        for line in result.stdout.splitlines():
            parts = line.split()
            if parts and parts[0] in ("RESUMED", "ALIVE", "PENDING", "PROBE", "FAIL") and len(parts) > 1:
                found[parts[1]] = self._read_result(home, parts[1], line)
        return found

    def _read_result(self, home, key, text):
        status = text.split()[0]
        table = json.loads((home / "fleet-table.json").read_text())
        opened = home / f"opened-{key}"
        return {"status": status, "session": table[key].get("agent_session"),
                "opened": opened.read_text().strip() if opened.exists() else "", "text": text}

    def _assert_opened(self, home, found):
        table = json.loads((home / "fleet-table.json").read_text())
        self.assertEqual(found["handoff"]["status"], "RESUMED", found["handoff"]["text"])
        self.assertNotEqual(found["handoff"]["session"], json.loads((home / ".tmux-sessions/handoff.json").read_text())[0])
        self.assertIn(found["handoff"]["session"], found["handoff"]["opened"])
        self.assertIn("--model sample", table["handoff"]["cmd"])
        self.assertEqual(found["signal"]["status"], "RESUMED")
        self.assertIn("--conversation " + found["signal"]["session"], found["signal"]["opened"])
        self.assertIn("--model sample", found["signal"]["opened"])
        self.assertEqual(found["dark"]["status"], "PENDING")
        self.assertFalse((home / "opened-dark").exists())
        self.assertEqual(table["dark"]["agent_session"], found["dark"]["session"])
        self.assertNotIn("resume_argv", table["dark"])
        self.assertEqual(found["member"]["status"], "RESUMED")
        self.assertEqual(found["neighbor"]["status"], "RESUMED")
        self.assertIn(found["member"]["session"], found["member"]["opened"])
        self.assertIn(found["neighbor"]["session"], found["neighbor"]["opened"])
        self.assertNotIn(found["neighbor"]["session"], found["member"]["opened"])
        self.assertEqual(found["cursor"]["status"], "RESUMED")
        marker = (home / "opened-cursor").read_text().strip()
        self.assertEqual(marker, table["cursor"]["agent_session"])
        commands = self._commands(home, "cursor")
        self.assertTrue(any(str(home / "cursor-ws") in command for command in commands), commands)
        for key in ("handoff", "signal", "member", "neighbor"):
            commands = self._commands(home, key)
            self.assertTrue(any(found[key]["session"] in command for command in commands), (key, commands))

    def _commands(self, home, key):
        env = self._env(home)
        listed = subprocess.run([self._env(home)["FLEET_TMUX"], "-S", str(home / "sock"), "list-panes", "-t", f"={key}:", "-F", "#{pane_pid}"],
                                capture_output=True, text=True)
        if listed.returncode:
            return []
        pid = listed.stdout.strip()
        ps = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,ppid=,command="], capture_output=True, text=True)
        rows, children = {}, {}
        for line in ps.stdout.splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                rows[int(parts[0])] = parts[2]
                children.setdefault(int(parts[1]), []).append(int(parts[0]))
        found, stack = [], [int(pid)]
        while stack:
            current = stack.pop()
            if current in rows:
                found.append(rows[current])
            stack.extend(children.get(current, []))
        return found

    def _pids(self, home, keys):
        env = self._env(home)
        found = {}
        for key in keys:
            listed = subprocess.run([env["FLEET_TMUX"], "-S", str(home / "sock"), "list-panes", "-t", f"={key}:", "-F", "#{pane_pid}"],
                                    env=env, capture_output=True, text=True)
            found[key] = listed.stdout.strip()
        return found
