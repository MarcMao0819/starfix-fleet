import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from lib import member_rules


class MemberTreeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.fleet = self.home / "fleet"
        self.fleet.mkdir()
        self.table = self.fleet / "fleet-table.json"
        self.env = dict(os.environ, HOME=tmp.name, FLEET_HOME=str(self.fleet), FLEET_TABLE=str(self.table),
                        FLEET_TMUX_SOCKET=str(self.home / "tmux.sock"), CODEX_HOME=str(self.home / ".codex"))
        for name in ("TMUX", "TMUX_PANE"):
            self.env.pop(name, None)

    def cli(self, *args, script="fleet-member.py", success=True, data=None):
        result = subprocess.run([sys.executable, SCRIPTS / script, *args], env=self.env,
                                input=data, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def add(self, key, role, *args, **kwargs):
        return self.cli("add", "--cmd=codex", "--key=" + key, "--name=" + key, "--role=" + role,
                        *args, **kwargs)

    def test_tree_and_refused_mutations_preserve_roster(self):
        self.add("lead", "captain")
        self.add("clerk", "secretary")
        self.add("second", "deputy", "--captain=lead")
        self.add("worker", "crew", "--captain=second")
        for parent in ("missing", "second", "worker", "clerk"):
            before = self.table.read_bytes()
            self.assertIn("总舰长", self.add("bad", "deputy", "--captain=" + parent, success=False).stdout)
            self.assertEqual(before, self.table.read_bytes())
        self.assertIn("总舰长", self.add("bad", "deputy", success=False).stdout)
        self.assertIn("    worker", self.cli("list").stdout)
        for args in [("remove", "lead"), ("remove", "second"), ("set", "lead", "--role=deputy", "--captain=second"),
                     ("set", "second", "--role=captain"), ("set", "second", "--role=crew", "--captain=lead")]:
            self.assertIn("名下还有", self.cli(*args, success=False).stdout)
        self.cli("set", "worker", "--role=crew", "--captain=clerk")
        self.cli("set", "second", "--role=captain")
        self.assertNotIn("captain", json.loads(self.table.read_bytes())["second"])
        self.cli("set", "second", "--role=deputy", "--captain=lead")
        self.cli("remove", "second")

    def test_native_default_folder_and_imported_cwd(self):
        self.add("lead", "captain")
        self.assertEqual(json.loads(self.table.read_bytes())["lead"]["cwd"], str(self.fleet / "captains/lead"))
        for key, role, parent, base in [("second", "deputy", "lead", "captains"), ("worker", "crew", "second", "workspaces")]:
            args = ["register", "--key=" + key, "--token=" + "a" * 32, "--role=" + role, "--name=" + key,
                    "--captain=" + parent, "--command=codex", "--default-folder", "--cwd=" + str(self.home / "unused")]
            self.cli(*args, script="fleet-create-session.py")
            self.assertEqual(json.loads(self.table.read_bytes())[key]["cwd"], str(self.fleet / base / key))
        self.assertFalse((self.home / "unused").exists())
        source = dict(key="clerk", name="Clerk", role="secretary", iterm="fixture-tab", action="register",
                      cwd=str(self.home), original_cmd="codex")
        self.cli("apply", "-", "--json", script="fleet-import.py", data=json.dumps([source]))
        self.assertEqual(json.loads(self.table.read_bytes())["clerk"]["cwd"], str(self.home))
        self.assertEqual(os.readlink(self.fleet / "captains/clerk/AGENTS.md"), "CLAUDE.md")
        source.update(key="imported", role="deputy", captain="lead", iterm="other-tab")
        work = self.fleet / "captains/imported"
        work.mkdir()
        (work / "AGENTS.md").write_text("keep")
        imported = self.cli("apply", "-", "--json", script="fleet-import.py", data=json.dumps([source]))
        self.assertIn("AGENTS.md", json.loads(imported.stdout)[0]["reason"])
        self.assertEqual((work / "AGENTS.md").read_text(), "keep")
        self.assertEqual(json.loads(self.table.read_bytes())["imported"]["captain"], "lead")

    def test_add_and_set_use_the_selected_table_directory(self):
        decoy = self.home / "decoy"
        decoy.mkdir()
        self.env["FLEET_HOME"] = str(decoy)
        self.add("lead", "captain")
        self.add("worker", "crew", "--captain=lead", "--default-folder")
        table = json.loads(self.table.read_bytes())
        for key, base in (("lead", "captains"), ("worker", "workspaces")):
            work = self.fleet / base / key
            self.assertEqual(table[key]["cwd"], str(work))
            self.assertTrue(work.is_dir())
        self.cli("set", "worker", "--role=captain")
        self.assertTrue((self.fleet / "captains/worker/CLAUDE.md").is_file())
        self.assertEqual(list(decoy.iterdir()), [])

    def test_templates_language_repeat_and_link_conflict(self):
        settings = self.home / "Library/Application Support/org.multi-agent-commander.fleet/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"language":"en"}')
        self.add("lead", "captain")
        work = self.fleet / "captains/lead"
        self.assertIn("200-line limit", (work / "CLAUDE.md").read_text())
        link = work / "AGENTS.md"
        self.assertEqual(os.readlink(link), "CLAUDE.md")
        guide = work / "CLAUDE.md"
        guide.write_text("keep")
        readme = work / member_rules.PRIVATE / "README.md"
        readme.write_text("keep too")
        link.unlink()
        link.symlink_to("different.md")
        self.cli("remove", "lead")
        self.assertIn("preserved", self.add("lead", "captain").stderr)
        self.assertEqual((os.readlink(link), guide.read_text(), readme.read_text()), ("different.md", "keep", "keep too"))
