"""Regression tests for member creation rollback, name/key rules, model/effort, and fields."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

import server
import member_create
import member_ops as ops
import member_terminal as terminal
from test_member_create_fixes import FAKE_OPENCODE, MemberCreateFixBase


class MemberCreateRuleTests(MemberCreateFixBase):
    def test_welcome_preserves_an_existing_send_draft_on_rollback_and_success(self):
        self.write_executable("opencode", FAKE_OPENCODE)
        drafts = self.root / ".send-drafts"
        drafts.mkdir()
        digest = hashlib.sha256(b"same-key").hexdigest()
        original = drafts / digest
        for request_id, hold, expected_code in (("hold-welcome", "1", "FAILED"), ("send-welcome", "0", "OK")):
            with self.subTest(request_id=request_id), patch.dict(os.environ, FLEET_SEND_HOLD_DRAFT=hold):
                original.write_bytes(b"OLD-DRAFT-KEEP")
                self.assertEqual(self.api("create", dict(request_id=request_id, name="same-key",
                                                        role="captain", vendor="opencode"))[0], 202)
                result = self.done(request_id)
                self.assertEqual(result["code"], expected_code, result)
                if expected_code == "FAILED":
                    self.assertEqual(result["reason"], "welcome_failed")
                records = [p.name for p in drafts.iterdir() if not p.name.endswith(".lock")]
                self.assertEqual(records, [digest])
                self.assertEqual(original.read_bytes(), b"OLD-DRAFT-KEEP")

    def test_nm06_exact_rollback_preserves_existing_user_and_sibling_artifacts(self):
        # Set up an existing sibling member and its files/drafts/welcome/session to ensure zero collateral impact.
        sibling_cap = self.root / "captains/sibling"
        sibling_cap.mkdir(parents=True)
        (sibling_cap / "CLAUDE.md").write_text("sibling guide\n", encoding="utf-8")
        sibling_ws = self.root / "workspaces/sib-crew"
        sibling_ws.mkdir(parents=True)
        (sibling_ws / "work.txt").write_text("keep\n", encoding="utf-8")
        drafts = self.root / ".send-drafts"
        drafts.mkdir(parents=True)
        sib_draft = drafts / hashlib.sha256(b"sibling").hexdigest()
        sib_draft.write_text("sibling draft", encoding="utf-8")
        welcomes = self.root / ".welcome-messages"
        welcomes.mkdir(parents=True)
        sib_welcome = welcomes / "sibling-aaaaaaaaaaaa.md"
        sib_welcome.write_text("sibling welcome", encoding="utf-8")
        tmux = terminal.fleet.Tmux()
        self.assertEqual(tmux.call("new-session", "-d", "-s", "sibling", "sleep 60").returncode, 0)
        self.table.write_text(json.dumps({
            "sibling": {"name": "sibling", "role": "captain", "backend": "tmux", "cwd": str(sibling_cap)}
        }), encoding="utf-8")

        # 1) Crew with default folder fails at launch -> default workspaces/<key> removed.
        self.write_executable("codex", "#!/bin/sh\nexit 1\n")
        self.assertEqual(
            self.api("create", dict(request_id="nm06-crew", name="fail-crew", role="crew",
                                    captain="sibling", vendor="codex"))[0],
            202,
        )
        res = self.done("nm06-crew")
        self.assertEqual(res["code"], "FAILED", res)
        self.assertEqual(res["reason"], "launch_failed", res)
        self.assertFalse((self.root / "workspaces/fail-crew").exists(),
                         "newly created default crew workspace must be rolled back")

        # 2) Captain with default folder fails at launch -> default captains/<key> + templates removed.
        self.assertEqual(
            self.api("create", dict(request_id="nm06-cap", name="fail-cap", role="captain", vendor="codex"))[0],
            202,
        )
        res = self.done("nm06-cap")
        self.assertEqual(res["code"], "FAILED", res)
        self.assertFalse((self.root / "captains/fail-cap").exists(),
                         "newly created default captain folder and templates must be rolled back")

        # 3) Pre-existing captain folder with user file -> folder & user file stay, only newly added templates removed.
        pre_dir = self.root / "captains/pre-cap"
        pre_dir.mkdir(parents=True)
        user_note = pre_dir / "notes.txt"
        user_note.write_text("do not delete", encoding="utf-8")
        self.assertEqual(
            self.api("create", dict(request_id="nm06-pre", name="pre-cap", role="captain", vendor="codex"))[0],
            202,
        )
        res = self.done("nm06-pre")
        self.assertEqual(res["code"], "FAILED", res)
        self.assertTrue(pre_dir.is_dir())
        self.assertEqual(user_note.read_text(encoding="utf-8"), "do not delete")
        self.assertFalse((pre_dir / "CLAUDE.md").exists(), "newly created CLAUDE.md must be rolled back")
        self.assertFalse((pre_dir / "AGENTS.md").exists(), "newly created AGENTS.md symlink must be rolled back")
        self.assertFalse((pre_dir / "战例集").exists(), "newly created case folder must be rolled back")

        # 4) User-chosen cwd (for both crew and captain) and its files are never deleted on failure.
        user_cwd = self.home / "user-picked"
        user_cwd.mkdir()
        keep_file = user_cwd / "keep.txt"
        keep_file.write_text("precious", encoding="utf-8")
        self.assertEqual(
            self.api("create", dict(request_id="nm06-user-crew", name="user-crew", role="crew",
                                    captain="sibling", vendor="codex", cwd=str(user_cwd)))[0],
            202,
        )
        self.assertEqual(self.done("nm06-user-crew")["code"], "FAILED")
        self.assertTrue(user_cwd.is_dir())
        self.assertEqual(keep_file.read_text(encoding="utf-8"), "precious")

        # 5) OpenCode welcome failure cleans up this creation's welcome file and send draft.
        # Fake opencode that becomes ready but refuses to echo the pasted prompt (causes welcome_failed).
        stubborn_oc = (
            "#!/usr/bin/env python3\n"
            "import sys, time\n"
            "sys.stdout.write('\\n┃  Ask anything...\\n\\n  tab agents  ctrl+p commands\\n')\n"
            "sys.stdout.flush()\n"
            "time.sleep(60)\n"
        )
        self.write_executable("opencode", stubborn_oc)
        self.assertEqual(
            self.api("create", dict(request_id="nm06-oc-fail", name="oc-fail", role="captain",
                                    vendor="opencode"))[0],
            202,
        )
        oc_res = self.done("nm06-oc-fail")
        self.assertEqual(oc_res["code"], "FAILED", oc_res)
        self.assertFalse((self.root / "captains/oc-fail").exists())
        self.assertEqual([p.name for p in welcomes.iterdir()], ["sibling-aaaaaaaaaaaa.md"],
                         "failed member welcome file must be removed while sibling welcome stays")
        self.assertFalse((drafts / hashlib.sha256(b"oc-fail").hexdigest()).exists(),
                         "failed member send draft must be removed")

        # 6) Sibling member's files, drafts, session, and roster entry are completely untouched.
        self.assertEqual((sibling_cap / "CLAUDE.md").read_text(encoding="utf-8"), "sibling guide\n")
        self.assertEqual((sibling_ws / "work.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertEqual(sib_draft.read_text(encoding="utf-8"), "sibling draft")
        self.assertEqual(sib_welcome.read_text(encoding="utf-8"), "sibling welcome")
        self.assertIsNotNone(tmux.session("sibling"))
        self.assertEqual(list(json.loads(self.table.read_text(encoding="utf-8")).keys()), ["sibling"])

    def test_nm07_name_validation_duplicate_and_cjk_key_hyphenation(self):
        self.write_executable("codex", "#!/bin/sh\nexec " +
                              shlex.join([sys.executable, str(ops.SCRIPTS / "tmux/demo-agent.py")]) + "\n")
        self.table.write_text(json.dumps({
            "alpha": {"name": "Alpha", "role": "captain", "backend": "tmux"},
            "cn": {"name": " 测试员 ", "role": "captain", "backend": "tmux"},
            "pending-row": {"name": "PendingOnly", "role": "captain", "backend": "tmux", "import_token": "a" * 32},
        }), encoding="utf-8")

        # Invalid names -> 400 invalid_field field=name.
        for idx, bad in enumerate(["", "   ", "a" * 41, "bad\tname", "bad\nname", "!!!@@@###", " --- ", "（）"]):
            with self.subTest(bad=bad):
                self.assertEqual(
                    self.api("create", dict(request_id=f"nm07-bad-{idx}", name=bad, role="captain", vendor="codex")),
                    (400, {"error": "invalid_field", "field": "name"}),
                )

        # Duplicate names (trimmed, case-insensitive) against existing non-import rows -> 409 duplicate_name.
        for idx, dup in enumerate(["alpha", "  ALPHA  ", "测试员", "  测试员"]):
            with self.subTest(dup=dup):
                self.assertEqual(
                    self.api("create", dict(request_id=f"nm07-dup-{idx}", name=dup, role="captain", vendor="codex")),
                    (409, {"error": "duplicate_name", "field": "name"}),
                )

        # Import placeholder rows must NOT block duplicate_name.
        self.assertIsInstance(
            member_create.validate(
                dict(name="PendingOnly", role="captain", vendor="codex"),
                json.loads(self.table.read_text(encoding="utf-8")),
                ops.members,
            ),
            str,
        )

        # Boundary valid names pass validation.
        for ok_name in ("a", "a" * 40, "123", "测-1!"):
            with self.subTest(ok_name=ok_name):
                self.assertIsInstance(
                    member_create.validate(
                        dict(name=ok_name, role="captain", vendor="codex"),
                        json.loads(self.table.read_text(encoding="utf-8")),
                        ops.members,
                    ),
                    str,
                )

        # CJK key hyphenation and ASCII preservation.
        self.assertEqual(member_create.new_key("测试Codex一号", set()), "ce-shi-codex-yi-hao")
        self.assertEqual(member_create.new_key("假总舰长", set()), "jia-zong-jian-zhang")
        self.assertEqual(member_create.new_key("Codex测试2号", set()), "codex-ce-shi-2-hao")
        self.assertEqual(member_create.new_key("lead", set()), "lead")
        self.assertEqual(member_create.new_key("My Agent 2", set()), "my-agent-2")
        self.assertEqual(member_create.new_key("假总舰长", {"jia-zong-jian-zhang"}), "jia-zong-jian-zhang-2")

    def test_nm08_model_effort_defaults_and_roster_persistence(self):
        import board

        def write_recorder(name):
            script = (
                "#!/bin/sh\n"
                'python3 -c \'import json, os, sys; from pathlib import Path; '
                'Path(os.environ["FAKE_LOG"]).write_text(json.dumps(sys.argv[1:]))\' "$@"\n'
                "exec " + shlex.join([sys.executable, str(ops.SCRIPTS / "tmux/demo-agent.py")]) + "\n"
            )
            self.write_executable(name, script)

        write_recorder("claude")
        write_recorder("codex")
        self.write_executable("opencode", "#!/bin/sh\nexit 0\n")

        # Claude default efforts follow ~/.claude/settings.json model (haiku=[], opus=5 levels, else 3 levels).
        claude_dir = self.home / ".claude"
        claude_dir.mkdir(exist_ok=True)
        self.assertEqual(member_create.models("claude")["default"], ["low", "medium", "high"])
        (claude_dir / "settings.json").write_text(json.dumps({"model": "claude-opus-5-5[1m]"}), encoding="utf-8")
        self.assertEqual(member_create.models("claude")["default"], ["low", "medium", "high", "xhigh", "max"])
        (claude_dir / "settings.json").write_text(json.dumps({"model": "haiku"}), encoding="utf-8")
        self.assertEqual(member_create.models("claude")["default"], [])
        (claude_dir / "settings.json").write_text(json.dumps({"model": "sonnet"}), encoding="utf-8")

        # Codex default efforts follow $CODEX_HOME/config.toml model in models_cache.json.
        codex_home = self.home / ".codex"
        codex_home.mkdir(exist_ok=True)
        (codex_home / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-fast", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]},
            {"slug": "gpt-default", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"},
                                            {"effort": "high"}, {"effort": "xhigh"}]},
        ]}), encoding="utf-8")
        # Without config.toml, default falls back to first listed model's efforts.
        self.assertEqual(member_create.models("codex")["default"], ["low", "high"])
        (codex_home / "config.toml").write_text(
            'model = "gpt-default"\n[mcp_servers.computer-use]\ncommand = "fixture"\n', encoding="utf-8")
        self.assertEqual(member_create.models("codex")["default"], ["low", "medium", "high", "xhigh"])
        # OpenCode models() segment stays untouched.
        self.assertEqual(member_create.models("opencode"), {"default": []})

        # 1) Default model + explicit effort: saves effort, omits model in roster and argv.
        self.assertEqual(
            self.api("create", dict(request_id="nm08-cl-def", name="cl-def", role="captain",
                                    vendor="claude", seat="main", effort="low"))[0],
            202,
        )
        res = self.done("nm08-cl-def")
        self.assertEqual(res["code"], "OK", res)
        self.assertEqual(json.loads(self.submitted_log.read_text(encoding="utf-8")), ["--effort", "low"])
        row = json.loads(self.table.read_text(encoding="utf-8"))["cl-def"]
        self.assertNotIn("model", row)
        self.assertEqual(row.get("effort"), "low")

        # 2) Explicit model + effort for Codex -> saved in roster and exposed by board.terminal_members.
        self.submitted_log.unlink(missing_ok=True)
        self.assertEqual(
            self.api("create", dict(request_id="nm08-cx-exp", name="cx-exp", role="captain",
                                    vendor="codex", model="gpt-fast", effort="high"))[0],
            202,
        )
        res = self.done("nm08-cx-exp")
        self.assertEqual(res["code"], "OK", res)
        self.assertEqual(
            json.loads(self.submitted_log.read_text(encoding="utf-8")),
            [
                "--model", "gpt-fast", "-c", 'model_reasoning_effort="high"',
                "-c", "plugins.computer-use@openai-bundled.enabled=false",
                "-c", "plugins.unified-computer-use@openai-bundled.enabled=false",
                "-c", "plugins.browser@openai-bundled.enabled=false",
                "-c", "mcp_servers.computer-use.enabled=false",
            ],
        )
        row = json.loads(self.table.read_text(encoding="utf-8"))["cx-exp"]
        self.assertEqual(row.get("model"), "gpt-fast")
        self.assertEqual(row.get("effort"), "high")
        members_by_key = {m["key"]: m for m in board.terminal_members(self.table)}
        self.assertEqual(members_by_key["cx-exp"].get("model"), "gpt-fast")

        # 3) Explicit model + effort for Claude -> saved in roster and exposed by board.terminal_members.
        self.submitted_log.unlink(missing_ok=True)
        self.assertEqual(
            self.api("create", dict(request_id="nm08-cl-exp", name="cl-exp", role="captain",
                                    vendor="claude", seat="main", model="sonnet", effort="medium"))[0],
            202,
        )
        res = self.done("nm08-cl-exp")
        self.assertEqual(res["code"], "OK", res)
        row = json.loads(self.table.read_text(encoding="utf-8"))["cl-exp"]
        self.assertEqual(row.get("model"), "sonnet")
        self.assertEqual(row.get("effort"), "medium")
        members_by_key = {m["key"]: m for m in board.terminal_members(self.table)}
        self.assertEqual(members_by_key["cl-exp"].get("model"), "sonnet")

    def test_nm09_nm10_validation_field_attribution_and_stage_codes(self):
        self.write_executable("claude", "#!/bin/sh\nexec " +
                              shlex.join([sys.executable, str(ops.SCRIPTS / "tmux/demo-agent.py")]) + "\n")
        base = dict(request_id="nm10-x", name="valid-one", role="captain", vendor="claude", seat="main")

        # Unknown top-level keys stay form-level (no field).
        self.assertEqual(self.api("create", dict(base, request_id="nm10-unk", extra="1")),
                         (400, {"error": "invalid_field"}))

        # Every attributable validation error returns its exact field.
        cases = [
            ("nm10-role", dict(role="invalid"), (400, {"error": "invalid_field", "field": "role"})),
            ("nm10-vendor", dict(vendor="missing-cli"), (400, {"error": "invalid_field", "field": "vendor"})),
            ("nm10-cap-miss", dict(captain="missing"), (400, {"error": "invalid_parent", "field": "captain"})),
            ("nm10-crew-nocap", dict(role="crew"), (400, {"error": "invalid_parent", "field": "captain"})),
            ("nm10-model", dict(model="nope"), (400, {"error": "invalid_model", "field": "model"})),
            ("nm10-effort", dict(effort="nope"), (400, {"error": "invalid_effort", "field": "effort"})),
            ("nm10-cwd-rel", dict(cwd="relative/path"), (400, {"error": "invalid_cwd", "field": "cwd"})),
            ("nm10-cwd-miss", dict(cwd=str(self.home / "does-not-exist")),
             (400, {"error": "invalid_cwd", "field": "cwd"})),
            ("nm10-seat", dict(seat="third"), (400, {"error": "invalid_field", "field": "seat"})),
            ("nm10-cwd-type", dict(cwd=123), (400, {"error": "invalid_field", "field": "cwd"})),
            ("nm10-vendor-ctl", dict(vendor="claude\n"), (400, {"error": "invalid_field", "field": "vendor"})),
        ]
        for rid, patch_body, expected in cases:
            with self.subTest(rid=rid):
                self.assertEqual(self.api("create", dict(base, request_id=rid, **patch_body)), expected)

        # Async stage failure codes: all 5 <step>_failed + terminal_exited + trust_required.
        for step in ("register", "launch", "ready", "welcome", "finish"):
            with self.subTest(step=step):
                def fake_run(cmd, *a, **kw):
                    cur = cmd[2] if len(cmd) > 2 else ""
                    if cur == step:
                        return subprocess.CompletedProcess(cmd, 1, "", "ERR boom\n")
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with patch.object(member_create.subprocess, "run", side_effect=fake_run):
                    with self.assertRaises(member_create.Problem) as ctx:
                        member_create.create(self.table, base, "/bin/true", "k1", lambda _s: None)
                    self.assertEqual(ctx.exception.body["error"], f"{step}_failed")

        for code in ("terminal_exited", "trust_required"):
            with self.subTest(code=code):
                def fake_code(cmd, *a, **kw):
                    cur = cmd[2] if len(cmd) > 2 else ""
                    if cur == "ready":
                        return subprocess.CompletedProcess(cmd, 1, f"CODE {code}\n", "ERR detail\n")
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with patch.object(member_create.subprocess, "run", side_effect=fake_code):
                    with self.assertRaises(member_create.Problem) as ctx:
                        member_create.create(self.table, base, "/bin/true", "k2", lambda _s: None)
                    self.assertEqual(ctx.exception.body["error"], code)


if __name__ == "__main__":
    unittest.main()
