"""fleet-peer.py push-update against a real board behind a local Unix-to-TCP forward; no SSH account involved."""
import base64
import contextlib
import fcntl
import hashlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "tests" / "fixtures"))
from fleet_env import child_env, module_fixture


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


peer = _load("fleet_peer", SCRIPTS / "fleet-peer.py")
host_send = peer.host_send
# The forward that also carries POST bodies lives with the host_send tests; reuse it rather than copy it.
ForwardRequest = _load("host_send_tests", SCRIPTS / "fleet-board" / "test_host_send.py").ForwardRequest

setUpModule, tearDownModule = module_fixture()

def make_release(home, build):
    directory = home / "release"
    directory.mkdir(exist_ok=True)
    contents = b"synthetic package"
    (directory / "Starfix.zip").write_bytes(contents)
    (directory / "latest.json").write_text(json.dumps({
        "build": build, "zip": "Starfix.zip", "zip_sha256": hashlib.sha256(contents).hexdigest(),
    }), encoding="utf-8")


def stop_process(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    if proc.stdout:
        proc.stdout.close()


class PushLineTests(unittest.TestCase):
    def test_every_result_code_is_the_first_word(self):
        cases = [
            ({"code": "prompted", "reason": None}, "prompted"),
            ({"code": "prompted", "reason": "later"}, "prompted"),
            ({"code": "installing"}, "installing"),
            ({"code": "up_to_date"}, "up_to_date"),
            ({"code": "not_paired", "text": "x"}, "not_paired"),
            ({"code": "off", "text": "x"}, "off"),
            ({"code": "failed", "reason": "no_answer"}, "failed:no_answer"),
            ({"code": "failed", "reason": "bad_signature"}, "failed:bad_signature"),
            ({"code": "failed", "reason": "two words"}, "failed:unknown"),
            ({"code": "failed"}, "failed:unknown"),
            ({"code": "stale", "text": "x"}, "failed:stale"),
            ({"code": "bad_request", "text": "x"}, "failed:bad_request"),
            ({"code": "unsupported"}, "failed:unsupported"),
            (None, "failed:unknown"),
        ]
        for reply, first in cases:
            line = peer.push_line(reply)
            self.assertEqual(line.split()[0], first, reply)
            self.assertGreater(len(line.split()), 1, "a plain reason follows the code")
        self.assertIn("稍后", peer.push_line({"code": "prompted", "reason": "later"}))
        # The App's own "unreachable" is about reaching this Mac's release, not this side reaching the colleague.
        self.assertEqual(peer.push_line({"code": "failed", "reason": "unreachable"}),
                         "failed:unreachable 对方连不上本机的发布地址")


class PushUpdateTests(unittest.TestCase):
    def setUp(self):
        self.client = Path(tempfile.mkdtemp(prefix="pp-c"))
        self.host = Path(tempfile.mkdtemp(prefix="pp-h"))
        self.addCleanup(shutil.rmtree, self.client, True)
        self.addCleanup(shutil.rmtree, self.host, True)
        environ = patch.dict(os.environ, child_env(self.client))
        environ.start()
        self.addCleanup(environ.stop)
        # The announce signs the configured outward name. The default name is 同事.
        (self.client / "peers").mkdir(mode=0o700, exist_ok=True)
        (self.client / "peers" / "self.json").write_text(json.dumps({"alias": "测试机"}), encoding="utf-8")
        # The board reads authorized_keys from this private home, never the account's own.
        self.keys = Path(tempfile.mkdtemp(prefix="pp-k"))
        self.addCleanup(shutil.rmtree, self.keys, True)
        os.chmod(self.keys, 0o700)
        (self.keys / ".ssh").mkdir(mode=0o700)
        self.key = self.client / "mac"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(self.key), "-N", "", "-C", "push-test"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (self.client / "peers.json").write_text(json.dumps([{
            "id": "desk", "alias": "隔壁", "address": "127.0.0.1", "port": 9,
            "key_path": str(self.key), "peer_secretary": {"key": "sec", "name": "书记"},
        }]), encoding="utf-8")
        self.release(1076)
        upload = patch.object(peer.remote, "send_package", wraps=peer.remote.send_package)
        self.transfer = upload.start()
        self.addCleanup(upload.stop)

    def release(self, build):
        make_release(self.client, build)

    def test_verified_upload_copy_keeps_test_storage_inside_the_fleet(self):
        until = time.monotonic() + 5
        with peer.verified_release(self.client, until, host_send.BUILD_LIMIT) as (copy, build, _, _):
            self.assertEqual(copy.parent.parent.resolve(), self.client.resolve())
            self.assertEqual(build, 1076)
        self.assertFalse(copy.exists())
        with patch.object(host_send.isolation_guard, "is_test_instance", return_value=False):
            with peer.verified_release(self.client, until, host_send.BUILD_LIMIT) as (copy, build, _, _):
                self.assertEqual(copy.parent.parent.resolve(), Path("/tmp").resolve())
                self.assertEqual(build, 1076)

    def test_update_refuses_an_external_log_before_opening_ssh(self):
        outside = self.host / "outside.lock"
        (self.client / "peers" / "log.lock").symlink_to(outside)
        with patch.object(peer, "_signing_key") as signing, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(peer.cmd_push_update(self.client, "desk"), 1)
        self.assertIn("failed:test_isolation_blocked TEST_ISOLATION_BLOCKED", output.getvalue())
        self.assertFalse(outside.exists())
        signing.assert_not_called()
        self.transfer.assert_not_called()

    def test_nat_never_uploads_to_an_older_board(self):
        @contextlib.contextmanager
        def opener(_peer):
            yield "", 9
        for features in (["peer-chat-1"], ["peer-chat-1", "peer-push-nat-1"]):
            with self.subTest(features=features), patch.object(peer, "_checked_identity", return_value={"features": features}), \
                    patch.object(peer.remote, "submit", side_effect=AssertionError("sent to old board")):
                self.assertEqual(self.push(opener)[1].split()[0], "failed:unsupported")
                self.transfer.assert_not_called()

    def test_nat_refuses_a_changed_release_before_opening_a_tunnel(self):
        (self.client / "release" / "Starfix.zip").write_bytes(b"changed")
        def never(_peer):
            self.fail("opened a tunnel for a bad release")
        self.assertEqual(self.push(never)[1].split()[0], "failed:bad_release")
        self.transfer.assert_not_called()

    def board(self, scripts_dir=None):
        """Start a Mac board on the host folder and return an opener that reaches it through a Unix socket."""
        env = {"HOME": str(self.host), "FLEET_HOME": str(self.host), "FLEET_TABLE": str(self.host / "fleet-table.json"),
               "PATH": os.environ["PATH"], "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
               "FLEET_TEST_ISOLATED": "1", "FLEET_PREFERENCES_SUITE": "peer-push-test", "PYTHONDONTWRITEBYTECODE": "1"}
        if scripts_dir:
            env["FLEET_SCRIPTS_DIR"] = str(scripts_dir)
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / "tests" / "fixtures" / "keys_home_board.py"),
                                 str(self.keys), "--port", "0"], env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, proc)
        prefix, port = proc.stdout.readline().split()
        self.assertEqual(prefix, "PORT")
        sock = Path(tempfile.mkdtemp(prefix="pp-s")) / "board"
        self.addCleanup(shutil.rmtree, sock.parent, True)
        forward = socketserver.UnixStreamServer(str(sock), ForwardRequest)
        forward.board_port = int(port)
        self.addCleanup(forward.server_close)
        self.addCleanup(forward.shutdown)
        threading.Thread(target=forward.serve_forever, daemon=True).start()

        @contextlib.contextmanager
        def opener(_peer):
            yield sock, int(port)

        return opener

    def push(self, opener):
        held = io.StringIO()
        with contextlib.redirect_stdout(held):
            status = peer.cmd_push_update(self.client, "隔壁", opener)
        lines = held.getvalue().strip().splitlines()
        return status, lines[-1]

    def pair(self):
        pending = host_send.load(self.host).get("pending") or []
        if pending:
            # The Windows host uses manual pairing approval.
            self.assertEqual(len(pending), 1)
            host_send.allow(self.host, pending[0]["fingerprint"])
            return
        # A Mac pairs once the owner adds the key to authorized_keys; there is no pending list to approve.
        path = self.keys / ".ssh" / "authorized_keys"
        path.write_text(Path(str(self.key) + ".pub").read_text(encoding="ascii"), encoding="ascii")
        os.chmod(path, 0o600)

    def log(self):
        path = self.client / "peers" / "log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def app(self, code="prompted"):
        """Stand in for the colleague's App: answer the first request it sees."""
        request = self.host / "update-push.json"

        def answer():
            deadline = time.monotonic() + 10
            while not request.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            seen = json.loads(request.read_text(encoding="utf-8"))
            (self.host / "update-push-result.json").write_text(json.dumps({
                "request_id": seen["request_id"], "code": code, "reason": None, "at": "1999-01-02T07:30:00Z"}),
                encoding="utf-8")

        worker = threading.Thread(target=answer)
        worker.start()
        self.addCleanup(worker.join)
        return worker

    def test_version_reaches_push_history_and_the_verified_package_prompt(self):
        directory = self.client / "release"
        archive = directory / "Starfix-update-3.4.5-1076.zip"
        info = {"CFBundleVersion": "1076", "CFBundleShortVersionString": "3.4.5"}
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("Fleet.app/Contents/Info.plist", plistlib.dumps(info))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        (directory / "latest.json").write_text(json.dumps({
            "build": 1076, "version": "3.4.5", "zip": archive.name, "zip_sha256": digest,
        }))
        with archive.open("rb") as source:
            self.assertIsNone(host_send._package_version(source, 1075))
        opener = self.board()
        self.pair()
        host_send.enable(self.host, host_send.CONFIRM)
        worker = self.app()
        status, line = self.push(opener)
        worker.join()
        self.assertEqual((status, line.split()[0]), (0, "prompted"))
        request = json.loads((self.host / "update-push.json").read_text())
        self.assertEqual((request["version"], request["build"]), ("3.4.5", 1076))
        self.assertEqual(self.log()[-1]["app_version"], "3.4.5")
        self.assertEqual(self.log()[-1]["preview"], "1076")

    def test_push_needs_pairing_then_the_switch_then_reports_prompted(self):
        opener = self.board()
        self.assertEqual(self.push(opener), (1, "failed:upload_denied 对方看板拒收"))
        self.pair()
        self.assertEqual(self.push(opener)[1].split()[0], "failed:upload_denied")
        host_send.enable(self.host, host_send.CONFIRM)
        worker = self.app()
        status, line = self.push(opener)
        worker.join()
        self.assertEqual((status, line.split()[0]), (0, "prompted"))
        request = json.loads((self.host / "update-push.json").read_text(encoding="utf-8"))
        # The colleague sees the outward name configured for this Mac.
        self.assertEqual((request["build"], request["alias"]), (1076, "测试机"))
        self.assertNotIn("url", request)
        self.assertEqual(hashlib.sha256(Path(request["path"]).read_bytes()).hexdigest(), request["sha256"])
        self.assertEqual((self.host / "update-push.json").stat().st_mode & 0o777, 0o600)
        rows = self.log()
        self.assertEqual([row["code"] for row in rows], ["failed:upload_denied", "failed:upload_denied", "prompted"])
        self.assertTrue(all(row["dir"] == "push" and row["peer_id"] == "desk" for row in rows))
        self.assertEqual(rows[-1]["request_id"], request["request_id"])
        self.assertEqual(rows[-1]["preview"], "1076")
        self.assertEqual(len(rows[-1]["fp8"]), 8)
        self.assertNotIn("SHA256:", json.dumps(rows))

    def test_push_reports_installing_and_a_pending_request_is_not_replaced(self):
        opener = self.board()
        self.push(opener)
        self.pair()
        host_send.enable(self.host, host_send.CONFIRM)
        worker = self.app("installing")
        self.assertEqual(self.push(opener)[1].split()[0], "installing")
        worker.join()
        filed = (self.host / "update-push.json").read_bytes()
        status, line = self.push(opener)
        self.assertEqual((status, line.split()[0]), (1, "failed:upload_denied"))
        self.assertEqual((self.host / "update-push.json").read_bytes(), filed)

    def test_push_answers_up_to_date_from_the_installed_bundle_without_a_file(self):
        opener = self.board(self.bundle("1076"))
        self.push(opener)
        self.pair()
        host_send.enable(self.host, host_send.CONFIRM)
        self.assertEqual(self.push(opener), (0, "up_to_date 对方已是这一版或更新的版本"))
        self.assertFalse((self.host / "update-push.json").exists())

    def test_push_keeps_machine_names_out_of_signed_requests(self):
        local_host_name = "synthetic-local-host"
        computer_name = "synthetic-computer-name"
        (self.client / "peers" / "self.json").unlink()
        subprocess.run(["ssh-keygen", "-q", "-c", "-C", f"test@{local_host_name}", "-P", "", "-f", str(self.key)],
                       check=True, capture_output=True)
        latest = self.client / "release" / "latest.json"
        manifest = json.loads(latest.read_text(encoding="utf-8"))
        manifest["url"] = f"http://{local_host_name}.local:8790/"
        latest.write_text(json.dumps(manifest), encoding="utf-8")
        opener = self.board(self.bundle("1076"))
        self.pair()
        host_send.enable(self.host, host_send.CONFIRM)
        run = subprocess.run
        name_queries = []
        upload_headers = []
        request = peer.remote.Forward.request

        def synthetic_scutil(args, **options):
            if args[0] == "/usr/sbin/scutil":
                name_queries.append(args[-1])
                name = local_host_name if args[-1] == "LocalHostName" else computer_name
                return subprocess.CompletedProcess(args, 0, name + "\n", "")
            return run(args, **options)

        def observe_request(conn, method, route, *args, **kwargs):
            if route == host_send.UPLOAD_ROUTE:
                upload_headers.append(dict(kwargs["headers"]))
            return request(conn, method, route, *args, **kwargs)

        with patch.object(subprocess, "run", side_effect=synthetic_scutil), \
                patch.object(peer.remote.Forward, "request", observe_request), \
                patch.object(peer.remote, "post", wraps=peer.remote.post) as post, \
                patch.object(host_send, "sign", wraps=host_send.sign) as sign:
            self.assertEqual(self.push(opener)[1].split()[0], "up_to_date")

        requests = [call.args[3] for call in post.call_args_list]
        self.assertEqual([body["action"] for body in requests], ["announce", "announce", "update"])
        for body in requests:
            self.assertEqual(body["alias"], "同事")
            self.assertNotIn("url", body)
            self.assertNotIn(local_host_name, json.dumps(body))
            self.assertNotIn(computer_name, json.dumps(body))
        for call in sign.call_args_list:
            self.assertNotIn(local_host_name.encode(), call.args[1])
            self.assertNotIn(computer_name.encode(), call.args[1])
        headers, = upload_headers
        upload = json.loads(base64.b64decode(headers[host_send.UPLOAD_HEADER]))
        self.assertEqual((upload["alias"], upload["purpose"], upload["request_id"]),
                         ("同事", "upload", requests[2]["request_id"]))
        for wire in (headers, upload):
            self.assertNotIn("url", {name.lower() for name in wire})
            self.assertNotIn(local_host_name, json.dumps(wire))
            self.assertNotIn(computer_name, json.dumps(wire))
        self.assertEqual(json.loads(requests[2]["text"]), {
            "build": 1076, "sha256": manifest["zip_sha256"], "file": requests[2]["request_id"] + ".zip",
        })
        self.assertEqual(name_queries, [])

    def bundle(self, build):
        scripts = self.host / "Starfix.app" / "Contents" / "Resources" / "scripts"
        scripts.mkdir(parents=True)
        (scripts.parent.parent / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": build}))
        return scripts

    def seen_by(self, opener):
        """The raw /api/board, the remote-board snapshot and the fleet-peer list row for this colleague."""
        with opener(None) as (sock, port):
            board = peer.remote.fetch(sock, port, "/api/board")
            read_fd, write_fd = os.pipe()
            os.close(write_fd)
            events = []
            with os.fdopen(read_fd) as stream:
                peer.remote.observe(sock, port, stream, lambda **fields: events.append(fields))
        held = io.StringIO()
        with contextlib.redirect_stdout(held):
            peer.cmd_list(self.client, opener)
        return board, events[0], json.loads(held.getvalue())[0]

    def test_board_keeps_numeric_version_beside_public_version(self):
        scripts = self.bundle("1080")
        info = {"CFBundleVersion": "1080", "CFBundleShortVersionString": "3.4.5"}
        (scripts.parent.parent / "Info.plist").write_bytes(plistlib.dumps(info))
        for item in self.seen_by(self.board(scripts)):
            self.assertEqual(item["version"], 1080)
            self.assertEqual(item["app_version"], "3.4.5")

    def test_board_inside_the_app_bundle_reports_its_build(self):
        board, snapshot, row = self.seen_by(self.board(self.bundle("1080")))
        self.assertEqual(board["version"], 1080)
        self.assertEqual(snapshot["version"], 1080)
        self.assertEqual((row["online"], row["version"]), (True, 1080))

    def test_board_outside_a_bundle_leaves_version_out_and_readers_show_null(self):
        board, snapshot, row = self.seen_by(self.board())
        self.assertNotIn("version", board)
        self.assertIsNone(snapshot["version"])
        self.assertEqual((row["online"], row["version"]), (True, None))

    def test_board_with_an_unusable_bundle_build_leaves_version_out(self):
        board, snapshot, _ = self.seen_by(self.board(self.bundle("1080.2")))
        self.assertNotIn("version", board)
        self.assertIsNone(snapshot["version"])

    def windows_board(self):
        """The Windows WezTerm host board, in process, behind the same Unix socket forward."""
        import wezterm_host
        board = wezterm_host.bind(self.host)
        self.addCleanup(board.server_close)
        threading.Thread(target=board.serve_forever, daemon=True).start()
        self.addCleanup(board.shutdown)
        sock = Path(tempfile.mkdtemp(prefix="pp-s")) / "board"
        self.addCleanup(shutil.rmtree, sock.parent, True)
        forward = socketserver.UnixStreamServer(str(sock), ForwardRequest)
        forward.board_port = board.server_port
        self.addCleanup(forward.server_close)
        self.addCleanup(forward.shutdown)
        threading.Thread(target=forward.serve_forever, daemon=True).start()

        @contextlib.contextmanager
        def opener(_peer):
            yield sock, board.server_port

        return opener

    def test_push_to_a_windows_host_fails_unsupported_without_a_file(self):
        opener = self.windows_board()
        windows = "failed:unsupported"
        with patch.object(host_send, "PUSH_WAIT", 0.3):
            for value in (None, "1"):
                with patch.dict(os.environ, {}):
                    os.environ.pop("FLEET_HOST_SEND", None)
                    if value is not None:
                        os.environ["FLEET_HOST_SEND"] = value
                    self.assertEqual(self.push(opener)[1].split()[0], windows, value)
            self.pair()
            host_send.enable(self.host, host_send.CONFIRM)
            self.assertEqual(self.push(opener)[1].split()[0], windows, "paired and enabled")
        self.assertFalse((self.host / "update-push.json").exists())
        self.assertEqual([row["code"] for row in self.log()], ["failed:unsupported"] * 3)
        # A board too old to have the send entry at all still reads as an older Starfix, not as Windows.
        self.assertEqual(peer.push_line({"code": "unsupported"}), "failed:unsupported 对方的 Starfix 还不支持推送更新")

    def test_upload_denial_or_timeout_never_submits_the_install_order(self):
        opener = self.board()
        self.pair()
        host_send.enable(self.host, host_send.CONFIRM)
        for reason in ("upload_denied", "upload_timeout"):
            self.transfer.side_effect = peer.remote.UploadFailure(reason)
            status, line = self.push(opener)
            self.assertEqual((status, line.split()[0]), (1, "failed:" + reason))
            self.assertFalse((self.host / "update-push.json").exists())

    def test_push_without_a_release_or_peer_fails_before_any_connection(self):
        def never(_peer):
            raise AssertionError("no connection without a release")

        (self.client / "release" / "latest.json").unlink()
        self.assertEqual(self.push(never)[1].split()[0], "failed:bad_release")
        self.release("1076")
        self.assertEqual(self.push(never)[1].split()[0], "failed:bad_release")
        self.release(1076)
        (self.client / "release" / "Starfix.zip").unlink()
        self.assertEqual(self.push(never)[1].split()[0], "failed:bad_release")
        self.assertEqual([row["code"] for row in self.log()],
                         ["failed:bad_release"] * 3)
        held = io.StringIO()
        with contextlib.redirect_stdout(held):
            self.assertEqual(peer.cmd_push_update(self.client, "没有这台", never), 1)
        self.assertEqual(held.getvalue().split()[0], "failed:invalid")

    def test_an_unregistered_name_is_logged_by_neither_push_nor_say(self):
        env = child_env(self.client, PYTHONDONTWRITEBYTECODE="1")
        for args in (["push-update", "没有这台"], ["say", "没有这台", "-"]):
            proc = subprocess.run([sys.executable, str(SCRIPTS / "fleet-peer.py"), *args], input="hi",
                                  text=True, capture_output=True, env=env, timeout=30)
            self.assertEqual(proc.returncode, 1, args)
        self.assertFalse((self.client / "peers" / "log.jsonl").exists(),
                         "both log only attempts to a registered colleague")

    def test_push_to_an_unreachable_peer_reports_failed_unreachable(self):
        @contextlib.contextmanager
        def down(_peer):
            raise OSError("down")
            yield

        self.assertEqual(self.push(down), (1, "failed:unreachable 连不上对方"))

    def test_command_line_prints_the_code_on_the_last_line(self):
        env = child_env(self.client, PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run([sys.executable, str(SCRIPTS / "fleet-peer.py"), "push-update", "没有这台"],
                              text=True, capture_output=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(proc.stdout.strip().splitlines()[-1].startswith("failed:invalid "), proc.stdout)


class SlowBoard(http.server.BaseHTTPRequestHandler):
    """A board that answers correctly but slowly: identity, announce and update each take their own delay."""

    def log_message(self, *args):
        return

    def address_string(self):
        return "slow-board"

    def _reply(self, payload, pause=0):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        time.sleep(pause)  # The headers are already out; the body follows after the pause.
        self.wfile.write(body)

    def do_GET(self):
        self.server.routes.append("GET " + self.path)
        time.sleep(self.server.delays["identity"])
        self._reply({"service": "fleet-board-v1", "port": self.server.board_port, "instance": "slow"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.routes.append("POST " + body["action"])
        time.sleep(self.server.delays[body["action"]])
        if body["action"] == "announce":
            self._reply({"ok": True, "code": "paired", "token": "slow-token", "text": ""})
        else:
            self._reply({"ok": True, "code": self.server.update_code, "reason": None, "text": ""},
                        self.server.delays.get("update_body", 0))


class SlowServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class PushDeadlineTests(unittest.TestCase):
    """Verify that a total push deadline bounds the individual steps."""

    def setUp(self):
        self.client = Path(tempfile.mkdtemp(prefix="pp-d"))
        self.addCleanup(shutil.rmtree, self.client, True)
        environ = patch.dict(os.environ, child_env(self.client))
        environ.start()
        self.addCleanup(environ.stop)
        # The announce signs the configured outward name. The default name is 同事.
        (self.client / "peers").mkdir(mode=0o700, exist_ok=True)
        (self.client / "peers" / "self.json").write_text(json.dumps({"alias": "测试机"}), encoding="utf-8")
        self.key = self.client / "mac"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(self.key), "-N", "", "-C", "push-deadline"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (self.client / "peers.json").write_text(json.dumps([{
            "id": "desk", "alias": "隔壁", "address": "127.0.0.1", "port": 9,
            "key_path": str(self.key), "peer_secretary": {"key": "sec", "name": "书记"},
        }]), encoding="utf-8")
        make_release(self.client, 1076)

    def slow_push(self, delays, budget, update_code="prompted"):
        """Run push-update against the slow board with `budget` seconds; return (status, line, elapsed, routes)."""
        sock = Path(tempfile.mkdtemp(prefix="pp-s")) / "board"
        self.addCleanup(shutil.rmtree, sock.parent, True)
        board = SlowServer(str(sock), SlowBoard)
        board.delays, board.board_port, board.routes, board.update_code = delays, 7, [], update_code
        self.addCleanup(board.server_close)
        threading.Thread(target=board.serve_forever, daemon=True).start()
        self.addCleanup(board.shutdown)

        @contextlib.contextmanager
        def opener(_peer):
            time.sleep(delays["tunnel"])
            yield sock, 7

        real_sign = host_send.sign

        def slow_sign(key, payload, **limits):
            time.sleep(delays["sign"])
            return real_sign(key, payload, **limits)

        held = io.StringIO()
        with patch.object(peer, "PUSH_BUDGET", budget), patch.object(peer, "_prepare_upload", return_value=None), \
                patch.object(host_send, "sign", slow_sign), contextlib.redirect_stdout(held):
            start = time.monotonic()
            status = peer.cmd_push_update(self.client, "隔壁", opener)
            elapsed = time.monotonic() - start
        return status, held.getvalue().strip().splitlines()[-1], elapsed, board.routes

    def test_slow_steps_inside_their_own_limits_still_end_within_the_budget(self):
        # Each synthetic delay is within its own step's
        # own limit (12 s tunnel, 5 s request, 10 s signature, 30 s update), the sum is over the budget.
        delays = {"tunnel": 1.15, "identity": 0.45, "announce": 0.45, "sign": 0.36, "update": 2.9}
        status, line, elapsed, routes = self.slow_push(delays, budget=3.0)
        self.assertGreater(sum(delays.values()) + delays["sign"], 3.0 + 2)
        self.assertEqual(status, 1)
        self.assertTrue(line.startswith("failed:timeout "), line)
        self.assertLess(elapsed, 3.0 + 0.5, "the budget holds the whole command, not each step")
        self.assertEqual(routes, ["GET /api/identity", "POST announce", "POST update"],
                         "no second board snapshot on the push path")
        log = [json.loads(row) for row in (self.client / "peers" / "log.jsonl").read_text().splitlines()]
        self.assertEqual([row["code"] for row in log], ["failed:timeout"])

    def test_headers_and_body_sent_apart_share_the_budget(self):
        # The response sends headers and body separately so their combined delay reaches the deadline.
        delays = {"tunnel": 1.15, "identity": 0.45, "announce": 0.45, "sign": 0.36,
                  "update": 2.2, "update_body": 1.3}
        status, line, elapsed, routes = self.slow_push(delays, budget=5.5, update_code="up_to_date")
        self.assertEqual(routes, ["GET /api/identity", "POST announce", "POST update"])
        self.assertEqual(status, 1)
        self.assertTrue(line.startswith("failed:timeout "), line)
        self.assertLess(elapsed, 5.5 + 0.5, "reading the body may not restart the wait")

    def test_a_held_log_lock_does_not_hold_back_the_result(self):
        # The board answers immediately while another process holds
        # peers/log.lock until well after the budget.
        peers = self.client / "peers"
        peers.mkdir(mode=0o700, exist_ok=True)
        holder = (peers / "log.lock").open("a+b")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        release = threading.Timer(3.0 + 2, fcntl.flock, (holder, fcntl.LOCK_UN))
        release.start()
        self.addCleanup(release.cancel)
        delays = {"tunnel": 0, "identity": 0, "announce": 0, "sign": 0, "update": 0}
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status, line, elapsed, _ = self.slow_push(delays, budget=3.0, update_code="up_to_date")
        self.assertEqual((status, line.split()[0]), (0, "up_to_date"))
        self.assertLess(elapsed, 3.0 + 0.5, "the row waits for the lock only while the budget lasts")
        self.assertEqual(errors.getvalue().strip(), "推送记录没写上（记录被占用）")
        self.assertFalse((peers / "log.jsonl").exists(), "the push is not logged once the lock is not had")

    def test_a_push_inside_the_budget_is_unchanged(self):
        delays = {"tunnel": 0.05, "identity": 0.05, "announce": 0.05, "sign": 0.0, "update": 0.1}
        status, line, elapsed, _ = self.slow_push(delays, budget=3.0)
        self.assertEqual((status, line.split()[0]), (0, "prompted"))

    def test_the_real_budget_leaves_room_to_close_the_tunnel_before_the_app_gives_up(self):
        self.assertLess(peer.PUSH_BUDGET, peer.PUSH_HARD_LIMIT)
        self.assertLessEqual(peer.PUSH_HARD_LIMIT + 2 * peer._REAP_WAIT, 58)
        self.assertEqual((peer.UPLOAD_BUDGET, peer.UPLOAD_HARD_LIMIT), (120, 126))
        self.assertLess(peer.UPLOAD_HARD_LIMIT + peer.PUSH_HARD_LIMIT + 2 * peer._REAP_WAIT, 190)

    def test_tunnel_readiness_stops_at_the_deadline(self):
        tunnel = peer.Tunnel.__new__(peer.Tunnel)
        tunnel.closed = False
        tunnel.staged = None
        tunnel.path = str(self.client / "never-bound")
        tunnel.ssh = subprocess.Popen(["sleep", "30"])
        self.addCleanup(tunnel.ssh.wait)
        self.addCleanup(tunnel.ssh.kill)
        start = time.monotonic()
        with self.assertRaises(OSError):
            tunnel.ready(until=time.monotonic() + 0.3)
        self.assertLess(time.monotonic() - start, 1.5)


class UploadTransportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="push-wire-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.contents = b"z" * (2 * host_send.UPLOAD_CHUNK + 7)
        self.package = self.root / "checked.zip"
        self.package.write_bytes(self.contents)

    @contextlib.contextmanager
    def transport(self, reply):
        observed = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            rbufsize = 0

            def log_message(self, *args):
                return

            def do_POST(self):
                observed["path"] = self.path
                observed["headers"] = dict(self.headers)
                if reply is None:
                    time.sleep(0.5)
                    return
                if reply.get("ok"):
                    self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                    remaining = int(self.headers["Content-Length"])
                    digest = hashlib.sha256()
                    while remaining:
                        block = self.rfile.read(min(remaining, 65536))
                        if not block:
                            break
                        remaining -= len(block)
                        digest.update(block)
                    observed["remaining"] = remaining
                    observed["digest"] = digest.hexdigest()
                else:
                    self.connection.settimeout(0.05)
                    try:
                        observed["body_before_accept"] = self.connection.recv(1)
                    except socket.timeout:
                        observed["body_before_accept"] = None
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        sock = self.root / "forward"
        with SlowServer(str(sock), Handler) as board:
            threading.Thread(target=board.serve_forever, daemon=True).start()
            try:
                yield sock, observed
            finally:
                board.shutdown()
                sock.unlink()

    def upload(self, sock, timeout=3):
        with patch.object(host_send, "sign", return_value="test signature"):
            peer.remote.send_package(sock, 9, "unused-key", self.package, alias="测试机",
                                     fingerprint="SHA256:" + "A" * 43, public="ssh-ed25519 QUJD", token="test-token",
                                     request_id="req1", build=123, sha256=hashlib.sha256(self.contents).hexdigest(),
                                     until=time.monotonic() + timeout)

    def test_streams_bytes_via_existing_forward_after_continue(self):
        with self.transport({"ok": True}) as (sock, observed):
            self.upload(sock)
            self.assertEqual(observed["path"], "/api/peer-inbox/upload")
            self.assertEqual(observed["headers"]["Content-Length"], str(len(self.contents)))
            self.assertEqual(observed["headers"]["Expect"], "100-continue")
            self.assertEqual(observed["remaining"], 0)
            self.assertEqual(observed["digest"], hashlib.sha256(self.contents).hexdigest())

    def test_refusal_and_local_or_receiver_timeout_have_distinct_results(self):
        for result, reason in (({"ok": False, "reason": "busy"}, "upload_denied"),
                               ({"ok": False, "reason": "upload_timeout"}, "upload_timeout"),
                               (None, "upload_timeout")):
            with self.subTest(result=result), self.transport(result) as (sock, observed):
                with self.assertRaises(peer.remote.UploadFailure) as error:
                    self.upload(sock, timeout=0.25 if result is None else 1)
                self.assertEqual(error.exception.reason, reason)
                if result is not None:
                    self.assertIsNone(observed["body_before_accept"])


# Runs the real command with one step that never returns: "identity" waits forever inside the open tunnel,
# whose stand-in "ssh" ignores SIGTERM, binds the forward socket, records its pid and socket path, and sleeps;
# "key-check" waits forever while the SSH arguments check the key file, before any ssh is started.
HANG_DRIVER = r"""
import importlib.util, sys, time
script, record, where = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("fleet_peer", script)
peer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)
STANDIN = ("import os, signal, socket, sys, time\n"
           "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
           "s = socket.socket(socket.AF_UNIX)\n"
           "s.bind(sys.argv[1])\n"
           "s.listen()\n"
           "open(sys.argv[2], 'w').write('%d %s' % (os.getpid(), sys.argv[1]))\n"
           "time.sleep(3600)\n")


def key_check_never_returns(peer, path):
    open(record, "w").write("0 " + path)
    time.sleep(3600)


if where == "key-check":
    peer.remote.tunnel_args = key_check_never_returns
else:
    peer.remote.tunnel_args = lambda peer, path: ([sys.executable, "-c", STANDIN, path, record], None)
    peer._checked_identity = lambda *args, **kwargs: time.sleep(3600)
peer._prepare_upload = lambda *args: None
raise SystemExit(peer.main(["push-update", "隔壁"]))
"""


class PushHardDeadlineTests(unittest.TestCase):
    """Full size: whatever step hangs, the command ends with failed:timeout before the App's minute."""

    def hang(self, where):
        """Run the command stuck at `where`; return (line, seconds to the line, seconds to exit, record)."""
        home = Path(tempfile.mkdtemp(prefix="pp-h"))
        self.addCleanup(shutil.rmtree, home, True)
        # The announce signs the configured outward name. The default name is 同事.
        (home / "peers").mkdir(mode=0o700, exist_ok=True)
        (home / "peers" / "self.json").write_text(json.dumps({"alias": "测试机"}), encoding="utf-8")
        key = home / "mac"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(key), "-N", "", "-C", "push-hard"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (home / "peers.json").write_text(json.dumps([{
            "id": "desk", "alias": "隔壁", "address": "127.0.0.1", "port": 9,
            "key_path": str(key), "peer_secretary": {"key": "sec", "name": "书记"},
        }]), encoding="utf-8")
        make_release(home, 1076)
        record = home / "standin"
        start = time.monotonic()
        proc = subprocess.Popen([sys.executable, "-c", HANG_DRIVER, str(SCRIPTS / "fleet-peer.py"), str(record),
                                 where], env=child_env(home, PYTHONDONTWRITEBYTECODE="1"), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, proc)
        if not select.select([proc.stdout], [], [], 70)[0]:
            self.fail("push-update printed nothing within 70 seconds")
        first = proc.stdout.readline()
        printed = time.monotonic() - start
        try:
            rest, err = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("push-update was still running 20 seconds after its line")
        elapsed = time.monotonic() - start
        self.assertEqual(proc.returncode, 1, err)
        self.assertEqual(len((first + rest).strip().splitlines()), 1, first + rest)
        self.assertTrue(first.startswith("failed:timeout "), first)
        self.assertGreater(printed, 53.5)
        self.assertLess(printed, 55.5)
        self.assertLess(elapsed, 59)
        pid, socket_path = record.read_text().split(" ", 1)
        self.assertFalse(Path(socket_path).parent.exists(), "the tunnel directory is removed")
        return printed, elapsed, int(pid)

    def test_a_step_that_never_returns_still_ends_the_command_near_54_seconds(self):
        printed, elapsed, pid = self.hang("identity")
        self.assertGreater(elapsed - printed, 1.5, "the stand-in ignored SIGTERM, so the reap had to wait")
        with self.assertRaises(ProcessLookupError, msg="the tunnel's stand-in is reaped"):
            os.kill(pid, 0)

    def test_a_key_check_that_never_returns_still_ends_the_command_near_54_seconds(self):
        # The SSH argument check blocks before any connection begins.
        printed, elapsed, pid = self.hang("key-check")
        self.assertEqual(pid, 0, "no ssh was started")

if __name__ == "__main__":
    unittest.main()
