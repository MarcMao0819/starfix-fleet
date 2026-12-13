"""Lean launcher switch for claude seats. Exec is stubbed except the MCP merge, which uses a fake claude."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from tmux.launch_env import clean_environment
from tmux.member_launch import main
from tmux.session_binding import hook_settings


class LeanLaunchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.fleet = self.home / "fleet"
        self.fleet.mkdir()
        self.table = self.fleet / "fleet-table.json"
        self.sid = "sid-a"
        self.key = "member"
        self.base = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "FLEET_HOME": str(self.fleet),
            "FLEET_TABLE": str(self.table),
            "FLEET_MEMBER_KEY": self.key,
            "TMUX_PANE": "%1",
            "TMPDIR": str(self.home),
        }
        self.write_roster("crew")
        self.trusted = self.make_trusted()
        self.launcher = self.make_launcher()
        self.log = self.fleet / "claude-lean.log"

    def trusted_parent(self):
        try:
            out = subprocess.check_output(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            import pwd
            out = pwd.getpwuid(os.getuid()).pw_dir
        return Path(out)

    def make_trusted(self):
        path = Path(tempfile.mkdtemp(prefix="ll-lean-", dir=self.trusted_parent()))
        os.chmod(path, 0o700)
        self.addCleanup(shutil.rmtree, str(path), True)
        return Path(os.path.realpath(path))

    def write_roster(self, role):
        self.table.write_text(json.dumps({self.key: {"name": "n", "role": role}}), encoding="utf-8")
        os.chmod(self.table, 0o600)

    def make_launcher(self, mode=0o755):
        path = self.trusted / "claude-lean"
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(path, mode)
        return Path(os.path.realpath(path))

    def write_token(self):
        path = self.home / ".claude-pro-token"
        path.write_text("fixture-token\n", encoding="utf-8")
        os.chmod(path, 0o600)

    def write_config(self, payload, mode=0o600):
        path = self.fleet / "claude-lean.json"
        if path.is_symlink() or path.exists():
            path.unlink()
        path.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(path, mode)
        return path

    def launch(self, argv=None, seat="main", fresh=False, iterm=False, environ=None, restore_role=None):
        if argv is None:
            argv = ["claude", "--resume", self.sid, "--model", "model-a", "--strict-mcp-config"]
        merged = dict(self.base if environ is None else environ)
        with patch.dict(os.environ, merged, clear=True), patch("os.execvpe") as exe:
            main(seat, list(argv), fresh=fresh, iterm=iterm, restore_role=restore_role)
        self.assertEqual(exe.call_count, 1)
        return exe.call_args.args

    def assert_log(self, reason):
        line = self.log.read_text(encoding="utf-8")
        self.assertEqual(line.count("\n"), 1)
        self.assertIn(f" {self.key} fallback {reason}\n", line)
        self.assertNotIn("fixture-token", line)
        self.assertNotIn("CLAUDE_CODE", line)

    def test_unconfigured_exec_matches_plain_claude(self):
        argv = ["claude", "--resume", self.sid, "--model", "model-a", "--strict-mcp-config"]
        with patch.dict(os.environ, self.base, clear=True):
            expected_env = clean_environment()
            expected_env["FLEET_CLAUDE_RESUMED_FROM"] = self.sid
            expected_argv = [*argv, "--settings", hook_settings()]
            with patch("os.execvpe") as exe:
                main("main", list(argv))
        exe.assert_called_once_with(expected_argv[0], expected_argv, expected_env)
        self.assertFalse(self.log.exists())

    def test_switch_off_matches_unconfigured_exec(self):
        plain = self.launch()
        self.write_config({"launcher": str(self.launcher), "crew": False, "captain": False})
        self.assertEqual(self.launch(), plain)
        self.write_config({"crew": True})
        self.assertEqual(self.launch(), plain)
        self.write_config({"launcher": "", "crew": True, "captain": True})
        self.assertEqual(self.launch(), plain)
        self.write_config({"launcher": str(self.launcher), "crew": "true", "captain": "true"})
        self.assertEqual(self.launch(), plain)
        self.write_roster("crew")
        self.write_config({"launcher": str(self.launcher), "captain": True})
        self.assertEqual(self.launch(), plain)
        self.assertFalse(self.log.exists())

    def test_crew_passes_arguments_and_pro_seat_env(self):
        self.write_token()
        argv = ["claude", "--resume", self.sid, "--model", "model-a", "--strict-mcp-config"]
        plain = self.launch(seat="pro", argv=argv)
        self.write_config({"launcher": str(self.launcher), "crew": True, "captain": True})
        program, got, env = self.launch(seat="pro", argv=argv)
        self.assertEqual(program, str(self.launcher))
        self.assertEqual(got, [str(self.launcher), "crew", *plain[1][1:]])
        self.assertEqual(got[-2:], ["--settings", hook_settings()])
        self.assertEqual(env, plain[2])
        self.assertEqual(env["CC_SEAT"], "pro")
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "fixture-token")
        self.assertEqual(env["FLEET_CLAUDE_RESUMED_FROM"], self.sid)
        self.assertFalse(self.log.exists())

    def test_lead_roles_use_the_captain_switch(self):
        self.write_config({"launcher": str(self.launcher), "crew": False, "captain": True})
        for role in ("captain", "deputy", "secretary"):
            with self.subTest(role=role):
                self.write_roster(role)
                program, got, _ = self.launch()
                self.assertEqual(program, str(self.launcher))
                self.assertEqual(got[:2], [str(self.launcher), "captain"])
                self.assertFalse(self.log.exists())

    def test_restore_uses_the_approved_role_without_rereading_the_roster(self):
        self.write_config({"launcher": str(self.launcher), "captain": True})
        with patch("fleet_roster.read_table", side_effect=AssertionError) as read:
            self.assertEqual(self.launch(restore_role="deputy")[1][:2], [str(self.launcher), "captain"])
            self.assertEqual(self.launch(restore_role="")[0], "claude")
            read.assert_not_called()

    def test_crew_switch_leaves_leads_on_claude(self):
        plain = self.launch()
        self.write_config({"launcher": str(self.launcher), "crew": True})
        for role in ("captain", "deputy", "secretary"):
            with self.subTest(role=role):
                self.write_roster(role)
                self.assertEqual(self.launch(), plain)
        self.assertFalse(self.log.exists())

    def test_missing_role_stays_on_claude_without_a_log(self):
        plain = self.launch()
        self.table.write_text(json.dumps({self.key: {"name": "n"}}), encoding="utf-8")
        os.chmod(self.table, 0o600)
        self.write_config({"launcher": str(self.launcher), "crew": True, "captain": True})
        self.assertEqual(self.launch(), plain)
        self.assertFalse(self.log.exists())

    def test_new_and_iterm_claude_use_the_crew_launcher(self):
        self.write_config({"launcher": str(self.launcher), "crew": True})
        fresh = ["claude", "--model", "model-a", "--strict-mcp-config"]
        program, got, env = self.launch(argv=fresh, fresh=True)
        self.assertEqual((program, got), (str(self.launcher), [str(self.launcher), "crew", *fresh[1:]]))
        self.assertNotIn("FLEET_CLAUDE_RESUMED_FROM", env)
        self.assertNotIn("--settings", got)
        self.assertNotIn("CLAUDE_LEAN_MCP", env)

        environ = dict(self.base)
        environ["ITERM_SESSION_ID"] = "pane-a"
        environ["TERM_SESSION_ID"] = "term-a"
        argv = ["claude", "--resume", self.sid, "--model", "model-a"]
        program, got, env = self.launch(argv=argv, iterm=True, environ=environ)
        self.assertEqual(got, [str(self.launcher), "crew", *argv[1:]])
        self.assertEqual(env["ITERM_SESSION_ID"], "pane-a")
        self.assertEqual(env["TERM_SESSION_ID"], "term-a")
        self.assertEqual(env["CLAUDE_LEAN_MCP"], "1")
        self.assertNotIn("--strict-mcp-config", got)
        self.assertNotIn("FLEET_CLAUDE_RESUMED_FROM", env)
        self.assertFalse(self.log.exists())

    def test_codex_ignores_a_broken_lean_config(self):
        link = self.fleet / "claude-lean.json"
        link.symlink_to(self.home / "missing-config")
        argv = ["codex", "resume", self.sid]
        program, got, env = self.launch(seat="codex", argv=argv)
        self.assertEqual((program, got), ("codex", argv))
        self.assertNotIn("FLEET_CLAUDE_RESUMED_FROM", env)
        self.assertNotIn("CC_SEAT", env)
        self.assertFalse(self.log.exists())

    def test_missing_or_non_executable_launcher_falls_back(self):
        plain = self.launch()
        self.write_config({"launcher": str(self.trusted / "missing-lean"), "crew": True})
        self.assertEqual(self.launch(), plain)
        self.assert_log("launcher-missing")
        self.log.unlink()

        os.chmod(self.launcher, 0o644)
        self.write_config({"launcher": str(self.launcher), "crew": True})
        self.assertEqual(self.launch(), plain)
        self.assert_log("launcher-not-executable")

    def test_launcher_checks_fall_back(self):
        plain = self.launch()
        folder = self.trusted / "lean-dir"
        folder.mkdir()
        writable = self.trusted / "writable-lean"
        writable.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(writable, 0o775)
        cases = {
            "launcher-not-absolute": "claude-lean",
            "launcher-not-regular": str(folder),
            "launcher-writable": str(writable),
        }
        for reason, launcher in cases.items():
            with self.subTest(reason=reason):
                self.write_config({"launcher": launcher, "crew": True})
                self.assertEqual(self.launch(), plain)
                self.assert_log(reason)
                self.log.unlink()

    def test_launcher_owned_by_someone_else_falls_back(self):
        plain = self.launch()
        self.write_config({"launcher": str(self.launcher), "crew": True})
        real = os.lstat

        def foreign(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if os.path.abspath(path) != str(self.launcher):
                return info
            values = list(info)
            values[4] = info.st_uid + 1
            cloned = os.stat_result(tuple(values))
            self.assertTrue(stat.S_ISREG(cloned.st_mode))
            self.assertFalse(cloned.st_mode & 0o022)
            self.assertNotEqual(cloned.st_uid, os.getuid())
            self.assertNotEqual(cloned.st_uid, 0)
            return cloned

        with patch("tmux.member_launch.os.lstat", foreign):
            self.assertEqual(self.launch(), plain)
        self.assert_log("launcher-owner")

    def test_root_owned_launcher_and_symlink_are_accepted(self):
        root_bin = "/bin/ls"
        info = os.stat(root_bin)
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(info.st_uid, 0)
        self.assertFalse(info.st_mode & 0o022)
        self.assertTrue(os.access(root_bin, os.X_OK))
        plain = self.launch()
        self.write_config({"launcher": root_bin, "crew": True})
        program, got, env = self.launch()
        self.assertEqual(program, root_bin)
        self.assertEqual(got, [root_bin, "crew", *plain[1][1:]])
        self.assertEqual(env, plain[2])

        link = self.home / "lean-link"
        link.symlink_to(self.launcher)
        self.write_config({"launcher": str(link), "crew": True})
        program, got, env = self.launch()
        self.assertTrue(link.is_symlink())
        self.assertNotEqual(program, str(link))
        self.assertEqual(program, os.path.realpath(self.launcher))
        self.assertEqual(got, [os.path.realpath(self.launcher), "crew", *plain[1][1:]])
        self.assertEqual(env, plain[2])
        self.assertFalse(self.log.exists())

    def test_config_file_checks_fall_back(self):
        plain = self.launch()
        target = self.home / "lean-body.json"
        target.write_text(json.dumps({"launcher": str(self.launcher), "crew": True}), encoding="utf-8")
        os.chmod(target, 0o600)
        link = self.fleet / "claude-lean.json"
        link.symlink_to(target)
        self.assertEqual(self.launch(), plain)
        self.assert_log("config-private")
        self.log.unlink()
        link.unlink()

        folder = self.fleet / "claude-lean.json"
        folder.mkdir()
        self.assertEqual(self.launch(), plain)
        self.assert_log("config-private")
        self.log.unlink()
        folder.rmdir()

        for mode in (0o644, 0o622, 0o606):
            with self.subTest(mode=oct(mode)):
                self.write_config({"launcher": str(self.launcher), "crew": True}, mode=mode)
                self.assertEqual(self.launch(), plain)
                self.assert_log("config-private")
                self.log.unlink()

    def test_config_owned_by_someone_else_falls_back(self):
        plain = self.launch()
        self.write_config({"launcher": str(self.launcher), "crew": True})
        real = os.fstat

        def foreign(fd):
            info = real(fd)
            values = list(info)
            values[4] = info.st_uid + 1
            cloned = os.stat_result(tuple(values))
            self.assertTrue(stat.S_ISREG(cloned.st_mode))
            self.assertFalse(cloned.st_mode & 0o077)
            self.assertNotEqual(cloned.st_uid, os.getuid())
            return cloned

        with patch("tmux.member_launch.os.fstat", foreign):
            self.assertEqual(self.launch(), plain)
        self.assert_log("config-private")

    def test_invalid_config_falls_back(self):
        plain = self.launch()
        path = self.fleet / "claude-lean.json"
        for body in ("{", "[]", "null"):
            with self.subTest(body=body):
                path.write_text(body, encoding="utf-8")
                os.chmod(path, 0o600)
                self.assertEqual(self.launch(), plain)
                self.assert_log("config-invalid")
                self.log.unlink()

    def test_log_symlink_does_not_block_fallback(self):
        plain = self.launch()
        sink = self.home / "sink"
        sink.write_text("kept\n", encoding="utf-8")
        self.log.symlink_to(sink)
        self.write_config({"launcher": str(self.home / "missing-lean"), "crew": True})
        self.assertEqual(self.launch(), plain)
        self.assertEqual(sink.read_text(encoding="utf-8"), "kept\n")

    def test_group_writable_directory_falls_back(self):
        plain = self.launch()
        opened = self.trusted / "opened"
        opened.mkdir()
        os.chmod(opened, 0o775)
        self.assertTrue(os.lstat(opened).st_mode & 0o020)
        tool = opened / "claude-lean"
        tool.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(tool, 0o755)
        self.write_config({"launcher": str(Path(os.path.realpath(tool))), "crew": True})
        self.assertEqual(self.launch(), plain)
        self.assert_log("launcher-writable")

    def test_rejected_launcher_exec_falls_back_through_new(self):
        text = self.trusted / "not-a-program"
        text.write_text("not a program\n", encoding="utf-8")
        os.chmod(text, 0o755)
        self.write_token()
        bindir = self.home / "bin"
        bindir.mkdir()
        fake = bindir / "claude"
        fake.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$@\" > \"$HOME/seen-argv\"\n"
            "python3 -c 'import os; p=os.environ[\"HOME\"]+\"/seen-env\"; "
            "open(p,\"w\").write(\"\".join(k+\"=\"+os.environ[k]+\"\\n\" for k in sorted(os.environ)))'\n",
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)
        env = dict(self.base)
        env["PATH"] = str(bindir) + ":/usr/bin:/bin"
        env["HOME"] = str(self.home)

        def run():
            for name in ("seen-argv", "seen-env"):
                path = self.home / name
                if path.exists():
                    path.unlink()
            return subprocess.run(
                [sys.executable, str(SCRIPTS / "tmux/member_launch.py"), "--new", "pro", "claude", "--model", "model-a"],
                env=env, cwd=str(self.home), text=True, capture_output=True, timeout=15,
            )

        plain = run()
        plain_argv = (self.home / "seen-argv").read_bytes()
        plain_env = (self.home / "seen-env").read_bytes()
        self.write_config({"launcher": str(Path(os.path.realpath(text))), "crew": True})
        failed = run()
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertEqual((self.home / "seen-argv").read_bytes(), plain_argv)
        self.assertEqual((self.home / "seen-env").read_bytes(), plain_env)
        self.assertEqual(plain_argv, b"--model\nmodel-a\n")
        self.assertIn(b"CC_SEAT=pro\n", plain_env)
        self.assertIn(b"CLAUDE_CODE_OAUTH_TOKEN=fixture-token\n", plain_env)
        self.assertNotIn(b"CLAUDE_LEAN_MCP", plain_env)
        self.assert_log("launcher-exec-failed")

    def _mcp_launcher(self):
        """The MCP branch of claude-lean: keep caller args, add --strict-mcp-config only when opted out."""
        path = self.trusted / "lean-mcp"
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import os, shutil, sys\n"
            "rest = sys.argv[2:]\n"
            "args, i = [], 0\n"
            "while i < len(rest):\n"
            "    word = rest[i]\n"
            "    if word == '--settings' and i + 1 < len(rest):\n"
            "        i += 2\n"
            "        continue\n"
            "    if word.startswith('--settings='):\n"
            "        i += 1\n"
            "        continue\n"
            "    args.append(word)\n"
            "    i += 1\n"
            "claude = shutil.which('claude')\n"
            "cmd = [claude]\n"
            "if os.environ.get('CLAUDE_LEAN_MCP') != '1':\n"
            "    if '--strict-mcp-config' not in args:\n"
            "        cmd.append('--strict-mcp-config')\n"
            "os.execv(claude, cmd + args)\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o755)
        bindir = self.home / "bin"
        bindir.mkdir(exist_ok=True)
        fake = bindir / "claude"
        fake.write_text(
            "#!/bin/sh\n"
            "if [ -n \"${CLAUDE_LEAN_MCP+x}\" ]; then\n"
            "  printf '%s\\n' \"$CLAUDE_LEAN_MCP\" > \"$HOME/seen-mcp\"\n"
            "else\n"
            "  printf '%s\\n' UNSET > \"$HOME/seen-mcp\"\n"
            "fi\n"
            "printf '%s\\n' \"$@\" > \"$HOME/seen-argv\"\n",
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)
        return Path(os.path.realpath(path))

    def _run_mcp(self, tail):
        launcher = self._mcp_launcher()
        self.write_config({"launcher": str(launcher), "crew": True})
        env = dict(self.base)
        env["PATH"] = str(self.home / "bin") + ":/usr/bin:/bin"
        run = subprocess.run(
            [sys.executable, str(SCRIPTS / "tmux/member_launch.py"), "main", *tail],
            env=env, cwd=self.home, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        marker = (self.home / "seen-mcp").read_text(encoding="utf-8").strip()
        argv = (self.home / "seen-argv").read_text(encoding="utf-8").splitlines()
        return marker, argv

    def test_mcp_stays_when_the_member_had_it_and_stays_off_otherwise(self):
        servers = self.home / "servers.json"
        servers.write_text("{}\n", encoding="utf-8")
        marker, argv = self._run_mcp(
            ["claude", "--resume", self.sid, "--model", "model-a", "--mcp-config", str(servers)])
        self.assertEqual(marker, "1")
        self.assertEqual(argv[:2], ["--resume", self.sid])
        self.assertIn("--mcp-config", argv)
        self.assertIn(str(servers), argv)
        self.assertNotIn("--strict-mcp-config", argv)

        marker, argv = self._run_mcp(
            ["claude", "--resume", self.sid, "--model", "model-a", "--mcp-config=" + str(servers)])
        self.assertEqual(marker, "1")
        self.assertIn("--mcp-config=" + str(servers), argv)
        self.assertNotIn("--strict-mcp-config", argv)

        marker, argv = self._run_mcp(["claude", "--resume", self.sid, "--model", "model-a"])
        self.assertEqual(marker, "1")
        self.assertNotIn("--strict-mcp-config", argv)
        self.assertFalse(any(word == "--mcp-config" or word.startswith("--mcp-config=") for word in argv))

        marker, argv = self._run_mcp(
            ["claude", "--resume", self.sid, "--model", "model-a", "--strict-mcp-config"])
        self.assertEqual(marker, "UNSET")
        self.assertEqual(argv.count("--strict-mcp-config"), 1)
        self.assertFalse(any(word == "--mcp-config" or word.startswith("--mcp-config=") for word in argv))

        marker, argv = self._run_mcp(
            ["claude", "--resume", self.sid, "--mcp-config", str(servers), "--strict-mcp-config"])
        self.assertEqual(marker, "UNSET")
        self.assertIn("--mcp-config", argv)
        self.assertIn(str(servers), argv)
        self.assertEqual(argv.count("--strict-mcp-config"), 1)

        marker, argv = self._run_mcp(
            ["claude", "--resume", self.sid, "--model", "model-a", "--strict-mcp-config=true"])
        self.assertEqual(marker, "1")
        self.assertIn("--strict-mcp-config=true", argv)
        self.assertEqual(argv.count("--strict-mcp-config"), 0)

        marker, argv = self._run_mcp(
            ["claude", "--resume", self.sid, "--mcp-config", str(servers), "--strict-mcp-config=true"])
        self.assertEqual(marker, "1")
        self.assertIn("--mcp-config", argv)
        self.assertIn(str(servers), argv)
        self.assertIn("--strict-mcp-config=true", argv)
        self.assertEqual(argv.count("--strict-mcp-config"), 0)
