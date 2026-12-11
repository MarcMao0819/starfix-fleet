"""A real demo board behind a local Unix-to-TCP forward; no SSH account involved."""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("remote_board", SCRIPTS / "remote-board.py")
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


class ForwardRequest(socketserver.StreamRequestHandler):
    def handle(self):
        with socket.create_connection(("127.0.0.1", self.server.board_port), timeout=5) as upstream:
            while True:
                line = self.rfile.readline()
                if not line:
                    return
                upstream.sendall(line)
                if line == b"\r\n":
                    break
            while block := upstream.recv(65536):
                self.wfile.write(block)


class RemoteBoardTests(unittest.TestCase):
    def test_tunnel_has_only_a_board_forward(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.NamedTemporaryFile() as key, \
                patch.dict(os.environ, FLEET_HOME=directory, FLEET_SSH_KNOWN_HOSTS=key.name):
            peer = {"id": "card-1", "address": "reader@board.example", "key_path": key.name, "port": 9881}
            args, staged = reader.tunnel_args(peer, Path(directory) / "board")
            self.assertIsNotNone(staged)
            self.assertIn("StrictHostKeyChecking=accept-new", args)
            self.assertIn(f"{directory}/board:127.0.0.1:9881", args)
            self.assertEqual(args[-2:], ["--", "reader@board.example"])
            self.assertIn("-N", args)
            options = reader.ssh_options(dict(peer, ssh_port=2222))
            for option in ("Port=2222", "HostKeyAlias=fleet-peer-card-1", "StrictHostKeyChecking=yes",
                           "PreferredAuthentications=publickey", "CheckHostIP=no", "UpdateHostKeys=no"):
                self.assertIn(option, options)
            for host in ("-oProxyCommand=test", "user@host;echo", "bad host"):
                with self.assertRaises(ValueError):
                    reader.ssh_options(dict(peer, address=host))

    def test_ssh_registration_includes_port_and_rejects_noninteger_values(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            peer = {"id": "card-1", "address": "reader@board.example", "key_path": "/example/key",
                    "port": 9881, "ssh_port": 2222, "peer_secretary": {"key": "sec"}}
            (home / "peers.json").write_text(json.dumps([peer]))
            args = (home, peer["address"], peer["key_path"], peer["port"])
            self.assertEqual(reader.registered_peer(*args, 2222), peer)
            self.assertIsNone(reader.registered_peer(*args))
            watch = reader.PeerWatch(home, "", 9881, peer["key_path"], peer["address"], False, peer_id=peer["id"])
            watch.run()
            self.assertEqual(watch()["last_error"], "UNREGISTERED")
            for port in (True, "2222", 0, 65536):
                (home / "peers.json").write_text(json.dumps([dict(peer, ssh_port=port)]))
                self.assertIsNone(reader.registered_peer(*args, port))

    def test_host_keys_migrate_from_hashed_source_and_survive_address_change(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            key = home / "key"
            source = home / "source"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            host_key = " ".join(key.with_suffix(".pub").read_text().split()[:2])
            source.write_text(f"[old.example]:2222 {host_key}\n@revoked [old.example]:2222 {host_key}\n")
            subprocess.run(["ssh-keygen", "-q", "-H", "-f", str(source)], check=True, capture_output=True)
            row = {"id": "card-1", "address": "reader@old.example", "ssh_port": 2222}
            with patch.dict(os.environ, FLEET_SSH_KNOWN_HOSTS=str(source)):
                pins = reader.HostKeys(home, row["id"])
                self.assertFalse(pins.lookup())
                scanned = f"new.example {host_key}\n"
                with patch.object(reader, "scan", return_value=reader.key_rows(scanned)):
                    self.assertEqual(reader.check_address(home, "card-1", "new.example", 22, row)[0], "OK")
                self.assertEqual(pins.path.read_text(), f"fleet-peer-card-1 {host_key}\n")
                self.assertEqual(pins.path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(pins.path.parent.stat().st_mode & 0o777, 0o700)

    def test_unknown_check_does_not_store_and_changed_pin_is_immutable(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            source = home / "source"
            source.touch()
            with patch.dict(os.environ, FLEET_SSH_KNOWN_HOSTS=str(source)):
                ssh = reader
                scanned = ssh.key_rows("host ssh-ed25519 YWJj")
                with patch.object(ssh, "scan", return_value=scanned):
                    code, detail = ssh.check_address(home, "card-1", "new.example", 22)
                    self.assertEqual((code, detail.split()[0]), ("HOST_KEY_UNKNOWN", "ungWv48B"))
                    keys = ssh.HostKeys(home, "card-1")
                    self.assertFalse(keys.path.exists())
                    keys.pin({("ssh-ed25519", "ZGVm")})
                    before = keys.path.read_bytes()
                    self.assertEqual(ssh.check_address(home, "card-1", "new.example", 22)[0], "HOST_KEY_CHANGED")
                    self.assertEqual(keys.path.read_bytes(), before)
                ec = ("ecdsa-sha2-nistp256", "YWJj")
                rsa = ("ssh-rsa", "YWJj")
                self.assertEqual(ssh.fingerprint8(scanned | {("ecdsa-sha2-nistp256", "ZGVm")}), "ungWv48B")
                self.assertEqual(ssh.fingerprint8({ec, rsa}), "ungWv48B")
                self.assertEqual(ssh.fingerprint8({rsa}), "")
                with patch.object(ssh, "scan", return_value={rsa}):
                    self.assertEqual(ssh.check_address(home, "card-2", "new.example", 22),
                                     ("HOST_KEY_UNKNOWN", "首次连接时自动记下"))
                    self.assertFalse(ssh.HostKeys(home, "card-2").lookup())

    def test_read_registered_member_through_forward(self):
        with contextlib.ExitStack() as stack:
            host = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            client = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
            roster = host / "fleet-table.json"
            roster.write_text(json.dumps({"captain": {"backend": "tmux", "name": "主机舰长"}}))
            proc = subprocess.Popen([sys.executable, str(SCRIPTS / "fleet-board/server.py"), "--demo", "--port", "0"],
                                    env={"HOME": str(host), "FLEET_HOME": str(host), "FLEET_TABLE": str(roster),
                                         "FLEET_PREFERENCES_SUITE": "WINDOWS2", "PATH": os.environ["PATH"]},
                                    stdout=subprocess.PIPE, text=True)
            stack.callback(proc.stdout.close)
            stack.callback(proc.wait)
            stack.callback(proc.terminate)
            prefix, port = proc.stdout.readline().split()
            self.assertEqual(prefix, "PORT")
            sock = client / "board"
            forward = stack.enter_context(socketserver.UnixStreamServer(str(sock), ForwardRequest))
            forward.board_port = int(port)
            threading.Thread(target=forward.serve_forever, daemon=True).start()
            stack.callback(forward.shutdown)
            read_fd, write_fd = os.pipe()
            stream = stack.enter_context(os.fdopen(read_fd))
            with os.fdopen(write_fd, "w") as commands:
                print(json.dumps({"member": "captain"}), file=commands)
            events = []
            reader.observe(sock, int(port), stream, lambda **fields: events.append(fields))
            self.assertEqual(events[0]["members"], [
                {"key": "captain", "name": "主机舰长", "live": None, "role": "captain"}])
            self.assertIsNone(events[0]["version"])
            self.assertEqual(events[-1]["member"], "captain")
            self.assertIn("演示", events[-1]["reason"])
            self.assertFalse((client / "fleet-table.json").exists())
            self.assertFalse((host / "dispatch.log").exists())

    def test_snapshot_keeps_role_and_integer_version_only(self):
        self.assertEqual(reader.member_view({"key": "sec", "name": "书记", "role": "secretary", "live": True})["role"],
                         "secretary")
        self.assertEqual(reader.member_view({"key": "plain", "name": "甲"})["role"], "")
        self.assertIsNone(reader.board_version({}))
        self.assertIsNone(reader.board_version({"version": "1076"}))
        self.assertIsNone(reader.board_version({"version": True}))
        self.assertEqual(reader.board_version({"version": 1076}), 1076)

    def test_snapshot_passes_delivery_through_as_given_and_never_invents_it(self):
        for board in ({"members": [], "delivery": "secretary"}, {"members": [], "delivery": "member"},
                      {"members": [], "delivery": "odd"}, {"members": []}):
            read_fd, write_fd = os.pipe()
            os.close(write_fd)
            events = []
            with os.fdopen(read_fd) as stream, patch.object(reader, "fetch", return_value=board):
                reader.observe_board("", 1, stream, lambda **fields: events.append(fields), None, lambda: None)
            if "delivery" in board:
                self.assertEqual(events[0]["delivery"], board["delivery"])
            else:
                self.assertNotIn("delivery", events[0], "an older host without the field stays without it")

    def test_unreadable_peers_file_adds_no_outbox_status_to_an_unregistered_host(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "peers.json").write_text("{broken", encoding="utf-8")
            calls = []
            real = reader.poll_reports
            def counted(*args):
                calls.append(1)
                return real(*args)
            with patch.dict(os.environ, FLEET_HOME=home), patch.object(reader, "poll_reports", counted):
                os.environ.pop("FLEET_BOARD_DEMO", None)
                os.environ.pop("FLEET_REMOTE_PEER_ID", None)
                with reader.report_watch("", 1, Path(home) / "key", "old-host") as status:
                    deadline = time.monotonic() + 5
                    while not calls and time.monotonic() < deadline:
                        time.sleep(0.01)
            # Leaving report_watch joins the worker, so the first poll has stored its result.
            self.assertTrue(calls)
            self.assertIsNone(status())
