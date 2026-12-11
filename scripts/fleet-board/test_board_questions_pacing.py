"""Regression tests for BoardQuestions cooldown and idle pacing."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server


class BoardQuestionsPacingTests(unittest.TestCase):
    def test_cooldown_starts_after_completion_and_uses_idle_vs_active_interval(self):
        worker = Mock()
        worker.ask.return_value = []
        bq = server.BoardQuestions(worker, {"root": "/tmp", "fleet_table": "/tmp/table.json"},
                                   idle_interval=3.0, active_interval=1.5)
        self.addCleanup(bq.close)
        table = {"lead": {"backend": "tmux"}}

        now = [100.0]
        with patch.object(server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(server._iterm_tabs, "peek", return_value=((), False)):
            bq.snapshot(table, {})
            self.assertIsNotNone(bq.future)
            bq.future.result(timeout=3)

            # Even if the scan took 2 seconds, collecting it sets cooldown from completion time (102 + 3 = 105).
            now[0] = 102.0
            bq.snapshot(table, {})
            self.assertIsNone(bq.future)
            self.assertEqual(worker.ask.call_count, 1)

            now[0] = 104.5
            bq.snapshot(table, {})
            self.assertIsNone(bq.future)
            self.assertEqual(worker.ask.call_count, 1)

            # Once idle cooldown elapses, next scan runs; if a question is returned, active_interval (1.5s) applies.
            worker.ask.return_value = [{"asker_key": "lead", "question": "Proceed?"}]
            now[0] = 105.0
            bq.snapshot(table, {})
            self.assertIsNotNone(bq.future)
            bq.future.result(timeout=3)

            now[0] = 105.5
            rows = bq.snapshot(table, {})
            self.assertEqual(len(rows), 1)
            self.assertIsNone(bq.future)

            now[0] = 106.5
            bq.snapshot(table, {})
            self.assertIsNone(bq.future)

            now[0] = 107.0
            bq.snapshot(table, {})
            self.assertIsNotNone(bq.future)
            bq.future.result(timeout=3)
            self.assertEqual(worker.ask.call_count, 3)

    def test_lazy_pane_ttys_only_called_when_scan_starts_and_broken_pipe_is_quiet(self):
        import host_send

        worker = Mock()
        worker.ask.return_value = []
        pane_loader = Mock(return_value={"lead": "ttys001"})
        bq = server.BoardQuestions(worker, {"root": "/tmp", "fleet_table": "/tmp/table.json"},
                                   idle_interval=5.0, active_interval=1.5)
        self.addCleanup(bq.close)
        table = {"lead": {"backend": "tmux"}}
        now = [200.0]
        with patch.object(server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(server._iterm_tabs, "peek", return_value=((), False)):
            bq.snapshot(table, pane_loader)
            bq.future.result(timeout=3)
            self.assertEqual(pane_loader.call_count, 1)
            now[0] = 201.0
            bq.snapshot(table, pane_loader)
            now[0] = 202.0
            bq.snapshot(table, pane_loader)
            self.assertEqual(pane_loader.call_count, 1)

        handler = object.__new__(host_send.BoardTransport)
        handler.close_connection = False
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError(32, "Broken pipe")
        handler._send(200, "application/json", b"{}")
        self.assertTrue(handler.close_connection)


if __name__ == "__main__":
    unittest.main()
