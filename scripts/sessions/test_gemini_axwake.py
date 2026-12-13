"""Unit tests for Gemini background Accessibility delivery and cheap polling.

All tests use a fake osascript runner and NEVER touch the real Gemini window.
Covers the focus and wake scenarios, backoff, 5s timeout, single-flight lock,
60s activity cache, FIFO 1-at-a-time draining, and `--gemini-chat-title` CLI binding.
"""

import fcntl
import json
import os
import re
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

from sessions import gemini_ax, gemini_desktop, isolation_guard, starfix_mcp_ctl as ctl  # noqa: E402

OSASCRIPT = "/usr/bin/osascript"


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


class GeminiAxTestBase(unittest.TestCase):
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


class GeminiAxWakeTests(GeminiAxTestBase):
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

    # 8. Starfix 自己没权限 → 失败且原因对
    def test_08_missing_accessibility_permission_fails_with_exact_message(self):
        self._write_member(chat_title="Starfix 总控")
        runner = FakeOsascript([
            (1, "", "osascript is not allowed assistive access. (-25211)"),  # 非端口（macOS 辅助功能错误码）
        ])
        with self.assertRaises(RuntimeError) as ctx:
            gemini_desktop.send(
                self.fleet_home, self.sid, "测试权限", "req-perm-1",
                now=1000.0, runner=runner, state_dir=self.state_dir,
                env={"FLEET_DISPATCH_SOURCE": "client", "FLEET_DELIVERY_ID": "req-perm-1"},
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



def _js_title_check(script, window_title, bound_title):
    """Run the title check the delivered SAY_JXA itself contains, in plain JavaScript (no app is touched)."""
    defined = re.search(r"const expectedTitle = (.+);\n", script).group(1)
    condition = re.search(r"if \(expectedTitle && (.+?)\) \{", script).group(1)
    helpers = script[:script.index("function run(")]
    probe = helpers + (
        "\nfunction run(argv) { const title = argv[0]; const expectedTitle = %s;"
        " return String(!(expectedTitle && %s)); }" % (defined, condition)
    )
    assert "Application(" not in probe
    proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", "-e", probe, "--", window_title, bound_title],
                          capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip() == "true"


class FakeGeminiWindow:
    """Plays a Gemini window with the given window name; the title check is the script's own."""

    def __init__(self, window_title):
        self.window_title = window_title
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if _js_title_check(cmd[4], self.window_title, cmd[-1]):
            payload = {"ok": True, "code": "delivered", "reason": "已送到会话", "title": self.window_title}
        else:
            payload = {"ok": False, "code": "title_mismatch", "title": self.window_title,
                       "reason": "Gemini 现在显示的不是这个对话"}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload, ensure_ascii=False), "")


PERMISSION_STDERR = "execution error: osascript is not allowed assistive access. (-1719)"
INVALID_INDEX_STDERR = "execution error: Error: Error: Invalid index. (-1719)"


