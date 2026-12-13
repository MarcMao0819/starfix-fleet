import importlib.util
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from sessions import codex_desktop as desk, desktop_snapshot, desktops
from sessions.member_activity import MemberActivity

FILE = Path(__file__).resolve().parents[1] / "fleet-member.py"
spec = importlib.util.spec_from_file_location("desktop_member_cli", FILE)
member = importlib.util.module_from_spec(spec)
spec.loader.exec_module(member)


class DesktopStartTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        # The Codex control socket a send would use is this test's own stand-in path.
        self.stack.enter_context(patch.dict(os.environ, CODEX_HOME=str(self.root / "codex")))
        self.sid = str(uuid.uuid4())
        self.location = dict(environmentId="local", cwd=str(self.root), runtimeWorkspaceRoots=[str(self.root)])
        self.result = dict(thread=dict(id=self.sid, environments=[self.location], cwd=str(self.root)),
                           model="example-model", reasoningEffort="high")
        (self.root/"codex-desktop-defaults.json").write_text(json.dumps({"model": "example-model"}))
        self.original_availability = desk.availability
        self.stack.enter_context(patch.object(desk, "availability", return_value="running"))
        self.process = self.stack.enter_context(patch("subprocess.run", side_effect=AssertionError("创建不得启动界面程序")))
        self.connect = self.stack.enter_context(patch("websockets.sync.client.unix_connect"))
        self.api = self.stack.enter_context(patch.object(desk, "DesktopRPC")).return_value
        self.account = {"requiresOpenaiAuth": True, "account": {"type": "test"}}
        self.api.call.side_effect = lambda method, **kw: {"account/read": self.account, "thread/start": self.result}.get(method, {})
        self.table = self.root / "fleet-table.json"
        self.table.write_text(json.dumps({"lead": {"role":"captain"}}))
        self.before = self.table.read_bytes()
        self.args = ["add", "--desktop", "codex", "--start", "--key", "worker", "--name", "队员",
                     "--role", "crew", "--captain", "lead", "--cwd", str(self.root)]

    def add(self, args):
        parsed = member.parser().parse_args(args)
        rows, original = member.read_table(self.table)
        member.add(parsed, self.table, rows, member.member_rows(rows), original)
        return json.loads(self.table.read_text())["worker"]

    def test_availability_uses_only_read_only_os_queries(self):
        with patch.object(desktop_snapshot.sys, "platform", "darwin"), patch.object(desktop_snapshot.subprocess, "run") as run:
            run.return_value = desktop_snapshot.subprocess.CompletedProcess([], 0, stdout="ASN:0x1", stderr="")
            self.assertEqual(self.original_availability(), "running")
            self.assertEqual(run.call_args.args[0], ["/usr/bin/lsappinfo", "find", "bundleID=com.openai.codex"])
            run.side_effect = [desktop_snapshot.subprocess.CompletedProcess([], 1, stdout=""),
                               desktop_snapshot.subprocess.CompletedProcess([], 0, stdout=str(self.root))]
            self.assertEqual(self.original_availability(), "installed")
            self.assertEqual(run.call_args.args[0][0], "/usr/bin/mdfind")

    def test_desktop_entry_attributes_room_and_preserves_the_rest_of_the_text(self):
        from fleet_recall import load

        send_script = FILE.with_name("send-desktop.py")
        template = "\n\t　{}\n署名 {{【负责人·聊天室】}}\n\n"
        for ident, flagged, tail, env_id, valid in (
                ("desk-room", True, "desk-room", "desk-room", True),
                ("desk-relay", False, "desk-relay", "desk-relay", False),
                ("desk-wrong", True, "other", "desk-wrong", False),
                ("desk-missing", True, "", "desk-missing", False),
                ("desk-id", True, "other", "other", False)):
            with self.subTest(ident=ident):
                command = f"回话：local-say.py --room --from sample - --re {tail}" if tail else ""
                original = template.format("【负责人·聊天室】") + command
                expected = template.format("【负责人·聊天室】" if valid else "【转述·聊天室】") + command
                env = dict(FLEET_TEST_ISOLATED="1", FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table),
                           FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID=env_id,
                           FLEET_ROOM="1" if flagged else "")
                with patch.dict(os.environ, env), patch.object(sys, "argv", [
                        str(send_script), "codex", self.sid, original, ident]), \
                        patch.object(desk, "send", return_value="delivered") as send, redirect_stdout(io.StringIO()) as out:
                    runpy.run_path(str(send_script), run_name="__main__")
                    runpy.run_path(str(send_script), run_name="__main__")
                send.assert_called_once()
                self.assertEqual(send.call_args.args[2], expected)
                self.assertEqual(out.getvalue().splitlines(), ["DELIVERED", "ALREADY_DELIVERED"])
                self.assertIs(load(self.root, ident)["room"], valid)

    def test_create_local_and_send_once(self):
        row = self.add(self.args + ["--brief", "第一句"])
        self.assertEqual([row[k] for k in ("agent_session","execution_location","backend","captain","brief")],
                         [self.sid,"local","codex-desktop","lead","第一句"])
        calls = {call.args[0]:call.kwargs for call in self.api.call.call_args_list}
        self.assertEqual(calls["thread/start"]["environments"], [self.location])
        self.assertEqual(calls["turn/start"]["input"], [{"type":"text","text":"第一句"}])
        self.assertEqual(calls["turn/start"]["model"], "example-model")
        self.process.assert_not_called()

    def test_alias_and_blank_first_turn_with_overrides(self):
        self.result.update(model="selected", reasoningEffort="medium")
        self.add(["add", "--codex-desktop", *self.args[3:], "--model", "selected", "--effort", "medium"])
        calls = {call.args[0]:call.kwargs for call in self.api.call.call_args_list}
        self.assertNotIn("turn/start", calls)
        self.assertEqual(calls["thread/start"]["config"], {"model_reasoning_effort":"medium"})
        self.assertEqual(calls["thread/name/set"]["threadId"], self.sid)

    def test_failed_preconditions_do_not_register(self):
        scenarios = [("missing", "没有打开"), ("disconnected", "连不上"), ("signed-out", "尚未登录"),
                     ("directory", "目录不存在"), ("wrong-environment", "本机"), ("wrong-directory", "本机"),
                     ("wrong-model", "型号")]
        for case, reason in scenarios:
            with self.subTest(case), ExitStack() as stack:
                args = list(self.args)
                if case == "directory": args[-1] += "/missing"
                if case == "missing": stack.enter_context(patch.object(desk, "availability", return_value="missing"))
                if case == "disconnected": stack.enter_context(patch("websockets.sync.client.unix_connect", side_effect=OSError))
                if case == "signed-out": stack.enter_context(patch.dict(self.account, account=None))
                if case == "wrong-environment": stack.enter_context(patch.dict(self.location, environmentId="other"))
                if case == "wrong-directory": stack.enter_context(patch.dict(self.location, cwd="/"))
                if case == "wrong-model": stack.enter_context(patch.dict(self.result, model="other"))
                with self.assertRaisesRegex(ValueError, reason):
                    self.add(args)
                self.assertEqual(self.table.read_bytes(), self.before)
        self.assertFalse(any(c.args[0] == "turn/start" for c in self.api.call.call_args_list))

    def test_only_explicit_environments_determine_location(self):
        for identifier, expected in [("local", "local"), ("cloud", "cloud"), ("ssh-example", "unknown")]:
            self.assertEqual(desk.execution_location({"environments":[{"environmentId":identifier}]}), expected)
        self.assertEqual(desk.execution_location({"cwd":str(self.root),"environments":None}), "unknown")

    def test_import_locations_and_cloud_confirmation(self):
        for location in ["cloud", "unknown", "local"]:
            self.table.write_bytes(self.before)
            args = [a for a in self.args if a != "--start"] + ["--agent-session", self.sid]
            row = self.add(args if location == "unknown" else args + ["--execution-location", location])
            self.assertEqual(row["execution_location"],location)
            with patch.dict(os.environ, FLEET_TABLE=str(self.table)), patch.object(desk,"send",return_value="queued") as send:
                if location == "cloud":
                    with self.assertRaisesRegex(ValueError,"先确认"):
                        desktops.dispatch(self.root,"codex",self.sid,"typed","request")
                    send.assert_not_called()
                self.assertEqual(desktops.dispatch(self.root,"codex",self.sid,"typed","request",location == "cloud"), "queued")
            with patch.object(desk,"activity",return_value={"status":"busy"}) as check:
                result,_ = MemberActivity().read({"worker":row}, processes=MagicMock(), tmux=MagicMock())
                self.assertEqual("worker" in result, location == "local")
                self.assertEqual(check.called, location == "local")
