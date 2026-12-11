import http.client
import json
import os
from pathlib import Path
import secrets
import shlex
import select
import subprocess
import sys
import tempfile
import time
import unittest

import owner_stdin
import server

ON = {owner_stdin.SWITCH: "1"}


class Receive(unittest.TestCase):
    def setUp(self):
        self.read, self.write = os.pipe()
        self.addCleanup(self.close, self.read)
        self.addCleanup(self.close, self.write)

    @staticmethod
    def close(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def receive(self, data=None, close=True, timeout=1.0, switch=True):
        if data is not None:
            os.write(self.write, data)
        if close:
            os.close(self.write)
        return owner_stdin.receive("1" if switch else None, self.read, timeout)

    def test_valid_line(self):
        token = secrets.token_hex(32)
        self.assertEqual(self.receive(token.encode() + b"\n"), (token, None))

    def test_take_switch_removes_it(self):
        env = dict(ON, OTHER="kept")
        self.assertEqual(owner_stdin.take_switch(env), "1")
        self.assertEqual(env, {"OTHER": "kept"})
        self.assertIsNone(owner_stdin.take_switch(env))

    def test_bad_lines_are_format(self):
        token = secrets.token_hex(32)
        for data in (b"\n", token.upper().encode() + b"\n", token[:-1].encode() + b"\n",
                     b" " + token.encode() + b"\n", token.encode() + b"0\n", token.encode() + b"\r\n",
                     token.encode(), b"abc"):
            with self.subTest(data=data):
                read, write = os.pipe()
                os.write(write, data)
                os.close(write)
                try:
                    self.assertEqual(owner_stdin.receive("1", read, 1.0), (None, "format"))
                finally:
                    os.close(read)

    def test_bytes_after_the_line_are_format(self):
        token = secrets.token_hex(32)
        for close in (True, False):
            with self.subTest(close=close):
                read, write = os.pipe()
                os.write(write, token.encode() + b"\nextra")
                if close:
                    os.close(write)
                try:
                    self.assertEqual(owner_stdin.receive("1", read, 1.0), (None, "format"))
                finally:
                    os.close(read)
                    if not close:
                        os.close(write)

    def test_open_writer_after_a_clean_line_does_not_wait(self):
        token = secrets.token_hex(32)
        os.write(self.write, token.encode() + b"\n")
        started = time.monotonic()
        self.assertEqual(owner_stdin.receive("1", self.read, 5.0), (token, None))
        self.assertLess(time.monotonic() - started, 0.5)

    def test_eof(self):
        self.assertEqual(self.receive(b""), (None, "eof"))

    def test_timeout_returns_after_the_limit(self):
        started = time.monotonic()
        self.assertEqual(self.receive(close=False, timeout=0.3), (None, "timeout"))
        self.assertLess(time.monotonic() - started, 2)

    def test_tty(self):
        main, child = os.openpty()
        self.addCleanup(os.close, main)
        self.addCleanup(self.close, child)
        self.assertEqual(owner_stdin.receive("1", child, 1.0), (None, "tty"))

    def test_switch_off_leaves_input_alone(self):
        os.write(self.write, b"kept\n")
        self.assertEqual(owner_stdin.receive(None, self.read, 1.0), (None, None))
        self.assertEqual(os.read(self.read, 5), b"kept\n")

    def test_descriptor_points_to_null_afterwards(self):
        token = secrets.token_hex(32)
        os.write(self.write, token.encode() + b"\nmore")
        owner_stdin.receive("1", self.read, 1.0)
        self.assertTrue(os.path.samestat(os.fstat(self.read), os.stat(os.devnull)))
        self.assertEqual(os.read(self.read, 10), b"")


class BoardStart(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.area = Path(area.name)
        self.root = self.area / "board"
        self.root.mkdir()
        self.err = self.area / "stderr.txt"
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.area), "TMPDIR": str(self.area),
                    "FLEET_HOME": str(self.root), "FLEET_TABLE": str(self.root / "fleet-table.json"),
                    "FLEET_TMUX_SOCKET": str(self.area / "tmux.sock")}

    def start(self, stdin, switch=True):
        env = dict(self.env, **(ON if switch else {}))
        with open(self.err, "wb") as err:
            proc = subprocess.Popen([sys.executable, server.__file__, "--port", "0"], stdin=stdin,
                                    stdout=subprocess.PIPE, stderr=err, env=env)

        def finish():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(10)
            proc.stdout.close()
        self.addCleanup(finish)
        return proc

    def port(self, proc, wait=10):
        self.assertTrue(select.select([proc.stdout], [], [], wait)[0], "no PORT line")
        line = proc.stdout.readline().decode()
        self.assertTrue(line.startswith("PORT "), line)
        return int(line.split()[1])

    def status(self, port, owner=None, path="/api/member-options"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", path, headers={} if owner is None else {"X-Starfix-Owner": owner})
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def record(self):
        return json.loads((self.root / ".fleet-board.json").read_text())

    def stderr(self):
        return self.err.read_text()

    def everything_written(self):
        """All bytes the board left in its private home, logs and stderr included."""
        data = b""
        for path in self.area.rglob("*"):
            if path.is_file() and not path.is_symlink():
                data += path.read_bytes()
        return data

    def test_correct_token_unlocks_management_and_stays_in_memory(self):
        token = secrets.token_hex(32)
        proc = self.start(subprocess.PIPE)
        proc.stdin.write(token.encode() + b"\n")
        proc.stdin.close()
        port = self.port(proc)
        self.assertEqual(set(self.record()), {"port", "instance", "pid"})
        self.assertEqual(self.status(port), 403)
        self.assertEqual(self.status(port, secrets.token_hex(32)), 403)
        self.assertEqual(self.status(port, token), 200)
        shown = subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(proc.pid)],
                               capture_output=True, text=True, check=True).stdout
        self.assertIn("server.py", shown)
        self.assertNotIn(token, shown)
        self.assertNotIn(token.encode(), self.everything_written())
        self.assertNotIn("owner token", self.stderr())

    def test_quota_helper_never_sees_the_switch(self):
        seen = self.area / "helper-env.txt"
        (self.root / "config.json").write_text(json.dumps(
            {"quota_cmd": "/usr/bin/env > %s; echo '[]'" % shlex.quote(str(seen))}))
        token = secrets.token_hex(32)
        proc = self.start(subprocess.PIPE)
        proc.stdin.write(token.encode() + b"\n")
        proc.stdin.close()
        port = self.port(proc)
        self.assertEqual(self.status(port, token), 200)
        self.assertEqual(self.status(port, path="/api/usage"), 200)
        deadline = time.monotonic() + 10
        while not seen.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        shown = seen.read_text()
        self.assertIn("FLEET_HOME=", shown)
        self.assertNotIn(owner_stdin.SWITCH, shown)
        self.assertNotIn(token, shown)

    def test_without_switch_input_is_ignored(self):
        token = secrets.token_hex(32)
        proc = self.start(subprocess.PIPE, switch=False)
        proc.stdin.write(token.encode() + b"\n")
        proc.stdin.flush()
        port = self.port(proc)
        self.assertEqual(self.status(port, token), 403)
        self.assertEqual(set(self.record()), {"port", "instance", "pid"})
        self.assertNotIn("owner token", self.stderr())
        proc.stdin.close()

    def test_terminal_input(self):
        main, child = os.openpty()
        self.addCleanup(os.close, main)
        try:
            proc = self.start(child)
        finally:
            os.close(child)
        port = self.port(proc)
        self.assertEqual(self.status(port, "0" * 64), 403)
        self.assertIn("owner token: none (tty)", self.stderr())

    def test_eof(self):
        proc = self.start(subprocess.PIPE)
        proc.stdin.close()
        port = self.port(proc)
        self.assertEqual(self.status(port, "0" * 64), 403)
        self.assertIn("owner token: none (eof)", self.stderr())

    def test_bad_format_reports_only_the_reason(self):
        bad = secrets.token_hex(32).upper()
        proc = self.start(subprocess.PIPE)
        proc.stdin.write(bad.encode() + b"\n")
        proc.stdin.close()
        port = self.port(proc)
        self.assertEqual(self.status(port, bad), 403)
        self.assertEqual(self.stderr().strip().splitlines()[-1], "owner token: none (format)")
        self.assertNotIn(bad.encode(), self.everything_written())

    def test_bytes_after_the_line_are_refused_on_a_real_board(self):
        token = secrets.token_hex(32)
        for close in (True, False):
            with self.subTest(close=close):
                proc = self.start(subprocess.PIPE)
                proc.stdin.write(token.encode() + b"\nextra")
                proc.stdin.flush()
                if close:
                    proc.stdin.close()
                port = self.port(proc)
                self.assertEqual(self.status(port, token), 403)
                self.assertEqual(self.stderr().strip().splitlines()[-1], "owner token: none (format)")
                proc.terminate()
                proc.wait(10)
                if not close:
                    proc.stdin.close()

    def test_silent_launcher_does_not_block_startup(self):
        started = time.monotonic()
        proc = self.start(subprocess.PIPE)
        port = self.port(proc, wait=15)
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, owner_stdin.TIMEOUT)
        self.assertLess(elapsed, owner_stdin.TIMEOUT + 3)
        self.assertEqual(self.status(port, "0" * 64), 403)
        self.assertIn("owner token: none (timeout)", self.stderr())
        proc.stdin.close()


if __name__ == "__main__":
    unittest.main()
