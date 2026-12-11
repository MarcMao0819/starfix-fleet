"""A test instance never types into a live iTerm window or resolves one from a roster
outside its own directory. The roster here is synthetic (shaped like a live one, with a made-up session id),
and every sender is a stand-in that records calls; nothing reads or writes a live fleet directory.
"""
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SCRIPTS / "lib"))
import host_send  # noqa: E402
import isolation_guard as guard  # noqa: E402
import server  # noqa: E402
from test_host_send import authorize, keys_home  # noqa: E402

LIVE_HOME = "/opt/starfix-isoguard-absent/fleet-data"
FAKE_SID = "w0t0p0:ISOGUARD-FAKE-SECRETARY-SESSION"
SECRETARY = {"name": "书记", "role": "secretary", "backend": "iterm", "iterm": FAKE_SID, "vendor": "claude"}


def synthetic_roster(directory):
    path = Path(directory) / "fleet-table.json"
    path.write_text(json.dumps({"secretary-a": SECRETARY,
                                "crew-a": {"name": "舰员", "role": "crew", "backend": "tmux", "session": "crew-a"}}),
                    encoding="utf-8")
    return path


def keypair(directory, name):
    private = Path(directory) / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(private), "-N", "", "-C", name], check=True)
    return private


def signed(private, **fields):
    public = host_send.public_from_private(str(private))
    fingerprint = host_send.fingerprint_of(public)
    purpose = fields.get("purpose", "send")
    payload = host_send.canonical(fields["alias"], fingerprint, fields["request_id"], fields.get("member", ""),
                                  fields.get("text", ""), purpose)
    return {"action": fields["action"], "alias": fields["alias"], "public_key": public,
            "signature": host_send.sign(str(private), payload), "request_id": fields["request_id"],
            "member": fields.get("member", ""), "text": fields.get("text", ""),
            "token": fields.get("token", ""), "purpose": purpose}, fingerprint


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="isog-root-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "fh"
        self.root.mkdir()
        # Stand-in senders: the scripts directory a delivery would run, recording every call. It sits outside this
        # test's private directory, where the App's own scripts live, so the gate treats it as the real one.
        self.calls = self.tmp / "sender-calls"
        self.fake_scripts = Path(tempfile.mkdtemp(prefix="isog-app-scripts-")).resolve()
        self.addCleanup(shutil.rmtree, self.fake_scripts, True)
        for name in ("send-to-session.sh", "send-to-tmux.sh"):
            (self.fake_scripts / name).write_text(f'echo "{name} $*" >> "{self.calls}"\necho DELIVERED\n',
                                                  encoding="utf-8")
        self.runs = []
        real_run = subprocess.run

        def recording_run(argv, *args, **kwargs):
            if any(str(part).endswith(("send-to-session.sh", "send-to-tmux.sh")) for part in argv):
                self.runs.append(argv)
            return real_run(argv, *args, **kwargs)

        patcher = mock.patch.object(host_send.subprocess, "run", side_effect=recording_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def environment(self, **values):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("FLEET_", "STEWARD_")) and k not in ("TMUX", "TMUX_PANE", "TMUX_TMPDIR")}
        env.update({"FLEET_SCRIPTS_DIR": str(self.fake_scripts), **values})
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_no_send(self):
        self.assertEqual(self.runs, [])
        self.assertFalse(self.calls.exists(), "a stand-in sender was called")


