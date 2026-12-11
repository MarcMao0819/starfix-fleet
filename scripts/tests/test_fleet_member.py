import contextlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from fleet_env import module_fixture

setUpModule, tearDownModule = module_fixture()

SCRIPTS = Path(__file__).resolve().parents[1]


class FleetMemberTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "fleet"
        self.home.mkdir()
        self.table = self.home / "fleet-table.json"
        self.cli = [sys.executable, str(SCRIPTS / "fleet-member.py")]
        self.env = {**os.environ, "FLEET_HOME": str(self.home)}
        self.env.pop("FLEET_TABLE", None)

    def run_cli(self, *args, ok=True):
        result = subprocess.run([*self.cli, *args], env=self.env, text=True, capture_output=True)
        self.assertEqual(result.stderr, "")
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(len(result.stdout.splitlines()), 1)
            self.assertTrue(result.stdout.startswith("ERR "), result.stdout)
        return result.stdout.rstrip("\n")

    def captain_args(self, key):
        return ["add", "--key", key, "--name", key, "--role", "captain", "--cmd", "codex"]

    def test_add_list_remove_and_main(self):
        self.assertEqual(self.run_cli("list", "--json"), "{}")
        self.assertEqual(self.run_cli(*self.captain_args("first"), "--main"), "OK add first")
        self.assertEqual(self.run_cli(*self.captain_args("second"), "--main"), "OK add second")
        self.assertEqual(self.run_cli(
            "add", "--key", "crew-a", "--name", "舰员甲", "--role", "crew", "--captain", "second",
            "--cmd", "codex", "--cwd", str(self.home), "--brief", "核对样例",
        ), "OK add crew-a")
        self.assertEqual(self.run_cli("list").splitlines(), [
            "first\tfirst", "second\tsecond", "  crew-a\t舰员甲",
        ])
        raw = json.loads(self.run_cli("list", "--json"))
        self.assertNotIn("main", raw["first"])
        self.assertIs(raw["second"]["main"], True)
        self.assertEqual(raw["crew-a"]["cwd"], str(self.home))
        self.assertEqual(raw["crew-a"]["brief"], "核对样例")
        self.assertIn("名下还有舰员", self.run_cli("remove", "second", ok=False))
        self.assertEqual(self.run_cli("remove", "crew-a"), "OK remove crew-a")
        self.assertEqual(self.run_cli("remove", "second"), "OK remove second")
        self.assertEqual(list(json.loads(self.run_cli("list", "--json"))), ["first"])

    def test_secretary_leads_crew_and_sorts_before_captains(self):
        self.assertEqual(self.run_cli(
            "add", "--key", "helm", "--name", "生产舰长", "--role", "captain", "--cmd", "codex", "--main",
        ), "OK add helm")
        self.assertEqual(self.run_cli(
            "add", "--key", "clerk", "--name", "书记", "--role", "secretary", "--cmd", "claude",
        ), "OK add clerk")
        self.assertEqual(self.run_cli(
            "add", "--key", "aide", "--name", "舰员甲", "--role", "crew", "--captain", "clerk", "--cmd", "codex",
        ), "OK add aide")
        self.assertEqual(self.run_cli("list").splitlines(), [
            "clerk\t书记", "  aide\t舰员甲", "helm\t生产舰长",
        ])
        raw = json.loads(self.run_cli("list", "--json"))
        self.assertEqual(raw["clerk"]["role"], "secretary")
        self.assertEqual(raw["aide"]["captain"], "clerk")
        self.assertIs(raw["helm"]["main"], True)
        self.assertIn("名下还有舰员", self.run_cli("remove", "clerk", ok=False))
        self.assertIn("只有舰长", self.run_cli(
            "add", "--key", "other", "--name", "另一位书记", "--role", "secretary", "--main", "--cmd", "claude",
            ok=False,
        ))
        self.assertIn("无需指定", self.run_cli(
            "add", "--key", "other", "--name", "另一位书记", "--role", "secretary", "--captain", "helm",
            "--cmd", "claude", ok=False,
        ))

    def test_invalid_mutations_preserve_table_and_backup(self):
        self.run_cli(*self.captain_args("lead"))
        original = self.table.read_bytes()
        self.assertIn("已存在", self.run_cli(*self.captain_args("lead"), ok=False))
        self.assertIn("小写字母", self.run_cli(*self.captain_args("bad_key"), ok=False))
        self.assertIn("已有舰长", self.run_cli(
            "add", "--key", "crew", "--name", "crew", "--role", "crew",
            "--captain", "missing", "--cmd", "codex", ok=False,
        ))
        self.run_cli("add", "--key", "only-a-key", ok=False)
        self.run_cli("remove", "missing", ok=False)
        self.assertEqual(self.table.read_bytes(), original)
        self.assertFalse(self.table.with_suffix(".json.bak").exists())

    def test_set_seat_records_only_the_field(self):
        resume = ["claude", "--resume", "kept-session"]
        rows = {
            "_note": "kept",
            "boss": {"backend": "tmux", "role": "captain", "name": "上级", "cmd": "codex"},
            "lead": {
                "backend": "iterm", "role": "captain", "name": "舰长", "vendor": "claude",
                "cmd": "CC_SEAT=pro claude", "resume_argv": resume, "unknown": 3,
            },
            "other": {"backend": "iterm", "seat": "main", "resume_argv": ["leave-me"]},
        }
        self.table.write_text(json.dumps(rows))
        original = self.table.read_bytes()
        plain = self.run_cli("list")

        self.assertIn("找不到", self.run_cli("set", "missing", "--seat", "pro", ok=False))
        self.assertEqual(self.table.read_bytes(), original)
        self.assertIn("单独设", self.run_cli(
            "set", "lead", "--seat", "pro", "--team-handoff-percent", "40", ok=False,
        ))
        self.assertEqual(self.table.read_bytes(), original)

        self.assertEqual(self.run_cli("set", "lead", "--seat", "main"), "OK set lead")
        saved = json.loads(self.table.read_text())
        self.assertEqual(saved["lead"]["seat"], "main")
        self.assertEqual(saved["lead"]["resume_argv"], resume)
        self.assertEqual(saved["lead"]["cmd"], rows["lead"]["cmd"])
        self.assertEqual(saved["lead"]["unknown"], 3)
        self.assertEqual(saved["other"], rows["other"])
        self.assertEqual(saved["boss"], rows["boss"])
        self.assertEqual(saved["_note"], "kept")
        self.assertEqual(json.loads(self.run_cli("list", "--json"))["lead"]["seat"], "main")
        self.assertEqual(self.run_cli("list"), plain)
        parked = self.table.read_bytes()
        backup = self.table.with_suffix(".json.bak").read_bytes()
        self.assertEqual(self.run_cli("set", "lead", "--seat", "main"), "OK set lead")
        self.assertEqual(self.table.read_bytes(), parked)
        self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), backup)

        self.assertEqual(self.quota_line("lead"), "本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。")
        self.assertEqual(self.run_cli(
            "set", "lead", "--seat", "pro", "--handoff-percent", "40",
            "--auto-handoff", "on", "--role", "crew", "--captain", "boss",
        ), "OK set lead")
        saved = json.loads(self.table.read_text())
        self.assertEqual(saved["lead"]["seat"], "pro")
        self.assertEqual(saved["lead"]["handoff_percent"], 40)
        self.assertIs(saved["lead"]["auto_handoff"], True)
        self.assertEqual(saved["lead"]["role"], "crew")
        self.assertEqual(saved["lead"]["captain"], "boss")
        self.assertEqual(saved["lead"]["resume_argv"], resume)
        self.assertEqual(saved["lead"]["cmd"], rows["lead"]["cmd"])
        self.assertEqual(saved["other"]["resume_argv"], ["leave-me"])
        self.assertEqual(json.loads(self.run_cli("list", "--json"))["lead"]["seat"], "pro")
        self.assertNotIn("pro", self.run_cli("list"))
        self.assertEqual(self.quota_line("lead"), "本座订阅额度（Claude 第二个账号）：周剩 24%，五小时剩 79%，周额度 11-30 14:00 重置。")

        self.assertEqual(self.run_cli("set", "lead", "--seat", "none"), "OK set lead")
        saved = json.loads(self.table.read_text())
        self.assertNotIn("seat", saved["lead"])
        self.assertEqual(saved["lead"]["resume_argv"], resume)
        self.assertEqual(saved["lead"]["handoff_percent"], 40)
        parked = self.table.read_bytes()
        backup = self.table.with_suffix(".json.bak").read_bytes()
        self.assertEqual(self.run_cli("set", "lead", "--seat", "none"), "OK set lead")
        self.assertEqual(self.table.read_bytes(), parked)
        self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), backup)

    def quota_line(self, key):
        feed = json.dumps([
            {"name": "Claude", "week": 56, "short": 32, "reset": "12-03 17:00"},
            {"name": "Claude 2", "week": 76, "short": 21, "reset": "11-30 14:00"},
        ], ensure_ascii=False)
        env = {**self.env, "CODEX_HOME": str(self.home), "FLEET_QUOTA_CMD": "printf %s " + shlex.quote(feed)}
        env.pop("FLEET_QUOTA_URL", None)
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "usage" / "quota.py"), "line", "--member", key],
            env=env, text=True, capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout.strip()

    def test_rename_keeps_key_role_session_and_matter_journal(self):
        row = {"name": "旧样例", "role": "crew", "captain": "lead", "backend": "tmux",
               "session": "original-pane", "agent_session": "original-thread"}
        other = {"name": "  NeIgHbOr  ", "role": "captain"}
        self.table.write_text(json.dumps({"crew": row, "lead": other}))
        before = self.table.read_bytes()
        journal = self.home / "matters" / "crew.jsonl"
        journal.parent.mkdir()
        journal.write_bytes(b'{"kind":"ask","id":"sample"}\n')
        matter = journal.read_bytes()

        def rename(target, name):
            return subprocess.run([*self.cli, "set", target, "--name", name], env=self.env,
                                  capture_output=True, text=True, timeout=10)

        for key, bad, message in (
            ("crew", "  ", "1–40"), ("crew", "字" * 41, "1–40"), ("crew", "★ - _ 🎏", "全是符号"),
            ("crew", "①", "全是符号"), ("crew", "前\n后", "可打印"),
            ("crew", " neighbor ", "同名"), ("missing", "新样例", "找不到已登记成员"),
        ):
            with self.subTest(key=key, message=message):
                rejected = rename(key, bad)
                self.assertEqual(rejected.returncode, 1)
                self.assertIn(message, rejected.stdout)
                self.assertEqual(self.table.read_bytes(), before)
                self.assertFalse(self.table.with_suffix(".json.bak").exists())
        for name in ("一", "新" * 40):
            before = self.table.read_bytes()
            result = rename("crew", "  " + name + "  ")
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (0, "OK set crew\n", "crew 已改名\n"))
            self.assertEqual(json.loads(self.table.read_bytes()), {"crew": {**row, "name": name}, "lead": other})
            self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), before)
            self.assertEqual(journal.read_bytes(), matter)
            retry = rename("crew", name)
            self.assertEqual((retry.returncode, retry.stderr), (0, ""))
            self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), before)

    def test_rename_rejects_names_of_active_and_staged_members(self):
        for row, proposed in (
            ({"name": "Staged", "import_token": "pending"}, " staged "),
            ({"name": "  Café  "}, " CAFE\u0301 "),
        ):
            with self.subTest(proposed=proposed):
                self.table.write_text(json.dumps({"crew": {"name": "旧名"}, "other": row}))
                original = self.table.read_bytes()
                self.assertIn("已有同名成员", self.run_cli("set", "crew", "--name", proposed, ok=False))
                self.assertEqual(self.table.read_bytes(), original)
                self.assertFalse(self.table.with_suffix(".json.bak").exists())

    def test_set_auto_handoff_only_changes_the_registered_member(self):
        rows = {
            "_note": "kept",
            "lead": {"backend": "tmux", "unknown": 3},
            "other": {"backend": "iterm", "auto_handoff": True},
            "pending": {"backend": "tmux", "import_token": "pending"},
        }
        self.table.write_text(json.dumps(rows))
        original = self.table.read_bytes()
        for key, value in (("pending", "on"), ("missing", "off"), ("lead", "invalid")):
            self.run_cli("set", key, "--auto-handoff", value, ok=False)
            self.assertEqual(self.table.read_bytes(), original)

        backup = self.table.with_suffix(".json.bak")
        self.assertEqual(self.run_cli("set", "lead", "--auto-handoff", "on"), "OK set lead")
        self.assertEqual(backup.read_bytes(), original)
        self.run_cli("set", "--auto-handoff", "on", "--", "lead")
        self.assertEqual(backup.read_bytes(), original, "a repeated value must not replace the backup")
        rows["lead"]["auto_handoff"] = True
        self.assertEqual(json.loads(self.table.read_text()), rows)
        self.run_cli("set", "lead", "--auto-handoff", "off")
        rows["lead"]["auto_handoff"] = False
        self.assertEqual(json.loads(self.table.read_text()), rows)

    def test_handoff_percent_sets_and_clears_without_touching_other_fields(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("fleet_member", SCRIPTS / "fleet-member.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for bad in (9, 96, "40", 40.5, True, False):
            with self.assertRaises(module.MemberError):
                module.handoff_percent(bad)
        self.assertEqual(module.handoff_percent(40), 40)

        rows = {
            "_note": "kept",
            "lead": {"backend": "tmux", "name": "舰长", "auto_handoff": True, "unknown": 3},
            "other": {"backend": "iterm", "handoff_percent": 20},
        }
        self.table.write_text(json.dumps(rows))
        original = self.table.read_bytes()
        for bad in ("9", "96", "40.5", "true", '"40"', "40.0"):
            self.assertIn("整数", self.run_cli("set", "lead", "--handoff-percent", bad, ok=False))
            self.assertEqual(self.table.read_bytes(), original)
            self.assertIn("整数", self.run_cli("set", "--team-handoff-percent", bad, ok=False))
            self.assertEqual(self.table.read_bytes(), original)

        self.assertEqual(self.run_cli("set", "lead", "--handoff-percent", "40"), "OK set lead")
        saved = json.loads(self.table.read_text())
        rows["lead"]["handoff_percent"] = 40
        self.assertEqual(saved, rows)
        backup = self.table.with_suffix(".json.bak").read_bytes()
        parked = self.table.read_bytes()
        self.assertEqual(self.run_cli("set", "lead", "--handoff-percent", "40"), "OK set lead")
        self.assertEqual(self.table.read_bytes(), parked)
        self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), backup)
        self.assertEqual(self.run_cli("set", "lead", "--handoff-percent", "clear"), "OK set lead")
        rows["lead"].pop("handoff_percent")
        self.assertEqual(json.loads(self.table.read_text()), rows)
        cleared = self.table.read_bytes()
        self.assertEqual(self.run_cli("set", "lead", "--handoff-percent", "clear"), "OK set lead")
        self.assertEqual(self.table.read_bytes(), cleared)

        self.assertEqual(self.run_cli("set", "--team-handoff-percent", "30"), "OK set team")
        team = json.loads(self.table.read_text())
        self.assertEqual(team["_handoff_percent"], 30)
        self.assertEqual(team["lead"], rows["lead"])
        self.assertEqual(team["other"], rows["other"])
        self.assertEqual(team["_note"], "kept")
        self.assertEqual(self.run_cli("set", "--team-handoff-percent", "clear"), "OK set team")
        self.assertNotIn("_handoff_percent", json.loads(self.table.read_text()))
        self.assertIn("单独设", self.run_cli(
            "set", "lead", "--team-handoff-percent", "40", ok=False,
        ))
        self.assertEqual(json.loads(self.table.read_text())["lead"], rows["lead"])

    def test_set_cwd_stores_an_existing_absolute_folder_and_leaves_the_table_alone_otherwise(self):
        first = self.root / "first"
        nested = self.root / "nested" / "second"
        first.mkdir()
        nested.mkdir(parents=True)
        self.run_cli(*self.captain_args("lead"), "--cwd", str(first))
        self.assertEqual(self.run_cli("set", "lead", "--cwd", str(nested.parent / "." / "second")), "OK set lead")
        raw = json.loads(self.table.read_text())
        self.assertEqual(raw["lead"]["cwd"], str(nested))
        self.assertEqual(raw["lead"]["role"], "captain")
        parked = self.table.read_bytes()
        self.assertEqual(self.run_cli("set", "lead", "--cwd", str(nested)), "OK set lead")
        self.assertEqual(self.table.read_bytes(), parked)
        for bad in (self.root / "missing", "", "   "):
            self.assertIn("工作目录不存在", self.run_cli("set", "lead", "--cwd", str(bad), ok=False))
        self.assertEqual(self.table.read_bytes(), parked)
        self.assertIn("找不到", self.run_cli("set", "missing", "--cwd", str(first), ok=False))
        self.assertIn("单独设", self.run_cli("set", "--team-handoff-percent", "40", "--cwd", str(first), ok=False))
        self.assertEqual(self.table.read_bytes(), parked)

    def test_set_role_makes_one_secretary_and_clears_main(self):
        self.run_cli(*self.captain_args("lead"), "--main")
        self.run_cli(
            "add", "--key", "aide", "--name", "舰员甲", "--role", "crew",
            "--captain", "lead", "--cmd", "codex",
        )
        self.assertIn("请指定", self.run_cli("set", "lead", ok=False))
        self.assertEqual(self.run_cli("set", "lead", "--role", "secretary"), "OK set lead")
        raw = json.loads(self.table.read_text())
        self.assertEqual(raw["lead"]["role"], "secretary")
        self.assertNotIn("main", raw["lead"])
        self.assertEqual(raw["aide"]["captain"], "lead")
        parked = self.table.read_bytes()
        self.assertEqual(self.run_cli("set", "lead", "--role", "secretary"), "OK set lead")
        self.assertEqual(self.table.read_bytes(), parked)
        self.assertIn("已经有书记", self.run_cli("set", "aide", "--role", "secretary", ok=False))
        self.assertEqual(self.table.read_bytes(), parked)
        self.assertEqual(json.loads(self.table.read_text())["aide"]["role"], "crew")

    def test_set_role_lifts_crew_off_its_captain(self):
        self.run_cli(*self.captain_args("lead"))
        self.run_cli(
            "add", "--key", "aide", "--name", "舰员甲", "--role", "crew",
            "--captain", "lead", "--cmd", "codex",
        )
        self.assertEqual(self.run_cli("set", "aide", "--role", "secretary"), "OK set aide")
        raw = json.loads(self.table.read_text())
        self.assertEqual(raw["aide"]["role"], "secretary")
        self.assertNotIn("captain", raw["aide"])
        self.assertEqual(raw["lead"]["role"], "captain")

    def test_legacy_table_and_byte_exact_backup(self):
        old = b'\xef\xbb\xbf{"_note":"kept","captain":{"cmd":"claude","session":"legacy"},\r\n'
        old += b'"worker":{"name":"legacy worker","cmd":"codex","unknown":3}}\r\n'
        self.table.write_bytes(old)
        self.assertIn("  worker", self.run_cli("list"))
        self.assertIn("名下还有舰员", self.run_cli("remove", "captain", ok=False))
        self.run_cli(*self.captain_args("new-lead"))
        self.assertEqual(self.table.with_suffix(".json.bak").read_bytes(), old)
        raw = json.loads(self.table.read_text())
        self.assertEqual(raw["_note"], "kept")
        self.assertEqual(raw["captain"]["session"], "legacy")
        self.assertEqual(raw["worker"]["unknown"], 3)
        self.assertNotIn("role", raw["captain"])

    def test_concurrent_adds(self):
        processes = [
            subprocess.Popen([*self.cli, *self.captain_args(key)], env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for key in ("first", "second")
        ]
        for process in processes:
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, (stdout, stderr))
        self.assertEqual(set(json.loads(self.run_cli("list", "--json"))), {"first", "second"})
        self.assertEqual(len(json.loads(self.table.with_suffix(".json.bak").read_text())), 1)

    def test_attach_start_brief_and_stop_use_registered_session(self):
        # Stub the tmux socket endpoint and composer; run the actual CLI and lifecycle script.
        scripts = self.root / "scripts"
        shutil.copytree(SCRIPTS / "tmux", scripts / "tmux")
        shutil.copy2(SCRIPTS / "fleet-member.py", scripts)
        shutil.copy2(SCRIPTS / "fleet_roster.py", scripts)
        shutil.copy2(SCRIPTS / "fleet_features.py", scripts)
        (scripts / "lib").mkdir()
        shutil.copy2(SCRIPTS / "lib/isolation_guard.py", scripts / "lib")
        shutil.copy2(SCRIPTS / "lib/member_rules.py", scripts / "lib")
        shutil.copy2(SCRIPTS / "lib/kill_audit.py", scripts / "lib")
        sender = scripts / "send-to-tmux.sh"
        sender.write_text(
            '#!/bin/bash\n[ "$1" = "--" ] || exit 2\n'
            'printf "%s\\n" "$2" "$3" "$4" > "$FLEET_HOME/brief-log"\n'
        )
        self.cli = [sys.executable, str(scripts / "fleet-member.py")]
        tmux = self.root / "tmux"
        tmux.write_text(
            '#!/bin/bash\nshift 2\nprintf "%s\\n" "$*" >> "$FLEET_HOME/tmux-log"\n'
            'case "$1:$3" in\n'
            '  has-session:=other-session) exit 0;;\n'
            '  has-session:*) exit 1;;\n'
            '  list-panes:-t) printf "4312|0|0\\n";;\n'
            '  kill-session:=other-session) exit 0;;\n'
            '  *) exit 2;;\nesac\n'
        )
        tmux.chmod(0o755)
        self.env.update(FLEET_TMUX=str(tmux), FLEET_TMUX_SOCKET=str(self.root / "mock.sock"))
        self.run_cli(*self.captain_args("lead"))
        attach = ["add", "--key", "crew", "--name", "crew", "--role", "crew", "--captain", "lead"]
        self.assertIn("检查 tmux 会话", self.run_cli(*attach, "--attach", "missing", ok=False))
        self.assertEqual(self.run_cli(*attach, "--attach", "other-session", "--start", "--brief", "检查样例"),
                         "OK add crew")
        row = json.loads(self.run_cli("list", "--json"))["crew"]
        self.assertEqual(row["session"], "other-session")
        self.assertNotIn("cmd", row)
        self.assertEqual((self.home / "brief-log").read_text().splitlines(), [
            "other-session", "检查样例", "检查样例",
        ])
        self.assertEqual(self.run_cli("remove", "crew", "--stop"), "OK remove crew")
        self.assertEqual((self.home / "tmux-log").read_text().splitlines(), [
            "has-session -t =missing", "has-session -t =other-session", "has-session -t =other-session",
            "list-panes -s -t =other-session: -F #{pane_pid}|#{window_linked}|#{pane_dead}",
            "kill-session -t =other-session",
        ])
        row, = map(json.loads, (self.home / ".audit/kill.log").read_text().splitlines())
        self.assertEqual((row["member"], row["pids"], row["action"]), ("crew", [4312], "kill-session"))

    def test_failed_start_preserves_registration_and_reports_it(self):
        self.env["FLEET_TMUX"] = str(self.root / "missing-tmux")
        self.assertIn("已登记 lead，启动会话失败", self.run_cli(
            *self.captain_args("lead"), "--start", ok=False,
        ))

        tmux = self.root / "tmux"
        tmux.write_text('#!/bin/bash\n[ "$3" = "new-session" ]\n')
        tmux.chmod(0o755)
        self.env["FLEET_TMUX"] = str(tmux)
        self.assertIn("tmux 未确认已创建会话", self.run_cli(
            *self.captain_args("other-lead"), "--start", ok=False,
        ))
        self.assertEqual(set(json.loads(self.run_cli("list", "--json"))), {"lead", "other-lead"})

    def test_targeted_launch_arguments_preserve_cwd_and_command(self):
        tmux = self.root / "tmux"
        tmux.write_text(
            '#!/bin/bash\nshift 2\n[ "$1" = "has-session" ] && exit 1\n'
            'printf "%s\\0" "$@" >> "$FLEET_HOME/tmux-args"\n'
            "if [ \"$1\" = new-session ]; then echo '4321|$4|%44|4322|0|0'; else echo alive; fi\n"
        )
        tmux.chmod(0o755)
        self.env.update(FLEET_TMUX=str(tmux), FLEET_TMUX_SOCKET=str(self.root / "mock.sock"), SHELL="/bin/bash")
        self.run_cli(*self.captain_args("lead"))
        cwd = self.root / "crew's work"
        cwd.mkdir()
        command = "printf 'a\\tb'\nprintf c"
        self.run_cli(
            "add", "--key", "crew", "--name", "crew", "--role", "crew", "--captain", "lead",
            "--cmd", command, "--cwd", str(cwd), "--start",
        )
        args = (self.home / "tmux-args").read_bytes().decode().rstrip("\0").split("\0")
        launch = shlex.split(args[args.index("if-shell") + 5])
        self.assertEqual(launch[launch.index("respawn-pane"):launch.index("run-shell")-1], [
            "respawn-pane", "-k", "-t", "%44", "-c", str(cwd),
            "python3", str(SCRIPTS / "tmux/launch_env.py"),
            "/bin/bash", "-lc", command,
        ])

    def test_start_from_inside_tmux_targets_new_session_and_clears_caller_tmux_env(self):
        tmux = self.root / "tmux"
        tmux.write_text(
            '#!/bin/bash\nshift 2\n[ "$1" = "has-session" ] && exit 1\n'
            'if [ "$1" = "new-session" ]; then\n'
            '  printf "%s|%s\\n" "${TMUX-}" "${TMUX_PANE-}" > "$FLEET_HOME/tmux-env"\n'
            "  echo '4321|$4|%44|4322|0|0'\n"
            'else\n  echo alive\nfi\n'
            'printf "%s\\0" "$@" >> "$FLEET_HOME/tmux-args"\n'
        )
        tmux.chmod(0o755)
        self.env.update(
            FLEET_TMUX=str(tmux),
            FLEET_TMUX_SOCKET=str(self.root / "mock.sock"),
            SHELL="/bin/bash",
            TMUX="/tmp/fleet,123,0",
            TMUX_PANE="%0",
        )
        self.run_cli("add", "--key", "secretary", "--name", "书记", "--role", "secretary", "--cmd", "claude")
        self.run_cli(
            "add", "--key", "codex-crew", "--name", "Codex舰员", "--role", "crew",
            "--captain", "secretary", "--cmd", "codex", "--start",
        )
        self.assertEqual((self.home / "tmux-env").read_text().strip(), "|")
        args = (self.home / "tmux-args").read_bytes().decode().rstrip("\0").split("\0")
        start = args.index("new-session")
        self.assertEqual(args[start + args[start:].index("-s") + 1], "codex-crew")
        verify = args.index("if-shell")
        self.assertEqual(args[verify:verify + 4], ["if-shell", "-F", "-t", "%44"])
        self.assertIn("#{==:#{pane_pid},4322}", args[verify + 4])
        launch = shlex.split(args[verify + 5])
        respawn = launch.index("respawn-pane")
        self.assertEqual(launch[respawn:respawn + 4], ["respawn-pane", "-k", "-t", "%44"])
        check = launch.index("run-shell")
        self.assertEqual(launch[check:check + 3], ["run-shell", "-t", "%44"])



