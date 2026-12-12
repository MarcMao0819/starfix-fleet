"""Regression tests for member creation vendor seats, GLM/MiniMax, rollback, and rules."""
import hashlib
import importlib.util
import json
import io
import shlex
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import server
import member_create
import member_ops as ops
from test_member_create_fixes import FAKE_OPENCODE, MemberCreateFixBase


class MemberCreateVendorTests(MemberCreateFixBase):
    def test_opencode_profile_commands_are_pinned_and_registered(self):
        profiles = member_create.opencode_profiles
        exe = profiles.executable()
        exe.parent.mkdir(parents=True)
        exe.touch(mode=0o700)
        for profile, model in profiles.MODELS.items():
            prepared = member_create.precheck(dict(name="Test", role="captain", vendor="opencode", profile=profile))
            argv = shlex.split(prepared["command"])
            self.assertEqual(argv, [str(ops.SCRIPTS / "opencode/opencode"), "mini", "--standalone",
                                    "--profile", profile, "--model", model])
            self.assertIn(profile, prepared["name"])
            notice = subprocess.run([sys.executable, str(ops.SCRIPTS / "fleet-member.py"), "add",
                                     "--role=captain", "--key=" + profile, "--name=" + prepared["name"],
                                     "--cmd=" + prepared["command"], "--profile=" + profile, "--cwd=" + str(self.home)],
                                    capture_output=True)
            self.assertEqual(notice.returncode, 0, notice.stderr)
            row = json.loads(self.table.read_text())[profile]
            self.assertEqual((row["vendor"], row["profile"], row["auto_handoff"]), ("opencode", profile, False))

    def make_fake_claude_env_recorder(self):
        script = (
            "#!/bin/sh\n"
            'python3 -c \'import hashlib, json, os, sys; from pathlib import Path; '
            'tok = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"); '
            'Path(os.environ["FAKE_LOG"]).write_text(json.dumps({'
            '"cc_seat": os.environ.get("CC_SEAT"), '
            '"has_oauth": tok is not None, '
            '"oauth_sha256": hashlib.sha256(tok.encode()).hexdigest() if tok is not None else None, '
            '"argv": sys.argv[1:]}))\' "$@"\n'
            "exec " + shlex.join([sys.executable, str(ops.SCRIPTS / "tmux/demo-agent.py")]) + "\n"
        )
        self.write_executable("claude", script)

    def test_nm04_claude_options_validation_and_seat_launch(self):
        self.make_fake_claude_env_recorder()
        self.write_executable("opencode", FAKE_OPENCODE)
        status, opts = self.api("options")
        self.assertEqual(status, 200)
        by_id = {v["id"]: v for v in opts["vendors"]}
        self.assertEqual(by_id["claude"].get("seats"), ["main", "pro"])
        self.assertEqual(by_id["claude"].get("default_seat"), "pro")
        self.assertNotIn("seats", by_id["opencode"])
        self.assertNotIn("default_seat", by_id["opencode"])

        self.assertEqual(
            self.api("create", dict(request_id="nm04-bad-nonclaude", name="oc-s", role="captain",
                                    vendor="opencode", seat="pro")),
            (400, {"error": "invalid_field", "field": "seat"}),
        )
        self.assertEqual(
            self.api("create", dict(request_id="nm04-bad-seat", name="cl-s", role="captain",
                                    vendor="claude", seat="third")),
            (400, {"error": "invalid_field", "field": "seat"}),
        )

        # Default seat is pro: missing credential MUST fail launch_failed, never fall back to main.
        self.assertEqual(
            self.api("create", dict(request_id="nm04-missing-pro", name="cl-miss", role="captain", vendor="claude"))[0],
            202,
        )
        miss = self.done("nm04-missing-pro")
        self.assertEqual(miss["code"], "FAILED", miss)
        self.assertEqual(miss["reason"], "launch_failed", miss)
        self.assertFalse(self.submitted_log.exists(), "Claude must never start on main when pro token is missing")

        # Explicit seat=main works without ~/.claude-pro-token and clears inherited credentials.
        self.assertEqual(
            self.api("create", dict(request_id="nm04-main", name="cl-main", role="captain",
                                    vendor="claude", seat="main"))[0],
            202,
        )
        main_res = self.done("nm04-main")
        self.assertEqual(main_res["code"], "OK", main_res)
        main_env = json.loads(self.submitted_log.read_text(encoding="utf-8"))
        self.assertIsNone(main_env["cc_seat"])
        self.assertFalse(main_env["has_oauth"])
        table = json.loads(self.table.read_text(encoding="utf-8"))
        self.assertEqual(table["cl-main"]["seat"], "main")

        # Bad mode (0644) ~/.claude-pro-token must also refuse to launch on pro.
        token_value = "fixture-seat-two-credential"
        token_file = self.home / ".claude-pro-token"
        token_file.write_text(token_value + "\n", encoding="utf-8")
        token_file.chmod(0o644)
        self.submitted_log.unlink(missing_ok=True)
        self.assertEqual(
            self.api("create", dict(request_id="nm04-bad-perm", name="cl-perm", role="captain",
                                    vendor="claude", seat="pro"))[0],
            202,
        )
        perm_res = self.done("nm04-bad-perm")
        self.assertEqual(perm_res["code"], "FAILED", perm_res)
        self.assertEqual(perm_res["reason"], "launch_failed", perm_res)
        self.assertFalse(self.submitted_log.exists())

        # Proper 0600 token file: default seat (pro) launches with CC_SEAT=pro and token only in child env.
        token_file.chmod(0o600)
        self.assertEqual(
            self.api("create", dict(request_id="nm04-pro", name="cl-pro", role="captain", vendor="claude"))[0],
            202,
        )
        pro_res = self.done("nm04-pro")
        self.assertEqual(pro_res["code"], "OK", pro_res)
        pro_env = json.loads(self.submitted_log.read_text(encoding="utf-8"))
        self.assertEqual(pro_env["cc_seat"], "pro")
        self.assertTrue(pro_env["has_oauth"])
        self.assertEqual(pro_env["oauth_sha256"], hashlib.sha256(token_value.encode()).hexdigest())
        raw_table = self.table.read_text(encoding="utf-8")
        self.assertNotIn(token_value, raw_table)
        self.assertNotIn(token_value, json.dumps(pro_res))
        self.assertNotIn(token_value, json.dumps(pro_env["argv"]))
        self.assertEqual(json.loads(raw_table)["cl-pro"]["seat"], "pro")

    def test_nm05_glm_still_uses_its_codex_profile(self):
        self.write_executable("codex", "#!/bin/sh\nexec " + shlex.join(
            [sys.executable, str(ops.SCRIPTS / "tmux/demo-agent.py")]) + "\n")
        ids = [v["id"] for v in self.api("options")[1]["vendors"]]
        self.assertIn("codex", ids)
        self.assertNotIn("glm", ids)

        codex_home = self.home / ".codex"
        codex_home.mkdir(parents=True, exist_ok=True)
        (codex_home / "glm.config.toml").write_text('model = "glm-sample"\n', encoding="utf-8")
        ids = [v["id"] for v in self.api("options")[1]["vendors"]]
        self.assertLess(ids.index("codex"), ids.index("glm"))
        dispatch_log = self.home / "dispatch.log"
        with patch.dict("os.environ", DISPATCH_LOG=str(dispatch_log)):
            self.assertEqual(
                self.api("create", dict(request_id="nm05-glm", name="glm-one", role="captain", vendor="glm"))[0],
                202,
            )
            result = self.done("nm05-glm")
        self.assertEqual(result["code"], "OK", result)
        self.assertIn("\tglm-one\ttmux\tdelivered", dispatch_log.read_text(encoding="utf-8"))
        row = json.loads(self.table.read_text(encoding="utf-8"))["glm-one"]
        self.assertEqual(shlex.split(row["cmd"]),
                         [str(self.bin / "codex"), "-p", "glm", *ops.member_create.DISABLED_DESKTOP_TOOLS])
        self.assertEqual(row["display_vendor"], "GLM")
        self.assertNotIn("minimax_key_file", row)

    def write_minimax_opencode_config(self):
        config = self.home / ".config/opencode/opencode.jsonc"
        config.parent.mkdir(parents=True)
        config.write_text(
            '{"providers": {"minimax-cn-coding-plan": {"settings": {"apiKey": "{file:fixture-key}"},'
            ' "models": {"MiniMax-M4": {"name": "MiniMax-M4"}}},},}', encoding="utf-8")
        return config

    def test_minimax_options_require_opencode_and_its_minimax_provider(self):
        self.write_executable("codex", "#!/bin/sh\nexit 99\n")
        self.write_executable("opencode", FAKE_OPENCODE)
        codex_home = self.home / ".codex"
        codex_home.mkdir()
        (codex_home / "minimax.config.toml").write_text('model = "minimax-sample"\n', encoding="utf-8")
        key = self.home / ".local/share/minimax/api.key"
        key.parent.mkdir(parents=True)
        key.write_text("fixture-minimax-key\n", encoding="utf-8")
        key.chmod(0o600)

        def vendors():
            status, result = self.api("options")
            self.assertEqual(status, 200)
            return {item["id"]: item for item in result["vendors"]}

        with self.subTest("only the legacy configuration exists"):
            self.assertIn("opencode", vendors())
            self.assertNotIn("minimax", vendors())
        config = self.write_minimax_opencode_config()
        with self.subTest("OpenCode executable is missing"):
            which = member_create.shutil.which
            with patch.object(member_create.shutil, "which",
                              side_effect=lambda name, **kwargs: None if name == "opencode" else which(name, **kwargs)):
                self.assertNotIn("minimax", vendors())
        with self.subTest("the OpenCode configuration works without the legacy profile or key"):
            (codex_home / "minimax.config.toml").unlink()
            key.unlink()
            self.assertEqual(vendors().get("minimax"), {
                "id": "minimax", "default_model": "minimax-cn-coding-plan/MiniMax-M4",
                "models": [{"id": model, "efforts": []} for model in (
                    "default", "minimax-cn-coding-plan/MiniMax-M4", "minimax-cn-coding-plan/MiniMax-M3.1-Flash")],
            })
        config.unlink()
        with self.subTest("OpenCode is present but the MiniMax provider was removed"):
            self.assertNotIn("minimax", vendors())

    def test_minimax_default_and_explicit_models_use_opencode_and_register_the_name(self):
        self.write_minimax_opencode_config()
        legacy = dict(name="Previous MiniMax", role="captain", backend="tmux", vendor="codex",
                      display_vendor="MiniMax", minimax_key_file=True, cmd="codex -p minimax")
        self.table.write_text(json.dumps({"old-mm": legacy}), encoding="utf-8")
        fake = FAKE_OPENCODE.replace(
            '    log = Path(os.environ["FAKE_LOG"])',
            '    Path(os.environ["FAKE_LOG"]).with_suffix(".argv").write_text(json.dumps(sys.argv[1:]))\n'
            '    log = Path(os.environ["FAKE_LOG"])',
        ).replace("Sample OpenCode", "MiniMax-M4 · MiniMax Token Plan · ctrl+p menu")
        opencode = self.write_executable("opencode", fake)
        dispatch_log = self.home / "dispatch.log"
        for rid, name, selected, model, expected_name in (
            ("default", "mm-one", None, "MiniMax-M4", "mm-one（MiniMax）"),
            ("explicit", "MINIMAX sample", "M3.1-flash", "MiniMax-M3.1-Flash", "MINIMAX sample"),
        ):
            with self.subTest(model=model):
                self.submitted_log.unlink(missing_ok=True)
                body = dict(request_id=rid, name=name, role="captain", vendor="minimax")
                if selected is not None:
                    body["model"] = selected
                with patch.dict("os.environ", DISPATCH_LOG=str(dispatch_log)):
                    status, reply = self.api("create", body)
                    self.assertEqual(status, 202, reply)
                    result = self.done(rid)
                self.assertEqual(result["code"], "OK", result)
                self.assertIn(f"\t{result['member']}\ttmux\tdelivered", dispatch_log.read_text(encoding="utf-8"))
                rows = json.loads(self.table.read_text(encoding="utf-8"))
                self.assertEqual(rows["old-mm"], legacy)
                row = rows[result["member"]]
                model_id = "minimax-cn-coding-plan/" + model
                argv = ["mini", "--standalone", "--model", model_id]
                self.assertEqual(json.loads(self.submitted_log.with_suffix(".argv").read_text()), argv)
                self.assertEqual(shlex.split(row["cmd"]), [str(opencode), *argv])
                self.assertEqual((row["vendor"], row["name"], row["model"]), ("opencode", expected_name, model_id))
                self.assertEqual(row["backend"], "tmux")
                self.assertFalse({"display_vendor", "minimax_key_file", "import_token"} & row.keys())
                submitted = self.submitted_log.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(submitted), 1)
                line = json.loads(submitted[0])
                welcome = self.root / ".welcome-messages" / f"{result['member']}-{row['creation_id'][:12]}.md"
                self.assertTrue(line.startswith(f"完整读 {welcome.resolve()} 照做。"), line)
                self.assertIn(expected_name, welcome.read_text(encoding="utf-8"))

        self.assertEqual(self.api("create", dict(request_id="duplicate", name="MM-ONE（minimax）",
                                                role="captain", vendor="minimax")),
                         (409, {"error": "duplicate_name", "field": "name"}))

    def test_minimax_rejects_other_providers_and_codex_effort(self):
        self.write_minimax_opencode_config()
        self.write_executable("opencode", FAKE_OPENCODE)
        body = dict(name="preview", role="captain", vendor="minimax")
        for model in ("default", "M4", "MiniMax-M4", "minimax-cn-coding-plan/MiniMax-M4"):
            with self.subTest(model=model):
                prepared = member_create.precheck(dict(body, model=model))
                self.assertEqual(prepared["model"], "minimax-cn-coding-plan/MiniMax-M4")
        for field, value in (("model", "opencode-go/MiniMax-M4"), ("effort", "max")):
            with self.subTest(field=field):
                self.assertEqual(self.api("create", dict(body, request_id=field, **{field: value})),
                                 (400, {"error": f"invalid_{field}", "field": field}))
        self.assertEqual(self.api("create", dict(body, request_id="name", name="x" * 32)),
                         (400, {"error": "invalid_field", "field": "name"}))

    def test_legacy_minimax_codex_resume_keeps_its_exec_time_key(self):
        codex = self.write_executable("codex", '#!/bin/sh\nprintf "%s\\n" "$MINIMAX_API_KEY" "$@"\n')
        key = self.home / ".local/share/minimax/api.key"
        key.parent.mkdir(parents=True)
        key.write_text("fixture-legacy-key\n", encoding="utf-8")
        key.chmod(0o600)
        argv = ["resume", "fixture-session", "-p", "minimax"]
        cmd = [sys.executable, str(ops.SCRIPTS / "tmux/member_launch.py"), "codex", str(codex), *argv]
        with patch.dict("os.environ", FLEET_LOAD_MINIMAX_KEY="1"):
            resumed = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            key.unlink()
            missing = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(resumed.stdout.splitlines(), ["fixture-legacy-key", *argv])
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, "")

    def test_codex_family_multiline_welcome_uses_private_file(self):
        spec = importlib.util.spec_from_file_location(
            "fleet_create_session_welcome_test", ops.SCRIPTS / "fleet-create-session.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        message = "Welcome to this workspace.\nRead the instructions and confirm the roster."

        for vendor in ("codex", "glm", "minimax"):
            with self.subTest(vendor=vendor):
                prompt, keyword = mod.prepare_welcome(self.table, vendor, "a" * 32, vendor, message)
                welcome_path = self.root / ".welcome-messages" / f"{vendor}-{'a' * 12}.md"
                self.assertEqual(prompt, f"完整读 {welcome_path.resolve()} 照做。 {keyword}")
                self.assertEqual(welcome_path.read_text(encoding="utf-8"), message)
                self.assertEqual(welcome_path.stat().st_mode & 0o777, 0o600)
                short_prompt, _ = mod.prepare_welcome(self.table, "short", "a" * 32, vendor, "Hello")
                self.assertEqual(short_prompt, f"Hello {keyword}")

    def test_claude_welcome_stops_without_typing_in_trust_dialog(self):
        spec = importlib.util.spec_from_file_location("welcome_guard_test", ops.SCRIPTS / "fleet-create-session.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        key, token = "welcome-trust", "a" * 32
        self.table.write_text(json.dumps({key: dict(import_token=token, cwd=str(self.home), vendor="claude")}))
        received = self.home / "typed"
        fixture = (
            "import os,sys,tty; tty.setraw(0); "
            "print('Accessing workspace:\\r\\n' + sys.argv[1] + "
            "'\\r\\nQuick safety check: Is this a project you created or one you trust?"
            "\\r\\n❯ Yes, I trust this folder\\r\\n  No, exit', flush=True); "
            "data=os.read(0,1); open(sys.argv[2],'wb').write(data)"
        )
        tmux = mod.fleet.Tmux()
        result = tmux.call("new-session", "-d", "-s", key, "-e", "FLEET_IMPORT_TOKEN=" + token,
                           sys.executable, "-c", fixture, str(self.home), str(received))
        self.assertEqual(result.returncode, 0, result.stderr)
        for _ in range(100):
            if "Quick safety check" in tmux.call("capture-pane", "-p", "-t", key).stdout:
                break
            mod.time.sleep(0.02)
        else:
            self.fail("trust dialog did not render")
        args = SimpleNamespace(step="welcome", key=key, token=token, vendor="claude")
        with patch.dict("os.environ", FLEET_HOME=str(self.root)), patch.object(sys, "stdin", io.StringIO("welcome")), self.assertRaises(mod.StepFailure) as err:
            mod.run(args)
        self.assertEqual(err.exception.code, "trust_required")
        self.assertFalse(received.exists())

    def test_nm03_trust_dialog_retries_dropped_startup_navigation_key(self):
        spec = importlib.util.spec_from_file_location(
            "fleet_create_session_retry_test", ops.SCRIPTS / "fleet-create-session.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        work = self.home / "claude-retry-work"
        work.mkdir()
        token = "a" * 32
        frame_no = (
            "Accessing workspace:\n\n"
            f"{work}\n\n"
            "Quick safety check: Is this a project you created or one you trust?\n"
            " ❯ No, exit\n"
            "   Yes, I trust this folder\n"
            " Enter to confirm · Esc to cancel\n"
        )
        frame_yes = frame_no.replace(" ❯ No, exit\n   Yes, I trust this folder",
                                     "   No, exit\n ❯ Yes, I trust this folder")
        frame_idle = (
            " ▐▛███▛█   Claude Code\n"
            "────────────────────────────────────────\n"
            "❯ \n"
            "────────────────────────────────────────\n"
            "  ? for shortcuts\n"
        )

        class FakeTmux:
            def __init__(self):
                self.stage = "no"
                self.keys = []
                self.downs = 0

            def owned_pane(self, key, tok):
                return ["$1", "%1", "/dev/ttys1", "0", "0", "1", "1"] if tok == token else None

            def call(self, *args):
                if args[:1] == ("capture-pane",):
                    screen = {"no": frame_no, "yes": frame_yes, "idle": frame_idle}[self.stage]
                    return subprocess.CompletedProcess(args, 0, screen, "")
                return subprocess.CompletedProcess(args, 0, "", "")

            def send_trust_key(self, sid, pane_id, tok, key_name):
                self.keys.append(key_name)
                if key_name == "Down":
                    self.downs += 1
                    # Simulate Ink dropping the very first Down key before stdin mounts.
                    if self.downs >= 2 and self.stage == "no":
                        self.stage = "yes"
                elif key_name == "Enter" and self.stage == "yes":
                    self.stage = "idle"
                return True

        fake = FakeTmux()
        clock = [100.0]

        def fake_monotonic():
            return clock[0]

        def fake_sleep(dt):
            clock[0] += dt

        with patch.object(mod.time, "monotonic", fake_monotonic), patch.object(mod.time, "sleep", fake_sleep):
            mod.wait_for_prompt(fake, "cl-retry", token, "claude", str(work))
        self.assertEqual(fake.keys, ["Down", "Down", "Enter"])

        # A refused dialog must still abort immediately with zero keys.
        other = self.home / "other-work"
        other.mkdir()
        fake_refuse = FakeTmux()
        with patch.object(mod.time, "monotonic", fake_monotonic), patch.object(mod.time, "sleep", fake_sleep):
            with self.assertRaises(mod.StepFailure) as err:
                mod.wait_for_prompt(fake_refuse, "cl-retry", token, "claude", str(other))
        self.assertEqual(err.exception.code, "trust_required")
        self.assertEqual(fake_refuse.keys, [])


if __name__ == "__main__":
    unittest.main()