class MergedBoardMeterTests(GateCase):
    """CAR28 merge pin (board.py imports): on one test-instance board the STEWARD meter, tokens over the
    model's real window, and the ISO-GUARD roster guard both hold."""

    ROW = {"name": "Fable 舰长", "role": "captain", "backend": "tmux", "session": "fable", "vendor": "claude"}

    def board_members(self, table):
        root = self.root
        status = root / "universal-status.json"
        status.write_text(json.dumps({"heartbeat": time.time(), "mode": "universal", "targets": {"fable": {
            "key": "fable", "backend": "tmux", "model": "claude-fable-5-2[1m]", "tokens": 410_000,
            "used_percentage": 99, "window": 400_000, "threshold": {"percent": 40}}}}), encoding="utf-8")
        self.environment(FLEET_HOME=str(root), FLEET_TABLE=str(table), FLEET_TEST_ISOLATED="1")

        class Handler(server.Handler):
            paths = {"root": str(root), "fleet_table": str(table), "demo": False,
                     "activator": str(root / "absent-tasks"), "snapshot": None,
                     "steward": str(status), "universal_steward": str(status)}
            member_activity = type("Activity", (), {"read": lambda *a, **kw: ({}, False)})()

        http_server = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=http_server.serve_forever, kwargs={"poll_interval": 0.005})
        worker.start()
        try:
            client = http.client.HTTPConnection(*http_server.server_address, timeout=5)
            client.request("GET", "/api/board")
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            board = json.loads(response.read())
            client.close()
        finally:
            http_server.shutdown()
            http_server.server_close()
            worker.join(5)
        return {row["key"]: row for row in board["members"]}

    def test_fable_meter_uses_the_private_roster_and_its_real_window(self):
        own = self.root / "fleet-table.json"
        own.write_text(json.dumps({"fable": self.ROW}), encoding="utf-8")
        members = self.board_members(own)
        meter = members["fable"]["handoff_meter"]
        self.assertEqual((meter["used_percentage"], meter["window"], meter["tokens"], meter["estimated"]),
                         (41, 1_000_000, 410_000, False))
        self.assert_no_send()

    def test_outside_roster_is_read_zero_times_and_shows_no_meter(self):
        outside_dir = Path(tempfile.mkdtemp(prefix="isog-outside-")).resolve()
        self.addCleanup(shutil.rmtree, outside_dir, True)
        outside = outside_dir / "fleet-table.json"
        outside.write_text(json.dumps({"fable": self.ROW}), encoding="utf-8")
        own = self.root / "fleet-table.json"
        own.symlink_to(outside)
        load_json, reads = server.board.load_json, []

        def observe(path):
            if path and Path(path).resolve() == outside:
                reads.append(path)
            return load_json(path)

        with mock.patch.object(server.board, "load_json", observe), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            members = self.board_members(own)
        self.assertEqual((reads, members), ([], {}))
        self.assertIn(f"{guard.BLOCKED} exit=server.board_roster target={own}", stderr.getvalue())


class SecretaryWindowTests(GateCase):
    """Acceptance 1: the secretary row (iTerm) as target from an isolated FLEET_HOME."""

    def test_temporary_home_alone_refuses_the_iterm_secretary(self):
        self.environment(FLEET_HOME=str(self.root))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            word, detail = host_send.deliver_terminal(self.root, dict(SECRETARY, key="secretary-a"),
                                                      "回归 ISO-GUARD", "remote:up", "claude")
        self.assertEqual(word, guard.BLOCKED)
        self.assertIn(f"{guard.BLOCKED} exit=host_send.deliver_terminal target={FAKE_SID}", stderr.getvalue())
        self.assert_no_send()

    def test_flag_refuses_even_outside_a_temporary_directory(self):
        self.environment(FLEET_TEST_ISOLATED="1")
        with contextlib.redirect_stderr(io.StringIO()):
            word, _ = host_send.deliver_terminal(Path(LIVE_HOME), dict(SECRETARY, key="secretary-a"),
                                                 "回归 ISO-GUARD", "remote:up", "claude")
        self.assertEqual(word, guard.BLOCKED)
        self.assert_no_send()

    def test_board_notice_to_the_iterm_secretary_is_refused(self):
        self.environment(FLEET_HOME=str(self.root))
        with contextlib.redirect_stderr(io.StringIO()):
            word = server.notify_secretary(self.root, "secretary-a", SECRETARY, "回归 ISO-GUARD", raw=True)
        self.assertEqual(word, guard.BLOCKED)
        self.assert_no_send()

    def test_board_notice_to_a_desktop_secretary_is_refused(self):
        from sessions import codex_desktop
        self.environment(FLEET_HOME=str(self.root))
        row = {"name": "书记", "role": "secretary", "backend": "codex-desktop",
               "agent_session": "ISOGUARD-FAKE-DESKTOP-SESSION"}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), \
                mock.patch.object(codex_desktop, "send", side_effect=AssertionError("desktop transport used")):
            self.assertEqual(server.notify_secretary(self.root, "secretary-a", row, "回归 ISO-GUARD", raw=True),
                             guard.BLOCKED)
            self.assertEqual(server.notify_secretary(self.root, "secretary-a", row, "回归 ISO-GUARD"), "failed")
        self.assertIn(f"{guard.BLOCKED} exit=desktops.dispatch target=codex:", stderr.getvalue())

    def test_own_stand_in_sender_still_receives(self):
        own = self.tmp / "own-scripts"
        shutil.copytree(self.fake_scripts, own)
        self.environment(FLEET_HOME=str(self.root), FLEET_SCRIPTS_DIR=str(own))
        word, _ = host_send.deliver_terminal(self.root, dict(SECRETARY, key="secretary-a"),
                                             "替身 ISO-GUARD", "remote:up", "claude")
        self.assertEqual(word, "DELIVERED")
        self.assertIn("send-to-session.sh", self.calls.read_text(encoding="utf-8"))

    def test_live_home_without_flag_still_sends(self):
        self.environment()
        word, _ = host_send.deliver_terminal(Path(LIVE_HOME), dict(SECRETARY, key="secretary-a"),
                                             "正式实例 ISO-GUARD", "remote:up", "claude")
        self.assertEqual(word, "DELIVERED")
        self.assertEqual(len(self.runs), 1)


