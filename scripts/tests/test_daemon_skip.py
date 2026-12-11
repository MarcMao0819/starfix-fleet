"""Claude background helpers are not a second session in the same directory."""
import importlib.util
import shlex
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("fleet_import", SCRIPTS / "fleet-import.py")
fleet = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fleet
spec.loader.exec_module(fleet)

binding_spec = importlib.util.spec_from_file_location(
    "session_binding", SCRIPTS / "tmux/session_binding.py")
binding = importlib.util.module_from_spec(binding_spec)
binding_spec.loader.exec_module(binding)

from sessions import live_vendor

SID = "sample-session"
WORK = "/example/work"
OTHER_DIR = "/example/other"
RECORD = "/example/claude/projects/demo/sample-session.jsonl"


def proc(pid, argv, *, executable=None, tty="ttys010"):
    return fleet.Process(pid, pid, pid, tty, "start", executable or argv[0], shlex.join(argv), 1)


def activity_for(procs, dirs=None):
    dirs = dirs or {}
    return SimpleNamespace(
        by_pid={item.pid: item for item in procs},
        files={item.pid: (dirs.get(item.pid, WORK), ()) for item in procs},
    )


class FakeProcesses:
    def __init__(self, rows, dirs=None):
        self.rows = list(rows)
        self.dirs = dirs or {}

    def list(self):
        return list(self.rows)

    def files(self, pid):
        return self.dirs.get(pid, OTHER_DIR), []