class JoinTabSnapshotTests(unittest.TestCase):
    def read_from_child(self, program, timeout):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            from sessions import member_transcript
        with subprocess.Popen([sys.executable, "-c", program], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, start_new_session=True) as proc:
            with patch.object(member_transcript, "start_tab_reader", return_value=proc) as start, \
                    patch.object(member_transcript, "TAB_TIMEOUT", timeout):
                try:
                    return member_transcript.read_iterm_tabs_once()
                finally:
                    start.assert_called_once_with()
                    self.assertIsNotNone(proc.returncode)

    def test_one_request_then_eof_before_join_returns(self):
        program = r"""
import json, sys
assert sys.stdin.buffer.read() == b"identity\n"
print(json.dumps([["tab", "tty"]]))
"""
        self.assertEqual(self.read_from_child(program, 3), [["tab", "tty"]])

    def test_unresponsive_reader_is_reaped_before_join_fails(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.read_from_child("import time; time.sleep(30)", 0.15)


class JoinTests(unittest.TestCase):
    """join finds its own iTerm2 tab and agent; tested in-process with a fake process tree."""

    def setUp(self):
        import argparse
        import importlib.util
        spec = importlib.util.spec_from_file_location("fleet_member_join", SCRIPTS / "fleet-member.py")
        self.member = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.member)
        self.argparse = argparse
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "fleet-table.json"
        self.enter = contextlib.ExitStack()
        self.addCleanup(self.enter.close)
        self.enter.enter_context(patch.dict(os.environ, {"HOME": temporary.name, "FLEET_HOME": temporary.name,
                                                        "FLEET_TABLE": str(self.path)}))
        from sessions import current_iterm
        self.current = current_iterm
        self.api = current_iterm.fleet_import
        self.tabs = self.enter.enter_context(patch.object(current_iterm.terminal, "read_iterm_tabs_once"))
        self.tab = str(uuid.UUID(int=1)).upper()
        self.old_tab = str(uuid.UUID(int=1 << 96)).upper()

    def complete_agent(self, agent):
        if not agent or "session" not in agent:
            return agent
        tty = agent.get("tty", "tty-new")
        return dict(tty=tty, proof=agent["session"], process_iterm=agent["iterm"],
                    tabs=[(agent["iterm"], tty)], procs=[]) | agent

    def join(self, agent, **options):
        args = self.argparse.Namespace(role="captain", captain=None, name=None, key=None, brief=None, main=False)
        vars(args).update(options)
        table, previous = self.member.read_table(self.path)
        self.member.join(args, self.path, table, self.member.member_rows(table), previous,
                         agent=self.complete_agent(agent))
        return args.key, json.loads(self.path.read_text())

    def caller(self, command, environment=None, *, tty="tty-new", shell_tty="tty-new", agent_tty="tty-new", tabs=()):
        vendor = command.split()[0]
        process = self.api.Process
        procs = [
            process(31, 31, 30, tty, "", "python3", "python3 fleet-member.py", 30),
            process(30, 30, 30, shell_tty, "", "sh", "sh -c command", 20),
            process(20, 20, 30, agent_tty, "", vendor, command, 10),
            process(10, 10, 30, "tty-new", "", "login", "login", 1),
        ]
        self.tabs.return_value = [(self.tab, "tty-new")] if tabs == () else tabs
        env = {key: value for key, value in os.environ.items() if key != "CODEX_THREAD_ID"}
        env.update(ITERM_SESSION_ID=self.old_tab, **(environment or {}))
        with patch.object(self.api, "Processes") as processes, \
                patch.object(self.current.os, "getpid", return_value=31), \
                patch.object(self.current.terminal, "process_iterm_session", return_value=self.old_tab), \
                patch.dict(os.environ, env, clear=True):
            processes.return_value.list.return_value = procs
            processes.return_value.files.return_value = ("/new", [])
            return self.current.calling_agent()

    def test_finds_tab_and_agent_from_process_tree(self):
        agent = self.caller("claude --resume sample")
        self.assertEqual((agent["iterm"], agent["tty"], agent["process_iterm"], agent["session"]),
                         (self.tab, "tty-new", self.old_tab, "sample"))

    def test_detached_command_shell_uses_its_agent_tty(self):
        for command in ("claude --resume sample", "cursor-agent --resume sample"):
            with self.subTest(command=command):
                agent = self.caller(command, tty="??", shell_tty="??")
                self.assertEqual((agent["iterm"], agent["tty"], agent["session"]),
                                 (self.tab, "tty-new", "sample"))

    def test_agent_without_tty_or_process_chain_crossing_tty_is_refused(self):
        for options in (
            {"agent_tty": "??"},
            {"tty": "??", "agent_tty": "??", "shell_tty": "??"},
            {"tty": "??", "shell_tty": "tty-away"},
            {"tty": "tty-away", "shell_tty": "??"},
        ):
            with self.subTest(options=options):
                self.tabs.reset_mock()
                with self.assertRaises(self.member.MemberError):
                    self.caller("claude --resume sample", **options)
                self.tabs.assert_not_called()

    def test_join_from_inside_tmux_still_targets_the_calling_pane(self):
        # Independent of the module fixture: a test that means "inside tmux" sets the pair itself.
        socket = str(self.path.parent / "fleet.sock")
        self.path.write_text(json.dumps({"member-crew": {"name": "舰员", "backend": "tmux", "role": "crew"}}))
        calls = []

        def call(*args):
            calls.append(args)
            return self.argparse.Namespace(returncode=0, stdout=f"91|{socket}|member-crew\n")

        tools = self.argparse.Namespace(Tmux=lambda: self.argparse.Namespace(call=call))
        with patch.dict(os.environ, {"TMUX": f"{socket},91,0", "TMUX_PANE": "%0", "FLEET_TMUX_SOCKET": socket}), \
                patch.object(self.member, "importer", return_value=tools), \
                patch.object(self.member, "bind_member") as bind:
            self.assertEqual(self.cli_join(dict(iterm=self.tab)), "OK join member-crew")
        self.assertEqual(calls, [("display-message", "-p", "-t", "%0", "#{pid}|#{socket_path}|#{session_name}")])
        self.assertEqual(bind.call_args.kwargs["key"], "member-crew")

    def test_add_agy_iterm_stores_the_conversation_it_found(self):
        sid = str(uuid.uuid4())
        args = self.argparse.Namespace(
            key="crew-sample", name="样例舰员", role="captain", captain=None, iterm=self.tab,
            cmd=None, attach=None, agent_session=None, original_cmd="agy", env_file=None,
            import_token=None, cwd=None, brief=None, main=False, start=False,
        )
        table, previous = {}, None
        with patch("sessions.member_activity.discover_agy_session", return_value=sid) as found:
            self.member.add(args, self.path, table, {}, previous)
        found.assert_called_once_with(self.tab)
        self.assertEqual(table["crew-sample"]["agent_session"], sid)

    def test_registers_once_then_follows_a_new_conversation(self):
        agent = dict(iterm=self.tab, vendor="claude", session="aaaabbbb-0000", name="样例舰长", cwd="/work", cmd="claude")
        key, table = self.join(agent)
        self.assertEqual(key, "claude-aaaabbbb")
        self.assertEqual(table[key], {"name": "样例舰长", "backend": "iterm", "role": "captain",
                                      "agent_session": "aaaabbbb-0000", "iterm": self.tab, "cmd": "claude", "cwd": "/work"})
        key2, table = self.join({**agent, "session": "ccccdddd-2222"})
        self.assertEqual((key2, len(table), table[key]["agent_session"]), (key, 1, "ccccdddd-2222"))

    def test_crew_under_a_captain_and_needs_a_name(self):
        captain = dict(iterm=self.tab, vendor="claude", session="aaaabbbb-0000", name="样例舰长", cwd="/work", cmd="claude")
        self.join(captain)
        crew = dict(iterm=self.tab.replace("0001", "0002"), vendor="codex", session="eeeeffff-3333", name=None, cwd="/w", cmd="codex")
        with self.assertRaises(self.member.MemberError):
            self.join(crew, role="crew", captain="claude-aaaabbbb")
        key, table = self.join(crew, role="crew", captain="样例舰长", name="样例舰员")
        self.assertEqual((table[key]["role"], table[key]["captain"], table[key]["name"]), ("crew", "claude-aaaabbbb", "样例舰员"))

    def test_joining_again_with_a_role_moves_the_member(self):
        lead = dict(iterm=self.tab, vendor="claude", session="aaaabbbb-0000", name="书记", cwd="/work", cmd="claude")
        key, table = self.join(lead, role=None)
        self.assertEqual(table[key]["role"], "captain", "no --role on first join means captain")
        key, table = self.join(lead, role=None)
        self.assertEqual(table[key]["role"], "captain", "joining again without --role keeps the role")
        key, table = self.join(lead, role="secretary")
        self.assertEqual((len(table), table[key]["role"]), (1, "secretary"))
        other = dict(iterm=self.tab.replace("0001", "0003"), vendor="claude", session="ccccdddd-2222", name="样例舰长",
                     cwd="/w", cmd="claude")
        other_key, table = self.join(other, role=None, main=True)
        self.assertTrue(table[other_key]["main"])
        with self.assertRaises(self.member.MemberError):
            self.join(other, role="crew", captain="不存在")
        _, table = self.join(other, role="crew", captain="书记")
        self.assertEqual((table[other_key]["role"], table[other_key]["captain"]), ("crew", key))
        self.assertNotIn("main", table[other_key])
        _, table = self.join(other, role="captain")
        self.assertEqual(table[other_key]["role"], "captain")
        self.assertNotIn("captain", table[other_key])

    def test_join_promotes_in_table_directory_without_fleet_home(self):
        os.environ.pop("FLEET_HOME")  # setUp restores the environment after the test.
        agent = dict(iterm=self.tab, vendor="claude", session="sample", name="Sample",
                     cwd=str(self.path.parent), cmd="claude")
        self.path.write_text(json.dumps({"lead": {"role": "captain"}}))
        key, _ = self.join(agent, role="crew", captain="lead")
        work = self.path.parent / "captains" / key
        self.assertFalse(work.exists())
        _, table = self.join(agent, role="captain")
        self.assertEqual(table[key]["role"], "captain")
        self.assertEqual(table[key]["cwd"], agent["cwd"])
        self.assertEqual(os.readlink(work / "AGENTS.md"), "CLAUDE.md")

    def test_secretary_joins_and_crew_can_report_to_it(self):
        lead = dict(iterm=self.tab, vendor="claude", session="aaaabbbb-0000", name="书记", cwd="/work", cmd="claude")
        key, table = self.join(lead, role="secretary")
        self.assertEqual(table[key]["role"], "secretary")
        crew = dict(iterm=self.tab.replace("0001", "0002"), vendor="codex", session="eeeeffff-3333", name=None, cwd="/w", cmd="codex")
        crew_key, table = self.join(crew, role="crew", captain="书记", name="样例舰员")
        self.assertEqual(table[crew_key]["captain"], key)

    def cli_join(self, agent, *options, ok=True):
        with patch.object(self.current, "calling_agent", return_value=self.complete_agent(agent)), \
                patch.object(sys, "argv", ["fleet-member", "join", *options]), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.member.main(), 0 if ok else 1, output.getvalue())
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        return lines[0]

    def resumed(self, vendor="codex"):
        self.new_tab = str(uuid.UUID(int=(10 << 96) + 2)).upper()
        self.agent = dict(iterm=self.new_tab, vendor=vendor, session="conversation-a",
                          name=None, cwd="/new", cmd=vendor)
        self.row = dict(backend="iterm", iterm=self.tab, agent_session=self.agent["session"],
                        name="旧名", role="crew", captain="lead", tty="stale", cwd="/old",
                        cmd=vendor + " --resume conversation-a", brief="职责", handoff_percent=75,
                        auto_handoff=True, vendor=vendor)
        self.table = {"old-key": self.row, "lead": {"role": "captain"}, "_handoff_percent": 80}
        self.path.write_text(json.dumps(self.table))
        self.agent.update(tabs=[(self.new_tab, "tty-new")], tty="tty-new")

    def old_processes(self, *commands):
        self.agent["tabs"].append((self.tab, "tty-old"))
        processes = self.enter.enter_context(patch.object(self.api, "Processes")).return_value
        processes.list.return_value = [
            self.api.Process(i, i, i, "tty-old", "", cmd.split()[0], cmd)
            for i, cmd in enumerate(commands, 1)
        ]
        processes.files.return_value = ("/old", [])
        self.agent.update(processes=processes, procs=processes.list.return_value)
        return processes

    def assert_refused(self, *fragments):
        original = self.path.read_bytes()
        output = self.cli_join(self.agent, ok=False)
        self.assertTrue(output.startswith("ERR "), output)
        for fragment in fragments:
            self.assertIn(fragment, output)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.path.with_suffix(".json.bak").exists())
        return output

    def test_rebind_closed_tab_preserves_member_settings_and_is_idempotent(self):
        self.resumed()
        original = self.path.read_bytes()
        result = self.cli_join(self.agent, "--role", "captain", "--key", "old-key", "--name", "新名", "--main")
        self.assertEqual(result, f"OK rebind old-key {self.tab[:8]}→{self.new_tab[:8]}")
        expected = {**self.row, "iterm": self.new_tab, "tty": "tty-new", "cwd": "/new", "cmd": "codex"}
        self.assertEqual(json.loads(self.path.read_bytes()), {**self.table, "old-key": expected})
        self.assertEqual(self.cli_join(self.agent, "--key", "old-key"), "OK join old-key")
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), original)

    def test_rebind_old_tab_running_same_session_is_refused(self):
        for vendor, command in (("claude", "claude --resume conversation-a"),
                                ("codex", "codex resume conversation-a"),
                                ("cursor-agent", "cursor-agent -p --resume conversation-a")):
            with self.subTest(vendor=vendor):
                self.resumed(vendor)
                self.old_processes(command)
                self.assert_refused("旧窗口", "still running this session")

    def test_codex_still_holds_thread_despite_different_resume_argument(self):
        self.resumed()
        sid = str(uuid.UUID(int=1010101))
        self.agent["session"] = sid
        self.row["agent_session"] = sid.upper()
        self.path.write_text(json.dumps(self.table))
        processes = self.old_processes("codex resume original-thread")
        root = self.path.parent / "codex-home"
        with patch.dict(os.environ, {"CODEX_HOME": str(root)}):
            paths = [str(root / "sessions" / ("rollout-example-" + thread + ".jsonl"))
                     for thread in (sid, str(uuid.UUID(int=2)))]
            processes.files.return_value = ("/old", paths)
            self.assert_refused("旧窗口", "still running this session")

    def test_thread_environment_cannot_hide_a_session_still_running_in_the_old_tab(self):
        self.resumed()
        self.agent.update(proof=self.agent["session"], session="unverified-thread")
        self.old_processes("codex resume conversation-a")
        self.assert_refused("旧窗口", "still running this session")

    def test_legacy_iterm_session_can_move_but_tmux_registration_is_protected(self):
        self.resumed()
        self.row["session"] = self.row.pop("agent_session")
        self.row["iterm"] = self.tab[:8]
        self.path.write_text(json.dumps(self.table))
        self.assertTrue(self.cli_join(self.agent).startswith("OK rebind old-key "))

        self.resumed()
        self.row.update(backend="tmux", session="tmux-pane")
        del self.row["iterm"]
        self.path.write_text(json.dumps(self.table))
        saved = self.path.read_bytes()
        self.assertIn("no iTerm binding", self.cli_join(self.agent, ok=False))
        self.assertEqual(saved, self.path.read_bytes())

    def test_explicit_key_collision_names_its_owner(self):
        self.resumed()
        self.agent.update(session="another-thread", name="新成员")
        saved = self.path.read_bytes()
        output = self.cli_join(self.agent, "--key", "old-key", ok=False)
        self.assertIn("成员 old-key 与当前终端或代理进程不符", output)
        self.assertEqual(saved, self.path.read_bytes())
        self.tabs.assert_not_called()

    def test_live_old_tab_running_another_session_allows_rebind(self):
        self.resumed()
        self.old_processes("codex resume another-conversation")
        self.assertTrue(self.cli_join(self.agent).startswith("OK rebind old-key "))

    def test_old_codex_launcher_with_identified_child_can_release_tab(self):
        self.resumed()
        processes = self.old_processes("node /opt/bin/codex", "codex resume different-thread")
        launcher, child = processes.list.return_value
        self.agent["procs"] = [launcher, replace(child, ppid=launcher.pid)]
        self.assertTrue(self.cli_join(self.agent).startswith("OK rebind old-key "))

    def test_occupied_destination_is_refused_even_when_listed_first(self):
        self.resumed()
        other = dict(iterm=self.new_tab[:8].lower(), agent_session="other", role="captain")
        self.path.write_text(json.dumps({"other-key": other, **self.table}))
        self.assertEqual(self.assert_refused("registered to other-key"),
                         "ERR 当前窗口已登记在 other-key 名下，请核对窗口。 "
                         "This window is registered to other-key. Check the tab.")
        self.tabs.assert_not_called()

    def test_stale_process_window_rebinds_only_original_row_once(self):
        self.resumed("claude")
        neighbor = dict(iterm=self.old_tab, name="邻居", backend="iterm")
        self.table["neighbor"] = neighbor
        self.path.write_text(json.dumps(self.table))
        original = self.path.read_bytes()
        self.agent.update(process_iterm=self.tab, name=self.row["name"],
                          tabs=[(self.new_tab, "tty-new"), (self.old_tab, "tty-other")])
        with contextlib.redirect_stderr(io.StringIO()) as events:
            self.assertTrue(self.cli_join(self.agent, "--key", "old-key").startswith("OK rebind old-key "))
            self.assertEqual(self.cli_join(self.agent), "OK join old-key")
        self.assertEqual(events.getvalue(), f"窗号改绑 {self.tab}→{self.new_tab}\n")
        self.assertEqual(json.loads(self.path.read_text()), {
            **self.table, "old-key": {**self.row, "iterm": self.new_tab},
        })
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), original)

    def test_unknown_explicit_key_and_namesake_do_not_create_a_row(self):
        self.resumed()
        self.agent.update(session="unrelated-thread", name="旧名")
        original = self.path.read_bytes()
        self.assertIn("找不到已登记成员：absent", self.cli_join(self.agent, "--key", "absent", ok=False))
        self.assert_refused("已有同名成员 old-key，请用 --key")
        self.assertEqual(self.path.read_bytes(), original)

    def test_proved_owner_is_joined_regardless_of_unused_name(self):
        self.resumed("claude")
        self.row["iterm"] = self.new_tab
        self.table["other"] = {"name": "Another member"}
        self.path.write_text(json.dumps(self.table))
        original = self.path.read_bytes()
        self.agent["name"] = "ANOTHER MEMBER"
        for options in ((), ("--name", "another member")):
            with self.subTest(options=options):
                self.assertEqual(self.cli_join(self.agent, *options), "OK join old-key")
                self.assertEqual(self.path.read_bytes(), original)
                self.assertFalse(self.path.with_suffix(".json.bak").exists())

    def test_new_join_rejects_canonical_namesake_in_staged_row(self):
        self.resumed()
        self.agent.update(session="unrelated-thread", name="CAFE\u0301")
        self.table["staged"] = {"name": "Café", "import_token": "pending"}
        self.path.write_text(json.dumps(self.table))
        self.assert_refused("已有同名成员 staged，请用 --key")

    def test_unresolved_old_tab_and_neighbor_win_no_claim(self):
        self.resumed("claude")
        self.agent.update(process_iterm=self.tab, tabs=[(self.new_tab, "tty-new"), (self.tab, None)])
        self.assert_refused("无法核实旧窗口")
        self.agent["tabs"].pop()
        self.table["neighbor"] = dict(iterm=self.new_tab, name="邻居", backend="iterm")
        self.path.write_text(json.dumps(self.table))
        self.assert_refused("已登记在 neighbor")

    def test_shared_old_process_window_is_refused(self):
        self.resumed("claude")
        self.agent["process_iterm"] = self.tab
        with patch.object(self.current.terminal, "process_tabs",
                          return_value=[(self.tab, "tty-new"), (self.tab, "tty-neighbor")]):
            self.assert_refused("旧窗号对应多个终端")

    def test_unverified_thread_environment_cannot_claim_a_member(self):
        self.resumed()
        self.agent.update(proof=None)
        self.assert_refused("会话号与成员登记冲突")

    def test_duplicate_live_tty_and_unavailable_snapshot_are_refused(self):
        for snapshot in ([(self.tab, "tty-new"), (self.old_tab, "tty-new")], None, []):
            with self.subTest(snapshot=snapshot):
                with self.assertRaises(self.member.MemberError):
                    self.caller("claude --resume sample", tabs=snapshot)
        self.tabs.side_effect = subprocess.TimeoutExpired("snapshot", 3)
        with self.assertRaisesRegex(self.member.MemberError, "无法核实"):
            self.caller("claude --resume sample")

    def test_two_concurrent_joins_only_write_once(self):
        self.path.write_text("{}\n")
        original = self.path.read_bytes()
        agent = self.complete_agent(dict(iterm=self.tab, vendor="claude", session="concurrent",
                                         name="新标签", cwd="/work", cmd="claude"))
        with patch.object(self.current, "calling_agent", return_value=agent), \
                patch.object(sys, "argv", ["fleet-member", "join"]), \
                contextlib.redirect_stdout(io.StringIO()) as output, ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(self.member.main) for _ in range(2)]
            self.assertEqual([call.result(timeout=5) for call in calls], [0, 0])
        self.assertEqual(output.getvalue().splitlines(), ["OK join claude-concurre"] * 2)
        table = json.loads(self.path.read_text())
        self.assertEqual(list(table), ["claude-concurre"])
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), original)

    def test_unverified_window_or_session_is_refused(self):
        self.resumed()
        with patch.object(self.current, "calling_agent", side_effect=self.member.MemberError("无法核实快照")), \
                patch.object(sys, "argv", ["fleet-member", "join"]), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            original = self.path.read_bytes()
            self.assertEqual(self.member.main(), 1)
            self.assertIn("无法核实快照", output.getvalue())
            self.assertEqual(self.path.read_bytes(), original)
        self.old_processes("codex")
        self.assert_refused("无法核实", "Could not verify")

    def test_two_sessions_with_same_time_prefix_leave_existing_keys_in_place(self):
        self.resumed()
        legacy = dict(self.row, agent_session="abcd1234-first")
        old_key = "codex-abcd1234"
        self.path.write_text(json.dumps({old_key: legacy}))
        self.agent.update(session="abcd1234-second", name="新舰员")
        base = "codex-" + self.new_tab[:8].lower()
        self.assertEqual(self.cli_join(self.agent), f"OK join {base}")
        same_prefix = str(uuid.UUID(int=uuid.UUID(self.new_tab).int + 1))
        self.agent.update(iterm=same_prefix, session="abcd1234-third", name="另一个新舰员",
                          tabs=[(same_prefix, "tty-new")])
        self.assertEqual(self.cli_join(self.agent), f"OK join {base}-2")
        self.assertEqual(self.cli_join(self.agent), f"OK join {base}-2")
        rows = json.loads(self.path.read_bytes())
        self.assertEqual(set(rows), {old_key, base, base + "-2"})
        self.assertEqual(rows[old_key], legacy)
        self.tabs.assert_not_called()

    def test_codex_thread_and_cursor_chat_are_resolved_from_caller(self):
        thread = str(uuid.UUID(int=123))
        for vendor, cmd, environment, expected in (
            ("codex", "codex", {"CODEX_THREAD_ID": thread}, thread),
            ("codex", "codex resume other-thread", {}, "other-thread"),
            ("cursor-agent", "cursor-agent -p --resume cursor-chat", {"CODEX_THREAD_ID": thread}, "cursor-chat"),
        ):
            with self.subTest(cmd=cmd):
                agent = self.caller(cmd, environment)
                self.assertEqual((agent["vendor"], agent["session"]), (vendor, expected))
                if cmd == "codex":
                    self.assertIsNone(agent["proof"])


if __name__ == "__main__":
    unittest.main()
