"""Regression tests for Gemini CLI relay delivery and receipts.

All tests use stand-in osascript runners, synthetic temporary queues, fake clocks,
and isolation guards. Real Gemini Desktop and live queues are never touched.
"""

import io
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fleet_recall  # noqa: E402
from sessions import desktops, gemini_ax, gemini_desktop, starfix_mcp_ctl as ctl  # noqa: E402
from sessions.test_gemini_axwake import FakeOsascript, GeminiAxTestBase, PERMISSION_STDERR, _ok  # noqa: E402


class GeminiCliRelayTests(GeminiAxTestBase):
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

    def _run_send_inproc(self, args, *, env=None, runner=None):
        """Invoke send-desktop.py in-process with fake osascript and safe isolation."""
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
        from contextlib import ExitStack
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                runpy.run_path(str(send_script), run_name="__main__")
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else 1
        return exit_code, stdout.getvalue(), stderr.getvalue()

    # invalid request IDs rejected before delivery channel; delivered ID never re-delivers
    def test_01_invalid_request_ids_rejected_and_delivered_id_not_resent(self):
        self._write_member(chat_title="Starfix 总控")
        for bad_id in ("ticket:one", "", "   ", " req-pad", "req-pad ", " req-pad ", "../escape"):
            with self.subTest(bad_id=bad_id):
                runner = FakeOsascript([])
                code, out, err = self._run_send_inproc(
                    ["gemini", self.sid, "不该触达通道", bad_id],
                    runner=runner,
                )
                self.assertEqual(code, 1, f"expected reject for {bad_id!r}, got out={out!r} err={err!r}")
                self.assertEqual(runner.calls, [])
                self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

                with self.assertRaises(ValueError):
                    gemini_desktop.send(
                        self.fleet_home, self.sid, "不该触达通道", bad_id,
                        now=1000.0, runner=runner, state_dir=self.state_dir, env={},
                    )
                self.assertEqual(runner.calls, [])

                q_proc = self._cli("--receipt", "gemini", self.sid, bad_id)
                self.assertEqual(q_proc.returncode, 1, q_proc.stdout + q_proc.stderr)

        # Valid ID: terminal permission denied -> board delivers -> resend returns ALREADY_DELIVERED without calling runner
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        code, out, err = self._run_send_inproc(["gemini", self.sid, "只送一次", "good-id"], runner=perm_runner)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "QUEUED")

        board_runner = FakeOsascript([
            _ok({"status": "idle", "busy": False, "title": "Gemini - Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话", "title": "Gemini - Starfix 总控"}),
        ])
        outcomes = gemini_desktop.drain_pending_queues(
            self.fleet_home, now=time.time() + 30.0, runner=board_runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(outcomes[self.sid]["sent"], 1)

        # Query confirms DELIVERED
        d_proc = self._cli("--receipt", "gemini", self.sid, "good-id")
        self.assertEqual(d_proc.returncode, 0, d_proc.stderr)
        self.assertTrue(d_proc.stdout.strip().startswith("DELIVERED "), d_proc.stdout)

        # Resubmit same ID + same text with permission restored -> ALREADY_DELIVERED, zero osascript calls
        idle_runner = FakeOsascript([])
        code2, out2, err2 = self._run_send_inproc(["gemini", self.sid, "只送一次", "good-id"], runner=idle_runner)
        self.assertEqual(code2, 0, err2)
        self.assertEqual(out2.strip(), "ALREADY_DELIVERED")
        self.assertEqual(idle_runner.calls, [])

        # Direct gemini_desktop.send also checks existing settled record (same text -> no resend, diff text -> conflict)
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, self.sid, "只送一次", "good-id",
                now=2000.0, runner=idle_runner, state_dir=self.state_dir, env={},
            ),
            "already_delivered",
        )
        self.assertEqual(idle_runner.calls, [])
        with self.assertRaisesRegex(ValueError, "其他内容"):
            gemini_desktop.send(
                self.fleet_home, self.sid, "换了别的话", "good-id",
                now=2001.0, runner=idle_runner, state_dir=self.state_dir, env={},
            )

    # failed relay mirrors to .send-queue, blocks requeue, survives 64-item rotation
    def test_02_failed_relay_syncs_blocks_requeue_and_survives_64_rotation(self):
        self._write_member(chat_title="Starfix 总控")

        # Permission denied on board drain (use fake monotonic clock throughout this test)
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        with patch.object(gemini_desktop.time, "time", return_value=1000.0), \
                patch.object(gemini_ax.time, "time", return_value=1000.0):
            code, out, err = self._run_send_inproc(["gemini", self.sid, "early-body", "early"], runner=perm_runner)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "QUEUED")

        board_perm = FakeOsascript([(1, "", PERMISSION_STDERR)])
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0, runner=board_perm, state_dir=self.state_dir, env={},
        )
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

        f_proc = self._cli("--receipt", "gemini", self.sid, "early")
        self.assertEqual(f_proc.returncode, 0, f_proc.stderr)
        self.assertTrue(f_proc.stdout.strip().startswith("FAILED "), f_proc.stdout)
        self.assertIn(gemini_ax.PERMISSION_ERROR, f_proc.stdout)

        # Resubmitting same ID + same text must fail (not return QUEUED) and touch zero osascript
        no_call = FakeOsascript([])
        rc_retry, out_retry, err_retry = self._run_send_inproc(["gemini", self.sid, "early-body", "early"], runner=no_call)
        self.assertEqual(rc_retry, 1, f"out={out_retry!r} err={err_retry!r}")
        self.assertIn(gemini_ax.PERMISSION_ERROR, err_retry)
        self.assertEqual(no_call.calls, [])

        # Rotate AX queue and desktop ledger with 64 successful direct deliveries
        for idx in range(64):
            ok_runner = FakeOsascript([_ok({"ok": True, "code": "delivered", "reason": "已送到会话"})])
            rc_ok, out_ok, err_ok = self._run_send_inproc(
                ["gemini", self.sid, f"直投消息-{idx}", f"rot-{idx:03d}"],
                runner=ok_runner,
            )
            self.assertEqual(rc_ok, 0, err_ok)
            self.assertEqual(out_ok.strip(), "DELIVERED")

        # After rotation, querying `early` still reports FAILED with permission reason (never falls back to QUEUED)
        rot_proc = self._cli("--receipt", "gemini", self.sid, "early")
        self.assertEqual(rot_proc.returncode, 0, rot_proc.stderr)
        self.assertTrue(rot_proc.stdout.strip().startswith("FAILED "), rot_proc.stdout)
        self.assertIn(gemini_ax.PERMISSION_ERROR, rot_proc.stdout)

        # Resubmitting after rotation still fails and does not requeue
        rc_retry2, out_retry2, err_retry2 = self._run_send_inproc(["gemini", self.sid, "early-body", "early"], runner=no_call)
        self.assertEqual(rc_retry2, 1, f"out={out_retry2!r} err={err_retry2!r}")
        self.assertIn(gemini_ax.PERMISSION_ERROR, err_retry2)

        # Also verify board timeout, busy timeout, and title mismatch failures never return QUEUED on resubmit
        cases = [
            ("fail-board-to", "board_timeout", gemini_ax.BOARD_TIMEOUT_ERROR),
            ("fail-busy-to", "busy_timeout", gemini_ax.QUEUE_TIMEOUT_ERROR),
            ("fail-title", "title_mismatch", gemini_ax.TITLE_MISMATCH_ERROR),
        ]
        base_now = 5000.0
        for req_id, kind, expected_reason in cases:
            with self.subTest(kind=kind):
                p_run = FakeOsascript([(1, "", PERMISSION_STDERR)])
                with patch.object(gemini_desktop.time, "time", return_value=base_now), \
                        patch.object(gemini_ax.time, "time", return_value=base_now):
                    rc_s, out_s, err_s = self._run_send_inproc(["gemini", self.sid, f"body-{kind}", req_id], runner=p_run)
                self.assertEqual(rc_s, 0, err_s)
                self.assertEqual(out_s.strip(), "QUEUED")

                if kind == "board_timeout":
                    gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=base_now + 1805.0, runner=FakeOsascript([]), state_dir=self.state_dir, env={},
                    )
                elif kind == "busy_timeout":
                    gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=base_now + 30.0,
                        runner=FakeOsascript([_ok({"status": "busy", "busy": True, "title": "Gemini - Starfix 总控"})]),
                        state_dir=self.state_dir, env={},
                    )
                    gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=base_now + 1805.0, runner=FakeOsascript([]), state_dir=self.state_dir, env={},
                    )
                else:
                    gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=base_now + 30.0,
                        runner=FakeOsascript([
                            _ok({"status": "idle", "busy": False, "title": "Gemini - 别的对话"}),
                            _ok({"ok": False, "code": "title_mismatch", "reason": gemini_ax.TITLE_MISMATCH_ERROR}),
                        ]),
                        state_dir=self.state_dir, env={},
                    )

                rc_r, out_r, err_r = self._run_send_inproc(["gemini", self.sid, f"body-{kind}", req_id], runner=FakeOsascript([]))
                self.assertEqual(rc_r, 1, f"{kind}: out={out_r!r} err={err_r!r}")
                self.assertIn(expected_reason, err_r)
                q_r = self._cli("--receipt", "gemini", self.sid, req_id)
                self.assertEqual(q_r.returncode, 0, q_r.stderr)
                self.assertTrue(q_r.stdout.strip().startswith("FAILED "), q_r.stdout)
                self.assertIn(expected_reason, q_r.stdout)
                base_now += 5000.0

    # App sending literal `--receipt` / `--receipt=example` body must not be intercepted
    def test_03_app_send_literal_receipt_body_is_preserved_and_conflict_checked(self):
        self._write_member(chat_title=None)
        for req_id, body in (("app-lit-1", "--receipt"), ("app-lit-2", "--receipt=example")):
            with self.subTest(body=body):
                app_env = dict(self.env, FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID=req_id)
                proc = self._cli("gemini", self.sid, body, req_id, env=app_env, isolated=True)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(proc.stdout.strip(), "QUEUED")
                tasks = ctl.list_tasks(session_id=self.sid)
                matched = next((t for t in tasks if t.get("request_id") == req_id), None)
                self.assertIsNotNone(matched)
                self.assertEqual(matched["prompt"], body)

        # Claim an earlier normal message, then try sending `--receipt` with that same old ID -> conflict!
        old_env = dict(self.env, FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID="app-old-1")
        ok_proc = self._cli("gemini", self.sid, "原本的正文", "app-old-1", env=old_env, isolated=True)
        self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
        for _ in range(3):
            claimed = ctl.claim_next(session_id=self.sid)
            if claimed and claimed.get("request_id") == "app-old-1":
                break
        conflict_proc = self._cli("gemini", self.sid, "--receipt", "app-old-1", env=old_env, isolated=True)
        self.assertEqual(conflict_proc.returncode, 1, conflict_proc.stdout + conflict_proc.stderr)
        self.assertIn("其他内容", conflict_proc.stderr)

        # New leading --receipt query forms both work cleanly
        q1 = self._cli("--receipt", "gemini", self.sid, "app-old-1")
        self.assertEqual(q1.returncode, 0, q1.stderr)
        self.assertTrue(q1.stdout.strip().startswith("DELIVERED "), q1.stdout)
        q2 = self._cli("--receipt=app-old-1", "gemini", self.sid)
        self.assertEqual(q2.returncode, 0, q2.stderr)
        self.assertEqual(q2.stdout, q1.stdout)

    # MCP lease reclaim reports DELIVERED with lease-reclaim note identically across paths
    def test_04_mcp_lease_reclaim_same_result_with_or_without_receipts_poll(self):
        sid_a = "gm-lease-a"
        sid_b = "gm-lease-b"
        table = {
            "seat_a": {
                "name": "A", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": sid_a, "cwd": str(self.work_dir), "execution_location": "local",
            },
            "seat_b": {
                "name": "B", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": sid_b, "cwd": str(self.work_dir), "execution_location": "local",
            },
        }
        self.table_path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")

        for sid, req_id in ((sid_a, "req-la-1"), (sid_b, "req-lb-1")):
            with patch.object(ctl.time, "time", return_value=1000.0):
                self.assertEqual(desktops.dispatch(self.fleet_home, "gemini", sid, "租约测试", req_id), "queued")
            claimed = ctl.claim_next(session_id=sid, lease_seconds=20, now=1000.0)
            self.assertIsNotNone(claimed)

        # Group A only checks CLI receipt while leased; Group B also calls member page receipts()
        with patch.object(ctl.time, "time", return_value=1010.0):
            qa_during = gemini_desktop.receipt(self.fleet_home, sid_a, "req-la-1", env=self.env)
            rb_during = gemini_desktop.receipts(self.fleet_home, sid_b, env=self.env)
            qb_during = gemini_desktop.receipt(self.fleet_home, sid_b, "req-lb-1", env=self.env)
        self.assertEqual(qa_during["status"], "delivered")
        self.assertEqual(qb_during["status"], "delivered")
        self.assertEqual(rb_during[0]["status"], "delivered")

        # Advance fake clock +30s and enqueue a second task to trigger native reclaim to inbox
        for sid, req2 in ((sid_a, "req-la-2"), (sid_b, "req-lb-2")):
            ctl.enqueue("触发回收", session_id=sid, request_id=req2, now=1030.0)
            inbox = ctl.list_tasks(states=("inbox",), session_id=sid, now=1030.0)
            reclaimed_row = next(t for t in inbox if t["request_id"] in ("req-la-1", "req-lb-1"))
            self.assertIsNotNone(reclaimed_row["claimed_at"])
            self.assertGreaterEqual(reclaimed_row["attempts"], 1)

        # After reclaim, both groups and both query paths agree: status == delivered + lease-reclaim note
        with patch.object(ctl.time, "time", return_value=1030.0):
            qa_after = gemini_desktop.receipt(self.fleet_home, sid_a, "req-la-1", env=self.env)
            qb_after = gemini_desktop.receipt(self.fleet_home, sid_b, "req-lb-1", env=self.env)
            ra_after = next(r for r in gemini_desktop.receipts(self.fleet_home, sid_a, env=self.env) if r["id"] == "req-la-1")
            rb_after = next(r for r in gemini_desktop.receipts(self.fleet_home, sid_b, env=self.env) if r["id"] == "req-lb-1")
        for rec in (qa_after, qb_after, ra_after, rb_after):
            self.assertEqual(rec["status"], "delivered")
            self.assertIn("租约", rec.get("note", ""))
        self.assertEqual(qa_after["note"], qb_after["note"])
        self.assertEqual(ra_after["note"], rb_after["note"])
        self.assertEqual(qa_after["note"], ra_after["note"])

        # CLI output matches identically for both groups after reclaim
        cli_a = self._cli("--receipt", "gemini", sid_a, "req-la-1")
        cli_b = self._cli("--receipt", "gemini", sid_b, "req-lb-1")
        self.assertEqual(cli_a.returncode, 0, cli_a.stderr)
        self.assertEqual(cli_b.returncode, 0, cli_b.stderr)
        self.assertEqual(cli_a.stdout, cli_b.stdout)
        self.assertTrue(cli_a.stdout.strip().startswith("DELIVERED "), cli_a.stdout)
        self.assertIn("租约", cli_a.stdout)

        # Once re-claimed, both paths return to plain delivered note
        for sid, req_id in ((sid_a, "req-la-1"), (sid_b, "req-lb-1")):
            reclaimed_again = ctl.claim_next(session_id=sid, lease_seconds=60, now=1040.0)
            self.assertEqual(reclaimed_again["request_id"], req_id)
            with patch.object(ctl.time, "time", return_value=1045.0):
                q_re = gemini_desktop.receipt(self.fleet_home, sid, req_id, env=self.env)
                r_re = next(r for r in gemini_desktop.receipts(self.fleet_home, sid, env=self.env) if r["id"] == req_id)
            self.assertEqual(q_re["status"], "delivered")
            self.assertEqual(q_re["note"], gemini_ax.DELIVERED_NOTE)
            self.assertEqual(r_re["note"], gemini_ax.DELIVERED_NOTE)

    # cleared MCP tasks settle instead of staying QUEUED; unreadable queue never marks failed
    def test_05_cleared_mcp_tasks_and_unreadable_queue_distinction(self):
        # 5a: direct starfix_mcp_ctl.py remove-session default (even without FLEET_HOME)
        self.table_path.write_text(json.dumps({
            "seat": {
                "name": "Gemini", "role": "crew", "backend": "gemini-desktop", "vendor": "gemini",
                "cmd": "gemini-desktop", "agent_session": "default", "cwd": str(self.work_dir), "execution_location": "local",
            },
        }, ensure_ascii=False), encoding="utf-8")
        send_p = self._cli("gemini", "default", "待清理任务", "req-clear-1")
        self.assertEqual(send_p.returncode, 0, send_p.stderr)
        self.assertEqual(send_p.stdout.strip(), "QUEUED")

        # Confirm queued while present
        before_q = self._cli("--receipt", "gemini", "default", "req-clear-1")
        self.assertEqual(before_q.returncode, 0, before_q.stderr)
        self.assertTrue(before_q.stdout.strip().startswith("QUEUED "), before_q.stdout)

        # Unreadable MCP inbox (chmod 0o000): must NOT report FAILED and must distinguish from confirmed QUEUED
        inbox_dir = self.mcp_dir / "inbox"
        old_mode = inbox_dir.stat().st_mode
        inbox_dir.chmod(0o000)
        self.addCleanup(lambda: inbox_dir.exists() and inbox_dir.chmod(old_mode))
        unreadable_q = self._cli("--receipt", "gemini", "default", "req-clear-1")
        inbox_dir.chmod(old_mode)
        self.assertEqual(unreadable_q.returncode, 0, unreadable_q.stderr)
        self.assertFalse(unreadable_q.stdout.strip().startswith("FAILED "), unreadable_q.stdout)
        self.assertTrue(unreadable_q.stdout.strip().startswith("UNCONFIRMED "), unreadable_q.stdout)
        self.assertIn("暂不可读", unreadable_q.stdout)

        # Unreadable MCP task file (chmod 0o000): also UNCONFIRMED, never FAILED
        task_files = list(inbox_dir.glob("*.json"))
        self.assertEqual(len(task_files), 1)
        f_mode = task_files[0].stat().st_mode
        task_files[0].chmod(0o000)
        self.addCleanup(lambda: task_files[0].exists() and task_files[0].chmod(f_mode))
        unreadable_file_q = self._cli("--receipt", "gemini", "default", "req-clear-1")
        task_files[0].chmod(f_mode)
        self.assertEqual(unreadable_file_q.returncode, 0, unreadable_file_q.stderr)
        self.assertTrue(unreadable_file_q.stdout.strip().startswith("UNCONFIRMED "), unreadable_file_q.stdout)
        self.assertIn("暂不可读", unreadable_file_q.stdout)

        # Restored permissions confirm QUEUED again
        restored_q = self._cli("--receipt", "gemini", "default", "req-clear-1")
        self.assertEqual(restored_q.returncode, 0, restored_q.stderr)
        self.assertTrue(restored_q.stdout.strip().startswith("QUEUED "), restored_q.stdout)

        # Run starfix_mcp_ctl.py remove-session default WITHOUT FLEET_HOME
        ctl_env = {k: v for k, v in self.env.items() if k != "FLEET_HOME"}
        rem = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "sessions" / "starfix_mcp_ctl.py"),
             "--dir", str(self.mcp_dir), "remove-session", "default"],
            env=ctl_env, capture_output=True, text=True, check=False, timeout=20,
        )
        self.assertEqual(rem.returncode, 0, rem.stderr)
        self.assertIn("inbox_cleared=1", rem.stdout)
        self.assertEqual(ctl.queue_counts(session_id="default")["inbox"], 0)

        after_q = self._cli("--receipt", "gemini", "default", "req-clear-1")
        self.assertEqual(after_q.returncode, 0, after_q.stderr)
        self.assertTrue(after_q.stdout.strip().startswith("FAILED "), after_q.stdout)
        self.assertIn("清理", after_q.stdout)

        # 5b: fleet-member.py remove --stop seat settles cleanly without WARNING
        send_p2 = self._cli("gemini", "default", "随成员撤掉清理", "req-clear-2")
        self.assertEqual(send_p2.returncode, 0, send_p2.stderr)
        rm_member = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "fleet-member.py"), "remove", "--stop", "seat"],
            env=dict(self.env, FLEET_TEST_ISOLATED="1"),
            capture_output=True, text=True, check=False, timeout=20,
        )
        self.assertEqual(rm_member.returncode, 0, rm_member.stdout + rm_member.stderr)
        self.assertNotIn("排队没能结算", rm_member.stderr)
        after_rm = self._cli("--receipt", "gemini", "default", "req-clear-2")
        self.assertEqual(after_rm.returncode, 0, after_rm.stderr)
        self.assertTrue(after_rm.stdout.strip().startswith("FAILED "), after_rm.stdout)
        self.assertIn("清理", after_rm.stdout)

    # board relay preserves offline & no_composer wait notes and timeout reasons
    def test_06_board_relay_preserves_offline_and_no_composer_reasons(self):
        cases = [
            ("offline", "未运行", "未运行"),
            ("no_composer", "找不到输入框", "找不到输入框"),
        ]
        for idx, (probe_status, note_substr, timeout_substr) in enumerate(cases):
            sid = f"gm-probe-{idx}"
            sdir = self.base / f"ax-state-probe-{idx}"
            self.sid = sid
            self._write_member(chat_title="Starfix 总控")
            with self.subTest(probe_status=probe_status):
                perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
                self.assertEqual(
                    gemini_desktop.send(
                        self.fleet_home, sid, f"测试-{probe_status}", f"req-p-{idx}",
                        now=1000.0, runner=perm_runner, state_dir=sdir, env={},
                    ),
                    "queued",
                )
                probe_resp = _ok({"status": probe_status, "busy": False, "title": ""})
                runner = FakeOsascript([probe_resp] * 5)
                times = (1030.0, 1150.0, 1390.0, 1870.0, 2470.0)
                for at in times:
                    out = gemini_desktop.drain_pending_queues(
                        self.fleet_home, now=at, runner=runner, state_dir=sdir, env={},
                    )[sid]
                    self.assertTrue(out.get("probed"))
                    self.assertFalse(out.get("busy"))
                    self.assertTrue(out.get(probe_status))
                self.assertEqual(len(runner.calls), 5)

                mid_rcpt = gemini_desktop.receipt(self.fleet_home, sid, f"req-p-{idx}", env=self.env)
                self.assertEqual(mid_rcpt["status"], "queued")
                self.assertIn(note_substr, mid_rcpt.get("note", ""))
                self.assertNotIn("正在回答", mid_rcpt.get("note", ""))

                gemini_desktop.drain_pending_queues(
                    self.fleet_home, now=2801.0, runner=FakeOsascript([]), state_dir=sdir, env={},
                )
                end_rcpt = gemini_desktop.receipt(self.fleet_home, sid, f"req-p-{idx}", env=self.env)
                self.assertEqual(end_rcpt["status"], "failed")
                self.assertIn(timeout_substr, end_rcpt.get("error", ""))
                self.assertNotIn("一直在忙", end_rcpt.get("error", ""))

                # Direct delivery encountering offline or no_composer still fails immediately without queueing
                direct_reason = gemini_ax.OFFLINE_ERROR if probe_status == "offline" else gemini_ax.NO_COMPOSER_ERROR
                direct_runner = FakeOsascript([_ok({"ok": False, "code": probe_status, "reason": direct_reason})])
                with self.assertRaisesRegex(RuntimeError, re.escape(direct_reason)):
                    gemini_desktop.send(
                        self.fleet_home, sid, "直投出错不入队", f"req-direct-{idx}",
                        now=3000.0, runner=direct_runner, state_dir=sdir, env={},
                    )
                self.assertFalse(gemini_ax.has_pending(self.fleet_home, sid))

    # busy <-> hidden switches update queried note for existing board-relayed items
    def test_07_board_relay_busy_hidden_switches_update_note(self):
        busy_probe = _ok({"status": "busy", "busy": True, "title": "Gemini - Starfix 总控"})
        hidden_probe = _ok({"status": "hidden", "busy": False, "title": ""})

        # Direction 1: busy -> hidden
        sid1 = "gm-sw-1"
        sdir1 = self.base / "ax-state-sw-1"
        self.sid = sid1
        self._write_member(chat_title="Starfix 总控")
        gemini_desktop.send(
            self.fleet_home, sid1, "首条", "req-sw-1a",
            now=1000.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]), state_dir=sdir1, env={},
        )
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0, runner=FakeOsascript([busy_probe]), state_dir=sdir1, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid1, "req-sw-1a", env=self.env)["note"],
                         gemini_ax.BUSY_QUEUED_NOTE)
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1150.0, runner=FakeOsascript([hidden_probe]), state_dir=sdir1, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid1, "req-sw-1a", env=self.env)["note"],
                         gemini_ax.HIDDEN_QUEUED_NOTE)
        gemini_desktop.send(
            self.fleet_home, sid1, "跟排第二条", "req-sw-1b",
            now=1155.0, runner=FakeOsascript([]), state_dir=sdir1, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid1, "req-sw-1b", env=self.env)["note"],
                         gemini_ax.HIDDEN_QUEUED_NOTE)

        # Direction 2: hidden -> busy
        sid2 = "gm-sw-2"
        sdir2 = self.base / "ax-state-sw-2"
        self.sid = sid2
        self._write_member(chat_title="Starfix 总控")
        gemini_desktop.send(
            self.fleet_home, sid2, "首条", "req-sw-2a",
            now=1000.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]), state_dir=sdir2, env={},
        )
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0, runner=FakeOsascript([hidden_probe]), state_dir=sdir2, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid2, "req-sw-2a", env=self.env)["note"],
                         gemini_ax.HIDDEN_QUEUED_NOTE)
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1150.0, runner=FakeOsascript([busy_probe]), state_dir=sdir2, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid2, "req-sw-2a", env=self.env)["note"],
                         gemini_ax.BUSY_QUEUED_NOTE)
        gemini_desktop.send(
            self.fleet_home, sid2, "跟排第二条", "req-sw-2b",
            now=1155.0, runner=FakeOsascript([]), state_dir=sdir2, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid2, "req-sw-2b", env=self.env)["note"],
                         gemini_ax.BUSY_QUEUED_NOTE)

    # stale inherited FLEET_DELIVERY_ID != active request_id must still relay
    def test_08_stale_inherited_client_env_still_relays_while_matching_app_fails(self):
        self._write_member(chat_title="Starfix 总控")
        stale_env = {"FLEET_DISPATCH_SOURCE": "client", "FLEET_DELIVERY_ID": "stale"}
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "终端继承旧编号", "active",
            now=1000.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]), state_dir=self.state_dir, env=stale_env,
        )
        self.assertEqual(status, "queued")
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, self.sid, "active", env=self.env)["note"],
                         gemini_ax.BOARD_QUEUED_NOTE)

        # Matching App shape (both IDs equal `app-active`) must still fail with permission error
        sid2 = "gm-app-match"
        self.sid = sid2
        self._write_member(chat_title="Starfix 总控")
        matching_env = {"FLEET_DISPATCH_SOURCE": "client", "FLEET_DELIVERY_ID": "app-active"}
        with self.assertRaises(RuntimeError) as ctx:
            gemini_desktop.send(
                self.fleet_home, sid2, "真正来自 App", "app-active",
                now=1000.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]), state_dir=self.state_dir, env=matching_env,
            )
        self.assertEqual(str(ctx.exception), gemini_ax.PERMISSION_ERROR)
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, sid2))

    # App hidden-window follow-up keeps the existing busy note & timeout; board relay inherits
    def test_09_app_hidden_followup_preserves_baseline_and_board_relay_inherits(self):
        self._write_member(chat_title="Starfix 总控")
        hidden_say = _ok({"ok": False, "code": "hidden", "reason": gemini_ax.HIDDEN_ERROR})

        # App path: msg 1 hits hidden at 1000s, msg 2 queues behind at 1001s, no probes until 2802s
        app_env_1 = {"FLEET_DISPATCH_SOURCE": "client", "FLEET_DELIVERY_ID": "app-hid-1"}
        app_env_2 = {"FLEET_DISPATCH_SOURCE": "client", "FLEET_DELIVERY_ID": "app-hid-2"}
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, self.sid, "App 第一条", "app-hid-1",
                now=1000.0, runner=FakeOsascript([hidden_say]), state_dir=self.state_dir, env=app_env_1,
            ),
            "queued",
        )
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, self.sid, "App 第二条跟排", "app-hid-2",
                now=1001.0, runner=FakeOsascript([]), state_dir=self.state_dir, env=app_env_2,
            ),
            "queued",
        )
        r1 = gemini_desktop.receipt(self.fleet_home, self.sid, "app-hid-1", env=self.env)
        r2 = gemini_desktop.receipt(self.fleet_home, self.sid, "app-hid-2", env=self.env)
        self.assertEqual(r1["note"], gemini_ax.HIDDEN_QUEUED_NOTE)
        self.assertEqual(r2["note"], gemini_ax.BUSY_QUEUED_NOTE)

        gemini_desktop.drain_ax_queue(
            self.fleet_home, self.sid, now=2802.0, runner=FakeOsascript([]), state_dir=self.state_dir, env={},
        )
        r1_end = gemini_desktop.receipt(self.fleet_home, self.sid, "app-hid-1", env=self.env)
        r2_end = gemini_desktop.receipt(self.fleet_home, self.sid, "app-hid-2", env=self.env)
        self.assertEqual(r1_end["status"], "failed")
        self.assertEqual(r1_end["error"], gemini_ax.HIDDEN_TIMEOUT_ERROR)
        self.assertEqual(r2_end["status"], "failed")
        self.assertEqual(r2_end["error"], gemini_ax.QUEUE_TIMEOUT_ERROR)

        # Contrast: board-relay waiting item DOES inherit wait reason to follow-up message
        sid_relay = "gm-rel-inh"
        self.sid = sid_relay
        self._write_member(chat_title="Starfix 总控")
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, sid_relay, "终端第一条", "rel-hid-1",
                now=1000.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]), state_dir=self.state_dir, env={},
            ),
            "queued",
        )
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0,
            runner=FakeOsascript([_ok({"status": "hidden", "busy": False, "title": ""})]),
            state_dir=self.state_dir, env={},
        )
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, sid_relay, "终端第二条跟排", "rel-hid-2",
                now=1035.0, runner=FakeOsascript([]), state_dir=self.state_dir, env={},
            ),
            "queued",
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid_relay, "rel-hid-2", env=self.env)["note"],
                         gemini_ax.HIDDEN_QUEUED_NOTE)
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=2836.0, runner=FakeOsascript([]), state_dir=self.state_dir, env={},
        )
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, sid_relay, "rel-hid-2", env=self.env)["error"],
                         gemini_ax.HIDDEN_TIMEOUT_ERROR)


if __name__ == "__main__":
    unittest.main()