@unittest.skipUnless(Path(OSASCRIPT).exists(), "needs macOS osascript for plain JavaScript")
class GeminiChatTitleTests(GeminiAxTestBase):
    def test_title_normalization_matches_between_python_and_jxa(self):
        samples = ["Gemini - 周报整理", "  周报整理  ", "Gemini – 周报整理", "Gemini — 周报整理",
                   "Gemini - ", "Gemini-tips", "Gemini", "　Gemini - 周报整理　"]
        script = gemini_ax._JS_CHAT_TITLE + "\nfunction run(argv) { return JSON.stringify(argv.map(normalizeChatTitle)); }"
        proc = subprocess.run([OSASCRIPT, "-l", "JavaScript", "-e", script, "--", *samples],
                              capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), [gemini_ax.normalize_chat_title(v) for v in samples])
        self.assertEqual(gemini_ax.normalize_chat_title("Gemini — 周报整理"), "周报整理")
        self.assertEqual(gemini_ax.normalize_chat_title("Gemini-tips"), "Gemini-tips")
        self.assertIn(gemini_ax._JS_CHAT_TITLE, gemini_ax.SAY_JXA)

    def test_sidebar_title_binding_delivers_to_prefixed_window_name(self):
        self._write_member(chat_title="周报整理")
        runner = FakeGeminiWindow("Gemini - 周报整理")
        status = gemini_desktop.send(self.fleet_home, self.sid, "整理本周周报", "req-title-sidebar",
                                     now=1000.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(status, "delivered")
        self.assertEqual(len(runner.calls), 1)

    def test_full_window_name_binding_also_delivers(self):
        self._write_member(chat_title="Gemini - 周报整理")
        runner = FakeGeminiWindow("Gemini - 周报整理")
        status = gemini_desktop.send(self.fleet_home, self.sid, "整理本周周报", "req-title-full",
                                     now=1000.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(status, "delivered")
        other = FakeGeminiWindow("Gemini - 另一个对话")
        with self.assertRaisesRegex(RuntimeError, "不是这个对话"):
            gemini_desktop.send(self.fleet_home, self.sid, "别送错", "req-title-other",
                                now=1001.0, runner=other, state_dir=self.state_dir, env={})

    def test_binding_empty_after_normalization_counts_as_unbound(self):
        self._write_member(chat_title="Gemini - ")
        runner = FakeOsascript([])
        status = gemini_desktop.send(self.fleet_home, self.sid, "只走队列", "req-title-empty",
                                     now=1000.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(status, "queued")
        self.assertEqual(runner.calls, [])


class GeminiAxRealTests(GeminiAxTestBase):
    def _row(self):
        return json.loads(self.table_path.read_text(encoding="utf-8"))["gem"]

    def _queue(self):
        return json.loads((self.fleet_home / ".gemini-ax-queue" / f"{self.sid}.json").read_text(encoding="utf-8"))

    def _enqueue(self, count, *, now=1000.0):
        for n in range(count):
            gemini_ax.enqueue_ax(self.fleet_home, self.sid, f"第{n}条", f"req-q-{n}", expected_title="周报整理", now=now)

    # 2. 权限错进缓存
    def test_permission_denied_is_cached_for_activity(self):
        self._write_member(chat_title="周报整理")
        ctl.record_heartbeat(session_id=self.sid, worker_id="w1", waiting=True, now=3000.0)
        runner = FakeOsascript([(1, "", PERMISSION_STDERR), (1, "", PERMISSION_STDERR)])
        first = gemini_desktop.activity(self.sid, row=self._row(), now=3000.0, runner=runner,
                                        state_dir=self.state_dir, env={})
        self.assertEqual(first["status"], "idle")
        self.assertEqual(first["basis"], "ax")
        self.assertEqual(first["ax_error"], "permission_denied")
        self.assertEqual(first["hint"], "Starfix 没有辅助功能权限，Gemini 后台发话用不了")
        for n in range(19):
            gemini_desktop.activity(self.sid, row=self._row(), now=3001.0 + n * 3, runner=runner,
                                    state_dir=self.state_dir, env={})
        self.assertEqual(len(runner.calls), 1)
        gemini_desktop.activity(self.sid, row=self._row(), now=3061.0, runner=runner,
                                state_dir=self.state_dir, env={})
        self.assertEqual(len(runner.calls), 2)

    def test_permission_denied_fails_every_queued_item_in_one_drain(self):
        self._write_member(chat_title="周报整理")
        self._enqueue(3)
        runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        outcome = gemini_ax.drain_queue(self.fleet_home, self.sid, now=1120.0, runner=runner,
                                        state_dir=self.state_dir, env={})
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(outcome["remaining"], 0)
        items = self._queue()["items"]
        self.assertEqual([i["status"] for i in items], ["failed"] * 3)
        self.assertEqual({i["error"] for i in items}, {gemini_ax.PERMISSION_ERROR})

    def test_drain_reuses_recent_permission_cache_without_osascript(self):
        self._write_member(chat_title="周报整理")
        gemini_ax.probe_status(max_age=60.0, now=1100.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]),
                               state_dir=self.state_dir, env={})
        self._enqueue(2)
        runner = FakeOsascript([])
        gemini_ax.drain_queue(self.fleet_home, self.sid, now=1120.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(runner.calls, [])
        self.assertEqual([i["status"] for i in self._queue()["items"]], ["failed", "failed"])

    # 3. drain 撞锁不当忙
    def _stale_busy_cache(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "probe-cache.json").write_text(json.dumps({"status": "busy", "busy": True, "at": 1110.0}),
                                                         encoding="utf-8")

    def _assert_contended_then_delivers(self, hold, release):
        self._write_member(chat_title="周报整理")
        self._stale_busy_cache()
        self._enqueue(1)
        runner = FakeOsascript([
            _ok({"status": "idle", "busy": False, "title": "Gemini - 周报整理"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话"}),
        ])
        with patch.object(gemini_ax, "FRESH_LOCK_WAIT_SECONDS", 0.2, create=True):
            hold()
            try:
                outcome = gemini_ax.drain_queue(self.fleet_home, self.sid, now=1120.0, runner=runner,
                                                state_dir=self.state_dir, env={})
            finally:
                release()
        self.assertFalse(outcome.get("busy"))
        self.assertEqual(runner.calls, [])
        state = self._queue()
        self.assertEqual(state["poll_interval"], 120.0)
        self.assertAlmostEqual(state["next_poll_at"], 1135.0)
        self.assertEqual(state["items"][0]["status"], "queued")
        nxt = gemini_ax.drain_queue(self.fleet_home, self.sid, now=1135.0, runner=runner,
                                    state_dir=self.state_dir, env={})
        self.assertEqual(nxt["sent"], 1)
        self.assertEqual(self._queue()["items"][0]["status"], "delivered")

    def test_drain_with_probe_flock_held_waits_then_retries_in_15_seconds(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        holder = (self.state_dir / "probe.lock").open("a+")
        self.addCleanup(holder.close)
        self._assert_contended_then_delivers(
            lambda: fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB),
            lambda: fcntl.flock(holder.fileno(), fcntl.LOCK_UN),
        )

    def test_drain_with_in_process_lock_held_waits_then_retries_in_15_seconds(self):
        self._assert_contended_then_delivers(
            lambda: gemini_ax._IN_PROC_PROBE_LOCK.acquire(),
            lambda: gemini_ax._IN_PROC_PROBE_LOCK.release(),
        )

    def test_fresh_probe_takes_a_result_stamped_after_its_start(self):
        self.assertEqual(gemini_ax.FRESH_LOCK_WAIT_SECONDS, gemini_ax.PROBE_TIMEOUT_SECONDS + 1.0)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "probe-cache.json").write_text(json.dumps({"status": "idle", "at": 1120.0}), encoding="utf-8")
        runner = FakeOsascript([])
        self.assertEqual(gemini_ax.probe_status(now=1120.0, runner=runner, state_dir=self.state_dir, env={},
                                                fresh=True)["status"], "idle")
        self.assertEqual(runner.calls, [])

    # 4. 定时 drain 的那一拍
    def test_drain_pass_runs_nothing_without_queued_items(self):
        runner = FakeOsascript([])
        self.assertEqual(gemini_desktop.drain_pending_queues(self.fleet_home, now=5000.0, runner=runner,
                                                             state_dir=self.state_dir, env={}), {})
        self._enqueue(1)
        gemini_ax.recall_ax(self.fleet_home, self.sid, "req-q-0")
        self.assertEqual(gemini_desktop.drain_pending_queues(self.fleet_home, now=5000.0, runner=runner,
                                                             state_dir=self.state_dir, env={}), {})
        self.assertEqual(runner.calls, [])

    def test_drain_pass_delivers_when_idle_and_waits_for_next_poll(self):
        self._write_member(chat_title="周报整理")
        self._enqueue(1)
        runner = FakeOsascript([
            _ok({"status": "idle", "busy": False, "title": "Gemini - 周报整理"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话"}),
        ])
        early = gemini_desktop.drain_pending_queues(self.fleet_home, now=1119.0, runner=runner,
                                                    state_dir=self.state_dir, env={})
        self.assertFalse(early[self.sid]["probed"])
        self.assertEqual(runner.calls, [])
        done = gemini_desktop.drain_pending_queues(self.fleet_home, now=1120.0, runner=runner,
                                                   state_dir=self.state_dir, env={})
        self.assertEqual(done[self.sid]["sent"], 1)
        self.assertEqual(gemini_desktop.receipts(self.fleet_home, self.sid, env={})[-1]["status"], "delivered")

    def test_drain_pass_logs_one_member_error_and_goes_on(self):
        other = "gm-axwake002"
        self._enqueue(1)
        gemini_ax.enqueue_ax(self.fleet_home, other, "另一位", "req-other", expected_title="周报整理", now=1000.0)
        seen, lines = [], []

        def fake_drain(root, sid, **kwargs):
            seen.append(sid)
            if sid == self.sid:
                raise RuntimeError("坏了一位")
            return {"sent": 1}

        with patch.object(gemini_desktop, "drain_ax_queue", side_effect=fake_drain):
            outcomes = gemini_desktop.drain_pending_queues(self.fleet_home, now=1120.0, log=lines.append)
        self.assertEqual(sorted(seen), sorted([self.sid, other]))
        self.assertEqual(outcomes, {other: {"sent": 1}})
        self.assertEqual(len(lines), 1)
        self.assertIn("坏了一位", lines[0])

    # 5. -1719 分开判，隐藏窗口排队
    def test_invalid_index_1719_is_hidden_not_permission(self):
        probe = gemini_ax.probe_status(now=1000.0, runner=FakeOsascript([(1, "", INVALID_INDEX_STDERR)]),
                                       state_dir=self.state_dir, env={})
        self.assertEqual(probe["status"], "hidden")
        said = gemini_ax.deliver_text("你好", runner=FakeOsascript([(1, "", INVALID_INDEX_STDERR)]),
                                      staging_dir=self.state_dir / "tmp", env={})
        self.assertEqual(said["code"], "hidden")
        self.assertEqual(said["reason"], "Gemini 窗口被隐藏或不在当前桌面")

    def test_1719_with_assistive_access_text_is_permission(self):
        probe = gemini_ax.probe_status(now=1000.0, runner=FakeOsascript([(1, "", PERMISSION_STDERR)]),
                                       state_dir=self.state_dir, env={})
        self.assertEqual(probe["status"], "permission_denied")
        said = gemini_ax.deliver_text("你好", runner=FakeOsascript([(1, "", PERMISSION_STDERR)]),
                                      staging_dir=self.state_dir / "tmp", env={})
        self.assertEqual(said["code"], "permission_denied")

    def test_hidden_window_queues_retries_at_base_interval_and_expires_with_hidden_reason(self):
        self.assertIn("status: 'hidden'", gemini_ax.PROBE_JXA)
        self.assertIn("code: 'hidden'", gemini_ax.SAY_JXA)
        self.assertNotIn("没有打开主窗口", gemini_ax.SAY_JXA)
        self._write_member(chat_title="周报整理")
        hidden = {"status": "hidden", "busy": False, "title": "", "reason": "Gemini 窗口被隐藏或不在当前桌面"}
        runner = FakeOsascript([
            _ok({"ok": False, "code": "hidden", "reason": "Gemini 窗口被隐藏或不在当前桌面"}),
            _ok(hidden), _ok(hidden),
        ])
        status = gemini_desktop.send(self.fleet_home, self.sid, "窗口藏起来了", "req-hidden-1",
                                     now=1000.0, runner=runner, state_dir=self.state_dir, env={})
        self.assertEqual(status, "queued")
        recs = gemini_desktop.receipts(self.fleet_home, self.sid, env={})
        self.assertEqual(recs[-1]["note"], "已排队：Gemini 窗口被隐藏或不在当前桌面")
        for at in (1120.0, 1240.0):
            outcome = gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=at, runner=runner,
                                                    state_dir=self.state_dir, env={})
            self.assertTrue(outcome.get("hidden"))
            self.assertEqual(self._queue()["poll_interval"], 120.0)
            self.assertEqual(self._queue()["next_poll_at"], at + 120.0)
        gemini_desktop.drain_ax_queue(self.fleet_home, self.sid, now=2801.0, runner=runner,
                                      state_dir=self.state_dir, env={})
        recs = gemini_desktop.receipts(self.fleet_home, self.sid, env={})
        self.assertEqual(recs[-1]["status"], "failed")
        self.assertEqual(recs[-1]["error"], "Gemini 窗口一直被隐藏或不在当前桌面")

    def test_hidden_activity_falls_back_to_mcp_state_with_hint(self):
        self._write_member(chat_title="周报整理")
        ctl.record_heartbeat(session_id=self.sid, worker_id="w1", waiting=True, now=3000.0)
        runner = FakeOsascript([_ok({"status": "hidden", "busy": False, "title": ""})])
        state = gemini_desktop.activity(self.sid, row=self._row(), now=3000.0, runner=runner,
                                        state_dir=self.state_dir, env={})
        self.assertEqual(state["status"], "idle")
        self.assertEqual(state["ax_error"], "hidden")
        self.assertEqual(state["hint"], "Gemini 窗口被隐藏或不在当前桌面")

    def test_unreadable_window_without_mcp_state_reports_no_status_with_hint(self):
        self._write_member(chat_title="周报整理")
        cases = (
            ((1, "", PERMISSION_STDERR), "permission_denied", "Starfix 没有辅助功能权限，Gemini 后台发话用不了"),
            (_ok({"status": "hidden", "busy": False, "title": ""}), "hidden", "Gemini 窗口被隐藏或不在当前桌面"),
        )
        for at, (response, error, hint) in zip((4000.0, 5000.0), cases):
            state = gemini_desktop.activity(self.sid, row=self._row(), now=at, runner=FakeOsascript([response]),
                                            state_dir=self.state_dir, env={})
            self.assertEqual(state, {"status": None, "basis": "ax", "ax_error": error, "hint": hint})

    def test_hidden_resets_the_backoff_to_the_base_interval(self):
        self._write_member(chat_title="周报整理")
        self._enqueue(1)
        busy = _ok({"status": "busy", "busy": True, "title": "Gemini - 周报整理"})
        hidden = _ok({"status": "hidden", "busy": False, "title": ""})
        runner = FakeOsascript([busy, busy, hidden, busy])
        steps = ((1120.0, 240.0), (1360.0, 480.0), (1840.0, 120.0), (1960.0, 240.0))
        for at, interval in steps:
            gemini_ax.drain_queue(self.fleet_home, self.sid, now=at, runner=runner, state_dir=self.state_dir, env={})
            self.assertEqual((self._queue()["poll_interval"], self._queue()["next_poll_at"]), (interval, at + interval))

    # 6. drain 的暂存文件跟调用方给的 state_dir 走
    def test_drain_stages_text_under_the_given_state_dir(self):
        self._write_member(chat_title="周报整理")
        self._enqueue(1)
        given = self.base / "given-state"
        staged = []

        def deliver(cmd, kwargs):
            staged.append(cmd[6])
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "code": "delivered"}), "")

        runner = FakeOsascript([_ok({"status": "idle", "busy": False}), deliver])
        gemini_ax.drain_queue(self.fleet_home, self.sid, now=1120.0, runner=runner, state_dir=given, env={})
        self.assertTrue(staged[0].startswith(str(given / "tmp") + os.sep), staged)
        self.assertFalse((self.state_dir / "tmp").exists())


class GeminiCliRelayAndReceiptTests(GeminiAxTestBase):
    def _run_receipt_cli(self, *args, isolated=True):
        env = dict(self.env)
        if isolated:
            env["FLEET_TEST_ISOLATED"] = "1"
        else:
            env.pop("FLEET_TEST_ISOLATED", None)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "send-desktop.py"), *args],
            env=env, capture_output=True, text=True, check=False, timeout=20,
        )

    def test_terminal_permission_denied_queues_for_board_relay_and_receipt_tracks_lifecycle(self):
        self._write_member(chat_title="Starfix 总控")
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "终端请看板代投", "req-cli-relay-1",
            now=1000.0, runner=perm_runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "queued")
        self.assertTrue(gemini_ax.has_pending(self.fleet_home, self.sid))

        queued_receipt = gemini_desktop.receipt(self.fleet_home, self.sid, "req-cli-relay-1", env=self.env)
        self.assertIsNotNone(queued_receipt)
        self.assertEqual(queued_receipt["status"], "queued")
        self.assertIn("等看板代投", queued_receipt.get("note", ""))

        # CLI read-only receipt check while queued (does not touch osascript or trigger drain)
        q_proc = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-cli-relay-1", isolated=True)
        self.assertEqual(q_proc.returncode, 0, q_proc.stderr)
        self.assertTrue(q_proc.stdout.strip().startswith("QUEUED "), q_proc.stdout)
        self.assertIn("等看板代投", q_proc.stdout)

        # Board drains within 30s (does not wait 120s busy backoff)
        board_runner = FakeOsascript([
            _ok({"status": "idle", "busy": False, "title": "Gemini - Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话", "title": "Gemini - Starfix 总控"}),
        ])
        outcomes = gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0, runner=board_runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(outcomes[self.sid]["sent"], 1)
        self.assertEqual(outcomes[self.sid]["remaining"], 0)

        # CLI read-only receipt check after board drain shows delivered
        d_proc = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-cli-relay-1", isolated=True)
        self.assertEqual(d_proc.returncode, 0, d_proc.stderr)
        self.assertTrue(d_proc.stdout.strip().startswith("DELIVERED "), d_proc.stdout)
        self.assertIn("已送到会话", d_proc.stdout)

    def test_send_desktop_end_to_end_permission_fallback_and_receipt(self):
        import io
        import runpy
        from contextlib import redirect_stdout

        self._write_member(chat_title="Starfix 总控")
        send_script = SCRIPTS / "send-desktop.py"
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        cli_env = dict(self.env)
        cli_env.pop("FLEET_DISPATCH_SOURCE", None)
        cli_env.pop("FLEET_DELIVERY_ID", None)

        # Keep isolation checks safe: fake subprocess.run inside gemini_ax, never touch real osascript.
        with patch.dict(os.environ, cli_env, clear=True), \
                patch.object(gemini_ax, "_guard_real_desktop", return_value=None), \
                patch.object(gemini_desktop.isolation_guard, "check_desktop", return_value=True), \
                patch.object(gemini_ax.subprocess, "run", side_effect=perm_runner), \
                patch.object(sys, "argv", [str(send_script), "gemini", self.sid, "来自终端的正经发话", "req-e2e-1"]), \
                redirect_stdout(io.StringIO()) as out:
            runpy.run_path(str(send_script), run_name="__main__")

        self.assertEqual(out.getvalue().strip(), "QUEUED")
        self.assertEqual(len(perm_runner.calls), 1)

        # Read-only --receipt in a real isolated subprocess must NOT fail the queued item
        q_proc = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-e2e-1", isolated=True)
        self.assertEqual(q_proc.returncode, 0, q_proc.stderr)
        self.assertIn("QUEUED", q_proc.stdout)
        self.assertIn("等看板代投", q_proc.stdout)
        self.assertTrue(gemini_ax.has_pending(self.fleet_home, self.sid))

        # Board drains and delivers
        board_runner = FakeOsascript([
            _ok({"status": "idle", "busy": False, "title": "Gemini - Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话", "title": "Gemini - Starfix 总控"}),
        ])
        outcomes = gemini_desktop.drain_pending_queues(
            self.fleet_home, now=time.time() + 30.0, runner=board_runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(outcomes[self.sid]["sent"], 1)

        d_proc = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-e2e-1", isolated=True)
        self.assertEqual(d_proc.returncode, 0, d_proc.stderr)
        self.assertIn("DELIVERED", d_proc.stdout)
        self.assertIn("已送到会话", d_proc.stdout)

    def test_receipt_query_reports_failed_stage_with_reason_and_missing_receipt(self):
        self._write_member(chat_title="Starfix 总控")
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        gemini_desktop.send(
            self.fleet_home, self.sid, "如果看板也没权限", "req-cli-fail-1",
            now=1000.0, runner=perm_runner, state_dir=self.state_dir, env={},
        )
        # Board drain also encounters permission error -> fails queued item
        board_perm = FakeOsascript([(1, "", PERMISSION_STDERR)])
        gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0, runner=board_perm, state_dir=self.state_dir, env={},
        )
        f_proc = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-cli-fail-1", isolated=True)
        self.assertEqual(f_proc.returncode, 0, f_proc.stderr)
        self.assertTrue(f_proc.stdout.strip().startswith("FAILED "), f_proc.stdout)
        self.assertIn(gemini_ax.PERMISSION_ERROR, f_proc.stdout)

        missing = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-does-not-exist", isolated=True)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("FAILED", missing.stderr)

        bad_args = self._run_receipt_cli("--receipt", "gemini", self.sid, isolated=True)
        self.assertEqual(bad_args.returncode, 1)
        self.assertIn("FAILED", bad_args.stderr)

    def test_receipt_query_is_strictly_read_only_even_when_unisolated(self):
        self._write_member(chat_title="Starfix 总控")
        gemini_ax.enqueue_ax(
            self.fleet_home, self.sid, "只读查回执绝不能触发排空", "req-ro-1",
            expected_title="Starfix 总控", now=1000.0, wait="board",
        )
        queue_file = self.fleet_home / ".gemini-ax-queue" / f"{self.sid}.json"
        before_bytes = queue_file.read_bytes()
        ledger_dir = self.fleet_home / ".gemini-desktop-receipts"
        self.assertFalse(ledger_dir.exists())

        # Remove NO_AUTO_DRAIN to prove --receipt never calls drain_ax_queue or osascript
        env = dict(self.env)
        env.pop("STARFIX_GEMINI_NO_AUTO_DRAIN", None)
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "send-desktop.py"), "--receipt", "gemini", self.sid, "req-ro-1"],
            env=env, capture_output=True, text=True, check=False, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("QUEUED", proc.stdout)
        self.assertEqual(queue_file.read_bytes(), before_bytes)
        self.assertFalse(ledger_dir.exists())

    def test_other_errors_still_fail_without_queueing(self):
        self._write_member(chat_title="Starfix 总控")
        for code, reason in (
            ("draft_not_empty", gemini_ax.DRAFT_NOT_EMPTY_ERROR),
            ("title_mismatch", gemini_ax.TITLE_MISMATCH_ERROR),
            ("offline", "Gemini 桌面版未运行"),
        ):
            with self.subTest(code=code):
                runner = FakeOsascript([_ok({"ok": False, "code": code, "reason": reason})])
                with self.assertRaisesRegex(RuntimeError, re.escape(reason)):
                    gemini_desktop.send(
                        self.fleet_home, self.sid, "其他错误不入队", f"req-err-{code}",
                        now=1000.0, runner=runner, state_dir=self.state_dir, env={},
                    )
                self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

    def test_starfix_app_and_board_paths_keep_permission_error_behavior(self):
        self._write_member(chat_title="Starfix 总控")
        # 1. Starfix App path (FLEET_DISPATCH_SOURCE=client + FLEET_DELIVERY_ID) still fails on permission error
        app_env = {"FLEET_DISPATCH_SOURCE": "client", "FLEET_DELIVERY_ID": "req-app-perm-1"}
        app_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        with self.assertRaises(RuntimeError) as ctx:
            gemini_desktop.send(
                self.fleet_home, self.sid, "来自 App 的消息", "req-app-perm-1",
                now=1000.0, runner=app_runner, state_dir=self.state_dir, env=app_env,
            )
        self.assertEqual(str(ctx.exception), gemini_ax.PERMISSION_ERROR)
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

        # 2. Starfix App path with permission still delivers immediately
        ok_runner = FakeOsascript([_ok({"ok": True, "code": "delivered", "reason": "已送到会话"})])
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, self.sid, "App 有权限直达", "req-app-ok-1",
                now=1001.0, runner=ok_runner, state_dir=self.state_dir, env=app_env,
            ),
            "delivered",
        )

        # 3. Starfix board path (allow_board_relay=False) still fails on permission error
        board_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        with self.assertRaises(RuntimeError) as ctx2:
            gemini_desktop.send(
                self.fleet_home, self.sid, "看板自己发话", "req-board-perm-1",
                now=1002.0, runner=board_runner, state_dir=self.state_dir, env={},
                allow_board_relay=False,
            )
        self.assertEqual(str(ctx2.exception), gemini_ax.PERMISSION_ERROR)
        self.assertFalse(gemini_ax.has_pending(self.fleet_home, self.sid))

    def test_mcp_queue_receipt_is_readable_via_cli(self):
        self._write_member(chat_title=None)
        status = gemini_desktop.send(
            self.fleet_home, self.sid, "走 MCP 队列的消息", "req-mcp-rcpt-1",
            now=1000.0, runner=FakeOsascript([]), state_dir=self.state_dir, env={},
        )
        self.assertEqual(status, "queued")
        q_proc = self._run_receipt_cli("--receipt", "gemini", self.sid, "req-mcp-rcpt-1", isolated=True)
        self.assertEqual(q_proc.returncode, 0, q_proc.stderr)
        self.assertTrue(q_proc.stdout.strip().startswith("QUEUED "), q_proc.stdout)

        claimed = ctl.claim_next(session_id=self.sid)
        self.assertIsNotNone(claimed)
        d_proc = self._run_receipt_cli("--receipt=req-mcp-rcpt-1", "gemini", self.sid, isolated=True)
        self.assertEqual(d_proc.returncode, 0, d_proc.stderr)
        self.assertTrue(d_proc.stdout.strip().startswith("DELIVERED "), d_proc.stdout)
        self.assertIn("已送到会话", d_proc.stdout)

    def test_board_relay_second_message_inherits_note_and_busy_starts_base_backoff(self):
        self._write_member(chat_title="Starfix 总控")
        perm_runner = FakeOsascript([(1, "", PERMISSION_STDERR)])
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, self.sid, "第一条等代投", "req-rel-1",
                now=1000.0, runner=perm_runner, state_dir=self.state_dir, env={},
            ),
            "queued",
        )
        # Second message hits has_pending without calling osascript and keeps board-relay note
        self.assertEqual(
            gemini_desktop.send(
                self.fleet_home, self.sid, "第二条也等代投", "req-rel-2",
                now=1005.0, runner=perm_runner, state_dir=self.state_dir, env={},
            ),
            "queued",
        )
        self.assertEqual(len(perm_runner.calls), 1)
        r2 = gemini_desktop.receipt(self.fleet_home, self.sid, "req-rel-2", env=self.env)
        self.assertEqual(r2["status"], "queued")
        self.assertIn("等看板代投", r2.get("note", ""))

        # Board checks at +30s and finds Gemini busy -> base 120s backoff (next=1150) and note updated
        board_runner = FakeOsascript([
            _ok({"status": "busy", "busy": True, "title": "Gemini - Starfix 总控"}),
            _ok({"status": "idle", "busy": False, "title": "Gemini - Starfix 总控"}),
            _ok({"ok": True, "code": "delivered", "reason": "已送到会话"}),
        ])
        busy_out = gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1030.0, runner=board_runner, state_dir=self.state_dir, env={},
        )
        self.assertTrue(busy_out[self.sid].get("busy"))
        qstate = json.loads((self.fleet_home / ".gemini-ax-queue" / f"{self.sid}.json").read_text(encoding="utf-8"))
        self.assertEqual(qstate["poll_interval"], 120.0)
        self.assertEqual(qstate["next_poll_at"], 1150.0)
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, self.sid, "req-rel-1", env=self.env)["note"],
                         gemini_ax.BUSY_QUEUED_NOTE)

        # At 1150s -> delivers first item, leaves second queued
        done_out = gemini_desktop.drain_pending_queues(
            self.fleet_home, now=1150.0, runner=board_runner, state_dir=self.state_dir, env={},
        )
        self.assertEqual(done_out[self.sid]["sent"], 1)
        self.assertEqual(done_out[self.sid]["remaining"], 1)
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, self.sid, "req-rel-1", env=self.env)["status"], "delivered")
        self.assertEqual(gemini_desktop.receipt(self.fleet_home, self.sid, "req-rel-2", env=self.env)["status"], "queued")

    def test_isolated_receipt_query_ignores_outside_mcp_queue(self):
        with tempfile.TemporaryDirectory() as outside_tmp:
            outside_mcp = Path(outside_tmp) / "outside-mcp"
            ctl.enqueue("外部队列任务", session_id=self.sid, request_id="req-outside-1", root=outside_mcp)
            env = dict(self.env, FLEET_TEST_ISOLATED="1", STARFIX_MCP_DIR=str(outside_mcp))
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "send-desktop.py"), "--receipt", "gemini", self.sid, "req-outside-1"],
                env=env, capture_output=True, text=True, check=False, timeout=20,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("FAILED", proc.stderr)


if __name__ == "__main__":
    unittest.main()
