"""The board's background Gemini drain thread: when it starts and that one bad pass does not stop it."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import server  # noqa: E402
from sessions import gemini_desktop  # noqa: E402


class GeminiDrainThreadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.live = {"root": str(Path(self.temp.name) / "fleet"), "demo": False}

    def test_live_board_starts_the_drain(self):
        self.assertTrue(server.should_start_gemini_drain(self.live, env={}))

    def test_test_instance_demo_and_opt_out_start_no_drain(self):
        self.assertFalse(server.should_start_gemini_drain(self.live, env={"FLEET_TEST_ISOLATED": "1"}))
        self.assertFalse(server.should_start_gemini_drain(self.live, env={"FLEET_HOME": self.live["root"],
                                                                          "TMPDIR": tempfile.gettempdir()}))
        self.assertFalse(server.should_start_gemini_drain(self.live, env={"STARFIX_GEMINI_NO_AUTO_DRAIN": "1"}))
        self.assertFalse(server.should_start_gemini_drain(dict(self.live, demo=True), env={}))
        self.assertFalse(server.should_start_gemini_drain(None, env={}))

    def test_a_failing_pass_does_not_end_the_thread(self):
        stop = threading.Event()
        roots = []

        def one_pass(root):
            roots.append(root)
            if len(roots) == 1:
                raise RuntimeError("一拍出错")
            if len(roots) >= 3:
                stop.set()

        with patch.object(gemini_desktop, "drain_pending_queues", side_effect=one_pass), \
                patch("sys.stderr") as err:
            worker = threading.Thread(target=server.run_gemini_drain, args=(self.live["root"], stop, 0.01))
            worker.start()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(roots, [self.live["root"]] * 3)
        self.assertTrue(any("一拍出错" in str(c) for c in err.write.call_args_list))

    def test_stopped_drain_runs_no_pass(self):
        stop = threading.Event()
        stop.set()
        with patch.object(gemini_desktop, "drain_pending_queues") as one_pass:
            server.run_gemini_drain(self.live["root"], stop, 0.01)
        one_pass.assert_not_called()

    def test_board_notify_secretary_disables_board_relay_on_desktop(self):
        row = {"backend": "gemini-desktop", "agent_session": "gm-board01"}
        seen = {}

        def fake_dispatch(root, vendor, sid, message, req_id, **kwargs):
            seen.update(root=root, vendor=vendor, sid=sid, message=message, kwargs=kwargs)
            return "delivered"

        with patch("sessions.desktops.dispatch", side_effect=fake_dispatch):
            result = server.notify_secretary(self.live["root"], "sec", row, "测试通知")
        self.assertEqual(result, "delivered")
        self.assertEqual(seen["vendor"], "gemini")
        self.assertIs(seen["kwargs"].get("allow_board_relay"), False)


if __name__ == "__main__":
    unittest.main()