class OutsideRosterTests(GateCase):
    """Acceptance 2: FLEET_TABLE names a synthetic roster in another private directory, outside this
    instance's temporary root; a colleague notice for the secretary must not reach any sender."""

    def setUp(self):
        super().setUp()
        self.elsewhere = Path(tempfile.mkdtemp(prefix="isog-elsewhere-")).resolve()
        self.addCleanup(shutil.rmtree, self.elsewhere, True)
        self.table = synthetic_roster(self.elsewhere)

    def test_roster_outside_counts_as_absent(self):
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertIsNone(host_send._roster(self.root))
            self.assertIsNone(host_send.resolve_secretary(host_send._roster(self.root) or {}, host_send.SECRETARY_MARK))
        self.assertIn(f"{guard.BLOCKED} exit=host_send._roster target={self.table}", stderr.getvalue())

    def test_flagged_inherited_formal_roster_is_never_opened(self):
        inherited = Path(LIVE_HOME) / "fleet-table.json"
        self.environment(FLEET_HOME=LIVE_HOME, FLEET_TABLE=str(inherited), FLEET_TEST_ISOLATED="1")
        synthetic = self.table.read_text(encoding="utf-8")
        stderr = io.StringIO()
        with mock.patch.object(Path, "read_text", return_value=synthetic) as read, contextlib.redirect_stderr(stderr):
            rows = host_send._roster(LIVE_HOME)
            self.assertIsNone(rows)
            self.assertIsNone(host_send.resolve_secretary(rows or {}, host_send.SECRETARY_MARK))
            read.assert_not_called()
        self.assertIn(f"{guard.BLOCKED} exit=host_send._roster target={inherited}", stderr.getvalue())
        self.assert_no_send()

    def test_auto_pair_notice_refuses_a_default_roster_linked_outside(self):
        own_table = self.root / "fleet-table.json"
        own_table.symlink_to(self.table)
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(own_table), FLEET_TEST_ISOLATED="1")
        read_text = Path.read_text
        outside_reads = []

        def observe(path, *args, **kwargs):
            if path.resolve() == self.table:
                outside_reads.append(path)
            return read_text(path, *args, **kwargs)

        stderr = io.StringIO()
        with mock.patch.object(Path, "read_text", observe), contextlib.redirect_stderr(stderr), \
                mock.patch.object(host_send, "deliver", return_value=("DELIVERED", "stub")) as sender:
            host_send.notify_secretary(self.root, "synthetic notice", "up")
        self.assertEqual((outside_reads, sender.call_count), ([], 0))
        self.assertIn(f"{guard.BLOCKED} exit=host_send._own_roster target={own_table}", stderr.getvalue())

    def test_auto_pair_notice_still_delivers_in_an_unflagged_live_shape(self):
        home = Path(LIVE_HOME)
        own_table = home / "fleet-table.json"
        self.environment(FLEET_HOME=str(home), FLEET_TABLE=str(own_table))
        self.assertFalse(guard.is_test_instance())
        synthetic = self.table.read_text(encoding="utf-8")
        stderr = io.StringIO()
        with mock.patch.object(Path, "read_text", autospec=True, return_value=synthetic) as read, \
                contextlib.redirect_stderr(stderr), \
                mock.patch.object(host_send, "deliver", return_value=("DELIVERED", "stub")) as sender:
            host_send.notify_secretary(home, "synthetic notice", "up")
        read.assert_called_once_with(own_table, encoding="utf-8-sig")
        sender.assert_called_once_with(home, dict(SECRETARY, key="secretary-a"), "synthetic notice", "up")
        self.assertNotIn(guard.BLOCKED, stderr.getvalue())

    def test_board_cannot_reopen_an_outside_roster_for_legacy_chat(self):
        own_table = self.root / "fleet-table.json"
        own_table.symlink_to(self.table)
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(own_table), FLEET_TEST_ISOLATED="1")
        chat = self.root / "owner-chat.jsonl"
        chat.write_text(json.dumps({"from": "负责人", "recipientKey": "crew-a", "deliveryId": "fixture",
                                    "text": "synthetic"}) + "\n", encoding="utf-8")
        queue = self.root / ".send-queue"
        queue.mkdir()
        (queue / "fixture.json").write_text(json.dumps({"id": "fixture", "backend": "tmux", "local": True,
                                                         "target": "crew-a", "status": "delivered"}))
        board = server.board
        load_json = board.load_json
        outside_reads = []

        def observe(path):
            if path and Path(path).resolve() == self.table:
                outside_reads.append(path)
            return load_json(path)

        for configured in (None, "", str(self.table)):
            with self.subTest(configured=configured), mock.patch.object(board, "load_json", observe), \
                    contextlib.redirect_stderr(io.StringIO()):
                outside_reads.clear()
                payload = board.build_board(self.root, None, None, None, chat=chat, fleet_table=configured)
                self.assertEqual(outside_reads, [])
                self.assertEqual(payload["members"], [])
                self.assertNotIn("deliveryStatus", payload["chat"][0])
        with mock.patch.object(board, "load_json", observe), contextlib.redirect_stderr(io.StringIO()):
            outside_reads.clear()
            row, = board.load_chat(chat, root=self.root)
        self.assertEqual(outside_reads, [])
        self.assertNotIn("deliveryStatus", row)

    def test_colleague_notice_refused_and_logged(self):
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table))
        private = keypair(self.tmp, "up")
        # Build 1618: a Mac pairs a key listed in authorized_keys (a private home here) on its first announce.
        authorize(keys_home(self), private)
        host_send.enable(self.root, host_send.CONFIRM)
        ask, _ = signed(private, action="announce", alias="up", request_id="announce")
        token = host_send.handle(self.root, ask)["token"]
        body, _ = signed(private, action="send", alias="up", request_id="notice", member="@secretary",
                         text="新上游 up 已自动配对 ISO-GUARD", token=token)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = host_send.handle(self.root, body)
        self.assertEqual(result["code"], "test_isolation_blocked")
        self.assertIn(guard.BLOCKED, stderr.getvalue())
        log = (self.root / "peers" / "log.jsonl").read_text(encoding="utf-8")
        self.assertIn(guard.BLOCKED, log)
        self.assert_no_send()

    def test_same_roster_inside_the_root_still_never_types_into_iterm(self):
        inside = synthetic_roster(self.tmp)
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(inside))
        with contextlib.redirect_stderr(io.StringIO()):
            picked = host_send.resolve_secretary(host_send._roster(self.root), host_send.SECRETARY_MARK)
            self.assertEqual(picked[0], "secretary-a")
            word, _ = host_send.deliver(self.root, dict(picked[1], key=picked[0]), "回归 ISO-GUARD", "up")
        self.assertEqual(word, guard.BLOCKED)
        self.assert_no_send()

    def test_board_reads_only_its_own_roster(self):
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), \
                mock.patch.object(server, "deliver_terminal", side_effect=AssertionError("delivered")):
            paths = server.runtime_paths(False)
            self.assertIsNone(paths["fleet_table"])
            self.assertEqual(server.board_members(paths), {})
            self.assertEqual(server.notify_mass_exit(paths, "回归 ISO-GUARD"), "FAILED")
        self.assertIn(f"{guard.BLOCKED} exit=server.runtime_paths", stderr.getvalue())
        self.assert_no_send()

    def test_roster_readers_refuse_the_final_path_outside_the_instance(self):
        from sessions import desktops

        rows = json.loads(self.table.read_text(encoding="utf-8"))
        rows["cloud"] = {"backend": "codex-desktop", "agent_session": "synthetic-desktop",
                         "execution_location": "cloud"}
        self.table.write_text(json.dumps(rows), encoding="utf-8")
        own_table = self.root / "fleet-table.json"
        own_table.symlink_to(self.table)
        self.environment(FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table), FLEET_TEST_ISOLATED="1")
        adapter = desktops.PROVIDERS["codex"]
        with self.subTest(reader="board"), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(server, "notify_secretary", return_value="DELIVERED") as notify:
            self.assertEqual(server.notify_mass_exit(server.runtime_paths(False), "synthetic"), "FAILED")
            notify.assert_not_called()
            self.assertEqual(server.board_members({"root": str(self.root), "fleet_table": str(self.table)}), {})
        with self.subTest(reader="bundled board"), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(server, "demo_dir", return_value=str(self.elsewhere)), \
                mock.patch.object(server, "notify_secretary", return_value="DELIVERED") as notify:
            self.assertEqual(server.notify_mass_exit(server.runtime_paths(True), "synthetic"), "FAILED")
            notify.assert_not_called()
        with self.subTest(reader="desktop"), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(desktops, "provider", return_value=adapter), \
                mock.patch.object(desktops, "channel", return_value=self.root / "fake-control.sock"), \
                mock.patch.object(adapter, "send", return_value="DELIVERED") as send:
            with self.assertRaisesRegex(ValueError, f"^{guard.BLOCKED}"):
                desktops.dispatch(self.root, "codex", "synthetic-desktop", "synthetic", "probe")
            send.assert_not_called()
        for label, explicit in (("tmux default", ""), ("tmux explicit", str(self.table))):
            with self.subTest(reader=label):
                proc = subprocess.run(["bash", "-c", 'source "$1"; fleet_rows "$2"', "probe",
                                       str(SCRIPTS / "tmux" / "lib.sh"), explicit],
                                      capture_output=True, text=True, check=True)
                self.assertEqual(proc.stdout, "")
                self.assertIn(guard.BLOCKED, proc.stderr)
        self.assert_no_send()

    def test_live_home_keeps_its_configured_roster(self):
        self.environment(FLEET_HOME=LIVE_HOME, FLEET_TABLE=str(self.table))
        self.assertEqual(server.runtime_paths(False)["fleet_table"], str(self.table))


class WindowsImportTests(GateCase):
    def test_live_wezterm_import_and_cli_work_without_pwd(self):
        self.environment(FLEET_HOME=LIVE_HOME, FLEET_WEZTERM="synthetic-wezterm")
        code = """
import subprocess
import sys
from unittest import mock
sys.modules["pwd"] = None
import wezterm_host
import wezterm_backend as backend
with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
    backend.run_cli(["send-text", "--pane-id", "12"], "synthetic")
    run.assert_called_once()
    assert run.call_args.args[0] == ["synthetic-wezterm", "cli", "--no-auto-start", "send-text", "--pane-id", "12"]
    assert run.call_args.kwargs["input"] == b"synthetic"
"""
        proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
