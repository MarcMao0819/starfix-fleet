import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_send
import wezterm_backend as wez


class NativeWezTermTests(unittest.TestCase):
    def test_windows_lock_uses_the_same_byte_for_both_modes(self):
        fake = SimpleNamespace(locking=Mock(), LK_LOCK=1, LK_NBLCK=2)
        with tempfile.TemporaryFile() as handle:
            handle.write(b"already held")
            with patch.object(os, "name", "nt"), patch.dict(sys.modules, msvcrt=fake):
                for wait, mode in [(True, 1), (False, 2)]:
                    host_send.acquire_lock(handle, wait)
                    self.assertEqual(handle.tell(), 0)
                    fake.locking.assert_called_with(handle.fileno(), mode, 1)

    def test_windows_program_files_and_utf8_stdin(self):
        env = {"ProgramFiles": "C:/Program Files"}
        with patch.dict(os.environ, env, clear=True), patch.object(os, "name", "nt"), \
                patch.object(wez.shutil, "which", return_value=None), patch.object(wez.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="中文\r\n".encode())
            self.assertEqual(wez.run_cli(["send-text"], "两行\n中文", mux="target"), "中文\n")
            args, options = run.call_args
            self.assertTrue(args[0][0].replace("\\", "/").endswith("Program Files/WezTerm/wezterm.exe"))
            self.assertEqual(options["env"]["WEZTERM_UNIX_SOCKET"], "target")
            self.assertEqual(options["input"], "两行\n中文".encode())

    def test_multiline_signing_preserves_bytes_and_single_line_compatibility(self):
        fields = ("Mac", "fp", "req", "member")
        self.assertEqual(host_send.canonical(*fields, "hello", "send"),
                         b"fleet-host-send\nMac\nfp\nreq\nmember\nhello\nsend\n")
        signed = host_send.canonical(*fields, "中\r\n文", "send")
        self.assertNotEqual(signed, host_send.canonical(*fields, "中\n文", "send"))
        with self.assertRaises(ValueError):
            host_send.canonical("a\nb", *fields[1:], "hello", "send")
        with self.assertRaises(ValueError):
            host_send.fingerprint_of("first\nsecond")

    def test_no_pane_only_or_dead_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "wezterm-panes"
            folder.mkdir()
            row = {"pane": "1", "mux": "old", "vendor": "codex", "pid": 1, "base": tmp}
            (folder / "old.json").write_text(json.dumps(row))
            (folder / "old.lock").touch()
            with patch.object(wez, "run_cli") as cli:
                self.assertFalse(list(wez.active(root)))
                self.assertEqual(wez.send_member(root, row, "hello"), "TARGET_STATE_UNKNOWN")
                cli.assert_not_called()

    def test_changed_session_after_paste_is_never_submitted(self):
        sid = str(uuid.uuid4())
        other = str(uuid.uuid4())
        def frame(body, identity):
            return "› " + body + "\n\n  model · " + identity + "\n"
        reads = iter([frame("", sid)] + [frame("hello", other)] * 4)
        sent = []
        def run(args, text=None):
            if args[0] == "get-text":
                return next(reads)
            sent.append((args, text))
        with patch.object(wez.time, "sleep"):
            result = wez.deliver("1", "hello", run, vendor="codex", identity=lambda current: current == sid)
        self.assertEqual(result, "PASTE_NOT_VERIFIED")
        self.assertEqual(len(sent), 1)

    def test_folded_markers_require_the_exact_vendor_count(self):
        self.assertTrue(wez.paste_matches("[Pasted text #2 +2 lines]", "a\nb\nc", "claude"))
        self.assertFalse(wez.paste_matches("[Pasted text #2 +3 lines]", "a\nb\nc", "claude"))
        self.assertTrue(wez.paste_matches("[Pasted Content 3 chars]", "甲\n乙", "codex"))
        self.assertFalse(wez.paste_matches("前[Pasted Content 3 chars]", "甲\n乙", "codex"))

    def test_board_caps_reads_globally_even_when_the_mux_fails(self):
        roster = wez.Roster()
        candidates = [(str(i), {"vendor": "codex", "base": ""}) for i in range(3 * wez.BATCH)]
        with patch.object(wez, "active", return_value=candidates), patch.object(wez.time, "monotonic", return_value=3), \
                patch.object(wez, "read_frame", side_effect=OSError(errno.ECONNREFUSED, "closed")) as reader:
            for _ in range(30):
                self.assertFalse(roster.members("fleet"))
            self.assertEqual(reader.call_count, wez.BATCH)

    def test_register_waits_for_canonical_roster_lock_so_concurrent_writer_never_loses_rows(self):
        """Wide-window reproduction of WEZ-ROSTER-LOCK: holding fleet-table.json.lock must serialize register()."""
        import fcntl
        import threading
        scripts_dir = Path(__file__).resolve().parents[1]
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        import fleet_roster

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            table_path = home / "fleet-table.json"
            lock_path = table_path.with_suffix(table_path.suffix + ".lock")
            initial = {"cap": {"name": "舰长甲", "role": "captain", "backend": "tmux", "cmd": "sleep 1"}}
            table_path.write_text(json.dumps(initial, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            sid = str(uuid.uuid4())
            member = dict(wez.member_for_key(f"wez-claude-{sid}"), base=tmp)
            wez_done = threading.Event()
            wez_error = []

            def run_wez():
                try:
                    wez.register(home, member, "crew", name="Wez 舰员", captain="cap")
                except BaseException as exc:
                    wez_error.append(exc)
                finally:
                    wez_done.set()

            with patch.dict(os.environ, {"FLEET_HOME": str(home), "FLEET_TABLE": str(table_path)}):
                with lock_path.open("a") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    # Canonical writer (like fleet-member.py add m1) has already read the table under the roster lock.
                    table, previous = fleet_roster.read_table(table_path)
                    t = threading.Thread(target=run_wez)
                    t.start()
                    # Wide window: if register() takes the wrong lock (.wez-roster.lock), it slips through right now
                    # and gets overwritten when this canonical writer saves m1 below.
                    wez_done.wait(0.25)
                    table["m1"] = {"name": "并发舰员", "role": "crew", "captain": "cap", "backend": "tmux", "cmd": "sleep 1"}
                    fleet_roster.save_table(table_path, table, previous)
                t.join(timeout=5)

            self.assertFalse(wez_error, f"register() failed: {wez_error}")
            final = json.loads(table_path.read_text(encoding="utf-8"))
            self.assertIn("m1", final)
            self.assertIn(member["key"], final, "WEZ-ROSTER-LOCK: wezterm register() row was lost to concurrent writer")

    def test_register_concurrent_with_fleet_member_add_cli_keeps_both_rows(self):
        """Real subprocess fleet-member.py add m1 concurrent with wez.register() preserves both rows."""
        import fcntl
        import subprocess
        import threading
        scripts_dir = Path(__file__).resolve().parents[1]

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            table_path = home / "fleet-table.json"
            lock_path = table_path.with_suffix(table_path.suffix + ".lock")
            initial = {"cap": {"name": "舰长甲", "role": "captain", "backend": "tmux", "cmd": "sleep 1"}}
            table_path.write_text(json.dumps(initial, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            sid = str(uuid.uuid4())
            member = dict(wez.member_for_key(f"wez-claude-{sid}"), base=tmp)
            env = {
                **os.environ,
                "FLEET_HOME": str(home),
                "FLEET_TABLE": str(table_path),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            wez_error = []

            def run_wez():
                try:
                    with patch.dict(os.environ, env):
                        wez.register(home, member, "crew", name="Wez 舰员", captain="cap")
                except BaseException as exc:
                    wez_error.append(exc)

            # Hold the canonical lock briefly so both real fleet-member.py and wez.register() contend on it.
            with lock_path.open("a") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                proc = subprocess.Popen(
                    [sys.executable, str(scripts_dir / "fleet-member.py"), "add",
                     "--key", "m1", "--name", "并发成员", "--role", "crew", "--captain", "cap", "--cmd", "sleep 1"],
                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                t = threading.Thread(target=run_wez)
                t.start()
                time.sleep(0.15)
            out, err = proc.communicate(timeout=10)
            t.join(timeout=10)
            self.assertEqual(proc.returncode, 0, out + err)
            self.assertFalse(wez_error, f"register() failed: {wez_error}")

            final = json.loads(table_path.read_text(encoding="utf-8"))
            self.assertIn("m1", final)
            self.assertIn(member["key"], final)

    def test_register_respects_fleet_table_env_and_writes_bak(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            custom = home / "alt" / "fleet-table.json"
            custom.parent.mkdir(parents=True)
            initial = {"cap": {"name": "舰长甲", "role": "captain", "backend": "tmux", "cmd": "sleep 1"}}
            custom.write_text(json.dumps(initial, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            sid = str(uuid.uuid4())
            member = dict(wez.member_for_key(f"wez-claude-{sid}"), base=tmp)

            with patch.dict(os.environ, {"FLEET_HOME": str(home), "FLEET_TABLE": str(custom)}):
                key = wez.register(home, member, "crew", name="Wez 舰员", captain="cap")

            self.assertEqual(key, member["key"])
            self.assertIn(key, json.loads(custom.read_text(encoding="utf-8")))
            self.assertTrue(custom.with_suffix(".json.bak").is_file(), "expected .bak written via save_table")
            self.assertTrue(custom.with_suffix(".json.lock").is_file(), "expected canonical fleet-table.json.lock")
            self.assertFalse((home / ".wez-roster.lock").exists(), "should not create legacy .wez-roster.lock")

    def test_register_blocks_outside_fleet_table_in_test_instance(self):
        with tempfile.TemporaryDirectory() as home_tmp, tempfile.TemporaryDirectory() as outside_tmp:
            home = Path(home_tmp)
            outside_table = Path(outside_tmp) / "fleet-table.json"
            before = (json.dumps(
                {"cap": {"name": "正式舰长", "role": "captain", "backend": "tmux", "cmd": "sleep 1"}},
                ensure_ascii=False, indent=2,
            ) + "\n").encode("utf-8")
            outside_table.write_bytes(before)

            sid = str(uuid.uuid4())
            member = dict(wez.member_for_key(f"wez-claude-{sid}"), base=home_tmp)
            env = {
                "FLEET_HOME": str(home),
                "FLEET_TABLE": str(outside_table),
                "FLEET_TEST_ISOLATED": "1",
            }
            with patch.dict(os.environ, env):
                with self.assertRaisesRegex(ValueError, "测试实例只能登记到本实例自己的名册"):
                    wez.register(home, member, "crew", name="Wez 舰员", captain="cap")

            self.assertEqual(outside_table.read_bytes(), before)
            self.assertFalse(outside_table.with_suffix(".json.bak").exists())
            self.assertFalse(outside_table.with_suffix(".json.lock").exists())


