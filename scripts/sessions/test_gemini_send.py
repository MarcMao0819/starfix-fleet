"""Unit tests for Gemini desktop background AX delivery (`gemini_send.py`).

Never launches or activates Gemini.app; all `osascript` executions are mocked,
and JXA scripts are syntax-checked only via `osacompile -l JavaScript -o /dev/null`.
"""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sessions import gemini_ax, gemini_send, isolation_guard


class FakeRunner:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if not self.responses:
            raise AssertionError(f"未预期的外部命令调用：{cmd}")
        nxt = self.responses.pop(0)
        if callable(nxt):
            return nxt(cmd, kwargs)
        code, out, err = nxt
        return subprocess.CompletedProcess(cmd, code, out, err)


class GeminiSendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        # deliver_text stages under the AX state dir and the outbox under the Gemini cache; keep both private.
        private = patch.dict(os.environ, {
            "STARFIX_GEMINI_AX_STATE_DIR": str(self.root / "ax-state"),
            "STARFIX_GEMINI_CACHE": str(self.root / "gemini-cache"),
        })
        private.start()
        self.addCleanup(private.stop)

    def tearDown(self):
        self.temp.cleanup()

    def test_jxa_scripts_compile_and_never_activate_or_press_keys(self):
        for script in (gemini_ax.PROBE_JXA, gemini_ax.SAY_JXA):
            proc = subprocess.run(
                ["/usr/bin/osacompile", "-l", "JavaScript", "-o", "/dev/null", "-e", script],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("activate(", script)
            self.assertNotIn("key code", script)
            self.assertNotIn("keystroke", script)
        source = Path(gemini_send.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"/usr/bin/open"', source)
        self.assertNotIn("key code 36", source)

    def test_rejects_missing_and_empty_files(self):
        with self.assertRaisesRegex(ValueError, "不存在"):
            gemini_send.validate_task_file(self.root / "missing.txt")
        empty = self.root / "empty.txt"
        empty.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "为空"):
            gemini_send.validate_task_file(empty)

    def test_background_stage_and_send_uses_jxa_without_open_or_frontmost_change(self):
        runner = FakeRunner([
            (0, json.dumps({
                "ok": True,
                "code": "delivered",
                "reason": "已送到会话",
                "front_before": "com.googlecode.iterm2",
                "front_after": "com.googlecode.iterm2",
                "front_changed": False,
            }), ""),
        ])
        receipt = gemini_send.stage_and_send(
            "检查后台投递链路",
            request_id="req_01",
            staging_dir=self.root / "outbox",
            expected_title="Starfix 总控",
            runner=runner,
            env={},
        )
        self.assertEqual(receipt["status"], "sent")
        self.assertFalse(receipt["front_changed"])
        self.assertEqual(len(runner.calls), 1)
        cmd = runner.calls[0][0]
        self.assertEqual(cmd[:4], ["/usr/bin/osascript", "-l", "JavaScript", "-e"])
        self.assertEqual(cmd[-1], "Starfix 总控")

    def test_blocked_in_test_isolated_instance(self):
        task = self.root / "task.txt"
        task.write_text("测试任务\n", encoding="utf-8")
        runner = FakeRunner([])
        with self.assertRaises(isolation_guard.DesktopIsolationError):
            gemini_send.send_file(task, runner=runner, env={"FLEET_TEST_ISOLATED": "1"})
        self.assertEqual(runner.calls, [])

    def test_command_entry_outputs_sent_or_failed(self):
        task = self.root / "ok.txt"
        task.write_text("hello\n", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        runner = FakeRunner([(0, json.dumps({"ok": True, "code": "delivered", "reason": "已送到会话"}), "")])
        with redirect_stdout(out), redirect_stderr(err):
            code = gemini_send.main([str(task), "--chat-title", "Demo"], runner=runner, env={})
        self.assertEqual(code, 0)
        self.assertIn("SENT", out.getvalue())

    def test_stage_task_file_avoids_default_and_non_ascii_collisions_atomically(self):
        outbox = self.root / "outbox"
        explicit = gemini_send.stage_task_file("固定请求", request_id="req_01", staging_dir=outbox)
        self.assertEqual(explicit.name, "req_01.txt")

        default_a = gemini_send.stage_task_file("第一笔默认任务", request_id="task", staging_dir=outbox)
        default_b = gemini_send.stage_task_file("第二笔默认任务", request_id=None, staging_dir=outbox)
        self.assertNotEqual(default_a, default_b)
        self.assertEqual(default_a.read_text(encoding="utf-8"), "第一笔默认任务\n")
        self.assertEqual(default_b.read_text(encoding="utf-8"), "第二笔默认任务\n")

        zh_a = gemini_send.stage_task_file("中文一", request_id="任务一", staging_dir=outbox)
        zh_b = gemini_send.stage_task_file("中文二", request_id="任务二", staging_dir=outbox)
        self.assertNotEqual(zh_a, zh_b)
        self.assertNotEqual(zh_a.name, "task.txt")
        self.assertEqual(zh_a.read_text(encoding="utf-8"), "中文一\n")
        self.assertEqual(zh_b.read_text(encoding="utf-8"), "中文二\n")

        leftovers = [p.name for p in outbox.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
