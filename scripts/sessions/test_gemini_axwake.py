"""Unit tests for GEMINI-AXWAKE background Accessibility delivery and cheap polling.

All tests use a fake osascript runner and NEVER touch the real Gemini window.
Covers the focus and wake scenarios, backoff, 5s timeout, single-flight lock,
60s activity cache, FIFO 1-at-a-time draining, and `--gemini-chat-title` CLI binding.
"""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from sessions import gemini_ax, gemini_desktop, isolation_guard, starfix_mcp_ctl as ctl  # noqa: E402


class FakeOsascript:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if not self.responses:
            raise AssertionError(f"未预期的 osascript 调用：{cmd}")
        nxt = self.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        if callable(nxt):
            return nxt(cmd, kwargs)
        code, out, err = nxt
        return subprocess.CompletedProcess(cmd, code, out, err)


def _ok(payload):
    return (0, json.dumps(payload, ensure_ascii=False), "")


class GeminiAxWakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.fleet_home = self.base / "fleet"
        self.mcp_dir = self.base / "starfix-mcp"
        self.state_dir = self.base / "ax-state"
        self.work_dir = self.base / "work"
        self.fleet_home.mkdir()
        self.work_dir.mkdir()
        self.table_path = self.fleet_home / "fleet-table.json"
        self.sid = "gm-axwake001"
        self.env = {
            **os.environ,
            "FLEET_HOME": str(self.fleet_home),
            "FLEET_TABLE": str(self.table_path),
            "STARFIX_MCP_DIR": str(self.mcp_dir),
            "STARFIX_GEMINI_AX_STATE_DIR": str(self.state_dir),
            "STARFIX_GEMINI_AVAILABILITY": "running",
            "STARFIX_GEMINI_NO_AUTO_DRAIN": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for key in ("FLEET_TEST_ISOLATED", "STARFIX_TEST_ISOLATED", "FLEET_INSTANCE_KIND", "PYTEST_CURRENT_TEST"):
            self.env.pop(key, None)
        self.patcher = patch.dict(os.environ, self.env, clear=True)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def _write_member(self, *, chat_title="Starfix 总控"):
        row = {
            "name": "Gemini 舰长",
            "role": "captain",
            "backend": "gemini-desktop",
            "vendor": "gemini",
            "cmd": "gemini-desktop",
            "agent_session": self.sid,
            "cwd": str(self.work_dir),
            "execution_location": "local",
        }
        if chat_title is not None:
            row["gemini_chat_title"] = chat_title
        self.table_path.write_text(json.dumps({"gem": row}, ensure_ascii=False), encoding="utf-8")

    # 1. 空闲且框空 → 已送到
    def test_01_idle_empty_box_delivers_immediately(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({
                "ok": True,
                "code": "delivered",
                "reason": "已送到会话",
                "title": "Starfix 总控",
                "front_before": "com.googlecode.iterm2",
                "front_after": "com.googlecode.iterm2",
                "front_changed": False,
            }),
        ])
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "请汇报进度", "req-idle-1",
            now=1000.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "delivered")
        self.assertEqual(len(runner.calls), 1)
        recs = gemini_desktop.receipts(self.fleet_home, self.sid, env={})
        self.assertEqual(recs[-1]["id"], "req-idle-1")
        self.assertEqual(recs[-1]["status"], "delivered")
        self.assertEqual(recs[-1]["note"], "已送到会话")

    # 2. 忙 → 排队，空闲后发出
    def test_02_busy_queues_then_delivers_when_idle(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({"ok": False, "code": "busy", "reason": "已排队：Gemini 正在回答"}),
            _ok({"status": "idle", "busy": False, "title": "Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话", "title": "Starfix 总控"}),
        ])
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "忙时排队的话", "req-busy-1",
            now=1000.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "queued")
        recs = gemini_desktop.receipts(self.fleet_home, self.sid, env={})
        self.assertEqual(recs[-1]["status"], "queued")
        self.assertEqual(recs[-1]["note"], "已排队：Gemini 正在回答")

        # Before 120s interval elapses -> zero probes!
        early = gemini_desktop.drain_ax_queue(
            self.fleet_home, self.sid, now=1060.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertFalse(early["probed"])
        self.assertEqual(len(runner.calls), 1)

        # At 120s -> probes idle and delivers!
        drained = gemini_desktop.drain_ax_queue(
            self.fleet_home, self.sid, now=1120.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertTrue(drained["probed"])
        self.assertEqual(drained["sent"], 1)
        self.assertEqual(drained["remaining"], 0)
        recs_after = gemini_desktop.receipts(self.fleet_home, self.sid, env={})
        self.assertEqual(recs_after[-1]["status"], "delivered")
        self.assertEqual(recs_after[-1]["note"], "已送到会话")

    # 3. 框里有字 → 失败且不动
    def test_03_non_empty_box_fails_without_touching(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({"ok": False, "code": "draft_not_empty", "reason": "Gemini 输入框里有没发的字"}),
        ])
        with self.assertRaisesRegex(RuntimeError, "Gemini 输入框里有没发的字"):
            gemini_desktop.send(
                self.fleet_home, self.sid, "新消息", "req-draft-1",
                now=1000.0, runner=runner, state_dir=self.state_dir, env={},
            )
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

    # 4. 找不到发送键 → 失败
    def test_04_missing_send_button_fails(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({"ok": False, "code": "no_send_button", "draft_left": True, "reason": "找不到发送键（字留在输入框里）"}),
        ])
        with self.assertRaisesRegex(RuntimeError, "找不到发送键"):
            gemini_desktop.send(
                self.fleet_home, self.sid, "测试", "req-nosend-1",
                now=1000.0, runner=runner, state_dir=self.state_dir, env={},
            )

    # 5. 发送键不可用 → 失败
    def test_05_disabled_send_button_fails(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({"ok": False, "code": "send_disabled", "draft_left": True, "reason": "发送键不可用（字留在输入框里）"}),
        ])
        with self.assertRaisesRegex(RuntimeError, "发送键不可用"):
            gemini_desktop.send(
                self.fleet_home, self.sid, "测试", "req-disabled-1",
                now=1000.0, runner=runner, state_dir=self.state_dir, env={},
            )

    # 6. 标题对不上 → 失败
    def test_06_title_mismatch_fails(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({
                "ok": False,
                "code": "title_mismatch",
                "title": "另一个无关对话",
                "reason": "Gemini 现在显示的不是这个对话",
            }),
        ])
        with self.assertRaisesRegex(RuntimeError, "Gemini 现在显示的不是这个对话"):
            gemini_desktop.send(
                self.fleet_home, self.sid, "测试", "req-title-1",
                now=1000.0, runner=runner, state_dir=self.state_dir, env={},
            )

    # 7. 没设对话名 → 只走队列
    def test_07_unbound_chat_title_stays_queue_only(self):
        self._write_member(chat_title=None)
        runner = FakeOsascript([])
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "未绑定标题只走队列", "req-notitle-1",
            now=1000.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "queued")
        self.assertEqual(runner.calls, [])
        self.assertEqual(ctl.queue_counts(session_id=self.sid)["inbox"], 1)

    # 8. 没权限 → 失败且原因对
    def test_08_missing_accessibility_permission_fails_with_exact_message(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            (1, "", "osascript is not allowed assistive access. (-25211)"),  # 非端口（macOS 辅助功能错误码）
        ])
        with self.assertRaises(RuntimeError) as ctx:
            gemini_desktop.send(
                self.fleet_home, self.sid, "测试权限", "req-perm-1",
                now=1000.0, runner=runner, state_dir=self.state_dir, env={},
            )
        self.assertEqual(str(ctx.exception), gemini_ax.PERMISSION_ERROR)

    # 9. 测试实例 → 拦下
    def test_09_test_isolated_instance_is_blocked(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([])
        with self.assertRaises(isolation_guard.DesktopIsolationError):
            gemini_desktop.send(
                self.fleet_home, self.sid, "隔离测试不碰真窗口", "req-iso-1",
                now=1000.0, runner=runner, state_dir=self.state_dir,
                env={"FLEET_TEST_ISOLATED": "1"},
            )
        self.assertEqual(runner.calls, [])

    # 10. 有活着的 worker → 只走队列，不碰窗口
    def test_10_live_worker_uses_mcp_queue_without_touching_window(self):
        self._write_member(chat_title="Starfix 总控")
        ctl.record_heartbeat(session_id=self.sid, worker_id="w1", waiting=True, now=1000.0)
        runner = FakeOsascript([])
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "活 worker 走队列", "req-live-1",
            now=1045.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "queued")
        self.assertEqual(runner.calls, [])
        self.assertEqual(ctl.queue_counts(session_id=self.sid)["inbox"], 1)

    # 11. 排队超时 (> 30m) → 失败「Gemini 一直在忙」且保留原文
    def test_11_queue_timeout_after_30_minutes_marks_failed(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({"ok": False, "code": "busy", "reason": "已排队：Gemini 正在回答"}),
        ])
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "等太久的消息", "req-expire-1",
            now=1000.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "queued")

        # 30m + 1s later -> expires without even calling osascript
        outcome = gemini_desktop.drain_ax_queue(
            self.fleet_home, self.sid, now=1000.0 + 1801.0, runner=runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(outcome["expired"], 1)
        self.assertEqual(outcome["remaining"], 0)
        self.assertEqual(len(runner.calls), 1)
        recs = gemini_desktop.receipts(self.fleet_home, self.sid, env={})
        self.assertEqual(recs[-1]["status"], "failed")
        self.assertEqual(recs[-1]["error"], "Gemini 一直在忙")
        raw = json.loads((self.fleet_home / ".gemini-ax-queue" / f"{self.sid}.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["items"][-1]["text"], "等太久的消息")

    # 12. 撤回未发 → 原样还回；已发撤不回
    def test_12_recall_unsent_returns_original_text_and_delivered_cannot_recall(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            _ok({"ok": False, "code": "busy", "reason": "已排队：Gemini 正在回答"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话"}),
        ])
        gemini_desktop.send(
            self.fleet_home, self.sid, "先撤回再改", "req-rec-1",
            now=1000.0, runner=runner, state_dir=self.state_dir, env={},
        )
        verdict, detail = gemini_desktop.recall(self.fleet_home, self.sid, "req-rec-1")
        self.assertEqual(verdict, "RECALLED")
        self.assertEqual(detail, "先撤回再改")
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

        # Delivered message cannot be recalled
        gemini_desktop.send(
            self.fleet_home, self.sid, "已经发出去的话", "req-rec-2",
            now=1010.0, runner=runner, state_dir=self.state_dir, env={},
        )
        verdict2, _ = gemini_desktop.recall(self.fleet_home, self.sid, "req-rec-2")
        self.assertEqual(verdict2, "DELIVERED")

    # Cheap polling: backoff 2m -> 4m -> 8m -> 10m, 5s timeout -> busy, FIFO 1-at-a-time, reset to 2m
    def test_13_cheap_polling_backoff_timeout_and_fifo_one_at_a_time(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            # msg1 hits busy -> queued, next_poll_at = 1120 (interval=120)
            _ok({"ok": False, "code": "busy", "reason": "已排队：Gemini 正在回答"}),
            # poll #1 at 1120 -> 5s timeout -> treated as busy, interval doubles to 240, next=1360
            subprocess.TimeoutExpired(cmd=["/usr/bin/osascript"], timeout=5.0),
            # poll #2 at 1360 -> busy -> interval doubles to 480, next=1840
            _ok({"status": "busy", "busy": True, "title": "Starfix 总控"}),
            # poll #3 at 1840 -> busy -> interval caps at 600, next=2440
            _ok({"status": "busy", "busy": True, "title": "Starfix 总控"}),
            # poll #4 at 2440 -> idle -> sends msg1 ONLY, resets interval to 120, next=2560
            _ok({"status": "idle", "busy": False, "title": "Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话"}),
            # poll #5 at 2560 -> idle -> sends msg2
            _ok({"status": "idle", "busy": False, "title": "Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话"}),
        ])
        self.assertEqual(
            gemini_desktop.send(self.fleet_home, self.sid, "第一条", "req-q-1", now=1000.0, runner=runner, state_dir=self.state_dir, env={}),
            "queued",
        )
        # Second message appends to FIFO queue without calling osascript
        self.assertEqual(
            gemini_desktop.send(self.fleet_home, self.sid, "第二条", "req-q-2", now=1005.0, runner=runner, state_dir=self.state_dir, env={}),
            "queued",
        )
        self.assertEqual(len(runner.calls), 1)

        # Poll #1 at 1120 (timeout -> busy, next=1360)
        r1 = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=1120.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertTrue(r1["probed"] and r1.get("busy"))
        self.assertEqual(runner.calls[-1][1]["timeout"], 5.0)
        # At 1359 -> too early
        self.assertFalse(gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=1359.0, runner=runner, state_dir=self.state_dir, env={})["probed"])
        # Poll #2 at 1360 (busy, interval=480, next=1840)
        r2 = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=1360.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertTrue(r2["probed"] and r2.get("busy"))
        # Poll #3 at 1840 (busy, interval capped at 600, next=2440)
        r3 = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=1840.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertTrue(r3["probed"] and r3.get("busy"))
        self.assertFalse(gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=2439.0, runner=runner, state_dir=self.state_dir, env={})["probed"])
        # Poll #4 at 2440 -> idle -> sends ONLY msg1, resets interval to 120 (next=2560)
        r4 = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=2440.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(r4["sent"], 1)
        self.assertEqual(r4["remaining"], 1)
        # At 2559 -> still waiting for next 2m slot
        self.assertFalse(gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=2559.0, runner=runner, state_dir=self.state_dir, env={})["probed"])
        # Poll #5 at 2560 -> sends msg2
        r5 = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=2560.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(r5["sent"], 1)
        self.assertEqual(r5["remaining"], 0)
        # Empty queue -> zero probes!
        before_calls = len(runner.calls)
        r6 = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=3000.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertFalse(r6["probed"])
        self.assertEqual(len(runner.calls), before_calls)

    # Single-flight lock + 60s activity cache
    def test_14_single_flight_lock_and_60s_activity_cache(self):
        self._write_member(chat_title="Starfix 总控")
        row = json.loads(self.table_path.read_text(encoding="utf-8"))["gem"]
        runner = FakeOsascript([
            _ok({"status": "busy", "busy": True, "title": "Starfix 总控"}),
            _ok({"status": "idle", "busy": False, "title": "Starfix 总控"}),
        ])
        a1 = gemini_desktop.activity(self.sid, row=row, now=2000.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(a1["status"], "busy")
        self.assertEqual(len(runner.calls), 1)
        # Within 60s -> reuses cache, zero extra osascript calls
        a2 = gemini_desktop.activity(self.sid, row=row, now=2059.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(a2["status"], "busy")
        self.assertEqual(len(runner.calls), 1)
        # Hold machine-wide probe.lock -> concurrent caller reads cache without invoking osascript
        lock_file = self.state_dir / "probe.lock"
        with lock_file.open("r+") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                concurrent = gemini_ax.probe_status(max_age=0.0, now=2070.0, runner=runner, state_dir=self.state_dir, env={})
                self.assertTrue(concurrent.get("cached"))
                self.assertEqual(concurrent["status"], "busy")
                self.assertEqual(len(runner.calls), 1)
            finally:
                fcntl.flock(held.fileno(), fcntl.LOCK_UN)
        # After 60s and lock released -> fresh probe runs and sees idle
        a3 = gemini_desktop.activity(self.sid, row=row, now=2065.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(a3["status"], "idle")
        self.assertEqual(len(runner.calls), 2)

    # CLI binding: fleet-member.py set <key> --gemini-chat-title
    def test_15_cli_sets_and_clears_gemini_chat_title(self):
        self._write_member(chat_title=None)
        res = subprocess.run(
            [sys.executable, str(SCRIPTS / "fleet-member.py"), "set", "gem", "--gemini-chat-title", "Starfix 舰桥对话"],
            env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        table = json.loads(self.table_path.read_text(encoding="utf-8"))
        self.assertEqual(table["gem"]["gemini_chat_title"], "Starfix 舰桥对话")

        cleared = subprocess.run(
            [sys.executable, str(SCRIPTS / "fleet-member.py"), "set", "gem", "--gemini-chat-title", "clear"],
            env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(cleared.returncode, 0, cleared.stdout + cleared.stderr)
        table2 = json.loads(self.table_path.read_text(encoding="utf-8"))
        self.assertNotIn("gemini_chat_title", table2["gem"])


if __name__ == "__main__":
    unittest.main()
