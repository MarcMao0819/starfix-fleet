#!/usr/bin/env python3
"""Regression tests for TranscriptWorker select-based timeout and zero-thread IPC."""
import io
import json
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BOARD_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BOARD_DIR))
import server  # noqa: E402


class TranscriptWorkerTimeoutTests(unittest.TestCase):
    def test_hung_worker_times_out_and_releases_lock_without_spawning_threads(self):
        worker = server.TranscriptWorker(timeout=0.25)
        sleeper = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        worker.proc = sleeper
        with patch.object(threading.Thread, "start", wraps=threading.Thread.start) as started:
            start = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "worker timeout"):
                worker.ask("member=a", {"root": "/tmp", "demo": True})
            elapsed = time.monotonic() - start
            self.assertEqual(started.call_count, 0)
        self.assertLess(elapsed, 2.5)
        self.assertIsNone(worker.proc)
        self.assertIsNotNone(sleeper.poll())
        self.assertGreater(worker.retry_after, time.monotonic())
        with self.assertRaisesRegex(RuntimeError, "worker unavailable"):
            worker.ask("member=b", {"root": "/tmp", "demo": True})
        self.assertIsNone(worker.proc)
        self.assertTrue(worker.lock.acquire(blocking=False))
        worker.lock.release()
        worker.close()

    def test_exited_worker_still_starts_cooldown(self):
        worker = server.TranscriptWorker()
        self.addCleanup(worker.close)
        worker.proc = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.readline()"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        paths = {"root": "/tmp", "demo": True}
        with self.assertRaisesRegex(RuntimeError, "worker died"):
            worker.ask("member=a", paths)
        self.assertGreater(worker.retry_after, time.monotonic())
        with self.assertRaisesRegex(RuntimeError, "worker unavailable"):
            worker.ask("member=b", paths)

    def test_multiline_and_large_payload_ipc_spawns_zero_threads(self):
        script = (
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    sys.stdout.write(json.dumps({'read_screen': {'backend': 'tmux', 'target': 's1', 'iterm': None}}) + '\\n')\n"
            "    sys.stdout.flush()\n"
            "    _ = sys.stdin.readline()\n"
            "    big = '内容块' * 45000\n"
            "    sys.stdout.write(json.dumps({'ok': True, 'payload': {'text': big}}, ensure_ascii=False) + '\\n')\n"
            "    sys.stdout.flush()\n"
        )
        worker = server.TranscriptWorker(timeout=5.0)
        worker.proc = subprocess.Popen(
            [sys.executable, "-u", "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            with patch.object(threading.Thread, "start", wraps=threading.Thread.start) as started:
                for _ in range(5):
                    payload = worker.ask("member=a", {"root": "/tmp", "demo": True})
                    self.assertEqual(len(payload["text"]), 135000)
                self.assertEqual(started.call_count, 0)
        finally:
            worker.close()

    def test_mock_stdout_without_fileno_falls_back_cleanly(self):
        worker = server.TranscriptWorker(timeout=1.0)
        fake_proc = types.SimpleNamespace(
            stdin=io.StringIO(),
            stdout=io.StringIO(json.dumps({"ok": True, "payload": {"members": {}}}) + "\n"),
            poll=lambda: 0,
            terminate=lambda: None,
            wait=lambda timeout=None: 0,
            kill=lambda: None,
        )
        worker.proc = fake_proc
        got = worker.ask("member=a", {"root": "/tmp", "demo": True})
        self.assertEqual(got, {"members": {}})


if __name__ == "__main__":
    unittest.main()