class DaemonSkipTest(unittest.TestCase):
    def row(self, *, with_record=True):
        data = {"vendor": "claude", "cwd": WORK, "session": SID, "launch": ["claude"]}
        if with_record:
            data["record_path"] = RECORD
        return data

    def helper_procs(self):
        daemon = ["daemon", "run", "--json-path", "/example/daemon.json",
                  "--log-file", "/example/daemon.log", "--origin", "transient",
                  "--spawned-by", "fixture"]
        spare = ["bg-spare", "--bg-spare", "/example/claim.sock"]
        pty_host = ["bg-pty-host", "--socket", "/example/pty.sock"]
        serve = ["mcp", "serve"]
        argvs = [
            ["claude", *daemon],
            ["node", "/example/claude", *daemon],
            ["bun", "/example/claude.js", *daemon],
            ["python3", "/example/claude", *daemon],
            ["claude", *spare],
            ["node", "/example/claude", *spare],
            ["bun", "/example/claude.js", *spare],
            ["claude", *pty_host],
            ["node", "/example/claude", *pty_host],
            ["bun", "/example/claude.js", *pty_host],
            ["claude", *serve],
            ["node", "/example/claude", *serve],
            ["bun", "/example/claude.js", *serve],
        ]
        helpers = [proc(20 + index, argv) for index, argv in enumerate(argvs)]
        helpers.append(proc(41, ["Claude", "daemon", "run"], executable="/example/claude"))
        helpers.append(proc(42, ["Claude", "bg-pty-host"], executable="/example/claude"))
        return helpers

    def test_background_helpers_leave_real_session_visible(self):
        real = proc(11, ["claude", "--resume", SID])
        wrapped = proc(12, ["node", "/example/claude", "--resume", SID])
        helpers = self.helper_procs()
        activity = activity_for([real, wrapped, *helpers])
        holders = [(real, WORK), (wrapped, WORK)]
        fleet.assert_session_visible(self.row(), activity, holders)
        for helper in helpers:
            self.assertEqual(fleet.agent_args(helper), (None, [], []))
        self.assertEqual(
            fleet.agent_workers([real, wrapped, *helpers], fleet.agent_args),
            {real.pid: "claude", wrapped.pid: "claude"},
        )

    def test_unidentified_real_claude_still_blocks(self):
        real = proc(11, ["claude", "--resume", SID])
        other = proc(12, ["claude"])
        activity = activity_for([real, other])
        with self.assertRaises(fleet.ImportErrorDetail) as caught:
            fleet.assert_session_visible(self.row(), activity, [(real, WORK)])
        self.assertIn("同一工作目录里还有一个会话，编号无法确认", str(caught.exception))

    def test_prompt_flags_and_other_bg_words_stay_sessions(self):
        cases = {
            "print body": ["claude", "-p", "inspect daemon, bg-spare, bg-pty-host, and mcp serve"],
            "print two words": ["claude", "-p", "mcp", "serve"],
            "one argument": ["claude", "daemon run and bg-pty-host"],
            "model value": ["claude", "--model", "daemon"],
            "model equals": ["claude", "--model=bg-pty-host"],
            "flag then word": ["claude", "--dangerously-skip-permissions", "daemon"],
            "node print": ["node", "/example/claude", "-p", "bg-spare and bg-pty-host"],
            "bun print": ["bun", "/example/claude.js", "-p", "daemon"],
            "mcp list": ["claude", "mcp", "list"],
            "exact bg only": ["claude", "bg-other"],
            "resume prompt": ["claude", "--resume", SID, "stop daemon and bg-pty-host"],
        }
        real = proc(11, ["claude", "--resume", SID])
        for name, argv in cases.items():
            with self.subTest(name=name):
                other = proc(12, argv)
                vendor, _, args = fleet.agent_args(other)
                self.assertEqual(vendor, "claude")
                if name == "resume prompt":
                    self.assertEqual(fleet.explicit_session("claude", args), SID)
                    continue
                activity = activity_for([real, other])
                with self.assertRaises(fleet.ImportErrorDetail):
                    fleet.assert_session_visible(self.row(), activity, [(real, WORK)])

    def test_no_record_guard_skips_helpers_and_blocks_real_unknown(self):
        row = self.row(with_record=False)
        helpers = [
            proc(21, ["claude", "daemon", "run", "--origin", "transient"]),
            proc(22, ["claude", "bg-spare", "--bg-spare", "/example/claim.sock"]),
            proc(23, ["claude", "bg-pty-host", "--socket", "/example/pty.sock"]),
            proc(24, ["claude", "mcp", "serve"]),
        ]
        bare = proc(25, ["claude"])
        with patch.object(fleet.catalog, "claude_current", return_value={}):
            self.assertEqual(fleet.session_processes(FakeProcesses(helpers), row), [])
            with self.assertRaises(fleet.ImportErrorDetail) as caught:
                fleet.session_processes(FakeProcesses([*helpers, bare]), row)
        self.assertIn("无法核实会话号", str(caught.exception))

    def test_related_callers_keep_real_sessions_and_drop_helpers(self):
        real = proc(11, ["claude", "--resume", SID])
        wrapped = proc(12, ["bun", "/example/claude.js", "--resume", SID])
        renamed = proc(13, ["Claude", "--resume", SID], executable="/example/claude")
        daemon = proc(21, ["claude", "daemon", "run"])
        spare = proc(22, ["claude", "bg-spare", "--bg-spare", "/example/claim.sock"])
        pty_host = proc(23, ["claude", "bg-pty-host"])
        serve = proc(24, ["claude", "mcp", "serve", "--transport", "http"])
        cursor = proc(31, ["cursor-agent", "--resume", SID])
        codex = proc(32, ["codex", "resume", SID])
        server = proc(33, ["codex", "app-server"])

        self.assertEqual(fleet.agent_args(real)[0], "claude")
        self.assertEqual(fleet.agent_args(wrapped)[:2], ("claude", ["bun", "/example/claude.js"]))
        self.assertEqual(fleet.agent_args(renamed)[0], "claude")
        self.assertEqual(fleet.agent_args(cursor)[0], "cursor-agent")
        self.assertEqual(fleet.agent_args(codex)[0], "codex")
        self.assertEqual(fleet.agent_args(server), (None, [], []))

        stub_catalog = SimpleNamespace(
            claude_current=lambda by_pid: {real.pid: (SID, "fixture")} if real.pid in by_pid else {}
        )
        tools = SimpleNamespace(agent_args=fleet.agent_args, catalog=stub_catalog)
        self.assertEqual(
            binding.live_id(tools, "ttys010", [real, daemon, spare, pty_host, serve], required=True),
            SID,
        )
        vendor = lambda item: fleet.agent_args(item)[0]
        self.assertEqual(live_vendor.identify([real, daemon, pty_host], vendor)["vendor_live"], "Claude")
        self.assertEqual(
            live_vendor.identify([daemon, spare, pty_host, serve], vendor),
            live_vendor.ROSTER,
        )


if __name__ == "__main__":
    unittest.main()
