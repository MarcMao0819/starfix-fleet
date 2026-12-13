"""Regression tests for Gemini relay settlement plus non-Gemini baseline parity.

All tests run under isolation guards with stand-in osascript runners, stand-in Codex RPC,
synthetic temporary queues, and fake clocks. Real Gemini Desktop and live queues are never touched.
"""

from contextlib import ExitStack, contextmanager, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
import runpy
import sqlite3
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fleet_recall  # noqa: E402
from sessions import (  # noqa: E402
    codex_desktop,
    codex_receipts,
    desktops,
    gemini_ax,
    gemini_desktop,
    starfix_mcp_ctl as ctl,
)
from sessions.terminal_receipts import file_binding  # noqa: E402
from sessions.test_gemini_axwake import FakeOsascript, GeminiAxTestBase, PERMISSION_STDERR, _ok  # noqa: E402

SECOND_NS = 1_000_000_000


def _iso_ns(stamp_ns):
    return datetime.fromtimestamp(stamp_ns / SECOND_NS, timezone.utc).isoformat().replace("+00:00", "Z")


class FakeCodexRpc:
    """In-memory stand-in for Codex Desktop's local control socket."""

    def __init__(self):
        self.queues = {}
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        sid = params.get("threadId")
        if method == "thread/queue/add":
            qid = str(uuid.uuid4())
            entry = {
                "id": qid,
                "clientUserMessageId": params["clientUserMessageId"],
                "input": params["input"],
            }
            self.queues.setdefault(sid, []).append(entry)
            return {"queuedSubmission": entry}
        if method == "thread/queue/list":
            return {"data": list(self.queues.get(sid, []))}
        if method == "thread/queue/delete":
            qid = params["queuedSubmissionId"]
            items = self.queues.get(sid, [])
            for idx, item in enumerate(items):
                if item["id"] == qid:
                    items.pop(idx)
                    return {"deleted": True}
            return {"deleted": False}
        if method == "thread/read":
            return {"thread": {"id": sid, "threadSource": codex_desktop.LOCAL_SOURCE, "status": {"type": "active"}}}
        raise ValueError(f"unexpected rpc method: {method}")

    @contextmanager
    def control(self):
        yield self


class _SettlementTestBase(GeminiAxTestBase):
    def _cli(self, *args, env=None, isolated=True):
        run_env = dict(self.env if env is None else env)
        if isolated:
            run_env["FLEET_TEST_ISOLATED"] = "1"
        else:
            run_env.pop("FLEET_TEST_ISOLATED", None)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "send-desktop.py"), *args],
            env=run_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )

    def _member_cli(self, *args, env=None):
        run_env = dict(self.env if env is None else env)
        run_env["FLEET_TEST_ISOLATED"] = "1"
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "fleet-member.py"), *args],
            env=run_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )

    def _run_send_inproc(self, args, *, env=None, runner=None, fake_now=None, codex_rpc=None):
        send_script = SCRIPTS / "send-desktop.py"
        run_env = dict(self.env if env is None else env)
        run_env["FLEET_TEST_ISOLATED"] = "1"
        stdout = io.StringIO()
        stderr = io.StringIO()
        exit_code = 0
        patches = [
            patch.dict(os.environ, run_env, clear=True),
            patch.object(gemini_ax, "_guard_real_desktop", return_value=None),
            patch.object(gemini_desktop.isolation_guard, "check_desktop", return_value=True),
            patch.object(sys, "argv", [str(send_script), *args]),
            redirect_stdout(stdout),
            patch.object(sys, "stderr", stderr),
        ]
        if runner is not None:
            patches.append(patch.object(gemini_ax.subprocess, "run", side_effect=runner))
        if fake_now is not None:
            patches.append(patch.object(gemini_desktop.time, "time", return_value=fake_now))
            patches.append(patch.object(gemini_ax.time, "time", return_value=fake_now))
            patches.append(patch.object(ctl.time, "time", return_value=fake_now))
        if codex_rpc is not None:
            patches.append(patch.object(codex_desktop, "control", side_effect=codex_rpc.control))
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                runpy.run_path(str(send_script), run_name="__main__")
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else 1
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def _setup_codex_fixture(self, *, seat="seat"):
        codex_home = self.base / f"codex-home-{uuid.uuid4().hex[:8]}"
        codex_home.mkdir(exist_ok=True)
        (codex_home / "sessions").mkdir(exist_ok=True)
        sock_dir = codex_home / "app-server-control"
        sock_dir.mkdir(exist_ok=True)
        (sock_dir / "app-server-control.sock").write_text("", encoding="utf-8")
        sid = str(uuid.uuid4())
        history = sqlite3.connect(codex_home / codex_desktop.HISTORY)
        self.addCleanup(history.close)
        history.execute("PRAGMA journal_mode=WAL")
        history.executescript(
            "CREATE TABLE IF NOT EXISTS thread_items(thread_id, rollout_ordinal, created_at_ms, item_type, item_json);"
            "CREATE TABLE IF NOT EXISTS thread_turns(thread_id, rollout_ordinal, status, started_at, completed_at);"
        )
        history.commit()
        state = sqlite3.connect(codex_home / codex_desktop.STATE)
        state.execute(
            "CREATE TABLE IF NOT EXISTS threads(id,cwd,title,name,updated_at,source,originator,archived,rollout_path)"
        )
        state.execute(
            "INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)",
            (sid, str(self.work_dir), "Codex Sample", None, 10, "vscode", "Codex Desktop", 0, None),
        )
        state.commit()
        state.close()
        table = {
            seat: {
                "name": "Codex 成员", "role": "crew", "backend": "codex-desktop", "vendor": "codex",
                "cmd": "codex-desktop", "agent_session": sid, "cwd": str(self.work_dir),
                "execution_location": "local",
            }
        }
        self.table_path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
        return codex_home, sid, history, dict(self.env, CODEX_HOME=str(codex_home))

    def _append_codex_user_msg(self, history, sid, ordinal, text):
        payload = {"type": "userMessage", "content": [{"type": "text", "text": text}]}
        history.execute(
            "INSERT INTO thread_items VALUES (?,?,?,?,?)",
            (sid, ordinal, 1000 + ordinal, "userMessage", json.dumps(payload, ensure_ascii=False)),
        )
        history.commit()


