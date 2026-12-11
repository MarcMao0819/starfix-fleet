import ctypes
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import fleet_move as move
from sessions import member_transcript as members


class MemberMoveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "session.jsonl"
        self.path.write_text(json.dumps({"type": "turn_context", "payload": {
            "model": "current", "effort": "high", "approval_policy": "on-request",
            "sandbox_policy": {"type": "workspace-write"}}}) + "\n")

    def test_codex_restores_actual_mode_and_quoted_directory_without_replaying_prompt(self):
        argv, _ = move.resume_profile("codex", ["codex", "-m", "old", "-s", "read-only",
                               "--add-dir", "/two words", "first message"], "one", self.path)
        self.assertEqual(argv, ["codex", "resume", "one", "--add-dir", "/two words", "--model", "current",
                                "-c", "model_reasoning_effort=high", "--sandbox", "workspace-write",
                                "--ask-for-approval", "on-request"])

    def test_same_codex_cli_can_have_different_effective_permissions(self):
        args = ["codex"]
        old_argv, old_permissions = move.resume_profile("codex", args, "one", self.path)
        context = json.loads(self.path.read_text())
        context["payload"]["sandbox_policy"]["network_access"] = True
        self.path.write_text(json.dumps(context) + "\n")
        new_argv, new_permissions = move.resume_profile("codex", args, "one", self.path)
        self.assertEqual(old_argv, new_argv)
        self.assertNotEqual(old_permissions, new_permissions)

    def test_codex_plugin_override_accepts_only_the_expected_key_and_boolean(self):
        valid = "plugins.Tool-1_a.b@Store_2-x.y.enabled=true"
        self.assertEqual(move.direct_argv("codex", ["codex", "--config=" + valid], "one"),
                         ["codex", "resume", "one", "--config", valid])
        invalid = (
            "plugins.x.enabled=maybe",
            "plugins.x.other=false",
            "plugins.x.enabled=false",
            "plugins.x@y.enabled=maybe",
            "plugins.x@y.other=false",
            "plugins.x y@z.enabled=false",
            "plugins.x\ny@z.enabled=false",
            "plugins.x@y@z.enabled=false",
            "plugins.x/y@z.enabled=false",
            "plugins.x@yXenabled=false",
            "pluginsXx@y.enabled=false",
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                move.direct_argv("codex", ["codex", "-c", value], "one")

    def test_codex_plugin_override_rejects_empty_name_and_source_segments(self):
        for key in (
            "plugins.a..b@c",
            "plugins..x@y",
            "plugins.x@..y",
            "plugins.x@y..z",
            "plugins.x.@y",
            "plugins.x@y.",
        ):
            argv = ["codex", "-c", f"{key}.enabled=false"]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "无法核实 Codex 配置项"):
                move.direct_argv("codex", argv, "one")
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "无法核实 Codex 配置项"):
                move.resume_profile("codex", argv, "one", self.path)

    def test_claude_keeps_all_directories_in_a_variadic_option(self):
        rows = [{"type": "permission-mode", "permissionMode": "auto"},
                {"type": "api-request", "params": {"model": "haiku", "output_config": {"effort": "high"}}}]
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        args = ["claude", "--model", "haiku", "--add-dir", "/first path", "/second"]
        resumed, permissions = move.resume_profile("claude", args, "one", self.path)
        start = resumed.index("--add-dir")
        self.assertEqual(resumed[start:start + 3], ["--add-dir", "/first path", "/second"])
        self.assertEqual(move.resume_profile("claude", resumed, "one", self.path), (resumed, permissions))

    def claude_turn(self, model, effort, mode):
        rows = [{"type": "permission-mode", "permissionMode": mode},
                {"type": "api-request", "params": {"model": model, "output_config": {"effort": effort}}}]
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_clear_hooks_from_two_installations_keep_the_same_member_arguments(self):
        other = self.path.parent / "another Fleet's copy" / "scripts"
        for name in ["fleet-member.py", "tmux/member_launch.py", "tmux/session_binding.py"]:
            (other / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SCRIPTS / name, other / name)
        self.claude_turn("haiku", "low", "auto")
        argv = ["claude", "--resume", "one", "-n", "original", "--model", "haiku[1m]",
                "--effort", "low", "--permission-mode", "auto"]
        row = dict(vendor="claude", seat="main", session="one", resume_argv=argv)
        for root in (SCRIPTS, other):
            with self.subTest(root=root), patch.object(move.session_binding, "__file__", str(root / "tmux/session_binding.py")):
                settings = json.loads(move.session_binding.hook_settings())
                launched = [*argv, "--settings", json.dumps(settings, sort_keys=True, indent=2)]
            with patch.object(move, "source_profile", return_value=(launched, "main")):
                move.verify_running(row, ("$1", "/dev/ttys7"), [SimpleNamespace(pid=12, tty="ttys7")])
            self.assertEqual(move.resume_profile("claude", launched, "one", self.path), (argv, "auto"))

    def test_foreign_or_mixed_settings_survive_normalization_and_fail_migration(self):
        binding = move.session_binding
        command = shlex.join(["python3", str((SCRIPTS / "tmux/session_binding.py").resolve())])
        foreign = self.path.parent / "other" / "tmux/session_binding.py"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("print('third party')\n")
        for value in (
            "/tmp/claude-settings.json", "{}", "null", "{",
            json.dumps(binding._clear_hook(shlex.join(["python3", str(foreign)]))),
            json.dumps(binding._clear_hook(command + " && true")),
            json.dumps(binding._clear_hook(command + " --extra")),
            json.dumps({**binding._clear_hook(command), "permissions": {}}),
            json.dumps(binding._clear_hook(command)).replace('"clear"', '"startup"'),
            json.dumps(binding._clear_hook(command)).replace('"matcher":', '"matcher":"startup","matcher":'),
        ):
            argv = ["claude", "--settings", value]
            with self.subTest(value=value):
                self.assertEqual(binding.without_clear_hook(argv), argv)
                with self.assertRaisesRegex(ValueError, "未识别的启动参数"):
                    move.resume_profile("claude", argv, "one", self.path)
        mixed = ["claude", "--settings", "foreign.json", "--settings", binding.hook_settings()]
        self.assertEqual(binding.without_clear_hook(mixed), mixed[:3])

    def test_reseat_source_accepts_a_pre_hook_member_and_still_checks_seat_and_argv(self):
        from fleet_reseat import source
        argv = ["claude", "--resume", "one", "--model", "haiku[1m]"]
        row = dict(key="member", vendor="claude", session="one", seat="pro", resume_argv=argv)
        proc = SimpleNamespace(pid=12, tty="ttys7", started="then", active=True)
        tools = SimpleNamespace(Processes=lambda: None, session_processes=lambda *_: [proc])
        tmux = SimpleNamespace(call=lambda *_: SimpleNamespace(returncode=0, stdout="1|$1|%0|/dev/ttys7|/sock"))
        with patch.object(move, "source_profile", return_value=(argv, "pro")):
            self.assertEqual(source(tools, tmux, row), (("1", "$1", "%0", "/sock", 12, "then"), True))
        for actual in [(argv, "main"), ([*argv, "--settings", "foreign.json"], "pro")]:
            with patch.object(move, "source_profile", return_value=actual), self.assertRaisesRegex(ValueError, "不一致"):
                source(tools, tmux, row)

    def test_fleet_claude_launches_preserve_options_and_follow_the_latest_turn(self):
        opus = "claude-opus-5-5"
        fable = "claude-fable-5-2"
        haiku = "claude-haiku-5-5"
        cli = "/example/bin/claude"
        prompt = ["--append-system-prompt", "请核对“准备 发版”与 '说明'，保留 $HOME、[括号]。"]
        auto = ["--permission-mode", "auto"]
        bypass = ["--dangerously-skip-permissions"]
        cases = [
            ("claude", True, opus+"[1m]", [], auto, []),
            ("claude", True, opus+"[1m]", [], bypass, []),
            ("claude", True, opus+"[1m]", [], [], []),
            ("claude", True, opus+"[1m]", ["--effort", "xhigh"], auto, ["-n", "生产模块舰长"]),
            ("claude", True, opus+"[1m]", ["--effort", "medium"], auto, []),
            ("claude", True, haiku+"[1m]", [], auto, []),
            ("claude", True, fable+"[1m]", [], [], ["-n", "蓝图舰长"]),
            ("claude", True, fable+"[1m]", ["--effort", "xhigh"], auto, ["-n", "财务中台舰长"]),
            ("claude", True, None, [], [], []),
            ("claude", False, None, [], [], []),
            (cli, False, opus, ["--effort", "max"], auto, ["-n", "宣传片", *prompt]),
            (cli, False, opus, ["--effort", "high"], auto, ["-n", "中台舰员戊-发版准备", *prompt]),
            (cli, False, haiku+"[1m]", ["--effort", "low"], auto, ["--name", "迁移 靶子"]),
        ]
        for binary, resume, model, effort, permission, extra in cases:
            with self.subTest(model=model, effort=effort, permission=permission, extra=extra, resume=resume):
                mode = "bypassPermissions" if permission == bypass else "auto" if permission else "default"
                self.claude_turn("current", "low", mode)
                args = [binary] + (["--resume", "one"] if resume else [])
                if model:
                    args.extend(["--model", model])
                args.extend([*effort, *permission, *extra])
                resumed, observed = move.resume_profile("claude", args, "one", self.path)
                expected_model = "current[1m]" if model and model.endswith("[1m]") else "current"
                expected_mode = bypass if permission == bypass else ["--permission-mode", mode]
                self.assertEqual(resumed, [binary, "--resume", "one", *extra, "--model", expected_model,
                                           "--effort", "low", *expected_mode])
                self.assertEqual(observed, mode)
                self.assertEqual(move.resume_profile("claude", resumed, "one", self.path), (resumed, observed))

    def test_context_suffix_in_record_cannot_add_or_double_launch_suffix(self):
        self.claude_turn("changed[1m]", "low", "auto")
        for suffix in ("", "[1m]"):
            resumed, _ = move.resume_profile("claude", ["claude", "--model=old"+suffix], "one", self.path)
            self.assertEqual(resumed[resumed.index("--model")+1], "changed"+suffix)

    def test_codex_fleet_launch_restores_working_directory_and_latest_settings(self):
        cli = "/example/bin/codex"
        args = [cli, "-C", "/example/project", "-m", "gpt-6.2-example", "-c", "model_reasoning_effort=high"]
        resumed, _ = move.resume_profile("codex", args, "one", self.path)
        self.assertEqual(resumed, [cli, "resume", "one", "-C", args[2], "--model", "current",
                                   "-c", "model_reasoning_effort=high", "--sandbox", "workspace-write",
                                   "--ask-for-approval", "on-request"])

    def test_claude_refuses_unknown_switches_suffixes_controls_and_conflicting_permissions(self):
        self.claude_turn("current", "low", "auto")
        for options in (["--model", "claude[1m];"], ["--model", "claude[2m]"], ["--extra"], ["--name"],
                        ["--dangerously-skip-permissions"], ["--dangerously-skip-permissions=true"],
                        ["--append-system-prompt", "含\n换行"], ["--name", "含\x7f控制字符"],
                        ["--append-system-prompt", "含\x1b转义"]):
            with self.subTest(options=options), self.assertRaises(ValueError):
                move.resume_profile("claude", ["claude", *options], "one", self.path)

    def test_shell_status_stops_only_the_bound_session(self):
        root = Path(self.temp.name)
        (root / "sessions").mkdir()
        row = {"pid": 42, "session": "one", "vendor": "claude"}
        path = root / "sessions/42.json"
        with patch.object(move.catalog, "roots", return_value={"claude": root / "projects"}):
            path.write_text(json.dumps({"sessionId": "other", "status": "shell"}))
            self.assertEqual(move.turn_idle(row, None), (False, None))
            path.write_text(json.dumps({"sessionId": "one", "status": "shell"}))
            with self.assertRaisesRegex(ValueError, "原标签挂着后台任务（监听、后台命令），迁走会断，先停掉再迁"):
                move.turn_idle(row, None)

    def test_bare_claude_resolves_from_kernel_exec_path_only_for_launch(self):
        binary = Path(self.temp.name) / "claude"
        binary.touch(mode=0o700)
        data = struct.pack("=i", 2) + os.fsencode(binary) + b"\0\0claude\0--version\0\0"

        def sysctl(mib, length, buf, size, new, new_len):
            if buf is None:
                ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t))[0] = len(data)
            else:
                ctypes.memmove(buf, data, len(data))
            return 0

        with patch.object(move.ctypes, "CDLL") as lib:
            lib.return_value.sysctl.side_effect = sysctl
            self.assertEqual(move.source_profile(42, "claude", resolve_executable=True),
                             ([str(binary), "--version"], "main"))
            self.assertEqual(move.source_profile(42, "claude"), (["claude", "--version"], "main"))

    def test_unknown_switch_or_missing_model_refuses_resume(self):
        with self.assertRaises(ValueError):
            move.resume_profile("codex", ["codex", "--remote", "address"], "one", self.path)
        self.path.write_text("")
        with self.assertRaises(ValueError):
            move.resume_profile("codex", ["codex"], "one", self.path)

    def test_table_changed_during_move_is_not_replaced(self):
        old = {"backend": "iterm", "iterm": "one"}
        self.path.write_text(json.dumps({"one": {**old, "name": "changed"}}))
        def read(path):
            return json.loads(path.read_text()), None
        def save(*args):
            self.fail("must preserve concurrent edit")
        store = move.ExistingMember(self.path, "one", old, self.path.with_suffix(".stage"), read, save)
        with self.assertRaisesRegex(ValueError, "成员登记"):
            store.finish("one", "owner")
        store.remove("one", "owner")
        self.assertEqual(read(self.path)[0]["one"]["name"], "changed")

    def test_codex_queues_only_on_the_live_composers_footer(self):
        choose = move.codex_composer.submit_key
        self.assertEqual(choose("  tab to queue message\n› hello\n  ? for shortcuts"), "Enter")
        self.assertEqual(choose("• Working (2s • esc to interrupt)\n› hello"), "unknown")
        self.assertEqual(choose("• Working (2s • esc to in…)\n› hello"), "unknown")
        rows = move.codex_composer.tmux_rows("• Working (2s • esc to in…)\n› ")
        self.assertEqual(move.codex_composer.inspect(rows)[0], "WORKING")
        self.assertEqual(choose("• Working (2s • esc to interrupt)\n› hello\n  tab to queue message"), "Tab")
        queued = "• Queued follow-up inputs\n  ↳ next step\n• 1 background terminal running\n› Ask Codex to do anything"
        self.assertEqual(choose(queued), "unknown")
        self.assertEqual(move.codex_composer.inspect(move.codex_composer.tmux_rows(queued)), ("WORKING", ""))

    def test_process_snapshot_keeps_long_executable_and_command_in_one_ps(self):
        fleet = members.fleet_import
        width = os.pathconf("/", "PC_PATH_MAX")
        executable = "/example/一个 测试目录/bin/codex"
        cmd = executable + " resume one"
        line = (b" 321 12 321 321 ttys17 Thu Nov 12 04:55:12 2026     " +
                executable.encode().ljust(width) + b" " + cmd.encode())
        with patch.object(fleet.subprocess, "run") as run:
            run.return_value.stdout = b"header\n" + line + b"\n"
            proc, = fleet.Processes().list()
        run.assert_called_once()
        self.assertEqual((proc.pid, proc.ppid, proc.executable, proc.cmd), (321, 12, executable, cmd))

    def test_codex_tool_host_is_not_a_second_conversation(self):
        fleet = members.fleet_import
        proc = fleet.Process(11, 4, 4, "ttys3", "start", "codex-code-mode-host", "codex-code-mode-host", 4)
        self.assertIsNone(fleet.agent_args(proc)[0])

    def test_repeated_board_reads_preserve_cached_pane(self):
        tmux = members.BoardTmux()
        tmux.panes.value = {"one": {"ttys1"}}
        tmux.panes.until = float("inf")
        for _ in range(2):
            found, _, _ = members.member_ttys({"one": {"backend": "tmux"}}, [], [], tmux)
            self.assertEqual(found, {"one": "ttys1"})

    def test_main_seat_drops_stale_provider_credentials(self):
        from runpy import run_path
        launch = run_path(str(SCRIPTS / "tmux/member_launch.py"))["main"]
        with patch.dict(os.environ, {"CC_SEAT": "pro", "CLAUDE_CODE_OAUTH_TOKEN": "fixture"}), patch("os.execvpe") as execute:
            launch("main", ["claude", "--resume", "one"])
        env = execute.call_args.args[2]
        self.assertNotIn("CC_SEAT", env)
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
