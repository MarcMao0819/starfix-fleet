import asyncio
import fcntl
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from sessions import member_activity as activity
from sessions import member_transcript as members


def _window(prefix):
    # Built at runtime so the source does not contain a session-shaped literal.
    return str(uuid.UUID(int=(prefix << 96) | prefix))


OLD = _window(0x11111111)
NEW = _window(0x22222222)
OTHER = _window(0x33333333)


def process(pid, tty, cmd, executable=None):
    return activity.fleet_import.Process(
        pid, pid, pid, tty, "", executable or cmd.split()[0], cmd, 1)


class ITermRebindTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        inherited = {name: value for name, value in os.environ.items() if name.startswith(("TMUX", "FLEET_"))}
        for name in inherited:
            os.environ.pop(name)
        self.addCleanup(os.environ.update, inherited)
        self.root = Path(directory.name)
        self.table = self.root / "fleet-table.json"
        self.probe = activity.MemberActivity()
        self.envs = {}
        self.processes = Mock()
        self.processes.open_files.return_value = {}
        terminal = patch.object(members, "process_iterm_session", side_effect=lambda pid: self.envs.get(pid))
        screen = patch.object(activity._iterm_tabs, "screen", return_value=None)
        for mocked in (terminal, screen):
            mocked.start()
            self.addCleanup(mocked.stop)

    def write_roster(self, rows):
        self.table.write_text(json.dumps(rows), encoding="utf-8")

    def saved_roster(self):
        return json.loads(self.table.read_text(encoding="utf-8"))

    def read(self, rows, procs, snapshot, *, ensure=None):
        self.processes.list.return_value = procs
        stderr = io.StringIO()
        with patch.object(members._iterm_tabs, "peek", return_value=snapshot) as peeked, \
             patch.object(members._iterm_tabs, "ensure", return_value=ensure if ensure is not None else snapshot) as forced, \
             redirect_stderr(stderr):
            status, unavailable = self.probe.read(rows, self.processes, roster_path=self.table)
        return status, unavailable, stderr.getvalue(), peeked, forced

    def test_expired_cache_is_unknown_and_keeps_the_previous_status(self):
        cache = members.ITermTabs()
        cache.result = ([(NEW, "ttys001")], False)
        cache.valid_until = time.monotonic() - 1
        self.assertEqual(cache.peek(), (None, True))

        self.envs[2] = OLD
        rows = {"crew": {"backend": "iterm", "iterm": NEW, "vendor": "cursor-agent", "name": "甲"}}
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        self.write_roster(rows)
        status, unavailable, log, peeked, forced = self.read(rows, procs, ([(NEW, "ttys001")], False))
        self.assertEqual(status["crew"]["status"], "idle")
        self.assertFalse(unavailable)
        forced.assert_not_called()

        status, unavailable, log, peeked, forced = self.read(
            rows, procs, (None, True), ensure=(None, True))
        self.assertEqual(status["crew"]["status"], "idle")
        self.assertNotEqual(status["crew"]["status"], "exited")
        self.assertTrue(unavailable)
        self.assertEqual(log, "")
        self.assertEqual(self.saved_roster()["crew"]["iterm"], NEW)
        forced.assert_called_once()

    def test_old_env_and_new_roster_stay_online_when_the_tty_matches(self):
        self.envs[2] = OLD
        rows = {"crew": {"backend": "iterm", "iterm": NEW, "vendor": "cursor-agent"}}
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        self.write_roster(rows)
        before = self.table.read_bytes()
        status, unavailable, log, _peeked, forced = self.read(rows, procs, ([(NEW, "ttys001")], False))
        self.assertEqual(status["crew"]["status"], "idle")
        self.assertFalse(unavailable)
        self.assertEqual(log, "")
        self.assertEqual(self.table.read_bytes(), before)
        forced.assert_not_called()

    def test_old_env_and_old_roster_rebind_to_the_live_window(self):
        self.envs[2] = OLD
        rows = {
            "crew": {"backend": "iterm", "iterm": OLD, "vendor": "cursor-agent", "cwd": "/work", "name": "甲"},
            "neighbor": {"backend": "iterm", "iterm": OTHER, "name": "乙", "note": "leave"},
        }
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        self.write_roster(rows)
        status, unavailable, log, _peeked, _forced = self.read(
            rows, procs, ([(NEW, "ttys001"), (OTHER, "ttys009")], False))
        self.assertEqual(status["crew"]["status"], "idle")
        self.assertFalse(unavailable)
        self.assertEqual(log, f"窗号改绑 {OLD}→{NEW}\n")
        saved = self.saved_roster()
        self.assertEqual(saved["crew"]["iterm"], NEW)
        self.assertEqual(saved["crew"]["cwd"], "/work")
        self.assertEqual(saved["crew"]["name"], "甲")
        self.assertEqual(saved["neighbor"], rows["neighbor"])
        self.assertEqual(rows["crew"]["iterm"], NEW)
        self.assertTrue(self.table.with_suffix(self.table.suffix + ".bak").is_file())
        again, _, second_log, _, _ = self.read(rows, procs, ([(NEW, "ttys001"), (OTHER, "ttys009")], False))
        self.assertEqual(again["crew"]["status"], "idle")
        self.assertEqual(second_log, "")

    def test_a_dead_process_is_exited_and_a_live_process_with_an_empty_snapshot_is_not(self):
        rows = {"crew": {"backend": "iterm", "iterm": OLD, "vendor": "cursor-agent"}}
        self.write_roster(rows)
        dead, _, log, _, _ = self.read(rows, [process(1, "??", "iTerm2", "iTerm2")], ((), False))
        self.assertEqual(dead["crew"]["status"], "exited")
        self.assertEqual(log, "")

        self.envs[2] = OLD
        alive_rows = {"crew": {"backend": "iterm", "iterm": OLD, "vendor": "cursor-agent"}}
        alive, _, log, _, _ = self.read(
            alive_rows,
            [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")],
            ((), False))
        self.assertEqual(alive["crew"]["status"], "idle")
        self.assertNotEqual(alive["crew"]["status"], "exited")
        self.assertEqual(log, "")

    def test_a_failed_process_list_does_not_exit(self):
        self.envs[2] = OLD
        rows = {"crew": {"backend": "iterm", "iterm": NEW, "vendor": "cursor-agent"}}
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        self.write_roster(rows)
        self.read(rows, procs, ([(NEW, "ttys001")], False))
        self.processes.process_list.ok = False
        status, unavailable, log, _, _ = self.read(rows, [], ((), False))
        self.assertEqual(status["crew"]["status"], "idle")
        self.assertTrue(unavailable)
        self.assertEqual(log, "")

    def test_an_ambiguous_tty_does_not_rebind_or_exit(self):
        self.envs[2] = OLD
        rows = {
            "crew": {"backend": "iterm", "iterm": OLD, "vendor": "cursor-agent", "name": "甲"},
            "neighbor": {"backend": "iterm", "iterm": OTHER, "vendor": "cursor-agent", "name": "乙"},
        }
        self.write_roster(rows)
        before = self.table.read_bytes()
        status, _, log, _, _ = self.read(
            rows,
            [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")],
            ([(NEW, "ttys001"), (OTHER, "ttys001")], False))
        self.assertNotEqual(status.get("crew", {}).get("status"), "exited")
        self.assertEqual(log, "")
        self.assertEqual(self.table.read_bytes(), before)

    def test_prefix_and_full_ids_are_the_same_window_in_both_directions(self):
        self.assertTrue(members.windows_match(NEW[:8], NEW))
        self.assertTrue(members.windows_match(NEW, NEW[:8]))
        self.envs[2] = OLD
        rows = {"crew": {"backend": "iterm", "iterm": NEW[:8], "vendor": "cursor-agent"}}
        self.write_roster(rows)
        before = self.table.read_bytes()
        status, _, log, _, _ = self.read(
            rows,
            [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")],
            ([(NEW, "ttys001")], False))
        self.assertEqual(status["crew"]["status"], "idle")
        self.assertEqual(log, "")
        self.assertEqual(self.table.read_bytes(), before)

    def test_rebind_rereads_under_the_lock_and_keeps_the_neighbor(self):
        self.write_roster({
            "crew": {"backend": "iterm", "iterm": OLD, "cwd": "/old", "name": "甲"},
            "neighbor": {"backend": "iterm", "iterm": OTHER, "name": "乙", "note": "leave"},
        })
        lock_path = self.table.with_suffix(self.table.suffix + ".lock")
        with lock_path.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            outcome = {}

            def move():
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    outcome["result"] = members.rebind_iterm_window(self.table, "crew", OLD, NEW)
                outcome["log"] = stderr.getvalue()

            thread = threading.Thread(target=move)
            thread.start()
            time.sleep(0.05)
            current = self.saved_roster()
            current["crew"]["cwd"] = "/new"
            current["crew"]["cmd"] = "cursor-agent"
            current["neighbor"]["name"] = "乙改"
            self.table.write_text(json.dumps(current), encoding="utf-8")
            fcntl.flock(held, fcntl.LOCK_UN)
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["result"], "moved")
        self.assertEqual(outcome["log"], f"窗号改绑 {OLD}→{NEW}\n")
        saved = self.saved_roster()
        self.assertEqual(saved["crew"]["iterm"], NEW)
        self.assertEqual(saved["crew"]["cwd"], "/new")
        self.assertEqual(saved["crew"]["cmd"], "cursor-agent")
        self.assertEqual(saved["crew"]["name"], "甲")
        self.assertEqual(saved["neighbor"]["iterm"], OTHER)
        self.assertEqual(saved["neighbor"]["name"], "乙改")
        self.assertEqual(saved["neighbor"]["note"], "leave")

    def test_worker_json_list_matches_the_direct_tuple_and_rebinds(self):
        self.envs[2] = OLD
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        snapshot = ([(NEW, "ttys001")], False)
        wire = json.loads(json.dumps({"tabs": snapshot}))["tabs"]
        self.assertIsInstance(wire, list)
        local = [(OLD, "ttys001")]
        direct = members.iterm_member_ttys({"crew": NEW}, procs, local, snapshot)
        listed = members.iterm_member_ttys({"crew": NEW}, procs, local, wire)
        self.assertEqual(listed, direct)
        self.assertEqual(listed[0]["crew"], "ttys001")
        self.assertFalse(listed[1])
        self.assertFalse(listed[2])
        rows = {"crew": {"backend": "iterm", "iterm": OLD, "vendor": "cursor-agent", "cwd": "/work", "name": "甲"}}
        self.write_roster(rows)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            members.iterm_member_ttys(
                {"crew": OLD}, procs, local, wire, roster_path=self.table, rows=rows)
        self.assertEqual(stderr.getvalue(), f"窗号改绑 {OLD}→{NEW}\n")
        self.assertEqual(self.saved_roster()["crew"]["iterm"], NEW)
        self.assertEqual(self.saved_roster()["crew"]["cwd"], "/work")

    def test_a_confirmed_dead_member_exits_even_when_another_tab_has_no_tty(self):
        self.envs[2] = OLD
        rows = {
            "crew": {"backend": "iterm", "iterm": OLD, "vendor": "cursor-agent"},
            "gone": {"backend": "iterm", "iterm": OTHER, "vendor": "cursor-agent"},
        }
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        self.write_roster(rows)
        missing, _, log, _, _ = self.read(rows, procs, ((), False))
        self.assertEqual(missing["crew"]["status"], "idle")
        self.assertNotEqual(missing["crew"]["status"], "exited")
        self.assertEqual(missing["gone"]["status"], "exited")
        self.assertEqual(log, "")
        self.assertEqual(self.saved_roster()["crew"]["iterm"], OLD)

        self.write_roster(rows)
        listed, _, log, _, _ = self.read(rows, procs, ([(NEW, "ttys001")], False))
        self.assertEqual(listed["crew"]["status"], "idle")
        self.assertEqual(listed["gone"]["status"], "exited")
        self.assertEqual(self.saved_roster()["crew"]["iterm"], NEW)
        self.assertEqual(log, f"窗号改绑 {OLD}→{NEW}\n")

    def test_a_failed_read_or_an_unmatched_process_stays_unknown(self):
        self.envs[2] = OLD
        rows = {
            "crew": {"backend": "iterm", "iterm": NEW, "vendor": "cursor-agent"},
            "gone": {"backend": "iterm", "iterm": OTHER, "vendor": "cursor-agent"},
        }
        procs = [process(1, "??", "iTerm2", "iTerm2"), process(2, "ttys001", "cursor-crew")]
        self.write_roster(rows)
        unclear, unavailable, log, _, _ = self.read(rows, procs, ((), False))
        self.assertFalse(unavailable)
        self.assertNotEqual(unclear.get("crew", {}).get("status"), "exited")
        self.assertNotEqual(unclear.get("gone", {}).get("status"), "exited")
        self.assertEqual(log, "")
        self.assertEqual(self.saved_roster()["crew"]["iterm"], NEW)

        self.processes.process_list.ok = False
        failed, unavailable, log, _, _ = self.read(rows, [], (None, True), ensure=(None, True))
        self.assertTrue(unavailable)
        self.assertNotEqual(failed.get("crew", {}).get("status"), "exited")
        self.assertNotEqual(failed.get("gone", {}).get("status"), "exited")
        self.assertEqual(log, "")


class SessionFacts:
    def __init__(self, sid, variables):
        self.session_id = sid
        self.variables = variables

    async def async_get_variable(self, name):
        return self.variables.get(name)


class OneTab:
    def __init__(self, sessions):
        self.sessions = sessions


class OneWindow:
    def __init__(self, sessions):
        self.tabs = [OneTab(sessions)]


class ListedWindows:
    def __init__(self, windows):
        self.list_sessions_response = self
        self.windows = windows


class FakeIterm:
    class rpc:
        @staticmethod
        async def async_list_sessions(connection):
            return connection

    class Window:
        @staticmethod
        def create_from_proto(connection, item):
            return item


class ITermSnapshotEntryTests(unittest.TestCase):
    def setUp(self):
        self.lines = [b"tabs\n", b""]
        self.listed = []

    def read_tabs(self, sessions, processes):
        def listed(owner):
            self.listed.append(owner)
            return processes

        reader = Mock()
        reader.readline.side_effect = lambda: self.lines.pop(0) if self.lines else b""
        out = io.StringIO()
        layout = ListedWindows([OneWindow(sessions)])
        with patch.dict(sys.modules, {"iterm2": FakeIterm}), \
             patch.object(sys, "stdin", Mock(buffer=reader)), \
             patch.object(sys, "__stdout__", out), \
             patch.object(members.fleet_import.Processes, "list", listed):
            asyncio.run(members.serve_tab_requests(layout))
        return json.loads(out.getvalue()), len(self.listed)

    def test_restored_sessions_take_the_login_pid_tty_from_one_process_table(self):
        kept = _window(0x44444444)
        restored = _window(0x55555555)
        shared_a = _window(0x66666666)
        shared_b = _window(0x77777777)
        tabs, calls = self.read_tabs([
            SessionFacts(kept, {"tty": "/dev/ttys057", "pid": "1"}),
            SessionFacts(restored, {"tty": None, "pid": "49406"}),
            SessionFacts(shared_a, {"tty": "", "pid": 88888}),
            SessionFacts(shared_b, {"tty": None, "pid": "88889"}),
            SessionFacts(_window(0x88888888), {"tty": None, "pid": "nope"}),
            SessionFacts(_window(0x99999999), {"tty": None, "pid": 77777}),
        ], [
            process(49406, "ttys015", "login"),
            process(88888, "ttys020", "login"),
            process(88889, "ttys020", "login"),
        ])
        self.assertEqual(tabs, [[kept, "ttys057"], [restored, "ttys015"]])
        self.assertEqual(calls, 1)

    def test_an_api_tty_does_not_read_the_process_table(self):
        kept = _window(0x44444444)
        tabs, calls = self.read_tabs([
            SessionFacts(kept, {"tty": "/dev/ttys057"}),
        ], [process(1, "ttys001", "login")])
        self.assertEqual(tabs, [[kept, "ttys057"]])
        self.assertEqual(calls, 0)

    def test_identity_snapshot_preserves_listed_windows_without_a_tty(self):
        self.lines = [b"identity\n", b""]
        tabs, calls = self.read_tabs([
            SessionFacts(NEW, {"pid": 202}),
            SessionFacts(OLD, {"pid": 303}),
            SessionFacts(OTHER, {"tty": "/dev/ttys009"}),
        ], [process(202, "ttys001", "login")])
        self.assertEqual(tabs, [[NEW, "ttys001"], [OLD, None], [OTHER, "ttys009"]])
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
