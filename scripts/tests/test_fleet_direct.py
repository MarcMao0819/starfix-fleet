import argparse
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import fleet_direct as direct
from fleet_roster import MemberError, command_vendor, launch_family
spec = importlib.util.spec_from_file_location("direct_member_cli", SCRIPTS / "fleet-member.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


class DirectStartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.key = "member"
        self.sid = str(uuid4())
        self.proc = SimpleNamespace(pid=123, tty="ttys13", started="start", executable="/bin/claude")
        self.processes = Mock()
        self.processes.list.return_value = [self.proc]
        self.processes.files.return_value = (str(self.root), [])
        self.tmux = Mock()
        self.tmux.call.return_value = SimpleNamespace(returncode=0, stdout="19|member|%1|/dev/ttys13|0|unique\n")
        self.tools = SimpleNamespace(Tmux=lambda: self.tmux, Processes=lambda: self.processes,
                                     agent_args=lambda p: (self.vendor, [], []), ImportErrorDetail=RuntimeError,
                                     catalog=Mock(), file_session=Mock())
        self.tools.catalog.claude_current.return_value = {123: (self.sid, "name")}
        self.tools.catalog.roots.return_value = {"codex": self.root / "sessions"}
        self.vendor = "claude"
        self.table = {"member": {"backend": "tmux", "direct_id": "unique", "role": "captain", "cmd": "claude"}}

    def test_fresh_claude_keeps_seat_and_permissions_and_drops_initial_message(self):
        argv = ["/bin/claude", "--strict-mcp-config", "--model", "haiku[1m]", "--permission-mode", "plan", "first"]
        with patch.object(direct.move, "source_profile", return_value=(argv, "pro")):
            self.assertTrue(direct.bind(self.tools, self.table, self.key))
            self.assertFalse(direct.bind(self.tools, self.table, self.key))
        row = self.table[self.key]
        self.assertEqual((row["vendor"], row["seat"], row["agent_session"]), ("claude", "pro", self.sid))
        self.assertEqual(row["resume_argv"], ["/bin/claude", "--resume", self.sid, "--model", "haiku[1m]",
                                              "--permission-mode", "plan", "--strict-mcp-config"])
        self.assertNotIn("first", row["cmd"])

    def test_fresh_codex_profiles_bind_only_the_writer_in_this_pane(self):
        self.vendor = "codex"
        writer = self.root / "thread-writer-locks" / (self.sid + ".lock")
        rollout = self.root / "sessions" / ("rollout-day-" + self.sid + ".jsonl")
        self.tools.file_session.return_value = self.sid
        for profile, files in [("glm", [str(writer)]), ("minimax", [str(rollout), str(writer)])]:
            argv = ["/bin/codex", "-p", profile, "--no-daemon", "-c", "mcp_servers.sample.enabled=false"]
            row = {"backend": "tmux", "cmd": "exec codex -p " + profile}
            self.processes.files.return_value = (str(self.root), files)
            with patch.object(direct.move, "source_profile", return_value=(argv, "codex")):
                direct.bind(self.tools, {self.key: row}, self.key)
            self.assertEqual((row["vendor"], row["seat"], row["agent_session"]), ("codex", "codex", self.sid))
            self.assertEqual(row["resume_argv"][:5], ["/bin/codex", "resume", self.sid, "-p", profile])
        self.tools.file_session.return_value = str(uuid4())
        self.assertIsNone(direct.live_id(self.tools, self.proc, "codex", [str(writer), str(rollout)]))

    def test_fresh_codex_and_glm_bind_with_all_desktop_tool_overrides(self):
        self.vendor = "codex"
        writer = self.root / "thread-writer-locks" / (self.sid + ".lock")
        self.processes.files.return_value = (str(self.root), [str(writer)])
        configs = [
            "-c", "plugins.computer-use@openai-bundled.enabled=false",
            "-c", "plugins.unified-computer-use@openai-bundled.enabled=false",
            "-c", "plugins.browser@openai-bundled.enabled=false",
            "-c", "mcp_servers.computer-use.enabled=false",
        ]
        for profile in ([], ["-p", "glm"]):
            argv = ["/bin/codex", *profile, *configs]
            expected = ["/bin/codex", "resume", self.sid, *profile, *configs]
            with self.subTest(profile=profile):
                self.assertEqual(direct.move.direct_argv("codex", argv, self.sid), expected)
                row = dict(self.table[self.key], cmd="codex")
                with patch.object(direct.move, "source_profile", return_value=(argv, "codex")):
                    self.assertTrue(direct.bind(self.tools, {self.key: row}, self.key))
                self.assertEqual(row["resume_argv"], expected)

    def test_duplicate_session_and_replaced_pane_do_not_publish(self):
        self.table["other"] = {"agent_session": self.sid}
        with self.assertRaisesRegex(ValueError, "other"):
            direct.bind(self.tools, self.table, self.key)
        self.table.pop("other")
        self.tmux.call.return_value.stdout = "19|member|%5|/dev/ttys15|0|another"
        with self.assertRaisesRegex(ValueError, "原启动窗格"):
            direct.bind(self.tools, self.table, self.key)
        self.assertNotIn("agent_session", self.table[self.key])

    def test_missing_session_reports_repair_and_old_cold_entry_is_not_removed(self):
        self.tools.catalog.claude_current.return_value = {}
        path = self.root / "fleet-table.json"
        path.write_text(json.dumps(self.table))
        args = argparse.Namespace(key=self.key)
        with patch.object(cli, "importer", return_value=self.tools), self.assertRaisesRegex(MemberError, "bind member"):
            cli.bind_member(args, path, self.table, self.table, path.read_bytes())
        with self.assertRaisesRegex(ValueError, "没记下会话号.*bind member.*重新开"):
            asyncio.run(direct.move.resume_one(self.tools, self.key, self.table[self.key], self.table, self.root))
        self.assertEqual(json.loads(path.read_bytes()), self.table)

    def test_bound_id_without_durable_history_is_not_reopened_as_a_new_conversation(self):
        row = dict(self.table[self.key], vendor="claude", agent_session=self.sid, initial_process=[123, "start"],
                   resume_argv=["/bin/claude", "--resume", self.sid], seat="main")
        self.tmux.session.return_value = None
        with patch.object(direct.move, "record", side_effect=direct.move.MissingRecord()), self.assertRaisesRegex(
                ValueError, "会话号已登记.*首轮"):
            asyncio.run(direct.move.resume_one(self.tools, self.key, row, {self.key: row}, self.root))
        self.tmux.up.assert_not_called()

    def test_vendor_and_no_credential_in_first_roster_or_backup(self):
        path = self.root / "fleet-table.json"
        table = {}
        for key, vendor, cmd in [("a", "claude", "CC_SEAT=pro CLAUDE_CODE_OAUTH_TOKEN=fixture-only /bin/claude"),
                                 ("b", "codex", "unset NO_COLOR; exec /bin/codex -p glm")]:
            args = cli.parser().parse_args(["add", "--key", key, "--name", key, "--role", "captain", "--cmd", cmd])
            with patch.object(direct.move, "pro_token", return_value="fixture-only"):
                cli.add(args, path, table, table, path.read_bytes() if path.exists() else None)
            self.assertEqual(table[key]["vendor"], vendor)
        self.assertNotIn("fixture-only", path.read_text() + path.with_suffix(".json.bak").read_text())
        self.assertEqual(command_vendor(table["a"]["cmd"]), "claude")
        self.assertIsNone(command_vendor("echo codex"))
        with patch.object(direct.move, "pro_token", return_value="different"), self.assertRaises(ValueError):
            direct.safe_command("CC_SEAT=pro CLAUDE_CODE_OAUTH_TOKEN=unknown claude")

    def test_legacy_vendor_is_inferred_on_read_only(self):
        import contextlib
        import io
        old = {"worker": {"backend": "tmux", "cmd": "export TERM=xterm; exec /usr/bin/codex -p minimax"}}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            cli.list_members(old, True)
        self.assertEqual(json.loads(output.getvalue())["worker"]["vendor"], "codex")
        self.assertNotIn("vendor", old["worker"])
        from sessions.member_activity import registered_vendor
        from sessions.member_transcript import transcript_vendor
        self.assertEqual(registered_vendor(old["worker"]), "codex")
        self.assertEqual(transcript_vendor(old["worker"]), "codex")
        self.assertEqual(transcript_vendor({"cmd": "node /opt/bin/cursor-agent.js"}), "cursor-agent")
        self.assertEqual(transcript_vendor({"vendor": "Cursor", **old["worker"]}), "cursor-agent")
        self.assertNotIn("vendor", old["worker"])
        self.assertEqual(command_vendor("env -u NO_COLOR CC_SEAT=main exec /bin/claude;"), "claude")
        legacy = {"backend": "tmux", "cmd": "exec claude --resume " + self.sid, "agent_session": self.sid,
                  "resume_argv": ["/bin/claude", "--resume", self.sid]}
        self.assertTrue(direct.move.session_binding.follows(self.key, legacy))
        self.assertNotIn("vendor", legacy)

    def test_list_names_the_client_when_vendor_is_empty(self):
        import contextlib
        import io
        rows = {
            "worker": {"backend": "iterm", "cmd": "agy"},
            "shell": {"backend": "iterm", "cmd": "env -u NO_COLOR exec /bin/opencode"},
            "moved": {"backend": "iterm", "cmd": "echo ready", "original_cmd": "cursor-agent"},
            "kept": {"backend": "iterm", "vendor": "Codex", "cmd": "agy"},
            "echo": {"backend": "tmux", "cmd": "echo codex"},
        }
        snapshot = json.dumps(rows, sort_keys=True)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            cli.list_members(rows, True)
        listed = json.loads(output.getvalue())
        self.assertEqual(listed["worker"]["vendor"], "agy")
        self.assertEqual(listed["shell"]["vendor"], "opencode")
        self.assertEqual(listed["moved"]["vendor"], "cursor-agent")
        self.assertEqual(listed["kept"]["vendor"], "Codex")
        self.assertNotIn("vendor", listed["echo"])
        self.assertEqual(json.dumps(rows, sort_keys=True), snapshot)
        self.assertIsNone(command_vendor("agy"))
        self.assertEqual(command_vendor("/bin/codex"), "codex")
        self.assertEqual(launch_family("/opt/antigravity-cli/antigravity"), "agy")
        self.assertIsNone(launch_family("echo codex"))
