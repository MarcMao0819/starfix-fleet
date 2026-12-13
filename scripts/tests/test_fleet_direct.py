import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import fleet_direct as direct
from fleet_roster import MemberError, codex_exec_prefix, command_vendor, launch_family
from lib.codex_config import COMPUTER_USE_MCP_DISABLED, DISABLED_DESKTOP_TOOLS, INERT_COMPUTER_USE
from tmux import member_restore as restore
spec = importlib.util.spec_from_file_location("direct_member_cli", SCRIPTS / "fleet-member.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


CLEAR = ("""eval "$(/usr/bin/env | /usr/bin/awk 'BEGIN{FS="="} /^CLAUDE/ && """
         """$1 ~ /^[A-Za-z_][A-Za-z0-9_]*$/ {printf "unset %s; ", $1}')"; """)
PREFIX = (CLEAR + "unset ITERM_SESSION_ID TERM_SESSION_ID; unset SAMPLE_DROP SAMPLE_EXTRA; "
          "export COLORTERM=fixture SAMPLE_COLOR=1; exec ")
ENV_WRAPPERS = ("env -u SAMPLE -- ", "/usr/bin/env -u FIRST -u NEXT -- ")


def codex_command(root):
    return [str(root / "codex"), "-C", str(root), "--no-daemon", *DISABLED_DESKTOP_TOOLS,
            "-m", "sample", "-c", 'model_reasoning_effort="high"']


def multiple_exec_commands(root):
    wrong = shlex.join([str(root / "codex"), "-C", str(root / "other")])
    tail = "; exec " + shlex.join([str(root / "codex"), "-C", str(root)])
    yield "unset GITNEXUS_MCP_BEARER_TOKEN; exec " + wrong + tail
    yield "true && exec " + wrong + tail
    yield "unset FOO; exec /usr/bin/true" + tail
    for start in ("", "false || ", "true | ", "true & "):
        yield start + "exec " + wrong + tail
    for start in ("FOO=1 ", "FOO=1 BAR=2 ", "unset FOO\n", "unset FOO\r\n", "! ", "builtin ",
                  "command ", "time "):
        yield start + "exec " + wrong + tail
    yield "if true; then exec " + wrong + "; fi" + tail
    yield "if false; then :; else exec " + wrong + "; fi" + tail
    yield "if false; then :; elif exec " + wrong + "; then :; fi" + tail
    yield "for item in a; do exec " + wrong + "; done" + tail
    yield "{ exec " + wrong + "; }" + tail


def unsafe_commands(root):
    yield from multiple_exec_commands(root)
    simple = shlex.join([str(root / "codex"), "-C", str(root)])
    for start in ("export PATH=/usr/bin:/bin; exec ", "export A=x PATH=other; exec ",
                  "export path=other; exec ", "unset PATH; exec ", "env -u PATH -- ",
                  "export PYTHONPATH=other; exec ", "export DYLD_LIBRARY_PATH=other; exec ",
                  "env -u SAMPLE -- -- ", "env -u SAMPLE --", "env -u SAMPLE -- exec ",
                  "env -u SAMPLE -- PATH=other ", "env -u BAD-NAME -- "):
        yield start + simple
    fixed = shlex.quote(INERT_COMPUTER_USE)
    yield f"export NOTE={fixed}; exec {simple}"
    for value in (INERT_COMPUTER_USE.replace("false}", "true}"),
                  INERT_COMPUTER_USE.replace("/usr/bin/false", "/usr/bin/true"), "other={x=1}"):
        yield "unset SAMPLE; exec " + simple + " -c " + shlex.quote(value)
    for suffix in (f"-m {fixed}", f"x-c {fixed}", f"-c {fixed}x", f"-c {fixed} -c {fixed}",
                   f"-c {fixed}''", f"--config {fixed}", f"-c{fixed}"):
        yield simple + " " + suffix
    tail = "exec " + shlex.join(codex_command(root))
    for setup in (
        'echo "exec"', "true", "cd /", "true | cat", "unset FOO | cat", "unset FOO && true",
        "if true; then unset FOO; fi", "{ unset FOO; }", "(unset FOO)", "builtin unset FOO",
        "unset", "unset -f FOO", "unset BAD-NAME", "unset FOO=1", "unset 'FOO; exec unwanted'",
        "export", "export NOTE", "export 1BAD=value", "export NOTE=one TWO",
        'export NOTE="$(echo text)"', "export NOTE=`echo text`", "export NOTE=${HOME}",
        "export NOTE=one >out", "export NOTE=one & true", 'export NOTE="first\nsecond"',
        'eval "$(env | awk -F= \'/^CLAUDE_/ {print "unset " $1}\')"',
        """eval "$(env | awk -F= '$1 ~ /^CLAUDE/ {printf "unset %s; ", $1}')" """,
        r"""eval "$(env | awk -F= '$1 ~ /^CLAUDE/ {printf \"unset %s; \", $1}')" """,
        """eval "$(env | sed "s/'//g")" """,
        CLEAR.replace("unset %s", "echo %s").rstrip("; "),
        CLEAR.replace("/usr/bin/env", "env").rstrip("; "),
        CLEAR.replace("&& $1 ~ /^[A-Za-z_][A-Za-z0-9_]*$/ ", "").rstrip("; "),
        "eval 'unset FOO'", 'eval "exec unwanted"', "unset FOO; :",
    ):
        yield setup + "; " + tail
    yield "unset FOO\n" + tail
    yield tail + "\n"
    yield tail + " | cat"
    yield tail + "; true"
    yield "FOO=/opt/codex " + tail
    yield "export A=one; echo exec; " + tail
    yield CLEAR + "unset GOOD; echo other; " + tail
    yield "unset FOO; " + tail + " && true"
    yield "unset FOO; " + tail + "\nexec codex"
    yield "unset FOO; exec codex --model $(echo other)"
    yield "unset FOO; exec exec codex"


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

    def test_codex_without_a_computer_use_server_keeps_a_disabled_transport_on_resume(self):
        from lib.codex_config import COMPUTER_USE_MCP_DISABLED, desktop_tools, refresh_desktop_tools

        home = self.root / "config"
        home.mkdir()
        config = home / "config.toml"
        config.write_text('[plugins."computer-use@openai-bundled"]\nenabled = true\n')
        options = desktop_tools(home)
        self.assertEqual(options.count("-c"), 4)
        self.assertEqual(options[-1], 'mcp_servers.computer-use={command="/usr/bin/false",enabled=false}')
        original = ["/bin/codex", *options]
        resumed = [original[0], "resume", self.sid, *options]
        self.assertEqual(direct.move.direct_argv("codex", original, self.sid), resumed)
        previous = [*resumed[:-1], COMPUTER_USE_MCP_DISABLED]
        self.assertEqual(refresh_desktop_tools(previous, home, None), resumed)
        for changed in (options[-1].replace("false}", "true}"), options[-1].replace("/usr/bin/false", "other")):
            with self.assertRaises(ValueError):
                direct.move.direct_argv("codex", [*original[:-1], changed], self.sid)

        project = self.root / "project"
        (project / ".codex").mkdir(parents=True)
        (project / ".git").mkdir()
        (project / ".codex/config.toml").write_text('[mcp_servers."computer-use"]\nurl = "fixture"\n')
        self.assertEqual(desktop_tools(home, project)[-1], COMPUTER_USE_MCP_DISABLED)
        config.write_text('[mcp_servers.computer-use]\ncommand = "fixture"\n')
        self.assertEqual(desktop_tools(home)[-1], COMPUTER_USE_MCP_DISABLED)
        self.assertEqual(refresh_desktop_tools(resumed, home, None), previous)
        custom = [*resumed[:3], "-c", options[-1]]
        self.assertEqual(refresh_desktop_tools(custom, home, None), custom)

    def test_duplicate_session_and_replaced_pane_do_not_publish(self):
        self.table["other"] = {"agent_session": self.sid}
        with self.assertRaisesRegex(ValueError, "other"):
            direct.bind(self.tools, self.table, self.key)
        self.table.pop("other")
        self.tmux.call.return_value.stdout = "19|member|%5|/dev/ttys15|0|another"
        with self.assertRaisesRegex(ValueError, "原启动窗格"):
            direct.bind(self.tools, self.table, self.key)
        self.assertNotIn("agent_session", self.table[self.key])

    def test_bind_keeps_codex_setup_and_verified_live_arguments(self):
        self.vendor = "codex"
        writer = self.root / "thread-writer-locks" / (self.sid + ".lock")
        self.processes.files.return_value = (str(self.root), [str(writer)])
        argv = codex_command(self.root)
        self.table[self.key].update(vendor="codex", cmd=PREFIX + shlex.join(argv), cwd=str(self.root))
        path = self.root / "fleet-table.json"
        path.write_text(json.dumps(self.table))
        args = cli.parser().parse_args(["bind", self.key])
        with patch.object(cli, "importer", return_value=self.tools), patch.object(
                direct.move, "source_profile", return_value=(argv, "codex")):
            cli.bind_member(args, path, self.table, self.table, path.read_bytes())
        bound = json.loads(path.read_text())[self.key]
        expected = [argv[0], "resume", self.sid, *argv[1:]]
        self.assertEqual(bound["resume_argv"], expected)
        self.assertEqual(bound["cmd"], PREFIX + shlex.join(expected))
        self.assertEqual((bound["agent_session"], bound["seat"]), (self.sid, "codex"))
        with patch.object(direct.move, "source_profile", return_value=(argv, "codex")):
            direct.move.verify_running(dict(bound, session=self.sid), ("pane", self.proc.tty), [self.proc])

    def test_saved_prefix_cannot_override_an_unverified_live_config(self):
        self.vendor = "codex"
        argv = codex_command(self.root)
        self.table[self.key].update(vendor="codex", cmd=PREFIX + shlex.join(argv))
        live = [*argv, "-c", "unknown.setting=false"]
        with patch.object(direct, "live_id", return_value=self.sid), patch.object(
                direct.move, "source_profile", return_value=(live, "codex")):
            with self.assertRaisesRegex(ValueError, "无法核实 Codex 配置项"):
                direct.bind(self.tools, self.table, self.key)
        self.assertNotIn("resume_argv", self.table[self.key])

    def test_env_end_marker_binds_only_verified_process_arguments(self):
        self.vendor = "codex"
        argv = [str(self.root / "codex"), "-m", "live"]
        expected = [argv[0], "resume", self.sid, "-m", "live"]
        for wrapper in ENV_WRAPPERS:
            command = wrapper + shlex.join([argv[0], "-m", "saved"])
            row = dict(self.table[self.key], cmd=command, vendor="codex")
            with self.subTest(wrapper=wrapper), patch.object(direct, "live_id", return_value=self.sid), \
                    patch.object(direct.move, "source_profile", return_value=(argv, "codex")):
                self.assertEqual(direct.move.direct_launch("codex", argv, self.sid, command, str(self.root)),
                                 (expected, shlex.join(expected)))
                self.assertTrue(direct.bind(self.tools, {self.key: row}, self.key))
                self.assertEqual((row["resume_argv"], row["cmd"]), (expected, shlex.join(expected)))

    def test_prefix_never_replays_a_prompt_or_changes_the_live_directory(self):
        argv = codex_command(self.root)
        command = PREFIX + shlex.join(argv)
        other = str(self.root / "other")
        for extra in (["first prompt"], ["-c", "sandbox_mode=danger-full-access"],
                      ["-C", other], ["--cd=" + other]):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                direct.move.direct_launch("codex", [*argv, *extra], self.sid, command, str(self.root))
        plain = [argv[0], "-m", "sample"]
        resume, cmd = direct.move.direct_launch("codex", [*plain, "first prompt"], self.sid,
                                               shlex.join(plain), str(self.root))
        self.assertEqual(resume, [argv[0], "resume", self.sid, *plain[1:]])
        self.assertEqual(cmd, shlex.join(resume))

    def test_multiple_execs_cannot_bind_even_with_a_verified_writer(self):
        self.vendor = "codex"
        argv = codex_command(self.root)
        writer = self.root / "thread-writer-locks" / (self.sid + ".lock")
        self.processes.files.return_value = (str(self.root), [str(writer)])
        with patch.object(direct.move, "source_profile", return_value=(argv, "codex")):
            for command in unsafe_commands(self.root):
                with self.subTest(command=command):
                    row = dict(self.table[self.key], vendor="codex", cmd=command)
                    before = dict(row)
                    with self.assertRaisesRegex(ValueError, "exec"):
                        direct.move.direct_launch("codex", argv, self.sid, command, str(self.root))
                    with self.assertRaisesRegex(ValueError, "exec"):
                        direct.bind(self.tools, {self.key: row}, self.key)
                    self.assertEqual(row, before)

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


class CodexRestoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.table = self.home / "fleet-table.json"
        self.sid = str(uuid4())
        self.argv = codex_command(self.home)
        self.resume = [self.argv[0], "resume", self.sid, *self.argv[1:]]
        self.row = dict(backend="tmux", vendor="codex", agent_session=self.sid, cwd=str(self.home),
                        cmd=PREFIX + shlex.join(self.argv))
        self.write()
        env = patch.dict(os.environ, clear=True, HOME=str(self.home), FLEET_HOME=str(self.home),
                         TMPDIR=str(self.home.parent), PATH=os.environ["PATH"], LANG="en_US.UTF-8",
                         FLEET_TABLE=str(self.table), FLEET_TEST_ISOLATED="1", SHELL="/bin/sh",
                         FLEET_TMUX_SOCKET=str(self.home / "sock"), SAMPLE_DROP="inherited")
        env.start()
        self.addCleanup(env.stop)
        self.records = self.home / ".codex/sessions"
        self.records.mkdir(parents=True)
        self.record(self.sid)

    def write(self, **others):
        self.table.write_text(json.dumps({"member": self.row, **others}))

    def record(self, sid, **changes):
        meta = {"id": sid, "cwd": str(self.home), **changes}
        path = self.records / f"rollout-test-{sid}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": meta}) + "\n")
        return path

    def align(self):
        return restore.align(self.table, "member", self.home)

    def test_prefixed_codex_without_seat_or_arguments_and_repeat(self):
        for seat in (None, "codex"):
            with self.subTest(seat=seat):
                if seat:
                    self.row["seat"] = seat
                self.write()
                self.assertEqual(self.align().status, "LAUNCH")
                expected = dict(self.row, seat="codex", resume_argv=self.resume, cmd=PREFIX + shlex.join(self.resume))
                self.assertEqual(json.loads(self.table.read_text())["member"], expected)
                self.assertEqual(self.align().status, "LAUNCH")
                self.assertEqual(json.loads(self.table.read_text())["member"], expected)

    def test_plain_codex_and_prefixed_claude_keep_previous_rules(self):
        self.row.update(cmd=shlex.join(self.argv), seat="codex")
        self.write()
        self.assertEqual(self.align().status, "LAUNCH")
        saved = json.loads(self.table.read_text())["member"]
        self.assertEqual((saved["cmd"], saved["resume_argv"]), (shlex.join(self.resume), self.resume))
        self.row.update(cmd=PREFIX + "/bin/claude --model sample", vendor="claude", seat="main")
        self.write()
        record = self.home / ".claude/projects/work" / (self.sid + ".jsonl")
        record.parent.mkdir(parents=True)
        record.write_text("{}\n")
        self.assert_pending()

    def test_plain_codex_only_removes_the_registered_session_pair(self):
        newer = str(uuid4())
        self.record(newer)
        journal = self.home / ".tmux-sessions/member.json"
        journal.parent.mkdir()
        journal.write_text(json.dumps([self.sid, newer]))
        before = ["--no-daemon", "-p", "resume"]
        after = ["--model=sample", "--no-alt-screen"]
        original = [self.argv[0], *before, "resume", self.sid, *after]
        self.row.update(cmd=shlex.join(original), seat="codex")
        self.write()
        self.assertEqual(self.align().status, "LAUNCH")
        argv = [self.argv[0], "resume", newer, *before, *after]
        expected = dict(self.row, agent_session=newer, resume_argv=argv, cmd=shlex.join(argv))
        saved = json.loads(self.table.read_text())["member"]
        history = saved.pop("session_history")
        self.assertEqual([item["agent_session"] for item in history], [self.sid])
        self.assertEqual(saved, expected)

    def test_plain_codex_unclear_resume_does_not_change_roster(self):
        for tail in (["-p", "resume", self.sid], ["-p", "resume", "-m"],
                     ["-p", "resume", "resume"], ["resume", self.sid, "resume", self.sid],
                     ["-p", "resume", "resume", str(uuid4())]):
            with self.subTest(tail=tail):
                self.row.update(cmd=shlex.join([self.argv[0], *tail]), seat="codex")
                self.write()
                self.assert_pending()

    def test_literal_quoted_options_keep_their_values(self):
        option = DISABLED_DESKTOP_TOOLS[1]
        self.row["cmd"] = self.row["cmd"].replace(option, "'" + option + "'")
        self.write()
        self.assertEqual(self.align().status, "LAUNCH")
        saved = json.loads(self.table.read_text())["member"]
        self.assertEqual(saved["resume_argv"], self.resume)
        self.assertEqual(saved["cmd"], PREFIX + shlex.join(self.resume))

    def test_multiple_execs_never_launch_or_change_the_roster(self):
        for command in unsafe_commands(self.home):
            with self.subTest(command=command):
                self.assertIsNone(codex_exec_prefix(command))
                with self.assertRaisesRegex(ValueError, "exec"):
                    codex_exec_prefix(command, reject_multiple=True)
                for bound in (False, True):
                    fields = dict(seat="codex", resume_argv=self.resume) if bound else {}
                    self.table.write_text(json.dumps({"member": dict(self.row, cmd=command, **fields)}))
                    self.assert_pending()

    def test_fixed_disabled_transport_only_in_program_options(self):
        for value in (COMPUTER_USE_MCP_DISABLED, INERT_COMPUTER_USE):
            for prefix in ("", "unset SAMPLE; exec "):
                with self.subTest(prefix=prefix, value=value):
                    argv = [self.argv[0], "-C", str(self.home), "-c", value]
                    self.row.update(cmd=prefix + shlex.join(argv), seat="codex")
                    self.write()
                    self.assertEqual(self.align().status, "LAUNCH")
                    expected = [argv[0], "resume", self.sid, *argv[1:]]
                    saved = json.loads(self.table.read_text())["member"]
                    self.assertEqual((saved["resume_argv"], saved["cmd"]), (expected, prefix + shlex.join(expected)))

    def test_quoted_exec_is_data(self):
        for prefix in ('export NOTE="a; exec not-real"; exec ', "export NOTE='a; exec not-real'; exec ",
                       "unset ONE TWO; export A= B='two words' C=one; exec ",
                       " unset\tONE;\texport NOTE=exec;  exec  ", CLEAR + "exec ", PREFIX):
            with self.subTest(prefix=prefix):
                self.row["cmd"] = prefix + shlex.join(self.argv)
                self.write()
                self.assertEqual(codex_exec_prefix(self.row["cmd"]), prefix)
                self.assertEqual(self.align().status, "LAUNCH")
                saved = json.loads(self.table.read_text())["member"]
                self.assertEqual(saved["cmd"], prefix + shlex.join(self.resume))
                self.assertEqual(direct.move.direct_launch("codex", self.argv, self.sid, self.row["cmd"],
                                                          str(self.home)), (self.resume, saved["cmd"]))

    def test_bound_prefix_reports_changed_workspace(self):
        self.assertEqual(self.align().status, "LAUNCH")
        self.row = json.loads(self.table.read_text())["member"]
        changed = self.home / "other"
        changed.mkdir()
        self.row["cwd"] = str(changed)
        self.write()
        self.assert_pending("cwd-mismatch")
        self.row["cmd"] = shlex.join(self.resume)
        self.write()
        self.assertEqual(self.align().status, "LAUNCH")

    def test_profile_vendors_do_not_inherit_prefixed_codex_restore(self):
        for profile in ("glm", "minimax"):
            with self.subTest(profile=profile):
                args = [self.argv[0], "-C", str(self.home), "-p", profile]
                self.row.update(vendor=profile, cmd=PREFIX + shlex.join(args))
                self.write()
                self.assert_pending()

    def test_plain_glm_still_requires_a_registered_seat(self):
        args = [self.argv[0], "-p", "glm"]
        self.row.update(vendor="glm", cmd=shlex.join(args))
        self.write()
        self.assert_pending()
        self.row.update(seat="codex")
        self.write()
        self.assertEqual(self.align().status, "LAUNCH")
        saved = json.loads(self.table.read_text())["member"]
        self.assertEqual(saved["resume_argv"], [args[0], "resume", self.sid, "-p", "glm"])
        self.assertEqual(saved["vendor"], "glm")

    def assert_pending(self, reason="no-signal"):
        before = self.table.read_bytes()
        decision = self.align()
        self.assertEqual((decision.status, decision.reason), ("PENDING", reason))
        self.assertEqual(self.table.read_bytes(), before)

    def test_requires_a_unique_matching_record_and_exclusive_registration(self):
        self.record(self.sid).unlink()
        self.assert_pending()
        self.record(self.sid, id=str(uuid4()))
        self.assert_pending()
        self.record(self.sid, cwd=str(self.home / "other"))
        self.assert_pending()
        self.record(self.sid)
        self.write(other={"agent_session": self.sid.upper()})
        self.assert_pending()
        self.write(other={"iterm": "fixture", "session": self.sid.upper()})
        self.assert_pending()
        self.write()
        (self.records / f"rollout-copy-{self.sid}.jsonl").touch()
        self.assert_pending()

    def test_bad_header_symlink_and_duplicate_rollout_directories(self):
        record = self.record(self.sid)
        for bad in ("{", "null", '{"type":"session_meta","payload":[]}',
                    json.dumps({"type": "turn_context", "payload": {"id": self.sid, "cwd": str(self.home)}})):
            record.write_text(bad + "\n")
            self.assert_pending()
        good = self.record(self.sid).read_bytes()
        outside = self.home / "fixture.jsonl"
        record.rename(outside)
        record.symlink_to(outside)
        self.assert_pending()
        record.unlink()
        for folder in ("earlier", "later"):
            (self.records / folder).mkdir()
            (self.records / folder / record.name).write_bytes(good)
        self.assert_pending()

    def test_incomplete_workspace_or_seat_proof_does_not_change_a_row(self):
        for fields in ({"cwd": None}, {"cwd": "work"}, {"cwd": "~/work"}, {"seat": "pro"},
                       {"resume_argv": "codex"}, {"resume_argv": [self.argv[0], 1]}):
            with self.subTest(fields=fields):
                row = dict(self.row, **fields)
                if fields.get("cwd", "") is None:
                    row.pop("cwd")
                self.table.write_text(json.dumps({"member": row}))
                self.assert_pending()

    def test_journal_must_connect_this_member_to_the_target(self):
        newer = str(uuid4())
        self.record(newer)
        journal = self.home / ".tmux-sessions/member.json"
        journal.parent.mkdir()
        journal.write_text(json.dumps([newer]))
        self.assert_pending("journal-stale")
        journal.write_text(json.dumps([self.sid, newer]))
        self.write(other={"agent_session": newer})
        self.assert_pending("journal-neighbor")
        self.write()
        self.record(newer, cwd=str(self.home / "other"))
        self.assert_pending()
        self.record(newer)
        self.assertEqual(self.align().status, "LAUNCH")
        saved = json.loads(self.table.read_text())["member"]
        self.assertEqual(saved["resume_argv"][2], newer)
        self.assertEqual(saved["cmd"], PREFIX + shlex.join(saved["resume_argv"]))
        latest = str(uuid4())
        self.record(latest)
        journal.write_text(json.dumps([newer, latest]))
        self.assertEqual(self.align().status, "LAUNCH")
        saved = json.loads(self.table.read_text())["member"]
        self.assertEqual(saved["resume_argv"][2], latest)
        self.assertEqual(saved["cmd"], PREFIX + shlex.join(saved["resume_argv"]))

    def test_ambiguous_commands_do_not_launch(self):
        for cmd in (PREFIX + shlex.join([self.argv[0], "resume", str(uuid4())]),
                    PREFIX + shlex.join([self.argv[0], "-C", str(self.home / "other")]),
                    PREFIX + shlex.join([*self.argv, "-C", str(self.home / "other")]),
                    PREFIX + shlex.join([*self.argv, "--cd=" + str(self.home / "other")]),
                    PREFIX + shlex.join([*self.argv, "-c", "unknown.setting=false"]),
                    PREFIX + shlex.join([*self.argv, "first message"]),
                    PREFIX + shlex.join(self.argv) + " | cat",
                    PREFIX + "codex --add-dir ~/other", "echo setup; " + shlex.join(self.argv)):
            with self.subTest(cmd=cmd):
                self.row.update(cmd=cmd)
                self.write()
                self.assert_pending()

    def test_failed_launch_removes_inferred_seat_and_argv(self):
        self.tracked_program(self.home)
        for fields in ({}, {"seat": ""}):
            with self.subTest(fields=fields):
                self.row.update(fields)
                self.write()
                decision = self.align()
                self.assertEqual(decision.status, "LAUNCH")
                with patch.object(restore.subprocess, "run", side_effect=OSError) as launch:
                    self.assertEqual(restore._launch(self.table, "member", decision).status, "FAIL")
                launch.assert_called_once()
                self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def private_tmux(self):
        if not (shutil.which("tmux") or Path("/opt/homebrew/bin/tmux").is_file()):
            self.skipTest("需要 tmux")
        self.addCleanup(subprocess.run, restore._tmux("kill-server"), capture_output=True, timeout=10)
        binary = self.home / "codex"
        binary.write_text("#!/bin/sh\nexec /bin/sleep 60\n")
        binary.chmod(0o755)

    def tmux(self, *args):
        return subprocess.check_output(restore._tmux(*args), text=True, timeout=10).strip()

    def test_restore_rejects_multiple_execs_before_starting_a_pane(self):
        self.private_tmux()
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home))
        marker = self.home / "started"
        (self.home / "codex").write_text("#!/bin/sh\ntouch started\nexec /bin/sleep 60\n")
        for command in multiple_exec_commands(self.home):
            with self.subTest(command=command):
                self.row["cmd"] = command
                self.write()
                result = restore.restore_member(self.table, "member", entry="app", home=self.home)
                self.assertEqual((result.status, result.reason), ("PENDING", "no-signal"))
                self.assertEqual(restore.probe("member"), "dead")
                self.assertFalse(marker.exists())
                self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def restore_command(self, command, **changes):
        self.row.update(cmd=command, **changes)
        self.write()
        return restore.restore_member(self.table, "member", entry="app", home=self.home)

    def test_inferred_codex_rejects_earlier_command_before_start(self):
        self.private_tmux()
        self.row.pop("vendor")
        binary = self.home / "codex"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> started\n/bin/sleep 60\n')
        wrong = shlex.join([str(binary), "-C", str(self.home / "other")])
        right = shlex.join([str(binary), "resume", self.sid, "-C", str(self.home)])
        result = self.restore_command("unset SAMPLE; exec " + wrong + "; exec " + right)
        self.assertFalse((self.home / "started").exists())
        self.assertEqual((result.status, result.reason), ("PENDING", "no-signal"))
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
        self.assertEqual(restore.probe("member"), "dead")

    def test_explicit_search_path_never_runs_either_program(self):
        self.private_tmux()
        mock = self.home / "mock"
        mock.mkdir()
        for binary in (mock / "env", self.home / "codex"):
            binary.write_text("#!/bin/sh\nprintf x >> started\n/bin/sleep 60\n")
            binary.chmod(0o755)
        command = shlex.join([self.argv[0], "-C", str(self.home)])
        result = self.restore_command(f"export PATH={mock}:/usr/bin:/bin; exec {command}")
        self.assertFalse((self.home / "started").exists())
        self.assertEqual((result.status, result.reason), ("PENDING", "no-signal"))
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_login_path_cannot_replace_the_restore_launcher(self):
        self.private_tmux()
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home))
        mock = self.home / "mock"
        mock.mkdir()
        (self.home / ".zprofile").write_text('export PATH="$HOME/mock:$PATH"\n')
        for binary in (mock / "env", self.home / "codex"):
            binary.write_text(f"#!/bin/sh\nprintf x >> {binary.name}-count\n/bin/sleep 60\n")
            binary.chmod(0o755)
        command = "unset SAMPLE; exec " + shlex.join([self.argv[0], "-C", str(self.home)])
        self.assertEqual(self.restore_command(command).status, "RESUMED")
        self.assertFalse((self.home / "env-count").exists())
        self.assertEqual((self.home / "codex-count").read_text(), "x")

    def test_wrapper_can_forward_the_verified_arguments(self):
        self.private_tmux()
        original = self.home / "codex"
        other = self.tracked_program(self.home / "other")
        tail = ["resume", self.sid, "-m", "sample"]
        for header in ("/bin/sh", "/bin/bash", "/bin/bash -o posix"):
            with self.subTest(header=header):
                original.write_text("#!" + header + '\nexec ./other/codex "$@"\n')
                if header == "/bin/sh":
                    command = "unset SAMPLE; exec " + shlex.join([str(original), *tail[2:]])
                else:
                    command = shlex.join([str(original), *tail])
                result = self.restore_command(command)
                self.assertEqual((result.status, result.reason), ("RESUMED", "opened"))
                self.assertEqual(restore.probe("member"), "alive")
                self.assertEqual(other.with_suffix(".count").read_text(), "x")
                self.assertEqual(other.with_suffix(".args").read_text().splitlines(), [str(self.home), *tail])
                if header != "/bin/sh":
                    self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")
            other.with_suffix(".count").unlink(missing_ok=True)

    def test_same_program_needs_exact_argument_boundaries_and_session(self):
        self.private_tmux()
        for replacement in ('resume "$2" -m changed', 'other "$2" -m sample',
                            '"resume $2" -m sample', 'resume "$2-extra" -m sample'):
            with self.subTest(replacement=replacement):
                (self.home / "codex").write_text(
                    '#!/bin/sh\nif [ ! -f seen ]; then\n  : > seen\n  exec "$0" '
                    + replacement + '\nfi\n/bin/sleep 60\n')
                result = self.restore_command("exec " + shlex.join([self.argv[0], "-m", "sample"]))
                self.assertEqual((result.status, result.reason), ("FAIL", "verify-failed"))
                self.assertEqual(restore.probe("member"), "dead")
                (self.home / "seen").unlink()

    def test_raw_resume_checks_arguments_after_script_exec(self):
        self.private_tmux()
        self.tmux("new-session", "-d", "-s", "keep", "/bin/sleep", "60")
        program = self.home / "codex"
        command = shlex.join([str(program), "resume", self.sid, "-m", "sample"])
        for header in ("/bin/bash", "/bin/bash -o posix"):
            for replacement in (None, 'resume "$2" -m changed', 'other "$2" -m sample',
                                '"resume $2" -m sample', 'resume "$2-extra" -m sample'):
                with self.subTest(header=header, replacement=replacement):
                    change = "" if not replacement else (
                        'if [ ! -f seen ]; then\n  : > seen\n  exec "$0" ' + replacement + '\nfi\n')
                    program.write_text("#!" + header + "\n" + change + '/bin/sleep 60\n')
                    result = self.restore_command(command)
                    self.assertEqual(restore.probe("keep"), "alive")
                    self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
                    expected = ("FAIL", "verify-failed") if replacement else ("RESUMED", "opened")
                    self.assertEqual((result.status, result.reason), expected)
                    self.assertEqual(restore.probe("member"), "dead" if replacement else "alive")
                if restore.probe("member") == "alive":
                    self.tmux("kill-session", "-t", "=member")
                (self.home / "seen").unlink(missing_ok=True)

    def check_forwarded_resume(self, header):
        self.private_tmux()
        self.login_profile('export PATH="$SEARCH_DIR"\n')
        with patch.dict(os.environ, SEARCH_DIR="/bin"):
            self.tmux("new-session", "-d", "-s", "keep", "/bin/sleep", "120")
        # env sh 这一组只有已有服务器能定位解释器。
        os.environ["SEARCH_DIR"] = str(self.home / "absent")
        other = str(uuid4())
        self.record(other)
        directory = self.home / "alternate"
        directory.mkdir()
        entry = self.home / "codex"
        child = self.home / "runner"
        child.write_text('#!/bin/bash\nif [ "$3" = -C ]; then cd "$4" || exit 1; fi\n'
                         'printf "%s\\n" "$PWD" "$@" >> "$HOME/observed"\n/bin/sleep 60\n')
        child.chmod(0o755)
        model, cwd = ["-m", "sample"], ["-C", str(self.home)]
        same, different = ["resume", self.sid], ["resume", other]
        cases = (
            ("profile", [], ["-p", "resume", self.sid], False, False),
            ("wrong-profile", [], [*different, "-p", "resume", self.sid], False, False),
            ("model", model, [*same, "-m", "changed", "-p", "sample"], False, False),
            ("directory", cwd, [*same, "-C", str(directory), "--add-dir", str(self.home)], False, False),
            ("wrong-child", model, [*different, *model], True, False),
            ("wrong-exec", model, [*different, *model], False, False),
            ("same-child", model, [*same, *model], True, True),
            ("same-exec", model, [*same, *model], False, True),
            ("extras", model, ["-p", "review", *same, "--no-alt-screen", *model], False, True),
        )
        observed = self.home / "observed"
        for label, tail, actual, wait, allowed in cases:
            with self.subTest(case=label):
                call = shlex.join([str(child), *actual])
                entry.write_text("#!" + header + "\n" + (call + "\nexit $?\n" if wait else "exec " + call + "\n"))
                result = self.restore_command(shlex.join([str(entry), *same, *tail]))
                self.assertEqual(restore.probe("keep"), "alive")
                self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
                work = directory if label == "directory" else self.home
                self.assertEqual(observed.read_text().splitlines(), [str(work), *actual])
                expected = ("RESUMED", "opened") if allowed else ("FAIL", "verify-failed")
                self.assertEqual((result.status, result.reason), expected)
                self.assertEqual(restore.probe("member"), "alive" if allowed else "dead")
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")
            observed.unlink(missing_ok=True)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_forwarded_resume_from_bash(self):
        self.check_forwarded_resume("/bin/bash")

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_forwarded_resume_from_bash_posix(self):
        self.check_forwarded_resume("/bin/bash -o posix")

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_forwarded_resume_from_server_env(self):
        self.check_forwarded_resume("/usr/bin/env sh")

    def test_env_end_marker_preserves_bound_and_already_resuming_commands(self):
        self.private_tmux()
        argv = [self.argv[0], "-C", str(self.home)]
        resume = [argv[0], "resume", self.sid, *argv[1:]]
        (self.home / "codex").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > observed\n/bin/sleep 60\n')
        for wrapper in ENV_WRAPPERS:
            self.row.pop("resume_argv", None)
            self.row.update(cmd=wrapper + shlex.join(argv), seat="codex")
            self.write()
            self.assert_pending()
            for bound in (True, False):
                with self.subTest(wrapper=wrapper, bound=bound):
                    self.row.pop("resume_argv", None)
                    fields = dict(resume_argv=resume) if bound else {}
                    result = self.restore_command(wrapper + shlex.join(argv if bound else resume), **fields)
                    self.assertEqual(result.status, "RESUMED")
                    self.assertEqual((self.home / "observed").read_text().splitlines(), resume[1:])
                    self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
                    self.tmux("kill-session", "-t", "=member")
                    (self.home / "observed").unlink()

    def test_inferred_existing_resume_with_global_flags_keeps_original_row(self):
        self.private_tmux()
        self.row.pop("vendor")
        command = shlex.join([self.argv[0], "-C", str(self.home), "resume", self.sid])
        (self.home / "codex").write_text("#!/bin/sh\n/bin/sleep 60\n")
        self.assertEqual(self.restore_command("env -u SAMPLE -- " + command).status, "RESUMED")
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def tracked_program(self, directory, header="#!/bin/sh", check=""):
        directory.mkdir(exist_ok=True)
        program = directory / "codex"
        program.write_text(header + "\n" + check +
                           'printf x >> "$0.count"\nprintf "%s\\n" "$PWD" "$@" > "$0.args"\n/bin/sleep 60\n')
        program.chmod(0o755)
        return program

    def assert_replaced_before_start(self, field):
        self.private_tmux()
        original = self.tracked_program(self.home)
        replacement = self.tracked_program(self.home / "other")
        prefix = "unset SAMPLE; exec "
        self.row.update(cmd=prefix + shlex.join([str(original), "-m", "sample"]))
        self.write()
        align = restore.align

        def change(*args):
            decision = align(*args)
            self.assertEqual(decision.status, "LAUNCH")
            self.row = json.loads(self.table.read_text())["member"]
            if field == "cwd":
                self.row["cwd"] = str(replacement.parent)
            else:
                self.row["resume_argv"][0] = str(replacement)
                self.row["cmd"] = prefix + shlex.join(self.row["resume_argv"])
            self.write()
            self.latest = self.table.read_bytes()
            return decision

        with patch.object(restore, "align", side_effect=change):
            result = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual([p.with_suffix(".count").exists() for p in (original, replacement)], [False, False])
        reason = "cwd-mismatch" if field == "cwd" else "roster-changed"
        self.assertEqual((result.status, result.reason), ("PENDING", reason))
        self.assertEqual(self.table.read_bytes(), self.latest)
        self.assertEqual(restore.probe("member"), "dead")

    def test_restore_verifies_the_locked_target_even_if_roster_changes(self):
        self.private_tmux()
        self.row.update(cmd=shlex.join([self.argv[0], "-C", str(self.home)]), seat="codex")
        self.write()
        decision = self.align()
        replacement = self.tracked_program(self.home / "other")
        self.row.update(resume_argv=[str(replacement), "resume", self.sid])
        self.write()
        result = restore._launch(self.table, "member", decision)
        self.assertEqual((result.status, result.reason), ("PENDING", "roster-changed"))
        self.assertFalse(replacement.with_suffix(".count").exists())
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
        self.assertEqual(restore.probe("member"), "dead")

    def test_restore_rejects_changed_program_before_start(self):
        self.assert_replaced_before_start("program")

    def test_restore_rejects_changed_directory_before_start(self):
        self.assert_replaced_before_start("cwd")

    def test_restore_invalidates_the_entire_approved_row(self):
        self.tracked_program(self.home)
        decision = self.align()
        saved = json.loads(self.table.read_text())["member"]
        for change in (dict(session="other"), dict(agent_session="other"), dict(seat="main"),
                       dict(env_file=str(self.home / "other")), dict(resume_argv=self.resume + ["--help"])):
            with self.subTest(field=next(iter(change))), patch.object(restore.subprocess, "run") as start:
                self.row = dict(saved, **change)
                self.write()
                before = self.table.read_bytes()
                result = restore._launch(self.table, "member", decision)
                reason = "no-signal" if "seat" in change or "agent_session" in change else "roster-changed"
                self.assertEqual((result.status, result.reason), ("PENDING", reason))
                start.assert_not_called()
                self.assertEqual(self.table.read_bytes(), before)

    def assert_started_once(self, program, result, work=None, *, args=None):
        self.assertEqual((result.status, result.reason), ("RESUMED", "opened"))
        # 系统已经能看到解释器进程时，脚本正文可能还没写完标记。
        deadline = time.monotonic() + 2
        while not program.with_suffix(".args").is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(program.with_suffix(".count").read_text(), "x")
        if args is None:
            args = ["resume", self.sid, "-C", str(self.home)]
        self.assertEqual(program.with_suffix(".args").read_text().splitlines(), [str(work or self.home), *args])

    def test_plain_codex_preserves_resume_as_an_option_value(self):
        self.private_tmux()
        program = self.tracked_program(self.home)
        self.tmux("new-session", "-d", "-s", "keep", "/bin/sleep", "120")
        target = ["resume", self.sid]
        for label, tail in (
            ("short", ["-p", "resume", "-m", "sample"]),
            ("long", ["--profile", "resume", "--model", "sample"]),
            ("model", ["-m", "resume", "-p", "review"]),
            ("equals", ["--profile=resume", "-m", "sample"]),
            ("ordinary", ["-p", "review", "-m", "sample"]),
            ("existing", ["-p", "resume", *target, "-m", "sample"]),
        ):
            original = [str(program), *tail]
            self.row.update(cmd=shlex.join(original), seat="codex")
            self.write()
            expected = dict(self.row)
            argv = original if label == "existing" else [str(program), *target, *tail]
            if label != "existing":
                expected.update(cmd=shlex.join(argv), resume_argv=argv)
            options = direct.move.launch_options("codex", original, self.sid)
            for attempt in (1, 2):
                with self.subTest(case=label, attempt=attempt):
                    with patch.object(restore, "_codex_launch", wraps=restore._codex_launch) as approve:
                        result = restore.restore_member(self.table, "member", entry="app", home=self.home)
                    self.assertEqual(restore.probe("member"), "alive")
                    self.assert_started_once(program, result, args=argv[1:])
                    approve.assert_called_once_with(expected, self.sid)
                    self.assertEqual(json.loads(self.table.read_text()), {"member": expected})
                    actual = [str(program), *program.with_suffix(".args").read_text().splitlines()[1:]]
                    self.assertEqual(direct.move.launch_options("codex", actual, self.sid), options)
                if restore.probe("member") == "alive":
                    self.tmux("kill-session", "-t", "=member")
                program.with_suffix(".count").unlink(missing_ok=True)
                program.with_suffix(".args").unlink(missing_ok=True)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_restore_bare_program_only_in_login_path(self):
        self.private_tmux()
        program = self.tracked_program(self.home / "login")
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home), PATH="/usr/bin:/bin")
        (self.home / ".zprofile").write_text('export PATH="$HOME/login:/usr/bin:/bin"\n')
        self.assertIsNone(shutil.which("codex"))
        result = self.restore_command("unset SAMPLE; exec codex -C " + shlex.quote(str(self.home)))
        self.assert_started_once(program, result)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_login_search_rechecks_the_env_file_target_when_path_changes(self):
        self.private_tmux()
        original = self.tracked_program(self.home / "login")
        other = self.tracked_program(self.home / "other")
        env_file = self.home / "settings"
        env_file.write_text(f"PROGRAM_DIR={original.parent}\n")
        env_file.chmod(0o600)
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home))
        (self.home / ".zprofile").write_text(
            'if [[ -e "$HOME/seen" ]]; then PROGRAM_DIR="$HOME/other"; fi\n'
            ': > "$HOME/seen"\nexport PATH="$PROGRAM_DIR:/usr/bin:/bin"\n')
        command = "env -u SAMPLE -- " + shlex.join(["codex", "resume", self.sid, "-C", str(self.home)])
        result = self.restore_command(command, env_file=str(env_file))
        self.assert_program_changed(result, original, other)
        (self.home / "seen").unlink()
        (self.home / ".zprofile").write_text('export PATH="$PROGRAM_DIR:/usr/bin:/bin"\n')
        self.assert_started_once(original, self.restore_command(command, env_file=str(env_file)))

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_verified_absolute_binding_wins_over_login_path(self):
        self.private_tmux()
        original = self.tracked_program(self.home)
        other = self.tracked_program(self.home / "other")
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home))
        (self.home / ".zprofile").write_text('export PATH="$HOME/other:/usr/bin:/bin"\n')
        cmd = "unset SAMPLE; exec codex -C " + shlex.quote(str(self.home))
        result = self.restore_command(cmd, resume_argv=[str(original), "resume", self.sid, "-C", str(self.home)])
        self.assert_started_once(original, result)
        self.assertFalse(other.with_suffix(".count").exists())

    def test_unknown_program_is_pending_before_launch(self):
        self.private_tmux()
        os.environ["PATH"] = "/usr/bin:/bin"
        result = self.restore_command("unset SAMPLE; exec codex -C " + shlex.quote(str(self.home)))
        self.assertEqual(result.status, "PENDING")
        self.assertEqual(restore.probe("member"), "dead")
        self.assertFalse((self.home / ".audit/kill.log").exists())
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def test_restore_script_with_interpreter_option(self):
        self.private_tmux()
        program = self.tracked_program(self.home, "#!/bin/sh -e")
        result = self.restore_command("unset SAMPLE; exec " + shlex.join([str(program), "-C", str(self.home)]))
        self.assert_started_once(program, result)

    def counted_programs(self):
        self.private_tmux()
        programs = [self.home / name / "codex" for name in ("first", "other")]
        for program in programs:
            program.parent.mkdir()
            # 用独立的固定标记，不能通过可能已被换向的 $0 写计数。
            stem = shlex.quote(str(program))
            program.write_text(f'#!/bin/sh\nprintf x >> {stem}.count\n'
                               f'printf "%s\\n" "$PWD" "$@" > {stem}.args\n/bin/sleep 60\n')
            program.chmod(0o755)
        return programs

    def start_with(self, program):
        return self.restore_command("unset SAMPLE; exec " + shlex.join([str(program), "-C", str(self.home)]))

    def start_raw(self, program):
        return self.restore_command(shlex.join([str(program), "resume", self.sid, "-C", str(self.home)]))

    def assert_program_changed(self, result, *programs):
        for program in programs:
            self.assertFalse(program.with_suffix(".count").exists())
        self.assertEqual((result.status, result.reason), ("PENDING", "program-unverified"))
        self.assertEqual(restore.probe("member"), "dead")
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def login_profile(self, body):
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home), PATH="/usr/bin:/bin")
        (self.home / ".zprofile").write_text(body)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_login_cannot_retarget_approved_codex_link(self):
        first, other = self.counted_programs()
        link = self.home / "codex"
        link.unlink()
        link.symlink_to(first)
        self.login_profile('if [[ -f "$HOME/seen" ]]; then /bin/ln -sfn "$HOME/other/codex" "$HOME/codex"; fi\n'
                           ': > "$HOME/seen"\nexport PATH="$HOME:/usr/bin:/bin"\n')
        result = self.start_with("codex")
        self.assertTrue(link.samefile(other))
        self.assert_program_changed(result, first, other)

    def test_absolute_link_to_differently_named_script_cannot_be_redirected(self):
        first, other = self.counted_programs()
        actual = first.rename(first.with_name("cli"))
        first.symlink_to(actual)
        approve = restore._codex_launch

        def change_link(*args):
            plan = approve(*args)
            first.unlink()
            first.symlink_to(other)
            return plan

        with patch.object(restore, "_codex_launch", side_effect=change_link):
            result = self.start_with(first)
        self.assert_program_changed(result, first, other)

    def test_regular_file_replaced_after_approval_never_executes(self):
        first, other = self.counted_programs()
        approve = restore._codex_launch

        def replace(*args):
            plan = approve(*args)
            other.replace(first)
            return plan

        with patch.object(restore, "_codex_launch", side_effect=replace):
            result = self.start_with(first)
        self.assert_program_changed(result, first, other)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_login_replaces_regular_file_before_exec(self):
        first, other = self.counted_programs()
        self.login_profile('/bin/mv -f "$HOME/other/codex" "$HOME/first/codex"\n')
        result = self.start_with(first)
        self.assertFalse(other.exists())
        self.assert_program_changed(result, first, other)

    def test_replacing_entry_after_start_does_not_change_the_running_arguments(self):
        first, other = self.counted_programs()
        verify = restore._opened

        def replace(*args):
            other.replace(first)
            return verify(*args)

        with patch.object(restore, "_opened", side_effect=replace):
            result = self.start_with(first)
        self.assert_started_once(first, result)
        self.assertFalse(other.with_suffix(".count").exists())
        self.assertEqual(restore.probe("member"), "alive")

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_env_interpreter_change_in_pane_stops_before_execution(self):
        self.private_tmux()
        program = self.tracked_program(self.home, "#!/usr/bin/env sh")
        other = self.home / "sh"
        other.write_text('#!/bin/sh\nprintf x >> "$HOME/wrong"\n/bin/sleep 60\n')
        other.chmod(0o755)
        self.login_profile('export PATH=/usr/bin:/bin\n'
                           'if [[ -f "$HOME/seen" ]]; then export PATH="$HOME:$PATH"; fi\n: > "$HOME/seen"\n')
        result = self.start_with(program)
        self.assertFalse((self.home / "wrong").exists())
        self.assert_program_changed(result, program)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_overwrite_while_resolving_env_interpreter_stops_before_launch(self):
        self.private_tmux()
        program = self.home / "codex"
        other = self.home / "mock/codex"
        other.parent.mkdir()
        for path, label in ((program, "one"), (other, "two")):
            path.write_text('#!/usr/bin/env sh\n' + f'printf x >> {label}.count\n'
                            'printf "%s\\n" "$@" > observed\n/bin/sleep 60\n')
            path.chmod(0o755)
        old = program.stat()
        self.login_profile('if [[ -f "$HOME/seen" ]]; then /bin/cat "$HOME/mock/codex" > "$HOME/codex"; fi\n'
                           'printf x >> "$HOME/seen"\nexport PATH="$HOME:/usr/bin:/bin"\n')
        result = self.start_with("codex")
        new = program.stat()
        self.assertEqual((old.st_dev, old.st_ino, old.st_size), (new.st_dev, new.st_ino, new.st_size))
        self.assertNotEqual(old.st_ctime_ns, new.st_ctime_ns)
        self.assertEqual(program.read_bytes(), other.read_bytes())
        self.assert_program_changed(result, self.home / "one", self.home / "two")
        self.assertEqual((self.home / "seen").read_text(), "xx")
        self.assertFalse((self.home / ".audit/kill.log").exists())

    def test_kernel_preserves_end_of_interpreter_options(self):
        self.private_tmux()
        for i, header in enumerate(("#!/bin/sh --", "#!/usr/bin/env -S sh --", "#!/usr/bin/env -S /bin/sh -e --")):
            with self.subTest(header=header):
                check = 'case "$-" in *e*) ;; *) exit 1;; esac\n' if "-e" in header else ""
                program = self.tracked_program(self.home / str(i), header, check)
                self.assert_started_once(program, self.start_raw(program))
                self.tmux("kill-session", "-t", "=member")

    def test_kernel_preserves_script_link_and_neighbor_config(self):
        self.private_tmux()
        link = self.home / "codex"
        (self.home / "active").touch()
        for name, prefixed in (("cli", False), ("codex", False), ("cli", True)):
            with self.subTest(name=name, prefixed=prefixed):
                actual = self.tracked_program(self.home / "mock", check=(
                    'printf "%s" "$0" > entry\n[ -f "${0%/*}/active" ] || exit 2\n'))
                if name != actual.name:
                    actual = actual.rename(actual.with_name(name))
                link.unlink()
                link.symlink_to(actual)
                result = self.start_with(link) if prefixed else self.start_raw(link)
                self.assertEqual((self.home / "entry").read_text(), str(link))
                self.assert_started_once(link, result)
                self.tmux("kill-session", "-t", "=member")
                link.with_suffix(".count").unlink()

    def test_kernel_preserves_sh_alias_and_posix_mode(self):
        self.private_tmux()
        alias = self.home / "mock/sh"
        alias.parent.mkdir()
        alias.symlink_to("/bin/bash")
        program = self.tracked_program(self.home, "#!" + str(alias),
                                       'shopt -qo posix || exit 3\nprintf x > posix\n')
        self.assert_started_once(program, self.start_raw(program))
        self.assertEqual((self.home / "posix").read_text(), "x")

    def test_env_absolute_interpreter_and_split_options(self):
        self.private_tmux()
        for number, command in enumerate(("/bin/sh", "-S /bin/sh -e", "-S sh -e")):
            with self.subTest(command=command):
                check = 'case "$-" in *e*) ;; *) exit 1;; esac\n' if "-e" in command else ""
                program = self.tracked_program(self.home / str(number), "#!/usr/bin/env " + command, check)
                self.assert_started_once(program, self.start_with(program))
                self.tmux("kill-session", "-t", "=member")

    def test_unverified_env_commands_are_pending_before_launch(self):
        run = subprocess.run

        def lookup_only(argv, **kwargs):
            self.assertEqual(Path(argv[1]).name, "launch_env.py")
            return run(argv, **kwargs)

        for command in ("-S ./sh -e", "-S /bin/sh -c 'echo sample'", "-S /bin/sh -ec",
                        "-S /bin/sh -s", "-S /bin/sh $OPTION", "/usr/bin/env"):
            with self.subTest(command=command), patch.object(restore.subprocess, "run", side_effect=lookup_only) as start:
                program = self.tracked_program(self.home, "#!/usr/bin/env " + command)
                self.row.update(cmd="unset SAMPLE; exec " + shlex.quote(str(program)))
                self.write()
                result = restore._launch(self.table, "member", self.align())
                self.assertEqual(start.call_count, int(command.startswith("-S ./")))
                self.assertEqual((result.status, result.reason), ("PENDING", "program-unverified"))
                self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def test_env_script_interpreter_requires_a_live_session(self):
        self.private_tmux()
        nested = self.home / "interpreter"
        nested.write_text("#!/usr/bin/env sh\nexit 1\n")
        nested.chmod(0o755)
        program = self.tracked_program(self.home, "#!/usr/bin/env " + str(nested))
        result = self.start_with(program)
        self.assertEqual((result.status, result.reason), ("FAIL", "launch-failed"))
        self.assertFalse(program.with_suffix(".count").exists())
        self.assertEqual(restore.probe("member"), "dead")
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
        nested.write_text('#!/usr/bin/env sh\nexec /bin/sh "$@"\n')
        self.assert_started_once(program, self.start_with(program))

    def test_lookup_refuses_two_results_even_when_both_exist(self):
        paths = [self.tracked_program(self.home / name) for name in ("one", "two")]

        def lookup(*args, pass_fds, **kwargs):
            os.write(pass_fds[0], "".join(f"{p.parent}\n\0.\0" for p in paths).encode())

        with patch.object(restore.subprocess, "run", side_effect=lookup), self.assertRaises(ValueError):
            restore._program_path("codex", self.row)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_recheck_tolerates_equivalent_search_directory_spellings(self):
        self.tracked_program(self.home)
        self.login_profile('export PATH="$HOME:/usr/bin:/bin"\n')
        approved = {"program": restore._program_path("codex", self.row)}
        for suffix in ("/.", "//"):
            with self.subTest(suffix=suffix):
                self.assertTrue(restore.codex_files_match(approved, {"PATH": str(self.home) + suffix}))

    def check_server_search(self, same):
        self.private_tmux()
        (self.home / "mock").mkdir()
        first = self.tracked_program(self.home / "bin")
        other = self.tracked_program(self.home / "mock")
        (first.parent / "sh").symlink_to("/bin/bash")
        substitute = other.parent / "sh"
        substitute.write_text('#!/bin/sh\nprintf x >> "$HOME/wrong"\n/bin/sleep 60\n')
        substitute.chmod(0o755)
        commands = ("sh", "-- sh", '-S "sh" -e', "-S sh -e # note")
        programs = [self.tracked_program(self.home / str(i), "#!/usr/bin/env " + cmd)
                    for i, cmd in enumerate(commands)]
        self.login_profile('export PATH="$SEARCH_DIR:/usr/bin:/bin"\n')
        server = self.home / "mock/../bin" if same else other.parent
        with patch.dict(os.environ, SEARCH_DIR=str(server)):
            self.tmux("new-session", "-d", "-s", "keep", "/bin/sleep", "60")
        os.environ["SEARCH_DIR"] = str(first.parent)
        for entry, expected in [("codex", first)] + [(p, p) for p in programs]:
            with self.subTest(entry=entry):
                result = self.start_raw(entry)
                self.assertEqual(restore.probe("keep"), "alive")
                self.assertFalse((self.home / "wrong").exists())
                self.assertFalse(other.with_suffix(".count").exists())
                if same:
                    self.assert_started_once(expected, result)
                else:
                    self.assert_program_changed(result, expected)
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")
            (self.home / "wrong").unlink(missing_ok=True)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_same_search_target_in_existing_server(self):
        self.check_server_search(True)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_different_search_target_in_existing_server(self):
        self.check_server_search(False)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_relative_entries_follow_login_cd_without_path_search(self):
        self.private_tmux()
        (self.home / "codex").unlink()
        mock = self.home / "mock"
        program = self.tracked_program(mock, check='printf "%s" "$0" > entry\n')
        (mock / "sh").symlink_to("/bin/bash")
        using_env = self.tracked_program(self.home / "absolute", "#!/usr/bin/env ./sh")
        self.login_profile('cd "$HOME/mock"\n')
        for entry, prefixed in (("./codex", False), ("../mock/codex", False), ("./codex", True), (using_env, False)):
            with self.subTest(entry=entry, prefixed=prefixed):
                result = self.start_with(entry) if prefixed else self.start_raw(entry)
                self.assert_started_once(using_env if entry == using_env else program, result, work=mock)
                if entry != using_env:
                    self.assertEqual((mock / "entry").read_text(), entry)
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")
            program.with_suffix(".count").unlink(missing_ok=True)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_relative_entry_rechecked_in_the_pane_working_directory(self):
        first, other = self.counted_programs()
        self.login_profile('cd "$START_DIR"\n')
        with patch.dict(os.environ, START_DIR=str(other.parent)):
            self.tmux("new-session", "-d", "-s", "keep", "/bin/sleep", "60")
        os.environ["START_DIR"] = str(first.parent)
        self.assert_program_changed(self.start_raw("./codex"), first, other)
        self.assertEqual(restore.probe("keep"), "alive")

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_only_server_can_resolve_env_interpreter(self):
        self.private_tmux()
        program = self.tracked_program(self.home, "#!/usr/bin/env sh")
        self.login_profile('export PATH="$SEARCH_DIR"\n')
        with patch.dict(os.environ, SEARCH_DIR="/bin"):
            self.tmux("new-session", "-d", "-s", "keep", "/bin/sleep", "60")
        os.environ["SEARCH_DIR"] = str(self.home / "absent")
        with patch.object(restore, "_codex_opened", wraps=restore._codex_opened) as verify:
            self.assert_started_once(program, self.start_raw(program))
            verify.assert_called_once()
        self.assertEqual(restore.probe("keep"), "alive")

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_relative_search_uses_the_login_working_directory(self):
        self.private_tmux()
        mock = self.home / "mock"
        mock.mkdir()
        (mock / "sh").symlink_to("/bin/bash")
        for directory, bare in ((".", True), ("mock", True), ("mock", False)):
            with self.subTest(directory=directory, bare=bare):
                self.login_profile(f'export PATH="{directory}:/usr/bin:/bin"\n')
                program = self.tracked_program(self.home / directory if bare else self.home,
                                               "#!/bin/sh" if bare else "#!/usr/bin/env sh")
                result = self.start_raw("codex" if bare else program)
                self.assert_started_once(program, result)
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")
            program.with_suffix(".count").unlink(missing_ok=True)
        self.login_profile('cd "$HOME/mock"\nexport PATH=.:/usr/bin:/bin\n')
        entry = restore._program_path("codex", self.row)["entry"]
        self.assertTrue(Path(entry).is_absolute())
        self.assertTrue(Path(entry).samefile(mock / "codex"))

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_env_uses_default_search_only_when_path_is_unset(self):
        self.private_tmux()
        (self.home / "sh").symlink_to("/bin/bash")
        for i, setup in enumerate(("unset PATH", "export PATH=''")):
            with self.subTest(setup=setup):
                self.login_profile(setup + "\n")
                program = self.tracked_program(self.home / str(i), "#!/usr/bin/env sh")
                expected = self.home / "sh" if i else "/bin/sh"
                entry = restore._program_path("sh", self.row)["entry"]
                self.assertTrue(Path(entry).samefile(expected))
                self.assert_started_once(program, self.start_raw(program))
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")

    def check_script_headers(self, headers):
        self.private_tmux()
        for i, (header, check) in enumerate(headers):
            with self.subTest(header=header):
                program = self.tracked_program(self.home / str(i), "#!" + header, check)
                with patch.object(restore, "_codex_opened", wraps=restore._codex_opened) as verify:
                    result = self.start_raw(program)
                verify.assert_called_once()
                self.assert_started_once(program, result)
                self.assertEqual(restore.probe("member"), "alive")
            if restore.probe("member") == "alive":
                self.tmux("kill-session", "-t", "=member")

    def test_fixed_env_spellings_and_bash_option_value(self):
        errexit = 'case "$-" in *e*) ;; *) exit 1;; esac\n'
        self.check_script_headers((("/usr/bin/env -- sh", ""),
                                   ('/usr/bin/env -S "/bin/sh" -e', errexit),
                                   ("/usr/bin/env -S sh -e # note", errexit),
                                   ("/bin/bash -o posix", "shopt -qo posix || exit 3\n")))

    @unittest.skipUnless(Path("/BIN/SH").is_file() and Path("/bin/SH").is_file(), "需要系统壳的大小写别名")
    def test_system_sh_alternate_case(self):
        self.check_script_headers([(alias + " -e", 'case "$-" in *e*) ;; *) exit 1;; esac\n')
                                   for alias in ("/BIN/SH", "/bin/SH", "/bin/sh")])

    def test_fallback_keeps_file_checks_and_requires_the_exact_session(self):
        first = self.tracked_program(self.home, "#!/bin/bash -o posix")
        row = dict(self.row, resume_argv=[str(first), "resume", self.sid])
        _, target = restore._codex_launch(row, self.sid)
        self.assertEqual(target[1], (self.sid, [("resume", self.sid)]))
        with patch.object(restore, "_commands", return_value=[123]), \
                patch.object(direct.move, "process_command", return_value=(None, ["codex", "resume", self.sid + "x"])):
            self.assertFalse(restore._opened(row, "member", self.sid, target))
        first.write_text("#!/bin/bash -o posix\nexit 1\n")
        self.assertFalse(restore.codex_files_match(target[0]))
        self.assertFalse(restore.codex_files_match(target[0], os.environ))

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_login_output_is_not_a_lookup_result(self):
        first, other = self.counted_programs()
        self.login_profile('print -r -- "登录就绪"\nexport PATH="$HOME/first:/usr/bin:/bin"\n'
                           'print -r -- "$HOME/other/codex"\n')
        result = self.start_with("codex")
        self.assertFalse(other.with_suffix(".count").exists())
        self.assert_started_once(first, result)

    def test_script_verifies_resume_and_ordered_tail_across_interpreters(self):
        program = self.tracked_program(self.home, "#!/bin/sh -e")
        row = dict(self.row, seat="codex", resume_argv=[str(program), "resume", self.sid, "-m", "sample"])
        _, proof = restore._codex_launch(row, self.sid)
        with patch.object(restore, "_codex_opened", return_value=False), \
                patch.object(restore, "_commands", return_value=["codex resume " + self.sid]) as commands:
            self.assertFalse(restore._opened(row, "member", self.sid, proof))
            commands.assert_not_called()
        prefix = ["/bin/sh", "-e", str(program)]
        tail = row["resume_argv"][1:]
        with patch.object(restore, "_commands", return_value=[123]), \
                patch.object(direct.move, "process_command") as inspect:
            inspect.return_value = (Path("/bin/sh"), prefix + tail)
            self.assertTrue(restore._codex_opened("member", proof))
            for valid in (["/bin/sh", *prefix[2:], *tail], ["/bin/sh", "-x", *prefix[2:], *tail],
                          ["/bin/sh", "-e", "other", *prefix[2:], *tail], ["/bin/bash", *prefix[1:], *tail],
                          ["cli", *tail[:2], "--extra", *tail[2:], "extra"]):
                inspect.return_value = (Path("/bin/sh"), valid)
                self.assertTrue(restore._codex_opened("member", proof))
            for wrong in ([*prefix, "other", *tail[1:]], [*prefix, "resume", "other", *tail[2:]],
                          [*prefix, *tail[:2], "-m sample"], [*prefix, *tail[:-1]],
                          [*prefix, *tail[:2], "sample", "-m"], [*prefix, "resume", "extra", *tail[1:]]):
                inspect.return_value = (Path("/bin/sh"), wrong)
                self.assertFalse(restore._codex_opened("member", proof))
            inspect.return_value = (Path("/bin/sleep"), prefix + tail)
            self.assertTrue(restore._codex_opened("member", proof))

    def test_approval_requires_a_real_resume_command(self):
        program = self.tracked_program(self.home)
        value = ["-p", "resume", self.sid]
        for args in (value, ["resume", str(uuid4()), *value], ["--profile=resume", self.sid]):
            with self.assertRaises(ValueError):
                restore._codex_launch(dict(self.row, resume_argv=[str(program), *args]), self.sid)
        argv = [str(program), "-p", "resume", "resume", self.sid]
        _, proof = restore._codex_launch(dict(self.row, cmd=shlex.join(argv)), self.sid)
        self.assertEqual(proof[1][0], self.sid)

    def test_added_options_must_preserve_approved_values_and_order(self):
        program = self.tracked_program(self.home)
        pair = ["resume", self.sid]
        tail = ["-m", "sample", "-c", "features.memories=false", "-c", "features.fast_mode=true"]
        row = dict(self.row, resume_argv=[str(program), *pair, *tail])
        _, proof = restore._codex_launch(row, self.sid)
        with patch.object(restore, "_commands", return_value=[123]), \
                patch.object(direct.move, "process_command") as inspect:
            for before, after, valid in (
                (["-p", "review"], ["--model=sample", "--no-alt-screen", *tail[2:]], True),
                ([], [*tail[:4], "-c", "service_tier=default", *tail[4:]], True),
                ([], [*tail, "--model=changed"], False),
                (["--model=changed"], tail, False),
                ([], [*tail, "--config=features.memories=true"], False),
                ([], [*tail[2:], *tail[:2]], False),
                ([], [*tail, "resume", str(uuid4())], False),
            ):
                inspect.return_value = (None, ["cli", *before, *pair, *after])
                self.assertEqual(restore._codex_opened("member", proof), valid)

    def test_ordered_tail_requires_repeated_options_in_one_process(self):
        program = self.tracked_program(self.home)
        pair = ["resume", self.sid]
        options = ["-c", "a=1", "-c", "b=2"]
        row = dict(self.row, resume_argv=[str(program), *pair, *options])
        _, proof = restore._codex_launch(row, self.sid)
        args = {1: ["cli", *pair, "-c", "a=1", "b=2"], 2: ["cli", *options]}
        with patch.object(restore, "_commands", return_value=[1, 2]), \
                patch.object(direct.move, "process_command", side_effect=lambda pid: (None, args[pid])):
            self.assertFalse(restore._codex_opened("member", proof))
            args[2] = ["cli", *pair, *options[:2], "--extra", *options[2:]]
            self.assertTrue(restore._codex_opened("member", proof))

    def test_only_explicit_downstream_resume_can_veto_a_waiting_wrapper(self):
        program = self.tracked_program(self.home)
        argv = [str(program), "resume", self.sid, "-m", "sample"]
        _, proof = restore._codex_launch(dict(self.row, resume_argv=argv), self.sid)
        other = str(uuid4())
        args = {1: argv, 2: ["sleep", "60"], 3: ["helper", "-p", "resume", other]}

        def tree(key, *, parents):
            parents.update({2: 1, 3: 2})
            return [1, 2, 3]

        with patch.object(restore, "_commands", side_effect=tree), \
                patch.object(direct.move, "process_command", side_effect=lambda pid: (None, args[pid])):
            self.assertTrue(restore._codex_opened("member", proof))
            args[3] = ["runner", "resume", other, "-m", "sample"]
            self.assertFalse(restore._codex_opened("member", proof))
            args[3] = ["runner", "resume", self.sid, "-m", "changed"]
            self.assertFalse(restore._codex_opened("member", proof))
            args[3] = ["runner", "resume", self.sid, "-m"]
            self.assertFalse(restore._codex_opened("member", proof))
            args[3] = ["runner", *argv[1:]]
            self.assertTrue(restore._codex_opened("member", proof))

    def test_bare_codex_pins_entry_before_launch_and_allows_forwarding(self):
        target = self.home / "codex"
        target.write_text("#!/bin/sh\n")
        target.chmod(0o755)
        row = dict(resume_argv=["codex", "resume", self.sid])
        with patch.dict(os.environ, SHELL="/bin/zsh", ZDOTDIR=str(self.home)):
            (self.home / ".zprofile").write_text('export PATH="$HOME:/usr/bin:/bin"\n')
            pinned, proof = restore._codex_launch(row, self.sid)
        self.assertEqual(pinned["resume_argv"][0], str(target))
        with patch.object(restore, "_commands", return_value=[123]), \
                patch.object(direct.move, "process_command") as inspect:
            for path in (target, self.home / "other" / "codex"):
                inspect.return_value = (Path("/bin/sh"), ["/bin/sh", str(path), "resume", self.sid])
                self.assertTrue(restore._codex_opened("member", proof))

    def test_immediate_exit_reverts_an_explicit_empty_seat(self):
        self.private_tmux()
        self.row.update(seat="")
        self.write()
        (self.home / "codex").write_text("#!/bin/sh\nexit 1\n")
        decision = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual((decision.status, decision.reason), ("FAIL", "launch-failed"))
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})
        self.assertEqual(restore.probe("member"), "dead")

    def test_unverified_new_session_is_audited_stopped_and_retryable(self):
        self.private_tmux()
        self.tmux("new-session", "-d", "-s", "neighbor", "/bin/sleep", "60")
        before = self.table.read_bytes()
        result = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual((result.status, result.reason), ("FAIL", "verify-failed"))
        self.assertEqual(restore.probe("member"), "dead")
        self.assertEqual(restore.probe("neighbor"), "alive")
        self.assertEqual(json.loads(self.table.read_bytes()), json.loads(before))
        rows = [json.loads(line) for line in (self.home / ".audit/kill.log").read_text().splitlines()]
        self.assertEqual([r["member"] for r in rows if r["action"] == "kill-session"], ["member"])
        (self.home / "codex").write_text("#!/bin/sh\nsleep 60\n")
        retry = restore.restore_member(self.table, "member", entry="cli", home=self.home)
        self.assertEqual(retry.status, "RESUMED")

    def test_restore_does_not_stop_an_existing_session_or_a_concurrent_start(self):
        self.private_tmux()
        self.tmux("new-session", "-d", "-s", "member", "/bin/sleep", "60")
        pane = ("display-message", "-p", "-t", "=member:", "#{pane_pid}")
        original = self.tmux(*pane)
        self.assertEqual(restore.restore_member(self.table, "member", entry="app", home=self.home).status, "ALIVE")
        with patch.object(restore, "probe", return_value="dead"):
            result = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual(result.status, "ALIVE")
        self.assertEqual(self.tmux(*pane), original)

    def test_replaced_pane_survives_failed_verification(self):
        self.private_tmux()
        pane = ("display-message", "-p", "-t", "=member:", "#{pane_pid}")
        replacement = []

        def replace(*_):
            self.tmux("respawn-pane", "-k", "-t", "=member:", "/bin/sleep", "60")
            replacement.append(self.tmux(*pane))
            return False

        with patch.object(restore, "_opened", side_effect=replace):
            result = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual(result.reason, "verify-failed")
        self.assertEqual(self.tmux(*pane), replacement[0])
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    def test_process_replaced_after_audit_survives_the_stop_guard(self):
        self.private_tmux()
        audit = restore.record_tmux_stop
        replacement = []
        pane = ("display-message", "-p", "-t", "=member:", "#{pane_pid}")

        def audit_then_replace(*args, **kwargs):
            audit(*args, **kwargs)
            self.tmux("respawn-pane", "-k", "-t", "=member:", "/bin/sleep", "60")
            replacement.append(self.tmux(*pane))

        with patch.object(restore, "record_tmux_stop", side_effect=audit_then_replace):
            result = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual(result.reason, "verify-failed")
        self.assertEqual(len(replacement), 1)
        self.assertEqual(self.tmux(*pane), replacement[0])

    def test_failed_stop_audit_keeps_pane_and_reverts_registration(self):
        self.private_tmux()
        with patch.object(restore, "record_tmux_stop", side_effect=OSError):
            result = restore.restore_member(self.table, "member", entry="app", home=self.home)
        self.assertEqual(result.reason, "verify-failed")
        self.assertIn("未能确认", result.detail)
        self.assertEqual(restore.probe("member"), "alive")
        self.assertEqual(json.loads(self.table.read_text()), {"member": self.row})

    @unittest.skipUnless(shutil.which("tmux") or Path("/opt/homebrew/bin/tmux").is_file(), "requires tmux")
    def test_private_tmux_runs_prefix_and_wrapper_on_first_and_second_start(self):
        self.assert_both_starts(PREFIX)

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "需要 zsh")
    def test_login_shell_clears_reintroduced_names_and_keeps_literal_exports(self):
        self.private_tmux()
        os.environ.update(SHELL="/bin/zsh", ZDOTDIR=str(self.home))
        (self.home / ".zprofile").write_text(
            "export CLAUDEPROBE=sample ITERM_SESSION_ID=sample TERM_SESSION_ID=sample\n"
            "export SAMPLE_DROP=sample SAMPLE_EXTRA=sample\nprintf x >> \"$HOME/login-seen\"\n")
        prefix = PREFIX.replace("SAMPLE_COLOR=1", 'SAMPLE_COLOR=1 NOTE="a; exec not-real"')
        self.argv[-1] = "model_reasoning_effort='xhigh'"
        self.resume[-1] = self.argv[-1]
        self.row["cmd"] = prefix + shlex.join(self.argv[:-1]) + f' "{self.argv[-1]}"'
        self.write()
        self.assert_both_starts(prefix, note="a; exec not-real")
        self.assertEqual((self.home / "login-seen").read_text(), "xx")

    def assert_both_starts(self, prefix, note=""):
        binary = self.home / "codex"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "${SAMPLE_DROP-unset}" "$COLORTERM" '
                          '"${SAMPLE_EXTRA-unset}" "${CLAUDEPROBE-unset}" "${ITERM_SESSION_ID-unset}" '
                          '"${TERM_SESSION_ID-unset}" "$SAMPLE_COLOR" "$NOTE" '
                          '"$FLEET_MEMBER_KEY" "$@" > observed\nsleep 60\n')
        binary.chmod(0o755)
        script = ["/bin/bash", str(SCRIPTS / "tmux/fleet-tmux.sh")]
        for action in (["restore", "member"], ["resume-all"]):
            with self.subTest(action=action):
                try:
                    result = subprocess.run([*script, *action], text=True, capture_output=True, timeout=40)
                    self.assertIn("RESUMED member", result.stdout, result.stderr)
                    observed = self.home / "observed"
                    self.assertEqual(observed.read_text().splitlines(),
                                     ["unset", "fixture", *(["unset"] * 4), "1", note, "member", *self.resume[1:]])
                    saved = json.loads(self.table.read_text())["member"]
                    self.assertEqual(saved["cmd"], prefix + shlex.join(self.resume))
                    self.assertEqual(saved["resume_argv"], self.resume)
                    observed.unlink()
                finally:
                    subprocess.run([*script, "stop", "--all"], capture_output=True, timeout=10)
