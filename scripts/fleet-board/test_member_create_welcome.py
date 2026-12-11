"""SEC-TOKEN-TEXT: the board's welcome gives complete check-in commands and never leaks a raw placeholder."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import member_create
from test_member_create_fixes import FAKE_OPENCODE, MemberCreateFixBase

RULE = "舰队文件夹里负责人的私有文件不要读"
OWNER_FILES = (".fleet-board.json", "owner-chat.jsonl", "ask-inbox.jsonl", "dispatch.log", ".send-feed.jsonl")


def placeholders(text):
    return set(re.findall(r"\{\{([a-z]+)\}\}", text))


class WelcomeTemplate(unittest.TestCase):
    def test_both_templates_use_the_same_complete_set(self):
        zh = (member_create.SKILL / "onboarding-first-message.md").read_text(encoding="utf-8")
        en = (member_create.SKILL / "onboarding-first-message.en.md").read_text(encoding="utf-8")
        self.assertEqual(placeholders(zh), placeholders(en))
        self.assertIn("checkin", placeholders(zh))
        # Check in before reading the guide; the commands come first.
        for text in (zh, en):
            self.assertLess(text.index("{{list}}"), text.index("{{checkin}}"))
            self.assertLess(text.index("{{checkin}}"), text.index("{{skill}}"))
            for name in OWNER_FILES:
                self.assertIn(name, text)
        self.assertIn(RULE, zh)

    def test_onboarding_guides_carry_the_rule_under_step_zero(self):
        for name, heading, step in (("SKILL.md", "**负责人的文件不要读**", "1. **读交接**"),
                                    ("SKILL.en.md", "**Do not read the owner's files**", "1. **Read the handoff:**")):
            text = (member_create.SKILL / name).read_text(encoding="utf-8")
            self.assertLess(text.index("\n0. "), text.index(heading))
            self.assertLess(text.index(heading), text.index(step))
            for owner_file in OWNER_FILES:
                self.assertIn(owner_file, text)

    def test_render_refuses_anything_left_unfilled(self):
        values = dict(name="甲", key="k")
        self.assertEqual(member_create.render_welcome("{{name}} {{key}}", values), "甲 k")
        # Values are inserted once; braces inside a value are not placeholders.
        self.assertEqual(member_create.render_welcome("{{name}}", dict(name="{{key}}")), "{{key}}")
        for template in ("{{name}} {{missing}}", "{{ name }}", "{{Name}}", "{{name}", "x }} {{name}}",
                         "{{name}}}", "{{{name}}", "{{name}} {", "} {{name}}"):
            with self.subTest(template=template):
                with self.assertRaises(member_create.Problem) as caught:
                    member_create.render_welcome(template, values)
                self.assertEqual(caught.exception.reason, "welcome_failed")


class WelcomeOverBoard(MemberCreateFixBase):
    LEAD = {"lead": {"name": "lead", "role": "captain", "backend": "tmux"}}

    def setUp(self):
        super().setUp()
        self.table.write_text(json.dumps(self.LEAD), encoding="utf-8")

    def sent_welcome(self):
        submitted = [json.loads(line) for line in self.submitted_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(submitted), 1)
        path = Path(submitted[0].removeprefix("完整读 ").partition(" 照做。")[0])
        return path.read_text(encoding="utf-8")

    def test_crew_welcome_is_complete_and_workspace_carries_the_rule(self):
        self.write_executable("opencode", FAKE_OPENCODE)
        body = dict(request_id="tt-crew", name="文案甲", role="crew", vendor="opencode", captain="lead")
        self.assertEqual(self.api("create", body)[0], 202)
        result = self.done("tt-crew")
        self.assertEqual(result["code"], "OK", result)
        text = self.sent_welcome()
        self.assertNotIn("{{", text)
        self.assertNotIn("}}", text)
        checkin = shlex.join(["env", "FLEET_HOME=" + str(self.root), sys.executable,
                              str(member_create.SCRIPTS / "relay/local-say.py"), "--from", "文案甲",
                              "--to", "负责人", "文案甲 已就位，开始读上任指南"])
        self.assertIn(checkin + "\n", text)
        self.assertIn("<你的回复>", text)
        self.assertIn(RULE, text)
        key = next(k for k, row in json.loads(self.table.read_text(encoding="utf-8")).items()
                   if row.get("name") == "文案甲")
        self.assertIn(f"成员键是 {key}", text)
        work = self.root / "workspaces" / key
        self.assertIn("负责人的文件不要读", (work / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertEqual(os.readlink(work / "AGENTS.md"), "CLAUDE.md")

    def test_unfilled_placeholder_stops_before_anything_is_created(self):
        self.write_executable("opencode", FAKE_OPENCODE)
        skill = Path(tempfile.mkdtemp(dir=self.home))
        shutil.copy(member_create.SKILL / "SKILL.md", skill / "SKILL.md")
        (skill / "onboarding-first-message.md").write_text("你是{{name}}，先跑 {{unknown}}\n", encoding="utf-8")
        with patch.object(member_create, "SKILL", skill):
            self.assertEqual(self.api("create", dict(request_id="tt-raw", name="文案乙", role="crew",
                                                     vendor="opencode", captain="lead"))[0], 202)
            result = self.done("tt-raw")
        self.assertEqual((result["code"], result["reason"]), ("FAILED", "welcome_failed"), result)
        self.assertFalse(self.submitted_log.exists())
        self.assertEqual(json.loads(self.table.read_text(encoding="utf-8")), self.LEAD)
        self.assertFalse((self.root / "workspaces").exists() and any((self.root / "workspaces").iterdir()))


if __name__ == "__main__":
    unittest.main()
