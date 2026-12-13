"""End-to-end and unit tests for the Gemini desktop <-> Starfix local MCP bridge."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fleet_recall  # noqa: E402
from sessions import desktops, gemini_desktop, starfix_mcp_ctl as ctl  # noqa: E402


class MCPStdioClient:
    """Drive starfix_mcp_server.py over real stdio pipes in both framing modes."""

    def __init__(self, server_script, env, framing="lines"):
        self.framing = framing
        self.proc = subprocess.Popen(
            [sys.executable, str(server_script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self._seq = 0

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()

    def send(self, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.framing == "headers":
            frame = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw
        else:
            frame = raw + b"\n"
        self.proc.stdin.write(frame)
        self.proc.stdin.flush()

    def recv(self):
        if self.framing == "headers":
            line = self.proc.stdout.readline()
            self.assert_line(line)
            length = int(line.split(b":", 1)[1].strip())
            while True:
                sep = self.proc.stdout.readline()
                if sep in (b"\r\n", b"\n", b""):
                    break
            body = self.proc.stdout.read(length)
            return json.loads(body.decode("utf-8"))
        line = self.proc.stdout.readline()
        self.assert_line(line)
        return json.loads(line.decode("utf-8"))

    @staticmethod
    def assert_line(line):
        if not line:
            raise EOFError("MCP server closed stdout unexpectedly")

    def call_tool(self, name, arguments=None):
        self._seq += 1
        req_id = self._seq
        self.send({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        reply = self.recv()
        assert reply["id"] == req_id
        result = reply["result"]
        text = result["content"][0]["text"]
        return json.loads(text) if not result.get("isError") else {"isError": True, "text": text}


class GeminiDesktopMCPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.fleet_home = self.base / "fleet"
        self.mcp_dir = self.base / "starfix-mcp"
        self.work_dir = self.base / "worktree"
        self.fleet_home.mkdir()
        self.work_dir.mkdir()
        self.env = {
            **os.environ,
            "FLEET_HOME": str(self.fleet_home),
            "FLEET_TABLE": str(self.fleet_home / "fleet-table.json"),
            "STARFIX_MCP_DIR": str(self.mcp_dir),
            "STARFIX_GEMINI_AVAILABILITY": "running",
            "STARFIX_MCP_WAIT_SECONDS": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.patcher = patch.dict(os.environ, self.env, clear=False)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def run_member(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "fleet-member.py"), *args],
            env=self.env, capture_output=True, text=True, check=False,
        )

    def test_mcp_version_uses_the_bundled_build_or_the_source_version(self):
        root = SCRIPTS.parent
        expected = (root / "VERSION").read_text().strip()
        if (root / ".git").exists():
            count = subprocess.check_output(["git", "-C", root, "rev-list", "--count", "HEAD"], text=True)
            expected += "+" + count.strip()
        self.assertEqual(ctl.server_version(), expected)
        contents = self.base / "Starfix.app" / "Contents"
        here = contents / "Resources" / "scripts" / "sessions"
        here.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleVersion": "37", "CFBundleShortVersionString": "3.4.5",
        }))
        with patch.object(ctl, "__file__", str(here / "starfix_mcp_ctl.py")):
            self.assertEqual(ctl.server_version(), "3.4.5+37")

    def test_install_local_creates_executables_and_queue_dirs(self):
        target = self.base / "installed-mcp"
        info = ctl.install_local(target)
        for name in ("inbox", "inflight", "done", "failed", "sessions"):
            self.assertTrue((target / name).is_dir(), name)
        for key in ("server", "server_py", "controller", "controller_py"):
            path = Path(info[key])
            self.assertTrue(path.is_file(), key)
            self.assertTrue(os.access(path, os.X_OK), f"{path} should be executable")

    def test_mcp_server_handshake_idle_heartbeat_and_full_task_lifecycle(self):
        installed = ctl.install_local(self.mcp_dir)
        client = MCPStdioClient(installed["server_py"], self.env, framing="headers")
        try:
            client.send({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "-".join(("2025", "06", "18")), "capabilities": {}, "clientInfo": {"name": "gemini", "version": "1"}},
            })
            init_reply = client.recv()
            self.assertEqual(init_reply["result"]["serverInfo"]["name"], "Starfix")
            self.assertEqual(init_reply["result"]["serverInfo"]["version"], ctl.server_version())
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

            client.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = [t["name"] for t in client.recv()["result"]["tools"]]
            self.assertEqual(tools, ["wait_for_task", "report_progress", "complete_task", "queue_status"])

            # Empty queue returns idle_retry heartbeat without hanging past timeout
            idle = client.call_tool("wait_for_task", {"timeout_seconds": 0})
            self.assertEqual(idle["status"], "idle_retry")
            self.assertEqual(idle["queue"], {"inbox": 0, "inflight": 0, "done": 0, "failed": 0})

            # Register a Gemini desktop member via fleet-member.py --gemini-desktop --start (正向建)
            added = self.run_member(
                "add", "--key", "gem", "--name", "Gemini 舰长", "--role", "captain",
                "--gemini-desktop", "--cwd", str(self.work_dir), "--brief", "初始化检查仓库状态", "--start",
            )
            self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
            table = json.loads((self.fleet_home / "fleet-table.json").read_text(encoding="utf-8"))
            sid = table["gem"]["agent_session"]
            self.assertTrue(sid.startswith("gm-"))
            self.assertEqual(table["gem"]["backend"], "gemini-desktop")

            # Initial brief is queued in inbox; receipt is queued
            counts = client.call_tool("queue_status")
            self.assertEqual(counts["inbox"], 1)
            self.assertEqual(gemini_desktop.receipts(self.fleet_home, sid)[0]["status"], "queued")

            # Worker claims task via wait_for_task -> moves to inflight, member becomes busy, receipt becomes delivered
            claimed = client.call_tool("wait_for_task", {"session_id": sid, "timeout_seconds": 1})
            self.assertEqual(claimed["status"], "task")
            self.assertEqual(claimed["prompt"], "初始化检查仓库状态")
            task_id = claimed["task_id"]
            self.assertEqual(gemini_desktop.activity(sid)["status"], "busy")
            self.assertEqual(gemini_desktop.receipts(self.fleet_home, sid)[0]["status"], "delivered")

            # Worker reports intermediate progress
            prog = client.call_tool("report_progress", {"task_id": task_id, "message": "已创建独立 worktree 并跑通单测"})
            self.assertEqual(prog["status"], "ok")
            self.assertEqual(prog["progress_count"], 1)

            # Worker completes task with deliverable file
            delivered_doc = self.work_dir / "report.md"
            delivered_doc.write_text("# 验收通过\n", encoding="utf-8")
            done = client.call_tool("complete_task", {
                "task_id": task_id,
                "status": "done",
                "result": "链路已接通，全部测试通过。",
                "files": [str(delivered_doc)],
            })
            self.assertEqual(done["status"], "done")
            self.assertEqual(gemini_desktop.activity(sid)["status"], "idle")

            # Starfix reads back full transcript page (user + progress + completion + delivered file)
            page = gemini_desktop.read(self.fleet_home, sid, after=None, before=None, limit=50)
            self.assertEqual([m["role"] for m in page["messages"]], ["user", "assistant", "assistant"])
            self.assertEqual(page["messages"][0]["text"], "初始化检查仓库状态")
            self.assertIn("已创建独立 worktree", page["messages"][1]["text"])
            self.assertEqual(page["messages"][2]["text"], "链路已接通，全部测试通过。")
            self.assertEqual(page["messages"][2]["files"][0]["path"], str(delivered_doc))

            # Also verify cached schema alias `artifacts` is accepted on complete_task
            desktops.dispatch(self.fleet_home, "gemini", sid, "兼容旧工具表字段", "req-art-1")
            claimed2 = client.call_tool("wait_for_task", {"timeout_seconds": 1})
            done2 = client.call_tool("complete_task", {
                "task_id": claimed2["task_id"],
                "status": "done",
                "result": "旧工具表别名已兼容。",
                "artifacts": [str(delivered_doc)],
            })
            self.assertEqual(done2["status"], "done")
            page2 = gemini_desktop.read(self.fleet_home, sid, after=page["after"], before=None, limit=50)
            self.assertEqual(page2["messages"][-1]["files"][0]["path"], str(delivered_doc))

            # Enqueue a second message via desktops.dispatch, then recall it before worker claims it!
            status = desktops.dispatch(self.fleet_home, "gemini", sid, "这条先撤回重改", "req-recall-1")
            self.assertEqual(status, "queued")
            verdict, recalled_text = fleet_recall.recall(self.fleet_home, "req-recall-1")
            self.assertEqual(verdict, "RECALLED")
            self.assertEqual(recalled_text, "这条先撤回重改")
            self.assertEqual(client.call_tool("queue_status")["inbox"], 0)

            # Reverse teardown (反向一路删回): enqueue one more pending task, then remove --stop cleans up member + pending inbox
            desktops.dispatch(self.fleet_home, "gemini", sid, "待清理的排队消息", "req-cleanup-1")
            self.assertEqual(client.call_tool("queue_status", {"session_id": sid})["inbox"], 1)
            removed = self.run_member("remove", "--stop", "gem")
            self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
            self.assertEqual(client.call_tool("queue_status", {"session_id": sid})["inbox"], 0)
            table_after = json.loads((self.fleet_home / "fleet-table.json").read_text(encoding="utf-8"))
            self.assertNotIn("gem", table_after)
        finally:
            client.close()

    def test_expired_lease_reclaims_task_back_to_inbox(self):
        ctl.enqueue("检查租约回收", session_id="c_0000000000000001", request_id="req-lease", now=100.0)
        claimed = ctl.claim_next(session_id="c_0000000000000001", lease_seconds=30, now=105.0)
        self.assertIsNotNone(claimed)
        self.assertEqual(ctl.queue_counts(now=120.0)["inflight"], 1)
        # After lease expires (105 + 30 = 135 < 140), queue_counts reclaims it back to inbox
        counts = ctl.queue_counts(now=140.0)
        self.assertEqual(counts["inflight"], 0)
        self.assertEqual(counts["inbox"], 1)
        reclaimed = ctl.claim_next(session_id="c_0000000000000001", lease_seconds=30, now=141.0)
        self.assertEqual(reclaimed["id"], claimed["id"])
        self.assertEqual(reclaimed["attempts"], 2)

    def test_catalog_and_import_plan_discover_gemini_desktop_sessions(self):
        ctl.register_session("c_0000000000000001", name="Starfix 本地 MCP 服务配置", cwd=str(self.work_dir))
        ctl.enqueue("跟 Starfix 接好这条链路", session_id="c_0000000000000001", request_id="req-1", cwd=str(self.work_dir))
        rows = gemini_desktop.catalog()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "gemini-desktop")
        self.assertEqual(rows[0]["session"], "c_0000000000000001")
        self.assertEqual(rows[0]["execution_location"], "local")

        # Verify fleet-import.py plan & apply register the Gemini desktop session cleanly
        scan_file = self.base / "scan.json"
        plan_file = self.base / "plan.json"
        scan_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        plan_proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "fleet-import.py"), "plan", str(scan_file), "--json"],
            env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(plan_proc.returncode, 0, plan_proc.stdout + plan_proc.stderr)
        planned = json.loads(plan_proc.stdout)
        self.assertEqual(planned[0]["action"], "desktop")
        self.assertEqual(planned[0]["source"], "gemini-desktop")
        plan_file.write_text(json.dumps(planned, ensure_ascii=False), encoding="utf-8")
        apply_proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "fleet-import.py"), "apply", str(plan_file), "--json"],
            env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(apply_proc.returncode, 0, apply_proc.stdout + apply_proc.stderr)
        applied = json.loads(apply_proc.stdout)
        self.assertEqual(applied[0]["status"], "OK")

        # Verify MemberTranscript and MemberActivity read the imported Gemini desktop member end-to-end
        from sessions.member_activity import MemberActivity
        from sessions.member_transcript import MemberTranscript
        claimed = ctl.claim_next(session_id="c_0000000000000001")
        self.assertIsNotNone(claimed)
        table = json.loads((self.fleet_home / "fleet-table.json").read_text(encoding="utf-8"))
        imported_key = applied[0]["key"]
        act, unavailable = MemberActivity().read({imported_key: table[imported_key]})
        self.assertFalse(unavailable)
        self.assertEqual(act[imported_key]["status"], "busy")
        ctl.complete_task(claimed["id"], "导入与流水读取验证完成", status="done")
        act_after, _ = MemberActivity().read({imported_key: table[imported_key]})
        self.assertEqual(act_after[imported_key]["status"], "idle")
        transcript = MemberTranscript({"root": str(self.fleet_home)}).page(f"member={imported_key}")
        self.assertEqual([m["role"] for m in transcript["messages"]], ["user", "assistant"])
        self.assertEqual(transcript["vendor"], "gemini")

        # Verify fleet-member.py desktops lists Gemini
        desktops_proc = self.run_member("desktops")
        self.assertEqual(desktops_proc.returncode, 0)
        offered = json.loads(desktops_proc.stdout)
        self.assertIn({"id": "gemini", "name": "Gemini"}, offered)

    def test_set_cwd_updates_session_metadata_and_only_new_tasks_carry_it(self):
        old_dir = self.base / "old-work"
        new_dir = self.base / "new-work"
        old_dir.mkdir()
        new_dir.mkdir()
        sid = "c_0000000000000002"
        ctl.register_session(sid, name="Gemini 舰长", cwd=str(old_dir), title="Gemini 对话")
        added = self.run_member(
            "add", "--key", "gem", "--name", "Gemini 舰长", "--role", "captain", "--gemini-desktop",
            "--agent-session", sid, "--cwd", str(old_dir), "--execution-location", "local",
        )
        self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
        self.assertEqual(gemini_desktop.enqueue(self.fleet_home, sid, "改之前的活", "req-before"), "queued")
        changed = self.run_member("set", "gem", "--cwd", str(new_dir))
        self.assertEqual(changed.stdout.rstrip("\n"), "OK set gem")
        sessions = ctl.list_sessions()
        self.assertEqual([(s["session_id"], s["cwd"]) for s in sessions], [(sid, str(new_dir.resolve()))])
        table = json.loads((self.fleet_home / "fleet-table.json").read_text(encoding="utf-8"))
        self.assertEqual(table["gem"]["cwd"], str(new_dir))
        self.assertEqual(gemini_desktop.enqueue(self.fleet_home, sid, "改之后的活", "req-after"), "queued")
        tasks = {t["request_id"]: t for t in ctl.list_tasks(states=("inbox",), session_id=sid)}
        self.assertEqual(tasks["req-after"]["cwd"], str(new_dir.resolve()))
        # Work that was already queued keeps the folder it was dispatched with.
        self.assertEqual(tasks["req-before"]["cwd"], str(old_dir.resolve()))
        missing = self.run_member("set", "gem", "--cwd", str(self.base / "missing"))
        self.assertNotEqual(missing.returncode, 0)
        self.assertTrue(missing.stdout.startswith("ERR 工作目录不存在"), missing.stdout)
        self.assertEqual(ctl.list_sessions()[0]["cwd"], str(new_dir.resolve()))
        table = json.loads((self.fleet_home / "fleet-table.json").read_text(encoding="utf-8"))
        self.assertEqual(table["gem"]["cwd"], str(new_dir))

    def test_read_queries_do_not_mutate_read_only_queue_directory(self):
        ctl.enqueue("只读目录查询安全", session_id="c_0000000000000003", request_id="req-ro", now=10.0)
        ctl.claim_next(session_id="c_0000000000000003", lease_seconds=20, now=12.0)
        saved_modes = []
        for folder in [self.mcp_dir, *(self.mcp_dir / s for s in ("inbox", "inflight", "done", "failed", "sessions"))]:
            saved_modes.append((folder, folder.stat().st_mode))
            folder.chmod(0o500)
        try:
            self.assertEqual(ctl.queue_counts(now=20.0)["inflight"], 1)
            self.assertEqual(ctl.session_activity("c_0000000000000003", now=20.0)["status"], "busy")
            self.assertEqual(ctl.queue_counts(now=50.0)["inbox"], 1)
            self.assertEqual(len(ctl.list_tasks(states=("inbox",), now=50.0)), 1)
            self.assertEqual(len(gemini_desktop.catalog()), 1)
        finally:
            for folder, mode in reversed(saved_modes):
                folder.chmod(mode)


if __name__ == "__main__":
    unittest.main()