class GeminiRelaySettlementTests(_SettlementTestBase):
    # expired MCP heartbeat must check native MCP tasks before switching to AX
    def test_01_expired_heartbeat_checks_native_mcp_before_switching_to_ax(self):
        self.sid = "default"
        self._write_member(chat_title="Starfix 总控")

        ctl.enqueue("消息", session_id="default", request_id="active", now=1000.0)
        claimed = ctl.claim_next(session_id="default", lease_seconds=300, now=1000.0)
        self.assertEqual(claimed["request_id"], "active")

        with patch.object(ctl.time, "time", return_value=1065.0):
            rcpt = gemini_desktop.receipt(self.fleet_home, "default", "active", env=self.env)
        self.assertEqual(rcpt["status"], "delivered")

        # Permission-denied terminal runner must NOT enqueue onto AX or call osascript
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        code, out, err = self._run_send_inproc(
            ["gemini", "default", "消息", "active"], runner=perm_runner, fake_now=1065.0,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "ALREADY_DELIVERED")
        self.assertEqual(perm_runner.calls, [])
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, "default"))

        # Permitted runner must also return already_delivered with zero osascript calls
        ok_runner = FakeOsascript([_ok({"ok": True, "code": "delivered", "reason": "已送到会话"})])
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, "default", "消息", "active",
                now=1065.0, runner=ok_runner, state_dir=self.state_dir, env={},
            ),
            "already_delivered",
        )
        self.assertEqual(ok_runner.calls, [])

        # Different body with same ID must fail with conflict (zero osascript calls)
        conflict_runner = FakeOsascript([])
        with self.assertRaisesRegex(ValueError, "其他内容"):
            gemini_desktop.send(
                self.fleet_home, "default", "换了别的话", "active",
                now=1065.0, runner=conflict_runner, state_dir=self.state_dir, env={},
            )
        self.assertEqual(conflict_runner.calls, [])

        # Unclaimed inbox task with expired heartbeat -> keep queued on MCP, never switch to AX
        ctl.enqueue("待领消息", session_id="default", request_id="pending-mcp", now=1000.0)
        ax_runner = FakeOsascript([])
        code_q, out_q, err_q = self._run_send_inproc(
            ["gemini", "default", "待领消息", "pending-mcp"], runner=ax_runner, fake_now=1065.0,
        )
        self.assertEqual(code_q, 0, err_q)
        self.assertEqual(out_q.strip(), "QUEUED")
        self.assertEqual(ax_runner.calls, [])
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, "default"))
        self.assertEqual(ctl.queue_counts(session_id="default", now=1065.0)["inbox"], 1)

        code_c, _, err_c = self._run_send_inproc(
            ["gemini", "default", "待领换正文", "pending-mcp"], runner=ax_runner, fake_now=1065.0,
        )
        self.assertEqual(code_c, 1)
        self.assertIn("其他内容", err_c)
        self.assertEqual(ax_runner.calls, [])

        # Control (+5s heartbeat alive) still routes via MCP without duplicate delivery
        code_alive, out_alive, err_alive = self._run_send_inproc(
            ["gemini", "default", "消息", "active"], runner=FakeOsascript([]), fake_now=1005.0,
        )
        self.assertEqual(code_alive, 0, err_alive)
        self.assertIn(out_alive.strip(), ("ALREADY_DELIVERED", "DELIVERED"))

    # Codex desktop member removal must return to the existing settlement
    def test_02_codex_desktop_remove_matches_baseline_delivered_and_recalled(self):
        # 2a: history updated before remove (without opening member page first) -> remove -> receipts -> delivered
        _, sid, history, env = self._setup_codex_fixture(seat="seat")
        rpc = FakeCodexRpc()
        code, out, err = self._run_send_inproc(["codex", sid, "请处理任务A", "cx-deliv-1"], env=env, codex_rpc=rpc)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "QUEUED")
        self._append_codex_user_msg(history, sid, 1, "请处理任务A")

        rm = self._member_cli("remove", "seat", env=env)
        self.assertEqual(rm.returncode, 0, rm.stdout + rm.stderr)
        with patch.dict(os.environ, env, clear=True):
            native = codex_receipts.receipts(self.fleet_home, sid)
        self.assertEqual(native[-1]["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.fleet_home, "cx-deliv-1")["status"], "delivered")
        q_proc = self._cli("--receipt", "codex", sid, "cx-deliv-1", env=env)
        self.assertEqual(q_proc.returncode, 0, q_proc.stderr)
        self.assertTrue(q_proc.stdout.strip().startswith("DELIVERED "), q_proc.stdout)

        # 2b: remove first, then delivered in history -> still updates to delivered
        _, sid2, history2, env2 = self._setup_codex_fixture(seat="seat")
        rpc2 = FakeCodexRpc()
        code2, out2, err2 = self._run_send_inproc(["codex", sid2, "先撤成员后取走", "cx-deliv-2"], env=env2, codex_rpc=rpc2)
        self.assertEqual(code2, 0, err2)
        self.assertEqual(out2.strip(), "QUEUED")
        rm2 = self._member_cli("remove", "seat", env=env2)
        self.assertEqual(rm2.returncode, 0, rm2.stdout + rm2.stderr)
        self._append_codex_user_msg(history2, sid2, 1, "先撤成员后取走")
        with patch.dict(os.environ, env2, clear=True):
            native2 = codex_receipts.receipts(self.fleet_home, sid2)
        self.assertEqual(native2[-1]["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.fleet_home, "cx-deliv-2")["status"], "delivered")
        q_proc2 = self._cli("--receipt", "codex", sid2, "cx-deliv-2", env=env2)
        self.assertEqual(q_proc2.returncode, 0, q_proc2.stderr)
        self.assertTrue(q_proc2.stdout.strip().startswith("DELIVERED "), q_proc2.stdout)

        # 2c: remove first, then recall from stand-in queue -> RECALLED
        _, sid3, _, env3 = self._setup_codex_fixture(seat="seat")
        rpc3 = FakeCodexRpc()
        code3, out3, err3 = self._run_send_inproc(["codex", sid3, "移除后撤回", "cx-rec-1"], env=env3, codex_rpc=rpc3)
        self.assertEqual(code3, 0, err3)
        self.assertEqual(out3.strip(), "QUEUED")
        rm3 = self._member_cli("remove", "seat", env=env3)
        self.assertEqual(rm3.returncode, 0, rm3.stdout + rm3.stderr)
        with patch.dict(os.environ, env3, clear=True), \
                patch.object(codex_desktop, "control", side_effect=rpc3.control):
            verdict, detail = fleet_recall.recall(self.fleet_home, "cx-rec-1")
        self.assertEqual((verdict, detail), (fleet_recall.RECALLED, "移除后撤回"))
        self.assertEqual(rpc3.queues.get(sid3, []), [])
        self.assertEqual(fleet_recall.load(self.fleet_home, "cx-rec-1")["status"], "recalled")
        q_proc3 = self._cli("--receipt", "codex", sid3, "cx-rec-1", env=env3)
        self.assertEqual(q_proc3.returncode, 0, q_proc3.stderr)
        self.assertTrue(q_proc3.stdout.strip().startswith("RECALLED "), q_proc3.stdout)

    # plain remove keeps deliverable receipts; remove --stop with unreadable inbox keeps verification
    def test_03_gemini_remove_plain_and_unreadable_stop_preserve_deliverable_receipts(self):
        self.table_path.write_text(json.dumps({
            "seat": {
                "name": "Gemini", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": "default", "cwd": str(self.work_dir),
                "execution_location": "local", "gemini_chat_title": "Starfix 总控",
            }
        }, ensure_ascii=False), encoding="utf-8")

        ctl.record_heartbeat(session_id="default", now=1000.0)
        c_mcp, o_mcp, e_mcp = self._run_send_inproc(["gemini", "default", "MCP待领", "plain-mcp-1"], fake_now=1005.0)
        self.assertEqual((c_mcp, o_mcp.strip()), (0, "QUEUED"), e_mcp)

        c_ax, o_ax, e_ax = self._run_send_inproc(
            ["gemini", "default", "AX代投", "plain-ax-1"],
            runner=FakeOsascript([(1, "", PERMISSION_STDERR)]),
            fake_now=1100.0,
        )
        self.assertEqual((c_ax, o_ax.strip()), (0, "QUEUED"), e_ax)

        # Plain remove without --stop must NOT mark either receipt failed
        rm_plain = self._member_cli("remove", "seat")
        self.assertEqual(rm_plain.returncode, 0, rm_plain.stdout + rm_plain.stderr)
        self.assertEqual(fleet_recall.load(self.fleet_home, "plain-mcp-1")["status"], "queued")
        self.assertEqual(fleet_recall.load(self.fleet_home, "plain-ax-1")["status"], "queued")
        self.assertEqual(ctl.queue_counts(session_id="default")["inbox"], 1)
        self.assertTrue(gemini_ax.has_pending(self.fleet_home, "default"))

        # Subsequent claim and board drain settle all views to DELIVERED
        self.assertIsNotNone(ctl.claim_next(session_id="default", now=1110.0))
        board_runner = FakeOsascript([
            _ok({"status": "idle", "busy": False, "title": "Gemini - Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话", "title": "Gemini - Starfix 总控"}),
        ])
        out_drain = gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1130.0, runner=board_runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(out_drain["default"]["sent"], 1)
        recs = {r["id"]: r["status"] for r in gemini_desktop.receipts(self.fleet_home, "default", env=self.env)}
        for rid in ("plain-mcp-1", "plain-ax-1"):
            self.assertEqual(recs[rid], "delivered")
            self.assertEqual(fleet_recall.load(self.fleet_home, rid)["status"], "delivered")
            qp = self._cli("--receipt", "gemini", "default", rid)
            self.assertEqual(qp.returncode, 0, qp.stderr)
            self.assertTrue(qp.stdout.strip().startswith("DELIVERED "), qp.stdout)

        # 3b: unreadable MCP inbox file during `remove --stop` warns and preserves verification
        sid_unr = "gm-unr-stop"
        self.table_path.write_text(json.dumps({
            "seat": {
                "name": "Gemini2", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": sid_unr, "cwd": str(self.work_dir),
                "execution_location": "local",
            }
        }, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self._cli("gemini", sid_unr, "不可读停止任务", "unr-stop-1").returncode, 0)
        tf = next(
            p for p in (self.mcp_dir / "inbox").glob("*.json")
            if json.loads(p.read_text(encoding="utf-8")).get("request_id") == "unr-stop-1"
        )
        old_mode = tf.stat().st_mode
        tf.chmod(0o000)
        self.addCleanup(lambda: tf.exists() and tf.chmod(old_mode))
        try:
            q_before = self._cli("--receipt", "gemini", sid_unr, "unr-stop-1")
            self.assertTrue(q_before.stdout.strip().startswith("UNCONFIRMED "), q_before.stdout)
            rm_stop = self._member_cli("remove", "--stop", "seat")
            self.assertEqual(rm_stop.returncode, 0, rm_stop.stdout + rm_stop.stderr)
            self.assertIn("排队没能结算", rm_stop.stderr)
            self.assertIn("unr-stop-1", rm_stop.stderr)
            self.assertEqual(fleet_recall.load(self.fleet_home, "unr-stop-1")["status"], "queued")
        finally:
            tf.chmod(old_mode)

        self.assertEqual(ctl.queue_counts(session_id=sid_unr)["inbox"], 1)
        self.assertEqual(ctl.claim_next(session_id=sid_unr)["request_id"], "unr-stop-1")
        recs_unr = {r["id"]: r["status"] for r in gemini_desktop.receipts(self.fleet_home, sid_unr, env=self.env)}
        self.assertEqual(recs_unr["unr-stop-1"], "delivered")
        self.assertEqual(fleet_recall.load(self.fleet_home, "unr-stop-1")["status"], "delivered")
        q_after = self._cli("--receipt", "gemini", sid_unr, "unr-stop-1")
        self.assertTrue(q_after.stdout.strip().startswith("DELIVERED "), q_after.stdout)

    # claimed task reclaimed to inbox stays DELIVERED after remove-session or remove --stop
    def test_04_reclaimed_claimed_task_stays_delivered_after_cleanup_both_paths(self):
        for tag, mode in (
            ("nohome", "remove-session-no-home"),
            ("withhome", "remove-session-with-home"),
            ("stop", "member-remove-stop"),
        ):
            with self.subTest(mode=mode):
                sid_a, sid_b = f"gm-rca-{tag}", f"gm-rcb-{tag}"
                table = {
                    "seat-a": {
                        "name": "A", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                        "cmd": "gemini-desktop", "agent_session": sid_a, "cwd": str(self.work_dir),
                        "execution_location": "local",
                    },
                    "seat-b": {
                        "name": "B", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                        "cmd": "gemini-desktop", "agent_session": sid_b, "cwd": str(self.work_dir),
                        "execution_location": "local",
                    },
                }
                self.table_path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
                req_a, req_b = f"rca-{tag}", f"rcb-{tag}"
                trig_a, trig_b = f"tra-{tag}", f"trb-{tag}"
                for sid, req, trig in ((sid_a, req_a, trig_a), (sid_b, req_b, trig_b)):
                    with patch.object(ctl.time, "time", return_value=1000.0):
                        self.assertEqual(desktops.dispatch(self.fleet_home, "gemini", sid, "已认领回收消息", req), "queued")
                    self.assertIsNotNone(ctl.claim_next(session_id=sid, lease_seconds=20, now=1000.0))
                    with patch.object(ctl.time, "time", return_value=1030.0):
                        self.assertEqual(desktops.dispatch(self.fleet_home, "gemini", sid, "未认领触发回收", trig), "queued")

                # Group A only used read-only --receipt; Group B opened member page receipts()
                qa_pre = self._cli("--receipt", "gemini", sid_a, req_a)
                self.assertTrue(qa_pre.stdout.strip().startswith("DELIVERED "), qa_pre.stdout)
                self.assertIn("租约", qa_pre.stdout)
                rb_pre = {r["id"]: r for r in gemini_desktop.receipts(self.fleet_home, sid_b, env=self.env)}
                self.assertEqual(rb_pre[req_b]["status"], "delivered")

                if mode.startswith("remove-session"):
                    ctl_env = {k: v for k, v in self.env.items() if k != "FLEET_HOME"} if mode.endswith("no-home") else self.env
                    for sid in (sid_a, sid_b):
                        p = subprocess.run(
                            [sys.executable, "-B", str(SCRIPTS / "sessions" / "starfix_mcp_ctl.py"),
                             "--dir", str(self.mcp_dir), "remove-session", sid],
                            env=ctl_env, capture_output=True, text=True, check=False, timeout=20,
                        )
                        self.assertEqual(p.returncode, 0, p.stderr)
                else:
                    for seat in ("seat-a", "seat-b"):
                        p = self._member_cli("remove", "--stop", seat)
                        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                        self.assertNotIn("排队没能结算", p.stderr)

                for sid, req, trig in ((sid_a, req_a, trig_a), (sid_b, req_b, trig_b)):
                    q_post = self._cli("--receipt", "gemini", sid, req)
                    self.assertTrue(q_post.stdout.strip().startswith("DELIVERED "), f"{mode}/{sid}: {q_post.stdout}")
                    page_map = {r["id"]: r for r in gemini_desktop.receipts(self.fleet_home, sid, env=self.env)}
                    self.assertEqual(page_map[req]["status"], "delivered")
                    self.assertEqual(fleet_recall.load(self.fleet_home, req)["status"], "delivered")
                    q_trig = self._cli("--receipt", "gemini", sid, trig)
                    self.assertTrue(q_trig.stdout.strip().startswith("FAILED "), f"{mode}/{sid}: {q_trig.stdout}")
                    self.assertEqual(page_map[trig]["status"], "failed")
                    self.assertEqual(fleet_recall.load(self.fleet_home, trig)["status"], "failed")

    # cleaning another MCP directory must never alter active fleet queue receipts
    def test_05_cleaning_other_mcp_dir_does_not_touch_active_fleet_receipts(self):
        second_mcp = self.base / "starfix-mcp-other"
        self.table_path.write_text(json.dumps({
            "seat": {
                "name": "Gemini", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": "default", "cwd": str(self.work_dir),
                "execution_location": "local",
            }
        }, ensure_ascii=False), encoding="utf-8")

        send_p = self._cli("gemini", "default", "默认队列正文", "active")
        self.assertEqual((send_p.returncode, send_p.stdout.strip()), (0, "QUEUED"), send_p.stderr)

        enq2 = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "sessions" / "starfix_mcp_ctl.py"),
             "--dir", str(second_mcp), "enqueue", "--session", "default", "--text", "第二队列正文", "--request-id", "active"],
            env=self.env, capture_output=True, text=True, check=False, timeout=20,
        )
        self.assertEqual(enq2.returncode, 0, enq2.stderr)

        rem2 = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "sessions" / "starfix_mcp_ctl.py"),
             "--dir", str(second_mcp), "remove-session", "default"],
            env=self.env, capture_output=True, text=True, check=False, timeout=20,
        )
        self.assertEqual(rem2.returncode, 0, rem2.stderr)
        self.assertIn("inbox_cleared=1", rem2.stdout)

        self.assertEqual(ctl.queue_counts(session_id="default", root=self.mcp_dir)["inbox"], 1)
        q_still = self._cli("--receipt", "gemini", "default", "active")
        self.assertTrue(q_still.stdout.strip().startswith("QUEUED "), q_still.stdout)
        self.assertEqual(fleet_recall.load(self.fleet_home, "active")["status"], "queued")

        # Direct settlement call with foreign native task_id must not alter the active queue's ledger or receipt
        gemini_desktop.settle_removed_mcp_tasks(
            self.fleet_home, "default",
            removed_unclaimed=[{"request_id": "active", "id": "sf-foreign-9999"}],
        )
        self.assertEqual(fleet_recall.load(self.fleet_home, "active")["status"], "queued")

        claimed = ctl.claim_next(session_id="default", root=self.mcp_dir)
        self.assertEqual(claimed["request_id"], "active")
        recs = {r["id"]: r["status"] for r in gemini_desktop.receipts(self.fleet_home, "default", env=self.env)}
        self.assertEqual(recs["active"], "delivered")
        self.assertEqual(fleet_recall.load(self.fleet_home, "active")["status"], "delivered")
        q_done = self._cli("--receipt", "gemini", "default", "active")
        self.assertTrue(q_done.stdout.strip().startswith("DELIVERED "), q_done.stdout)

    # single pass settling 65 AX failures must sync item #1 before 64-item trimming
    def test_06_single_pass_settling_65_ax_failures_updates_first_item(self):
        for case_name, trigger in (("permission_denied", "perm"), ("simultaneous_expire", "expire")):
            with self.subTest(case=case_name):
                sid = f"gm-bulk-{trigger}"
                sdir = self.base / f"ax-state-bulk-{trigger}"
                self.sid = sid
                self._write_member(chat_title="Starfix 总控")

                for idx in range(65):
                    rid = f"bulk-{trigger}-{idx:02d}"
                    runner = FakeOsascript([(1, "", PERMISSION_STDERR)]) if idx == 0 else FakeOsascript([])
                    code, out, err = self._run_send_inproc(
                        ["gemini", sid, f"批量消息-{idx}", rid],
                        runner=runner,
                        fake_now=1000.0 + idx * 0.01,
                    )
                    self.assertEqual((code, out.strip()), (0, "QUEUED"), err)

                if trigger == "perm":
                    out_drain = gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=1030.0,
                        runner=FakeOsascript([(1, "", PERMISSION_STDERR)]),
                        state_dir=sdir, env={},
                    )[sid]
                    self.assertEqual(out_drain["remaining"], 0)
                    expected_substr = gemini_ax.PERMISSION_ERROR
                else:
                    out_drain = gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=3000.0, runner=FakeOsascript([]), state_dir=sdir, env={},
                    )[sid]
                    self.assertEqual((out_drain["expired"], out_drain["remaining"]), (65, 0))
                    expected_substr = gemini_ax.BOARD_TIMEOUT_ERROR

                first_id, last_id = f"bulk-{trigger}-00", f"bulk-{trigger}-64"
                for rid in (first_id, last_id):
                    q_proc = self._cli("--receipt", "gemini", sid, rid)
                    self.assertEqual(q_proc.returncode, 0, q_proc.stderr)
                    self.assertTrue(q_proc.stdout.strip().startswith("FAILED "), f"{rid}: {q_proc.stdout}")
                    self.assertIn(expected_substr, q_proc.stdout)
                    shared = fleet_recall.load(self.fleet_home, rid)
                    self.assertEqual(shared["status"], "failed")
                    self.assertIn(expected_substr, shared.get("reason", ""))

                rc_re, out_re, err_re = self._run_send_inproc(
                    ["gemini", sid, "批量消息-0", first_id], runner=FakeOsascript([]), fake_now=3010.0,
                )
                self.assertEqual(rc_re, 1, f"out={out_re!r} err={err_re!r}")
                self.assertIn(expected_substr, err_re)

    # unrelated unreadable task file never degrades evidence; target unreadable is consistent
    def test_07_unrelated_unreadable_file_does_not_degrade_and_target_unreadable_consistent(self):
        self.table_path.write_text(json.dumps({
            "seat": {
                "name": "Gemini", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": "default", "cwd": str(self.work_dir),
                "execution_location": "local",
            }
        }, ensure_ascii=False), encoding="utf-8")

        self.assertEqual(self._cli("gemini", "default", "已认领主消息", "vis-ok-1").returncode, 0)
        self.assertEqual(ctl.claim_next(session_id="default")["request_id"], "vis-ok-1")

        other_task, _ = ctl.enqueue("别会话待领", session_id="other-seat", request_id="other-1")
        other_path = next(
            p for p in (self.mcp_dir / "inbox").glob("*.json")
            if json.loads(p.read_text(encoding="utf-8")).get("id") == other_task["id"]
        )
        other_mode = other_path.stat().st_mode
        other_path.chmod(0o000)
        self.addCleanup(lambda: other_path.exists() and other_path.chmod(other_mode))
        try:
            q_ok = self._cli("--receipt", "gemini", "default", "vis-ok-1")
            self.assertTrue(q_ok.stdout.strip().startswith("DELIVERED "), q_ok.stdout)
            page_rows = {r["id"]: r for r in gemini_desktop.receipts(self.fleet_home, "default", env=self.env)}
            self.assertEqual(page_rows["vis-ok-1"]["status"], "delivered")
            resend_ok = self._cli("gemini", "default", "已认领主消息", "vis-ok-1")
            self.assertEqual((resend_ok.returncode, resend_ok.stdout.strip()), (0, "ALREADY_DELIVERED"))
        finally:
            other_path.chmod(other_mode)

        # Target task itself unreadable -> CLI, member page, and resend all agree UNCONFIRMED
        self.assertEqual(self._cli("gemini", "default", "自身暂不可读", "self-unr-1").returncode, 0)
        target_path = next(
            p for p in (self.mcp_dir / "inbox").glob("*.json")
            if json.loads(p.read_text(encoding="utf-8")).get("request_id") == "self-unr-1"
        )
        target_mode = target_path.stat().st_mode
        target_path.chmod(0o000)
        self.addCleanup(lambda: target_path.exists() and target_path.chmod(target_mode))
        try:
            q_unr = self._cli("--receipt", "gemini", "default", "self-unr-1")
            self.assertTrue(q_unr.stdout.strip().startswith("UNCONFIRMED "), q_unr.stdout)
            page_unr = {r["id"]: r for r in gemini_desktop.receipts(self.fleet_home, "default", env=self.env)}
            self.assertEqual(page_unr["self-unr-1"]["status"], "unconfirmed")
            resend_unr = self._cli("gemini", "default", "自身暂不可读", "self-unr-1")
            self.assertEqual((resend_unr.returncode, resend_unr.stdout.strip()), (0, "UNCONFIRMED"))
        finally:
            target_path.chmod(target_mode)

        q_rec = self._cli("--receipt", "gemini", "default", "self-unr-1")
        self.assertTrue(q_rec.stdout.strip().startswith("QUEUED "), q_rec.stdout)
        self.assertEqual(ctl.claim_next(session_id="default")["request_id"], "self-unr-1")
        page_rec = {r["id"]: r for r in gemini_desktop.receipts(self.fleet_home, "default", env=self.env)}
        self.assertEqual(page_rec["self-unr-1"]["status"], "delivered")
        resend_rec = self._cli("gemini", "default", "自身暂不可读", "self-unr-1")
        self.assertEqual((resend_rec.returncode, resend_rec.stdout.strip()), (0, "ALREADY_DELIVERED"))

    # provider-scoped request ID validation (Codex SAFE_ID vs Gemini MCP)
    def test_08_provider_scoped_request_id_validation_codex_safe_id_and_gemini_mcp(self):
        _, sid, _, env = self._setup_codex_fixture(seat="seat")
        rpc = FakeCodexRpc()

        for req_id in ("_legal", ".legal", "-legal", "plain"):
            with self.subTest(codex_id=req_id):
                app_env = dict(env, FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID=req_id)
                code, out, err = self._run_send_inproc(["codex", sid, f"正文-{req_id}", req_id], env=app_env, codex_rpc=rpc)
                self.assertEqual((code, out.strip()), (0, "QUEUED"), err)
                code_dup, out_dup, err_dup = self._run_send_inproc(["codex", sid, f"正文-{req_id}", req_id], env=app_env, codex_rpc=rpc)
                self.assertEqual((code_dup, out_dup.strip()), (0, "QUEUED"), err_dup)
                q_p = self._cli("--receipt", "codex", sid, req_id, env=app_env)
                self.assertEqual(q_p.returncode, 0, q_p.stderr)
                self.assertTrue(q_p.stdout.strip().startswith("QUEUED "), q_p.stdout)
                with patch.dict(os.environ, app_env, clear=True), \
                        patch.object(codex_desktop, "control", side_effect=rpc.control):
                    verdict, detail = fleet_recall.recall(self.fleet_home, req_id)
                self.assertEqual((verdict, detail), (fleet_recall.RECALLED, f"正文-{req_id}"))
                q_recalled = self._cli("--receipt", "codex", sid, req_id, env=app_env)
                self.assertEqual(q_recalled.returncode, 0, q_recalled.stderr)
                self.assertTrue(q_recalled.stdout.strip().startswith("RECALLED "), q_recalled.stdout)
        self.assertEqual(rpc.queues.get(sid, []), [])

        legacy_dir = self.fleet_home / ".codex-desktop-receipts"
        legacy_dir.mkdir(exist_ok=True)
        (legacy_dir / f"{sid}.json").write_text(
            json.dumps([{"id": "_legacy-only", "status": "delivered"}], ensure_ascii=False),
            encoding="utf-8",
        )
        q_leg = self._cli("--receipt", "codex", sid, "_legacy-only", env=env)
        self.assertEqual(q_leg.returncode, 0, q_leg.stderr)
        self.assertTrue(q_leg.stdout.strip().startswith("DELIVERED "), q_leg.stdout)

        self.sid = "default"
        self._write_member(chat_title=None)
        for gem_bad in ("_legal", ".legal", "-legal", "ticket:one"):
            with self.subTest(gemini_bad=gem_bad):
                self.assertEqual(self._cli("gemini", "default", "不应接受", gem_bad).returncode, 1)
                self.assertEqual(self._cli("--receipt", "gemini", "default", gem_bad).returncode, 1)


class NonGeminiBaselineParityTests(_SettlementTestBase):
    """Non-Gemini members (Codex desktop, tmux/iTerm) must match the existing behavior across send/recall/remove/lookup."""

    def test_codex_desktop_send_recall_conflict_remove_lookup_parity(self):
        _, sid, history, env = self._setup_codex_fixture(seat="cx-seat")
        rpc = FakeCodexRpc()

        code, out, err = self._run_send_inproc(["codex", sid, "第一句", "_cx1"], env=env, codex_rpc=rpc)
        self.assertEqual((code, out.strip()), (0, "QUEUED"), err)
        code2, out2, _ = self._run_send_inproc(["codex", sid, "第一句", "_cx1"], env=env, codex_rpc=rpc)
        self.assertEqual((code2, out2.strip()), (0, "QUEUED"))
        self.assertEqual(len(rpc.queues[sid]), 1)

        code_diff, _, err_diff = self._run_send_inproc(["codex", sid, "换一句话", "_cx1"], env=env, codex_rpc=rpc)
        self.assertEqual(code_diff, 1)
        self.assertIn("其他内容", err_diff)

        with patch.dict(os.environ, env, clear=True), \
                patch.object(codex_desktop, "control", side_effect=rpc.control):
            self.assertEqual(fleet_recall.recall(self.fleet_home, "_cx1"), (fleet_recall.RECALLED, "第一句"))
        code_after, _, err_after = self._run_send_inproc(["codex", sid, "第一句", "_cx1"], env=env, codex_rpc=rpc)
        self.assertEqual(code_after, 1)
        self.assertIn("其他内容", err_after)
        q_rec = self._cli("--receipt", "codex", sid, "_cx1", env=env)
        self.assertTrue(q_rec.stdout.strip().startswith("RECALLED "), q_rec.stdout)

        code_b, out_b, err_b = self._run_send_inproc(["codex", sid, "第二句", "-cx2"], env=env, codex_rpc=rpc)
        self.assertEqual((code_b, out_b.strip()), (0, "QUEUED"), err_b)
        rm = self._member_cli("remove", "cx-seat", env=env)
        self.assertEqual(rm.returncode, 0, rm.stdout + rm.stderr)
        self.assertEqual(fleet_recall.load(self.fleet_home, "-cx2")["status"], "queued")
        self._append_codex_user_msg(history, sid, 1, "第二句")
        with patch.dict(os.environ, env, clear=True):
            native = codex_receipts.receipts(self.fleet_home, sid)
        self.assertEqual(native[-1]["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.fleet_home, "-cx2")["status"], "delivered")

    def test_tmux_and_iterm_send_recall_remove_lookup_parity(self):
        table = {
            "pilot": {"backend": "tmux", "session": "pilot", "role": "crew", "name": "甲", "vendor": "claude"},
            "tabber": {"backend": "iterm", "iterm": "term-tab-1", "role": "crew", "name": "乙", "vendor": "claude"},
        }
        self.table_path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
        sock = str(self.base / "tmux.sock")
        env = dict(self.env, FLEET_TMUX_SOCKET=sock, FLEET_TEST_ISOLATED="1")
        at = time.time_ns() + 2 * SECOND_NS

        with patch.dict(os.environ, env, clear=True):
            id_tm = fleet_recall.record(self.fleet_home, "tmux", "pilot", "claude", "终端消息一", "client", "_tm1", now=at)
            id_gone = fleet_recall.record(self.fleet_home, "tmux", "pilot", "claude", "终端未收消息", "client", "-tm2", now=at + 1)
            id_it = fleet_recall.record(self.fleet_home, "iterm", "term-tab-1", "claude", "iTerm撤回消息", "client", "it-1", now=at + 2)
            self.assertEqual((id_tm, id_gone, id_it), ("_tm1", "-tm2", "it-1"))
            self.assertEqual(fleet_recall.load(self.fleet_home, "_tm1")["status"], "queued")
            self.assertEqual(fleet_recall.load(self.fleet_home, "it-1")["status"], "queued")

            _, p_same, _ = fleet_recall.delivery_prior(self.fleet_home, "_tm1", "tmux", "pilot", "终端消息一", socket=sock, member="pilot")
            _, p_diff, _ = fleet_recall.delivery_prior(self.fleet_home, "_tm1", "tmux", "pilot", "不同正文", socket=sock, member="pilot")
            self.assertEqual((p_same, p_diff), ("queued", "conflict"))

            log_tm = self.base / "pilot.jsonl"
            log_tm.write_text(
                "\n".join([
                    json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": _iso_ns(at + SECOND_NS), "content": "终端消息一"}),
                    json.dumps({"type": "queue-operation", "operation": "dequeue", "timestamp": _iso_ns(at + 2 * SECOND_NS)}),
                    json.dumps({"type": "user", "timestamp": _iso_ns(at + 2 * SECOND_NS),
                                "message": {"role": "user", "content": [{"type": "text", "text": "终端消息一"}]}}),
                ]) + "\n",
                encoding="utf-8",
            )
            with patch.object(fleet_recall, "recall_binding", return_value=file_binding(log_tm, "pilot")):
                self.assertTrue(fleet_recall.settle_departing_member(self.fleet_home, "pilot", table["pilot"]))
            self.assertEqual(fleet_recall.load(self.fleet_home, "_tm1")["status"], "delivered")
            gone_row = fleet_recall.load(self.fleet_home, "-tm2")
            self.assertEqual((gone_row["status"], gone_row["reason"]), ("failed", "terminal-and-member-gone"))

            log_it = self.base / "tabber.jsonl"
            log_it.write_text(
                "\n".join([
                    json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": _iso_ns(at + SECOND_NS), "content": "iTerm撤回消息"}),
                    json.dumps({"type": "queue-operation", "operation": "remove", "timestamp": _iso_ns(at + 2 * SECOND_NS), "content": "iTerm撤回消息"}),
                ]) + "\n",
                encoding="utf-8",
            )
            with patch.object(fleet_recall, "recall_binding", return_value=file_binding(log_it, "tabber")):
                self.assertTrue(fleet_recall.settle_departing_member(self.fleet_home, "tabber", table["tabber"]))
            it_row = fleet_recall.load(self.fleet_home, "it-1")
            self.assertEqual((it_row["status"], it_row.get("reason")), ("recalled", "removed-from-queue"))


if __name__ == "__main__":
    unittest.main()
