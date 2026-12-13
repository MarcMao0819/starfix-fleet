"""Windows 主机发话口：默认关，配对和打开都在主机上，Mac 只发一句话。"""
import base64
import contextlib
import hashlib
import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import select
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SCRIPTS / "tests" / "fixtures"))
import authorized_keys
import host_send
import peer_pairing
import wezterm_backend
import wezterm_host
from fleet_env import child_env, module_fixture

_spec = importlib.util.spec_from_file_location("remote_board", SCRIPTS / "remote-board.py")
remote_board = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(remote_board)

CONFIRM = host_send.CONFIRM

setUpModule, tearDownModule = module_fixture()
KEYS_BOARD = SCRIPTS / "tests" / "fixtures" / "keys_home_board.py"


def keys_home(case):
    """A private account home for authorized_keys; the real ~/.ssh is never read or written."""
    home = Path(tempfile.mkdtemp(prefix="fleet-keys-"))
    case.addCleanup(shutil.rmtree, home, True)
    os.chmod(home, 0o700)
    (home / ".ssh").mkdir(mode=0o700)
    patcher = patch.object(authorized_keys, "home", lambda: str(home))
    patcher.start()
    case.addCleanup(patcher.stop)
    return home


def quiet_notices(case):
    """Pairing notices recorded in order instead of typed into a terminal; returns that list."""
    notices = []
    for patcher in (patch.object(host_send, "NOTICE_IN_BACKGROUND", False),
                    patch.object(host_send, "notify_secretary", lambda root, text, alias: notices.append(text))):
        patcher.start()
        case.addCleanup(patcher.stop)
    return notices


def waiguan(alias, reply_ref, text, owner=False):
    """What a Mac receiver types: this checkout's scripts directory, the private home is not a parent."""
    mark = "·负责人" if owner else ""
    return (f"【外舰·{alias}{mark}】回话：python3 {SCRIPTS / 'fleet-peer.py'} say {reply_ref} "
            "-（正文走标准输入，单条不超过 4000 字节）\n" + text)


def authorize(home, private):
    """Add the key's public line to the private authorized_keys, the way the colleague's owner does."""
    path = Path(home) / ".ssh" / "authorized_keys"
    line = Path(str(private) + ".pub").read_text(encoding="ascii").strip()
    with path.open("a", encoding="ascii") as handle:
        handle.write(line + "\n")
    os.chmod(path, 0o600)


def board_command(home, *args):
    """server.py, started so that its authorized_keys reads the private home."""
    return [sys.executable, str(KEYS_BOARD), str(home), *args]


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


def keypair(directory, name):
    private = directory / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(private), "-N", "", "-C", name], check=True)
    return private


def signed(private, **fields):
    public = host_send.public_from_private(str(private))
    fingerprint = host_send.fingerprint_of(public)
    purpose = fields.get("purpose", "send")
    payload = host_send.canonical(
        fields["alias"], fingerprint, fields["request_id"], fields.get("member", ""), fields.get("text", ""), purpose)
    return {
        "action": fields["action"], "alias": fields["alias"], "public_key": public,
        "signature": host_send.sign(str(private), payload), "request_id": fields["request_id"],
        "member": fields.get("member", ""), "text": fields.get("text", ""),
        "token": fields.get("token", ""), "purpose": purpose,
    }, fingerprint


class HostSendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        environ = patch.dict(os.environ, dict(child_env(self.root), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        self.keys = keys_home(self)
        self.notices = quiet_notices(self)

    def test_fresh_install_and_upgrade_stay_off(self):
        self.assertFalse(host_send.load(self.root).get("enabled"))
        self.assertFalse((self.root / "remote-send.json").exists())
        old = {"enabled": True, "revision": 0, "epoch": 2, "paired": [
            {"alias": "旧电脑", "fingerprint": "SHA256:abc", "token": "old-token"}]}
        (self.root / "remote-send.json").write_text(json.dumps(old), encoding="utf-8")
        state = host_send.load(self.root)
        self.assertFalse(state["enabled"])
        self.assertEqual(state["revision"], host_send.REVISION)
        self.assertEqual(state["paired"][0]["token"], "")
        self.assertGreater(state["epoch"], 2)
        host_send.enable(self.root, CONFIRM)
        self.assertTrue(host_send.load(self.root)["enabled"])
        with self.assertRaises(ValueError):
            host_send.enable(self.tmp.name + "-none", "打开")

    @patch.dict(os.environ, {"FLEET_HOST_SEND": "1"})
    def test_pairing_dedup_revoke_and_shutoff(self):
        private = keypair(self.root, "mac")
        sent = []

        def sender(root, row, text, alias):
            sent.append((row["key"], text, alias))
            return "DELIVERED", "DELIVERED"

        (self.root / "fleet-table.json").write_text(json.dumps({
            "crew": {"name": "舰员", "backend": "tmux"},
            "powershell": {"name": "原窗口", "backend": "powershell"},
        }), encoding="utf-8")
        ask, fingerprint = signed(private, action="announce", alias="书房的 Mac", request_id="announce-1")
        first = host_send.handle(self.root, ask)
        self.assertEqual(first["code"], "not_paired")
        self.assertIn("到那台上点允许", first["text"])
        host_send.allow(self.root, fingerprint)
        still = host_send.handle(self.root, ask)
        self.assertEqual(still["code"], "off")
        host_send.enable(self.root, CONFIRM)
        token = host_send.handle(self.root, ask)["token"]
        self.assertEqual(host_send.handle(self.root, ask)["token"], token)
        message, _ = signed(private, action="send", alias="书房的 Mac", request_id="one", member="crew",
                            text="你好", token=token)
        done = host_send.handle(self.root, message, sender=sender)
        self.assertEqual(done["result"], "DELIVERED")
        again = host_send.handle(self.root, message, sender=sender)
        self.assertEqual(again["code"], "duplicate")
        self.assertEqual(sent, [("crew", "你好", "书房的 Mac")])
        message["command"] = "rm"
        self.assertEqual(host_send.handle(self.root, message)["code"], "bad_request")
        blocked, _ = signed(private, action="send", alias="书房的 Mac", request_id="two", member="powershell",
                            text="不要发", token=token)
        self.assertEqual(host_send.handle(self.root, blocked)["code"], "unsupported")
        host_send.revoke(self.root, fingerprint)
        later, _ = signed(private, action="send", alias="书房的 Mac", request_id="three", member="crew",
                          text="再来", token=token)
        self.assertEqual(host_send.handle(self.root, later)["code"], "not_paired")
        host_send.allow(self.root, fingerprint)
        host_send.enable(self.root, CONFIRM)
        token = host_send.handle(self.root, ask)["token"]
        host_send.disable(self.root)
        shut, _ = signed(private, action="send", alias="书房的 Mac", request_id="four", member="crew",
                         text="关掉了", token=token)
        self.assertEqual(host_send.handle(self.root, shut)["code"], "off")
        log = (self.root / "dispatch.log").read_text(encoding="utf-8")
        self.assertIn("remote:书房的 Mac", log)
        self.assertNotIn("token", host_send.public_view(host_send.load(self.root))["paired"].__repr__())

    def test_read_only_key_never_writes(self):
        private = keypair(self.root, "reader")
        marked, fingerprint = signed(private, action="announce", alias="只读", request_id="read-1", purpose="read")
        self.assertEqual(host_send.handle(self.root, marked)["code"], "readonly")
        with self.assertRaises(ValueError):
            host_send.allow(self.root, fingerprint)
        again, _ = signed(private, action="send", alias="只读", request_id="read-2", member="crew", text="不行")
        self.assertEqual(host_send.handle(self.root, again)["code"], "readonly")

    def _post(self, port, path, body, headers=None):
        data = json.dumps(body).encode()
        sent = {"Content-Type": "application/json"}
        sent.update(headers or {})
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=data, method="POST", headers=sent)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw.decode())
            except ValueError:
                payload = {}
            return error.code, payload

    def test_mac_receive_stays_off_until_the_owner_confirms(self):
        sources = list((ROOT / "apps/mac/Sources").rglob("*.swift"))
        self.assertTrue(sources)
        self.assertFalse(any("FLEET_HOST_SEND" in path.read_text(encoding="utf-8") for path in sources))
        private = keypair(self.root, "mac")
        (self.root / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux"},
        }), encoding="utf-8")
        env = child_env(self.root, FLEET_PREFERENCES_SUITE="peer-secretary-delivery", PYTHONDONTWRITEBYTECODE="1")
        env.pop("FLEET_HOST_SEND", None)
        owner = os.urandom(32).hex()
        proc = subprocess.Popen(board_command(self.keys, "--port", "0"),
                                env=dict(env, FLEET_OWNER_STDIN="1"), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, proc)
        proc.stdin.write(owner + "\n")
        proc.stdin.close()
        line = proc.stdout.readline()
        self.assertTrue(line.startswith("PORT "), line)
        port = line.split()[1]
        ask, fingerprint = signed(private, action="announce", alias="书房的 Mac", request_id="announce-mac")
        status, body = self._post(port, "/api/remote-send", ask)
        self.assertEqual(status, 200)
        self.assertEqual((body["code"], body["reason"]), ("not_paired", "not_authorized"))
        self.assertFalse(host_send.load(self.root)["enabled"])
        self.assertEqual(self._post(port, "/api/reseat", {})[0], 403)
        self.assertNotIn("owner_token", json.loads((self.root / ".fleet-board.json").read_text(encoding="utf-8")))
        self.assertEqual(self._post(port, "/api/reseat", {}, {"X-Starfix-Owner": owner})[0], 400)
        authorize(self.keys, private)
        self.assertEqual(self._post(port, "/api/remote-send", ask)[1]["code"], "off")
        self.assertFalse(host_send.load(self.root)["enabled"])
        host_send.enable(self.root, CONFIRM)
        paired = self._post(port, "/api/remote-send", ask)[1]
        self.assertEqual(paired["code"], "paired")
        self.assertTrue(paired.get("token"))
        cross = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/remote-send", data=b"{}", method="POST",
            headers={"Origin": "http://evil.example", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(cross, timeout=5)
        self.assertEqual(caught.exception.code, 403)
        stop_process(proc)

        demo_env = dict(env)
        demo = subprocess.Popen([sys.executable, str(HERE / "server.py"), "--demo", "--port", "0"],
                                env=demo_env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, demo)
        demo_port = demo.stdout.readline().split()[1]
        self.assertEqual(self._post(demo_port, "/api/remote-send", ask)[0], 403)

    def test_forward_cannot_open_pairing_or_management(self):
        private = keypair(self.root, "mac")
        (self.root / "fleet-table.json").write_text("{}", encoding="utf-8")
        env = child_env(self.root, FLEET_PREFERENCES_SUITE="peer-secretary-isolated", PYTHONDONTWRITEBYTECODE="1")
        env.pop("FLEET_HOST_SEND", None)
        proc = subprocess.Popen(board_command(self.keys, "--port", "0"),
                                env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, proc)
        port = int(proc.stdout.readline().split()[1])
        client = Path(tempfile.mkdtemp(prefix="fleet-fwd-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, client, True)
        sock = client / "board"
        forward = socketserver.UnixStreamServer(str(sock), ForwardRequest)
        forward.board_port = port
        self.addCleanup(forward.server_close)
        self.addCleanup(forward.shutdown)
        threading.Thread(target=forward.serve_forever, daemon=True).start()
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "w") as commands:
            print(json.dumps({"announce": {"alias": "书房的 Mac"}}), file=commands)
        events = []
        with os.fdopen(read_fd) as stream:
            remote_board.observe(sock, port, stream, lambda **fields: events.append(fields), key=private)
        status = next(item["send_status"] for item in events if "send_status" in item)
        self.assertEqual(status["code"], "not_paired")
        self.assertNotIn("token", status)
        self.assertFalse(host_send.load(self.root)["enabled"])
        self.assertEqual(self._post(port, "/api/reseat", {})[0], 403)

    def test_wsl_wrapper_refuses_to_guess_a_distro(self):
        wrapper = SCRIPTS / "tmux/wsl-tmux.sh"
        env = {"PATH": os.environ["PATH"]}
        proc = subprocess.run(["bash", str(wrapper), "has-session"], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("WSL", proc.stderr)
        bindir = self.root / "bin"
        bindir.mkdir()
        fake = bindir / "wsl.exe"
        fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$OUT\"\n", encoding="utf-8")
        fake.chmod(0o755)
        out = self.root / "wsl-args"
        env = {"PATH": f"{bindir}:{os.environ['PATH']}", "FLEET_WSL_DISTRO": "Debian", "OUT": str(out)}
        proc = subprocess.run(["bash", str(wrapper), "has-session"], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out.read_text(encoding="utf-8").splitlines(), ["-d", "Debian", "--", "tmux", "has-session"])

    def _paired(self, private, alias="登记名"):
        ask, fingerprint = signed(private, action="announce", alias=alias, request_id="announce")
        refused = host_send.handle(self.root, ask)
        self.assertEqual(refused["code"], "not_paired")
        if host_send.windows_host():
            host_send.allow(self.root, fingerprint)
        else:
            # A Mac pairs the key once its owner adds it to authorized_keys; there is no approval step.
            self.assertEqual(refused["reason"], "not_authorized")
            authorize(self.keys, private)
        host_send.enable(self.root, CONFIRM)
        token = host_send.handle(self.root, ask)["token"]
        return fingerprint, token

    @patch.dict(os.environ, {"FLEET_HOST_SEND": "1"})
    def test_colleague_say_uses_paired_name_and_peersec_keyword(self):
        private = keypair(self.root, "mac")
        (self.root / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"},
            "sec2": {"name": "另一位", "role": "secretary", "backend": "tmux"},
            "crew": {"name": "舰员", "role": "crew", "backend": "tmux"},
            "shell": {"name": "命令行", "role": "secretary", "cmd": "bash"},
        }), encoding="utf-8")
        fingerprint, token = self._paired(private)
        sent = []

        def sender(root, row, text, alias):
            sent.append((row["key"], text, alias))
            return "DELIVERED", "DELIVERED cli=claude"

        ordinary, _ = signed(private, action="send", alias="临时名", request_id="plain",
                             member="crew", text="普通一句 PEER-MESSAGE-TEST", token=token)
        self.assertEqual(host_send.handle(self.root, ordinary, sender=sender)["result"], "DELIVERED")
        self.assertEqual(sent, [("crew", "普通一句 PEER-MESSAGE-TEST", "临时名")])
        ambiguous, _ = signed(private, action="send", alias="临时名", request_id="many",
                              member="@secretary", text="不要投 PEER-MESSAGE-TEST", token=token)
        self.assertEqual(host_send.handle(self.root, ambiguous, sender=sender)["code"], "no_secretary")
        self.assertEqual(len(sent), 1)
        wrong, _ = signed(private, action="send", alias="临时名", request_id="crew-key",
                          member="@secretary:crew", text="角色不对 PEER-MESSAGE-TEST", token=token)
        self.assertEqual(host_send.handle(self.root, wrong, sender=sender)["code"], "no_secretary")
        message, _ = signed(private, action="send", alias="临时名", request_id="one",
                            member="@secretary:sec", text="请记下 PEER-MESSAGE-TEST", token=token)
        done = host_send.handle(self.root, message, sender=sender)
        self.assertEqual(done["result"], "DELIVERED")
        key, text, alias = sent[-1]
        self.assertEqual((key, alias), ("sec", "登记名"))
        self.assertEqual(text.splitlines()[0], "【同事书记·登记名】")
        self.assertEqual(text.splitlines()[1], "请记下 PEER-MESSAGE-TEST")
        self.assertEqual(host_send._keyword(text), host_send._keyword("请记下 PEER-MESSAGE-TEST"))
        self.assertTrue(host_send._keyword(text).endswith("PEER-MESSAGE-TEST"))
        again = host_send.handle(self.root, message, sender=sender)
        self.assertEqual(again["code"], "duplicate")
        self.assertEqual(len(sent), 2)
        (self.root / "fleet-table.json").write_text(json.dumps({
            "shell": {"name": "命令行", "role": "secretary", "cmd": "bash"},
        }), encoding="utf-8")
        bare, _ = signed(private, action="send", alias="临时名", request_id="bare",
                         member="@secretary", text="只剩命令行 PEER-MESSAGE-TEST", token=token)
        blocked = host_send.handle(self.root, bare, sender=sender)
        self.assertEqual(blocked["code"], "bad_request")
        self.assertIn("命令行", blocked["text"])
        self.assertEqual(len(sent), 2)
        (self.root / "fleet-table.json").write_text("{}", encoding="utf-8")
        missing, _ = signed(private, action="send", alias="临时名", request_id="none",
                            member="@secretary", text="没有书记 PEER-MESSAGE-TEST", token=token)
        self.assertEqual(host_send.handle(self.root, missing, sender=sender)["code"], "no_secretary")
        long_text = ("B" * 80) + "TAIL-NOT-IN-LOG"
        long_message, _ = signed(private, action="send", alias="临时名", request_id="long",
                                 member="crew", text=long_text, token=token)
        (self.root / "fleet-table.json").write_text(json.dumps({
            "crew": {"name": "舰员", "role": "crew", "backend": "tmux"},
        }), encoding="utf-8")
        self.assertEqual(host_send.handle(self.root, long_message, sender=sender)["result"], "DELIVERED")
        huge = "a" * 4000
        (self.root / "fleet-table.json").write_text(json.dumps({
            "crew": {"name": "舰员", "role": "crew", "backend": "tmux"},
        }), encoding="utf-8")
        edge, _ = signed(private, action="send", alias="临时名", request_id="edge",
                         member="crew", text=huge, token=token)
        self.assertEqual(host_send.handle(self.root, edge, sender=sender)["result"], "DELIVERED")
        over, _ = signed(private, action="send", alias="临时名", request_id="over",
                         member="crew", text=huge + "b", token=token)
        self.assertEqual(host_send.handle(self.root, over)["code"], "bad_request")
        self.assertIn("4000", host_send.handle(self.root, over)["text"])
        bell, _ = signed(private, action="send", alias="临时名", request_id="bell",
                         member="crew", text="bad\u0007bell", token=token)
        self.assertEqual(host_send.handle(self.root, bell)["code"], "bad_request")
        log = (self.root / "peers" / "log.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(token, log)
        self.assertNotIn(fingerprint, log)
        self.assertIn("PEER-MESSAGE-TEST", log)
        self.assertNotIn("TAIL-NOT-IN-LOG", log)
        self.assertIn("B" * 80, log)
        self.assertIn('"request_id": "one"', log)
        rows = [json.loads(line) for line in log.splitlines()]
        self.assertTrue(all(len(row["preview"]) <= 80 and len(row["fp8"]) <= 8 for row in rows))
        self.assertNotIn("SHA256:", log)

    def _b1_roster(self, with_secretary=True):
        roster = {"crew1": {"name": "舰员", "role": "crew", "backend": "tmux"}}
        if with_secretary:
            roster["sec1"] = {"name": "书记", "role": "secretary", "backend": "tmux"}
        (self.root / "fleet-table.json").write_text(json.dumps(roster), encoding="utf-8")

    def _b1_send(self, private, token, request_id, member, sent, alias="临时名"):
        def sender(root, row, text, alias):
            sent.append((row["key"], text, alias))
            return "DELIVERED", "DELIVERED"

        message, _ = signed(private, action="send", alias=alias, request_id=request_id,
                            member=member, text="do X now", token=token)
        return host_send.handle(self.root, message, sender=sender)

    def test_mac_ignores_member_and_only_reaches_the_secretary(self):
        os.environ.pop("FLEET_HOST_SEND", None)
        private = keypair(self.root, "mac")
        self._b1_roster()
        fingerprint, token = self._paired(private, alias="alpha")
        sent = []
        done = self._b1_send(private, token, "b1-crew", "crew1", sent)
        self.assertEqual(done["result"], "DELIVERED")
        # A Mac displays the outward name signed with the current request.
        self.assertEqual(sent, [("sec1", waiguan("临时名", peer_pairing.peer_id(fingerprint), "do X now"), "临时名")])
        self._b1_roster(with_secretary=False)
        refused = self._b1_send(private, token, "b1-none", "crew1", sent)
        self.assertEqual(refused["code"], "no_secretary")
        self.assertEqual(len(sent), 1)
        self.assertNotIn("crew1", [key for key, _, _ in sent])

    def test_mac_secretary_mark_still_reaches_the_secretary(self):
        os.environ.pop("FLEET_HOST_SEND", None)
        private = keypair(self.root, "mac")
        self._b1_roster()
        fingerprint, token = self._paired(private, alias="alpha")
        sent = []
        done = self._b1_send(private, token, "b1-sec", "@secretary", sent)
        self.assertEqual(done["result"], "DELIVERED")
        # A Mac displays the outward name signed with the current request.
        self.assertEqual(sent, [("sec1", waiguan("临时名", peer_pairing.peer_id(fingerprint), "do X now"), "临时名")])

    @patch.dict(os.environ, {"FLEET_HOST_SEND": "1"})
    def test_windows_host_still_reaches_any_listed_member(self):
        private = keypair(self.root, "mac")
        self._b1_roster()
        _, token = self._paired(private, alias="alpha")
        sent = []
        done = self._b1_send(private, token, "b1-win", "crew1", sent)
        self.assertEqual(done["result"], "DELIVERED")
        self.assertEqual(sent, [("crew1", "do X now", "临时名")])

    def _snapshot(self, port):
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/board", timeout=10) as response:
            return json.loads(response.read().decode())

    def _windows_snapshot(self):
        board = wezterm_host.bind(self.root)
        try:
            threading.Thread(target=board.serve_forever, daemon=True).start()
            try:
                return self._snapshot(board.server_port)
            finally:
                board.shutdown()
        finally:
            board.server_close()

    def test_delivery_in_the_snapshot_is_the_switch_delivery_uses(self):
        private = keypair(self.root, "mac")
        self._b1_roster()
        _, token = self._paired(private, alias="alpha")
        for value, mode, landed in ((None, "secretary", "sec1"), ("0", "secretary", "sec1"), ("1", "member", "crew1")):
            with patch.dict(os.environ, {}):
                os.environ.pop("FLEET_HOST_SEND", None)
                if value is not None:
                    os.environ["FLEET_HOST_SEND"] = value
                self.assertEqual(host_send.delivery_mode(), mode)
                self.assertEqual(self._windows_snapshot()["delivery"], mode)
                sent = []
                self.assertEqual(self._b1_send(private, token, f"d-{value}", "crew1", sent)["result"], "DELIVERED")
                self.assertEqual([key for key, _, _ in sent], [landed], value)
        # Delivery and the snapshot read the one function, so changing it moves both together.
        os.environ.pop("FLEET_HOST_SEND", None)
        with patch.object(host_send, "delivery_mode", return_value="member"):
            self.assertEqual(self._windows_snapshot()["delivery"], "member")
            sent = []
            self._b1_send(private, token, "d-patched", "crew1", sent)
            self.assertEqual([key for key, _, _ in sent], ["crew1"])

    def test_mac_board_snapshot_says_every_sentence_goes_to_the_secretary(self):
        env = child_env(self.root, FLEET_PREFERENCES_SUITE="peer-push-test", PYTHONDONTWRITEBYTECODE="1")
        env.pop("FLEET_HOST_SEND", None)
        proc = subprocess.Popen(board_command(self.keys, "--port", "0"),
                                env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, proc)
        prefix, port = proc.stdout.readline().split()
        self.assertEqual(prefix, "PORT")
        self.assertEqual(self._snapshot(port)["delivery"], "secretary")

    @patch.dict(os.environ, {"FLEET_HOST_SEND": "1"})
    def test_windows_host_still_accepts_a_bracketed_alias(self):
        private = keypair(self.root, "mac")
        self._b1_roster()
        _, token = self._paired(private, alias="【办公室】Mac")
        sent = []
        done = self._b1_send(private, token, "r1-win", "crew1", sent, alias="【办公室】Mac")
        self.assertEqual(done["result"], "DELIVERED")
        self.assertEqual(sent, [("crew1", "do X now", "【办公室】Mac")])

    def _peer_log(self):
        path = self.root / "peers" / "log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_peer_log_has_no_preview_when_unpaired_or_off(self):
        os.environ.pop("FLEET_HOST_SEND", None)
        private = keypair(self.root, "mac")
        self._b1_roster()
        stranger, _ = signed(private, action="send", alias="陌生", request_id="s2-unpaired",
                             member="@secretary", text="UNPAIRED-BODY")
        self.assertEqual(host_send.handle(self.root, stranger)["code"], "not_paired")
        _, token = self._paired(private, alias="alpha")
        self.assertEqual(self._b1_send(private, token, "s2-paired", "@secretary", [])["result"], "DELIVERED")
        host_send.disable(self.root)
        shut, _ = signed(private, action="send", alias="alpha", request_id="s2-off",
                         member="@secretary", text="OFF-BODY", token=token)
        self.assertEqual(host_send.handle(self.root, shut)["code"], "off")
        self.assertEqual([(row["code"], row["preview"]) for row in self._peer_log()],
                         [("NOT_AUTHORIZED", ""), ("DELIVERED", "do X now"), ("OFF", "")])

    def test_peer_log_keeps_only_the_newest_rows(self):
        with patch.object(host_send, "PEER_LOG_ROWS", 3, create=True):
            for index in range(5):
                host_send.append_peer_log(self.root, direction="out", peer_id="p", alias="a", fingerprint="",
                                          request_id=f"r{index}", code="DELIVERED", preview=f"P{index}")
        self.assertEqual([row["request_id"] for row in self._peer_log()], ["r2", "r3", "r4"])
        self.assertEqual((self.root / "peers" / "log.jsonl").stat().st_mode & 0o777, 0o600)

    def test_peer_log_keeps_the_body_only_after_the_token_is_verified(self):
        os.environ.pop("FLEET_HOST_SEND", None)
        private = keypair(self.root, "mac")
        stranger = keypair(self.root, "stranger")
        self._b1_roster()
        _, token = self._paired(private, alias="alpha")
        self.assertEqual(self._b1_send(private, token, "n1-used", "@secretary", [])["result"], "DELIVERED")
        empty, _ = signed(stranger, action="send", alias="陌生", request_id="n1-empty",
                          member="", text="EMPTY-MEMBER-BODY")
        # A key outside authorized_keys is refused before anything else is looked at.
        self.assertEqual(host_send.handle(self.root, empty)["code"], "not_paired")
        clash, _ = signed(stranger, action="send", alias="陌生", request_id="n1-used",
                          member="@secretary", text="CLASH-BODY")
        self.assertEqual(host_send.handle(self.root, clash)["code"], "not_paired")
        self.assertEqual([(row["request_id"], row["preview"]) for row in self._peer_log()],
                         [("n1-used", "do X now"), ("n1-empty", ""), ("n1-used", "")])
        log = (self.root / "peers" / "log.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("EMPTY-MEMBER-BODY", log)
        self.assertNotIn("CLASH-BODY", log)

    def test_alias_with_control_is_refused_and_brackets_stay_out_of_the_header(self):
        os.environ.pop("FLEET_HOST_SEND", None)
        private = keypair(self.root, "mac")
        self._b1_roster()
        for index, bad in enumerate(("ev\x1b[201~i\x03l", "a\x7fb", "a\x85b")):
            ask, _ = signed(private, action="announce", alias=bad, request_id=f"bad-{index}")
            self.assertEqual(host_send.handle(self.root, ask)["code"], "bad_request", repr(bad))
        self.assertEqual(host_send.load(self.root).get("pending") or [], [])
        fingerprint, token = self._paired(private, alias="【办公室】Mac")
        sent = []
        refused = self._b1_send(private, token, "s1-esc", "@secretary", sent, alias="ev\x1b\x03l")
        self.assertEqual(refused["code"], "bad_request")
        done = self._b1_send(private, token, "s1-ok", "@secretary", sent, alias="【办公室】Mac")
        self.assertEqual(done["result"], "DELIVERED")
        self.assertEqual(sent, [("sec1", waiguan("办公室Mac", peer_pairing.peer_id(fingerprint), "do X now"), "【办公室】Mac")])
        self.assertEqual(host_send.colleague_header("e\x1bv\x03\x7f\x85【x】", "hi"), "【同事书记·evx】\nhi")

    def test_iterm_delivery_uses_the_existing_adapter(self):
        row = {"key": "sec", "backend": "iterm", "iterm": "wss-test:SECRETARY"}
        text = host_send.colleague_header("登记名", "送到输入框 PEER-MESSAGE-TEST")
        # The sender is this test's own stand-in: a test instance hands iTerm typing to no other program.
        scripts = self.root / "app-scripts"
        scripts.mkdir()
        (scripts / "send-to-session.sh").write_text("echo DELIVERED\n", encoding="utf-8")
        with patch.dict(os.environ, FLEET_SCRIPTS_DIR=str(scripts), FLEET_ROOM="1"), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "DELIVERED\n", "")
            word, _ = host_send.deliver(self.root, row, text, "登记名")
        self.assertEqual(word, "DELIVERED")
        self.assertNotIn("FLEET_ROOM", run.call_args.kwargs["env"])
        args = [str(part) for part in run.call_args.args[0]]
        self.assertTrue(any(part.endswith("send-to-session.sh") for part in args))
        self.assertIn("--verbatim", args)
        self.assertEqual(args[-2], text)
        self.assertTrue(args[-1].endswith("PEER-MESSAGE-TEST"))
        missing = host_send.deliver(self.root, {"key": "sec", "backend": "iterm"}, text, "登记名")
        self.assertEqual(missing[0], "FAILED")

    def test_status_preserves_request_time_and_paired_at(self):
        # The Windows host exposes pending pairings and allows manual approval.
        first = "SHA256:ABCDEFGHone"
        second = "SHA256:ABCDEFGHtwo"
        old = "SHA256:ABCDEFGHold"
        state = {
            "revision": host_send.WINDOWS_REVISION, "enabled": False, "epoch": 1,
            "readonly": [], "seen": {}, "recent": [],
            "pending": [
                {"alias": "甲", "fingerprint": first, "at": "1999-01-02T01:02:03Z"},
                {"alias": "乙", "fingerprint": second, "at": "1999-04-05T04:05:06Z"},
            ],
            "paired": [{"alias": "旧", "fingerprint": old, "token": "secret-token", "epoch": 1}],
        }
        (self.root / "remote-send.json").write_text(json.dumps(state), encoding="utf-8")

        def run(*args):
            proc = subprocess.run(
                [sys.executable, str(HERE / "host_send.py"), *args, "--home", str(self.root)],
                capture_output=True, text=True, check=False, env=dict(os.environ, FLEET_HOST_SEND="1"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("secret-token", proc.stdout)
            return json.loads(proc.stdout)

        opened = run("status")
        self.assertEqual(set(opened), {"enabled", "pending", "paired", "recent"})
        self.assertFalse(opened["enabled"])
        self.assertIsNone(opened["paired"][0]["paired_at"])
        self.assertEqual([row["at"] for row in opened["pending"]],
                         ["1999-01-02T01:02:03Z", "1999-04-05T04:05:06Z"])
        allowed = run("allow", "--fingerprint", first)
        self.assertEqual(allowed["pending"], [{"alias": "乙", "fingerprint": second, "at": "1999-04-05T04:05:06Z"}])
        fresh = next(row for row in allowed["paired"] if row["fingerprint"] == first)
        self.assertTrue(fresh["paired_at"])
        self.assertIsNone(next(row for row in allowed["paired"] if row["fingerprint"] == old)["paired_at"])
        run("allow", "--fingerprint", second)
        revoked = run("revoke", "--fingerprint", first)
        self.assertEqual([row["fingerprint"] for row in revoked["paired"]], [old, second])
        self.assertEqual(revoked["pending"], [])

    # Pushed updates: the board files update-push.json and waits for the App's update-push-result.json.

    def _order(self, private, request_id, token="", build=1076, purpose="update", **changes):
        payload = b"synthetic package"
        filename = request_id + ".zip"
        order = dict({"build": build, "sha256": hashlib.sha256(payload).hexdigest(), "file": filename}, **changes)
        message, fingerprint = signed(private, action="update", alias="临时名", request_id=request_id,
                                      purpose=purpose, text=json.dumps(order), token=token)
        if token and host_send.PUSH_REQUEST_ID.fullmatch(request_id):
            name = host_send.push_inbox_id(fingerprint)
            with host_send.push_inbox(self.root, name, create=True) as (directory, _):
                (directory / filename).write_bytes(payload)
        return message

    def _push(self, message, installed=None, wait=0.3):
        with patch.object(host_send, "installed_build", return_value=installed), \
                patch.object(host_send, "PUSH_WAIT", wait):
            return host_send.handle(self.root, message)

    @property
    def _request(self):
        return self.root / "update-push.json"

    def _answer(self, request_id, code="prompted", reason=None):
        (self.root / "update-push-result.json").write_text(json.dumps({
            "request_id": request_id, "code": code, "reason": reason, "at": "1999-01-02T07:30:00Z"}), encoding="utf-8")

    def test_push_nat_rejects_the_old_url_form(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        for order in ({"build": 1076, "url": "http://desk.local:8790/"}, {"stage": "upload"}):
            with self.subTest(order=order):
                legacy, _ = signed(private, action="update", purpose="update", alias="临时名",
                                   request_id="legacy", token=token, text=json.dumps(order))
                reply = self._push(legacy)
                self.assertEqual(reply["code"], "unsupported")
                self.assertNotIn("directory", reply)
        self.assertFalse(self._request.exists())

    def _upload_headers(self, private, token, request_id, contents, **changes):
        public = " ".join(host_send.public_from_private(str(private)).split()[:2])
        fields = dict(alias="临时名", fingerprint=host_send.fingerprint_of(public), public_key=public, token=token,
                      request_id=request_id, build=1076, sha256=hashlib.sha256(contents).hexdigest(),
                      size=len(contents), purpose="upload")
        payload = host_send.upload_payload(fields["alias"], fields["fingerprint"], request_id, fields["build"],
                                           fields["sha256"], fields["size"])
        fields["signature"] = host_send.sign(str(private), payload)
        fields.update(changes)
        return {host_send.UPLOAD_HEADER: base64.b64encode(json.dumps(fields).encode()).decode(),
                "Content-Length": str(fields["size"]), "Content-Type": "application/octet-stream"}

    def _open_upload(self, headers):
        if not getattr(self, "upload_server", None):
            import server

            class Handler(server.Handler):
                paths = {"root": self.root, "demo": False}

            board = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self.upload_server = board
            self.addCleanup(board.server_close)
            threading.Thread(target=board.serve_forever, daemon=True).start()
            self.addCleanup(board.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", self.upload_server.server_port, timeout=4)
        self.addCleanup(conn.close)
        conn.putrequest("POST", host_send.UPLOAD_ROUTE)
        for name, value in headers.items():
            conn.putheader(name, value)
        conn.endheaders()
        return conn

    def _upload(self, headers, contents=None):
        with contextlib.closing(self._open_upload(headers)) as conn:
            if contents is not None:
                conn.send(contents)
            return json.load(conn.getresponse())

    def _upload_part(self, fingerprint, request_id):
        return self.package_path(fingerprint, request_id).with_name(f".{request_id}.part")

    def _await_upload(self, condition):
        until = time.monotonic() + 3
        while not condition() and time.monotonic() < until:
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_upload_authenticates_before_reading_or_creating_inbox(self):
        private = keypair(self.root, "mac")
        authorize(self.keys, private)
        host_send.enable(self.root, CONFIRM)
        contents = b"package"

        def refuse(token, **changes):
            headers = self._upload_headers(private, token, "new-upload", contents, **changes)
            headers["Expect"] = "100-continue"
            self.assertEqual(self._upload(headers)["reason"], "upload_denied")
            self.assertFalse((self.root / "peer-inbox").exists())

        refuse("not-paired")
        self.assertEqual(host_send.load(self.root)["paired"], [])
        keys_file = self.keys / ".ssh" / "authorized_keys"
        keys_file.unlink()
        fingerprint, token = self._paired(private)
        refuse("")
        refuse("not-the-token")
        refuse(token, signature="bad signature")
        refuse(token, build=1077)  # A valid signature commits to the build, not just the digest.
        keys_file.unlink()
        refuse(token)
        authorize(self.keys, private)
        host_send.disable(self.root)
        refuse(token)
        self.assertFalse(self.package_path(fingerprint, "new-upload").exists())

    def test_upload_and_sweep_refuse_a_lock_outside_the_test_fleet(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        contents = b"test package"
        headers = self._upload_headers(private, token, "confined", contents)
        lock = self.root / "remote-send.json.lock"
        lock.unlink()
        (self.root / "peer-inbox").mkdir()
        with tempfile.TemporaryDirectory() as sibling:
            outside = Path(sibling) / "outside.lock"
            lock.symlink_to(outside)
            with patch.object(host_send.authorized_keys, "load") as load_keys:
                self.assertEqual(self._upload(headers)["reason"], "upload_denied")
                host_send.sweep_push_packages(self.root)
                self.assertFalse(outside.exists())
                load_keys.assert_not_called()
            self.assertEqual(list((self.root / "peer-inbox").iterdir()), [])
        lock.unlink()
        with patch.object(host_send.isolation_guard, "is_test_instance", return_value=False):
            self.assertEqual(self._upload(headers, contents), {"ok": True})

    def test_upload_checks_digest_and_length_then_renames_private_file(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        contents = b"package" * 12000  # Deliberately over the JSON reader's 64 KiB (非端口：字节数).
        headers = self._upload_headers(private, token, "ready", contents)
        package = self.package_path(fingerprint, "ready")
        self.assertEqual(self._upload(headers, b"x" * len(contents))["reason"], "bad_package")
        self.assertEqual(list(package.parent.iterdir()), [])
        self.assertEqual(self._upload(headers, contents), {"ok": True})
        self.assertEqual(list(package.parent.iterdir()), [package])
        self.assertEqual(package.read_bytes(), contents)
        self.assertEqual(package.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(package.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self._request.exists())

    def test_upload_requires_bounded_content_length_and_matches_the_signed_size(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        contents = b"small"
        for length, reason in ((None, "upload_denied"), (host_send.PUSH_MAX_BYTES + 1, "upload_denied"),
                               (len(contents) + 1, "bad_package")):
            with self.subTest(length=length):
                headers = self._upload_headers(private, token, "bounds", contents)
                if length is None:
                    headers.pop("Content-Length")
                else:
                    headers["Content-Length"] = str(length)
                self.assertEqual(self._upload(headers)["reason"], reason)
                self.assertFalse((self.root / "peer-inbox").exists())

    def test_upload_short_body_cleans_partial_on_eof_and_idle_timeout(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        contents = b"partial" * 4000
        headers = self._upload_headers(private, token, "short", contents)
        part = self._upload_part(fingerprint, "short")
        for eof, reason in ((True, "bad_package"), (False, "upload_timeout")):
            with self.subTest(eof=eof), patch.object(host_send, "UPLOAD_READ_TIMEOUT", 0.25):
                conn = self._open_upload(headers)
                conn.send(contents[:16384])  # 非端口：字节数
                if eof:
                    conn.sock.shutdown(socket.SHUT_WR)
                self.assertEqual(json.load(conn.getresponse())["reason"], reason)
                self.assertFalse(part.exists())
                self.assertFalse(self.package_path(fingerprint, "short").exists())

    def test_upload_total_deadline_is_independent_of_idle_timeout(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        contents = b"package"
        with patch.object(host_send, "UPLOAD_DURATION", 0.3), patch.object(host_send, "UPLOAD_READ_TIMEOUT", 3):
            self.assertEqual(self._upload(self._upload_headers(private, token, "deadline", contents),
                                          contents[:1])["reason"], "upload_timeout")
        self.assertFalse(self._upload_part(fingerprint, "deadline").exists())

    def test_reset_leaves_part_for_the_next_successful_upload_to_clean(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        contents = b"interrupted" * 3000
        part = self._upload_part(fingerprint, "interrupted")
        conn = self._open_upload(self._upload_headers(private, token, "interrupted", contents))
        conn.send(contents[:16384])  # 非端口：字节数
        self._await_upload(lambda: part.exists() and part.stat().st_size > 0)
        conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()
        self._await_upload(lambda: not host_send._upload_active(self.root, host_send.push_inbox_id(fingerprint)))
        self.assertTrue(part.exists())
        self.assertEqual(self._upload(self._upload_headers(private, token, "retry", contents), contents), {"ok": True})
        self.assertEqual(list(part.parent.iterdir()), [self.package_path(fingerprint, "retry")])

    def test_upload_allows_two_upstreams_but_only_one_request_each(self):
        contents = b"package"
        sessions = []
        for index in range(3):
            private = keypair(self.root, f"mac-{index}")
            fingerprint, token = self._paired(private)
            sessions.append((private, fingerprint, token))
        streams = []
        for index, (private, fingerprint, token) in enumerate(sessions[:2]):
            request_id = f"active-{index}"
            streams.append(self._open_upload(self._upload_headers(private, token, request_id, contents)))
            self._await_upload(self._upload_part(fingerprint, request_id).exists)
            self.assertEqual(self._upload(self._upload_headers(private, token, "same-key", contents))["reason"], "busy")
        private, fingerprint, token = sessions[2]
        self.assertEqual(self._upload(self._upload_headers(private, token, "third", contents))["reason"], "busy")
        self.assertFalse(self.package_path(fingerprint, "third").parent.exists())
        for stream in streams:
            stream.send(contents)
            self.assertEqual(json.load(stream.getresponse()), {"ok": True})

    def test_update_needs_pairing_the_owner_switch_and_a_live_token(self):
        private = keypair(self.root, "mac")
        refused = self._push(self._order(private, "u-new"))
        self.assertEqual((refused["code"], refused["reason"]), ("not_paired", "not_authorized"))
        self.assertNotIn("pending", host_send.load(self.root))
        authorize(self.keys, private)
        self.assertEqual(self._push(self._order(private, "u-off"))["code"], "off")
        host_send.enable(self.root, CONFIRM)
        self.assertEqual(self._push(self._order(private, "u-stale", token="wrong"))["code"], "stale")
        self.assertFalse(self._request.exists())
        self.assertFalse((self.root / "update-push-result.json").exists())

    def test_update_and_send_cannot_borrow_each_others_signature(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        as_send = self._order(private, "u-mixed", token=token)
        as_send["action"] = "send"
        self.assertEqual(self._push(as_send)["code"], "bad_request")
        unsigned = self._order(private, "u-send-purpose", token=token, purpose="send")
        self.assertEqual(self._push(unsigned)["code"], "bad_request")
        for build in (0, "1076", True, 2 ** 31):
            reply = self._push(self._order(private, "u-bad", token=token, build=build))
            self.assertEqual(reply["code"], "bad_request", build)
        extra, _ = signed(private, action="update", alias="临时名", request_id="u-extra", purpose="update", token=token,
                          text=json.dumps({"build": 1076, "file": "u-extra.zip", "sha256": "a" * 64, "extra": "x"}))
        self.assertEqual(self._push(extra)["code"], "bad_request")
        self.assertEqual(self._push(self._order(private, "../escape", token=token))["code"], "bad_request")
        self.assertFalse(self._request.exists())

    def package_path(self, fingerprint, request_id):
        return self.root / "peer-inbox" / host_send.push_inbox_id(fingerprint) / (request_id + ".zip")

    def test_update_makes_the_verified_package_private(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        order = self._order(private, "private-package", token=token)
        package = self.package_path(fingerprint, "private-package")
        package.chmod(0o644)

        self.assertEqual(self._push(order)["reason"], "no_answer")
        request = json.loads(self._request.read_text(encoding="utf-8"))
        self.assertEqual(Path(request["path"]), package.resolve())
        self.assertEqual(package.stat().st_mode & 0o777, 0o600)

    def test_update_discards_bad_packages_without_touching_outside_files(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        outside = self.root / "unrelated.zip"
        outside.write_bytes(b"outside")
        ident = "bad"
        package = self.package_path(fingerprint, ident)
        for problem in ("path", "absolute", "symlink", "hash", "missing", "too-big", "directory"):
            with self.subTest(problem=problem):
                changes = {"path": {"file": "../unrelated.zip"}, "absolute": {"file": str(outside)},
                           "hash": {"sha256": "0" * 64}}.get(problem, {})
                order = self._order(private, ident, token=token, **changes)
                if problem in ("missing", "symlink", "directory"):
                    package.unlink()
                    if problem == "symlink":
                        package.symlink_to(outside)
                    elif problem == "directory":
                        package.mkdir()
                with patch.object(host_send, "PUSH_MAX_BYTES", 3 if problem == "too-big" else 999):
                    reply = self._push(order)
                self.assertEqual((reply["code"], reply["reason"]), ("failed", "bad_package"))
                self.assertFalse(self._request.exists())
                if problem == "directory":
                    package.rmdir()
                self.assertFalse(os.path.lexists(package))
                self.assertEqual(outside.read_bytes(), b"outside")

        order = self._order(private, ident, token=token)
        package.unlink()
        package.parent.rmdir()
        package.parent.symlink_to(outside.parent)
        self.assertEqual(self._push(order)["reason"], "bad_package")
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_update_sweeps_partial_later_expired_and_terminal_packages(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        first = self._order(private, "keep", token=token)
        package = self.package_path(fingerprint, "keep")
        abandoned = package.with_name(".abandoned.part")
        abandoned.write_bytes(b"partial")
        def upload(request_id, contents=None):
            headers = self._upload_headers(private, token, request_id, b"new package")
            return self._upload(headers, contents)
        self.assertEqual(self._push(first)["reason"], "no_answer")
        self.assertFalse(abandoned.exists())
        self.assertEqual(upload("other")["reason"], "busy")
        self._answer("keep", "installing")
        host_send.sweep_push_packages(self.root)
        self.assertTrue(package.exists(), "the App still holds the request")
        self._request.unlink()
        host_send.sweep_push_packages(self.root)
        self.assertFalse(package.exists())

        for ident, next_upload in (("later", True), ("expired", False)):
            self.assertEqual(self._push(self._order(private, ident, token=token))["reason"], "no_answer")
            retained = self.package_path(fingerprint, ident)
            self._answer(ident, reason="later")
            self._request.unlink()
            host_send.sweep_push_packages(self.root)
            self.assertTrue(retained.exists())
            abandoned.touch()
            if next_upload:
                self.assertEqual(upload("following", b"new package"), {"ok": True})
                self.assertTrue(self.package_path(fingerprint, "following").exists())
            else:
                past = time.time() - host_send.PUSH_PACKAGE_TTL - 1
                for path in (retained, abandoned):
                    os.utime(path, (past, past))
                host_send.sweep_push_packages(self.root)
            self.assertFalse(retained.exists())
            self.assertFalse(abandoned.exists())

    def test_update_already_installed_answers_up_to_date_without_a_file(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        for installed in (1076, 1080):
            reply = self._push(self._order(private, f"u-{installed}", token=token), installed=installed)
            self.assertEqual((reply["ok"], reply["code"]), (True, "up_to_date"))
        self.assertFalse(self._request.exists())
        self.assertFalse((self.root / "update-push-result.json").exists())

    def test_update_writes_a_private_request_and_never_claims_prompted_without_the_app(self):
        private = keypair(self.root, "mac")
        fingerprint, token = self._paired(private)
        before = set(os.listdir(self.root))
        self._answer("someone-else")
        reply = self._push(self._order(private, "u-file", token=token), installed=1070)
        self.assertEqual((reply["ok"], reply["code"], reply["reason"]), (False, "failed", "no_answer"))
        self.assertEqual(self._request.stat().st_mode & 0o777, 0o600)
        request = json.loads(self._request.read_text(encoding="utf-8"))
        self.assertEqual(set(request), {"request_id", "alias", "fingerprint", "path", "sha256", "build", "requested_at"})
        self.assertEqual(request["request_id"], "u-file")
        self.assertEqual(request["alias"], "临时名", "a Mac shows the name signed with the newest request")
        self.assertEqual(request["fingerprint"], fingerprint)
        package = self.package_path(fingerprint, "u-file")
        self.assertEqual(Path(request["path"]), package.resolve())
        self.assertEqual(request["sha256"], hashlib.sha256(package.read_bytes()).hexdigest())
        self.assertIs(type(request["build"]), int)
        self.assertEqual(request["build"], 1076)
        self.assertRegex(request["requested_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        left = set(os.listdir(self.root)) - before - {"update-push.json", "update-push-result.json"}
        self.assertFalse([name for name in left if name.startswith(".update-push")], left)

    def test_update_reports_prompted_only_once_the_app_answers_that_request(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)

        def app():
            deadline = time.monotonic() + 5
            while not self._request.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self._answer(json.loads(self._request.read_text(encoding="utf-8"))["request_id"])

        shown = threading.Thread(target=app)
        shown.start()
        reply = self._push(self._order(private, "u-shown", token=token), wait=5)
        shown.join()
        self.assertEqual((reply["ok"], reply["code"], reply["reason"]), (True, "prompted", None))
        self.assertTrue(self._request.exists(), "only the App removes the request")

    def test_update_keeps_a_pending_request_and_a_retry_reuses_its_result(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        self._request.write_text(json.dumps({"request_id": "other"}), encoding="utf-8")
        busy = self._push(self._order(private, "u-late", token=token))
        self.assertEqual((busy["code"], busy["reason"]), ("failed", "busy"))
        self.assertEqual(json.loads(self._request.read_text(encoding="utf-8")), {"request_id": "other"})
        self._request.unlink()

        first = self._order(private, "u-retry", token=token)
        self.assertEqual(self._push(first)["reason"], "no_answer")
        filed = self._request.read_bytes()
        self.assertEqual(self._push(first)["reason"], "no_answer")
        self.assertEqual(self._request.read_bytes(), filed, "a retry never files the request again")
        self._answer("u-retry")
        self.assertEqual(self._push(first)["code"], "prompted")
        self._request.unlink()
        self._answer("u-retry", reason="later")
        again = self._push(first)
        self.assertEqual((again["code"], again["reason"]), ("prompted", "later"))
        self.assertFalse(self._request.exists(), "an answered request is not filed again")
        self._answer("u-retry", code="failed", reason="bad_signature")
        failed = self._push(first)
        self.assertEqual((failed["ok"], failed["code"], failed["reason"]), (False, "failed", "bad_signature"))
        self._answer("later-push")
        lost = self._push(first)
        self.assertEqual((lost["code"], lost["reason"]), ("failed", "unknown"))
        self.assertFalse(self._request.exists())

        stranger = keypair(self.root, "stranger")
        _, other_token = self._paired(stranger, alias="别人")
        borrowed = self._order(stranger, "u-retry", token=other_token)
        self.assertEqual(self._push(borrowed)["code"], "bad_request")
        self._b1_roster()
        said, _ = signed(private, action="send", alias="临时名", request_id="u-said", member="@secretary",
                         text="hi", token=token)
        done = host_send.handle(self.root, said, sender=lambda *args: ("DELIVERED", "DELIVERED"))
        self.assertEqual(done["result"], "DELIVERED")
        self.assertEqual(self._push(self._order(private, "u-said", token=token))["code"], "bad_request")

    def test_windows_wezterm_board_refuses_every_update_without_a_file(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        board = wezterm_host.bind(self.root)
        self.addCleanup(board.server_close)
        threading.Thread(target=board.serve_forever, daemon=True).start()
        self.addCleanup(board.shutdown)
        before = host_send.load(self.root)
        for value in (None, "1"):
            with patch.dict(os.environ, {}), patch.object(host_send, "PUSH_WAIT", 0.3):
                os.environ.pop("FLEET_HOST_SEND", None)
                if value is not None:
                    os.environ["FLEET_HOST_SEND"] = value
                for request_id, used in ((f"w-{value}-paired", token), (f"w-{value}-bare", "")):
                    status, reply = self._post(board.server_port, "/api/remote-send",
                                               self._order(private, request_id, token=used))
                    self.assertEqual((status, reply["code"], reply["text"]),
                                     (200, "unsupported", "对方是 Windows 收话机，不能推更新"), (value, request_id))
        self.assertFalse(self._request.exists())
        self.assertFalse((self.root / "update-push-result.json").exists())
        self.assertEqual(host_send.load(self.root)["seen"], before["seen"], "a refused update is not remembered")

    def test_a_board_running_on_windows_refuses_updates_and_a_mac_board_takes_them(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        refused = host_send.handle(self.root, self._order(private, "w-server", token=token), app=False)
        self.assertEqual((refused["code"], refused["text"]), ("unsupported", "对方是 Windows 收话机，不能推更新"))
        self.assertFalse(self._request.exists())
        # server.py also runs on a Windows host (host.go without WezTerm); there it has no App either.
        self.assertTrue(host_send.BoardTransport.app_host(None))
        with patch.object(host_send.os, "name", "nt"):
            on_windows = host_send.BoardTransport.app_host(None)
        self.assertFalse(on_windows)
        self.assertEqual(self._push(self._order(private, "w-mac", token=token))["reason"], "no_answer")
        self.assertTrue(self._request.exists(), "the Mac board still files the request")

    def test_a_retry_that_meets_the_app_tidying_up_still_finds_its_answer(self):
        private = keypair(self.root, "mac")
        _, token = self._paired(private)
        order = self._order(private, "race", token=token)
        self.assertEqual(self._push(order)["reason"], "no_answer")
        real = host_send._push_file
        tidied = []

        def app_finishes_after_the_first_look(root, name):
            value = real(root, name)
            if name == "update-push-result.json" and not tidied:
                # The App's order: answer first, then remove the request it answered.
                tidied.append(True)
                self._answer("race", code="up_to_date")
                self._request.unlink()
            return value

        with patch.object(host_send, "_push_file", app_finishes_after_the_first_look):
            reply = self._push(order)
        self.assertTrue(tidied)
        self.assertEqual((reply["ok"], reply["code"]), (True, "up_to_date"))

    def test_installed_build_reads_only_a_positive_integer_from_the_app_bundle(self):
        scripts = self.root / "Starfix.app" / "Contents" / "Resources" / "scripts"
        scripts.mkdir(parents=True)
        plist = scripts.parent.parent / "Info.plist"
        with patch.dict(os.environ, {"FLEET_SCRIPTS_DIR": str(scripts)}):
            self.assertIsNone(host_send.installed_build(), "no Info.plist")
            for raw, expected in (("1221", 1221), (" 1076 ", 1076), ("1221.3", None), ("0", None),
                                  ("-5", None), ("abc", None), ("\u0661\u0662", None), (str(2 ** 31), None)):
                plist.write_bytes(plistlib.dumps({"CFBundleVersion": raw}))
                self.assertEqual(host_send.installed_build(), expected, raw)
            plist.write_bytes(plistlib.dumps({"CFBundleVersion": 1221}))
            self.assertIsNone(host_send.installed_build(), "not a string")
            plist.write_bytes(b"<plist>broken")
            self.assertIsNone(host_send.installed_build())
        outside = self.root / "repo" / "scripts"
        outside.mkdir(parents=True)
        (self.root / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": "1221"}))
        with patch.dict(os.environ, {"FLEET_SCRIPTS_DIR": str(outside)}):
            self.assertIsNone(host_send.installed_build(), "scripts outside an App bundle")


class ForwardRequest(socketserver.StreamRequestHandler):
    def handle(self):
        with socket.create_connection(("127.0.0.1", self.server.board_port), timeout=5) as upstream:
            destinations = {self.request: upstream, upstream: self.request}
            while True:
                readable, _, _ = select.select(list(destinations), [], [], 5)
                if not readable:
                    return
                for source in readable:
                    destination = destinations[source]
                    try:
                        block = source.recv(65536)
                        if block:
                            destination.sendall(block)
                        elif source is upstream:
                            return
                        else:
                            destinations.pop(source)
                            destination.shutdown(socket.SHUT_WR)
                    except ConnectionError:
                        return


class ForwardTests(unittest.TestCase):
    def test_mac_client_reaches_the_windows_host_through_the_local_forward(self):
        host = Path(tempfile.mkdtemp(prefix="fleet-host-"))
        client = Path(tempfile.mkdtemp(prefix="fleet-fwd-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, host, True)
        self.addCleanup(shutil.rmtree, client, True)
        (host / "fleet-table.json").write_text(json.dumps({
            "crew": {"name": "舰员", "backend": "tmux"},
        }), encoding="utf-8")
        private = keypair(client, "mac")
        env = {"HOME": str(host), "FLEET_HOME": str(host), "PATH": os.environ["PATH"],
               "FLEET_HOST_SEND": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.Popen([sys.executable, str(HERE / "server.py"), "--port", "0"],
                                env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stop_process, proc)
        prefix, port = proc.stdout.readline().split()
        self.assertEqual(prefix, "PORT")
        sock = client / "board"
        forward = socketserver.UnixStreamServer(str(sock), ForwardRequest)
        forward.board_port = int(port)
        self.addCleanup(forward.server_close)
        self.addCleanup(forward.shutdown)
        threading.Thread(target=forward.serve_forever, daemon=True).start()
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "w") as commands:
            print(json.dumps({"announce": {"alias": "书房的 Mac"}}), file=commands)
        events = []
        with os.fdopen(read_fd) as stream:
            remote_board.observe(sock, int(port), stream, lambda **fields: events.append(fields), key=private)
        status = next(item["send_status"] for item in events if "send_status" in item)
        self.assertEqual(status["code"], "not_paired")
        self.assertEqual(status["text"], host_send.NOT_PAIRED)
        self.assertNotIn("token", status)


class WezTermTests(unittest.TestCase):
    def test_dialog_refuses_and_idle_confirms(self):
        calls = []

        def run(args, text=None):
            calls.append((args, text))
            if args[0] != "get-text":
                return ""
            if len(calls) == 1:
                return "\n".join([
                    "────────────────────────", " Bash command", " Do you want to proceed?",
                    " ❯ 1. Yes", " Esc to cancel",
                ])
            return ""

        self.assertEqual(wezterm_backend.deliver("7", "不要发", run=run), "TARGET_INTERACTIVE")
        self.assertTrue(all(item[0][0] == "get-text" for item in calls))

        screens = iter([
            "\n".join(["────────────────────────", "❯", "────────────────────────", "  ⏸ manual mode on"]),
            "\n".join(["────────────────────────", "❯ 你好", "────────────────────────", "  ⏸ manual mode on"]),
            "\n".join(["────────────────────────", "❯", "────────────────────────", "  ⏸ manual mode on"]),
        ])

        def idle(args, text=None):
            if args[0] == "get-text":
                return next(screens)
            return ""

        self.assertEqual(wezterm_backend.deliver("7", "你好", run=idle), "DELIVERED")


class TmuxTargetTests(unittest.TestCase):
    def test_deliver_terminal_normalizes_agy_vendor_case(self):
        captured = []

        def fake_run(cmd, **kwargs):
            captured.append((cmd, kwargs["env"].get("FLEET_TARGET_VENDOR")))
            return subprocess.CompletedProcess(cmd, 0, stdout="QUEUED cli=agy\n", stderr="")

        with tempfile.TemporaryDirectory() as root, patch.object(host_send.subprocess, "run", side_effect=fake_run), \
                patch.dict(os.environ, {"TMUX_TMPDIR": root}):
            for spelling in ("agy", "Agy", "AGY"):
                word, _ = host_send.deliver_terminal(
                    root, {"key": "pilot", "backend": "tmux", "session": "agy-s"}, "hello", "remote:mac", spelling)
                self.assertEqual(word, "QUEUED")
        self.assertEqual(len(captured), 3)
        for cmd, target_vendor in captured:
            self.assertIn("--queue-ok", cmd)
            self.assertEqual(target_vendor, "agy")

    def test_disposable_targets(self):
        tmux = "/opt/homebrew/bin/tmux"
        if not os.access(tmux, os.X_OK):
            self.skipTest("没有本机 tmux")
        root = Path(tempfile.mkdtemp(prefix="fleet-host-"))
        self.addCleanup(shutil.rmtree, root, True)
        socket = root / "sock"
        env = child_env(root, FLEET_TMUX_SOCKET=str(socket), FLEET_TMUX=tmux, FLEET_SEND_WAIT="3")
        queue = root / "queue.py"
        dialog = root / "dialog.py"
        queue.write_text(QUEUE_AGENT, encoding="utf-8")
        dialog.write_text(DIALOG_AGENT, encoding="utf-8")
        demo = SCRIPTS / "tmux/demo-agent.py"
        (root / "fleet-table.json").write_text(json.dumps({
            "idle": {"name": "闲着", "backend": "tmux", "cmd": f"python3 \"{demo}\""},
            "queue": {"name": "干活", "backend": "tmux", "vendor": "Claude", "cmd": f"python3 \"{queue}\""},
            "dialog": {"name": "权限", "backend": "tmux", "vendor": "Claude", "cmd": f"python3 \"{dialog}\""},
        }), encoding="utf-8")
        launcher = SCRIPTS / "tmux/fleet-tmux.sh"
        environ = patch.dict(os.environ, child_env(root, FLEET_HOST_SEND="1"))
        environ.start()
        self.addCleanup(environ.stop)
        for name in ("DISPATCH_LOG", "FLEET_TARGET_VENDOR", "FLEET_DISPATCH_SOURCE"):
            previous = os.environ.pop(name, None)
            if previous is not None:
                self.addCleanup(os.environ.__setitem__, name, previous)
        subprocess.run(["bash", str(launcher), "up"], env=env, check=True, stdout=subprocess.DEVNULL)
        self.addCleanup(subprocess.run, ["bash", str(launcher), "stop", "--all"],
                        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.environ["FLEET_TMUX"] = tmux
        os.environ["FLEET_TMUX_SOCKET"] = str(socket)
        os.environ["FLEET_SEND_WAIT"] = "3"
        self.addCleanup(os.environ.pop, "FLEET_TMUX", None)
        self.addCleanup(os.environ.pop, "FLEET_TMUX_SOCKET", None)
        self.addCleanup(os.environ.pop, "FLEET_SEND_WAIT", None)
        private = keypair(root, "mac")
        ask, fingerprint = signed(private, action="announce", alias="书房的 Mac", request_id="announce")
        self.assertEqual(host_send.handle(root, ask)["code"], "not_paired")
        host_send.allow(root, fingerprint)
        host_send.enable(root, CONFIRM)
        token = host_send.handle(root, ask)["token"]

        def once(member, text, request):
            body, _ = signed(private, action="send", alias="书房的 Mac", request_id=request,
                             member=member, text=text, token=token)
            return host_send.handle(root, body)

        self.assertEqual(once("idle", "闲着送到 KW1", "idle")["result"], "DELIVERED")
        self.assertEqual(once("queue", "干活中排队 KW2", "queue")["result"], "QUEUED")
        self.assertEqual(once("dialog", "不要发出去 KW3", "dialog")["result"], "TARGET_INTERACTIVE")
        self.assertEqual(once("idle", "闲着送到 KW1", "idle")["code"], "duplicate")
        log = (root / "dispatch.log").read_text(encoding="utf-8")
        self.assertIn("remote:书房的 Mac", log)
        self.assertIn("\tdialog\tremote:书房的 Mac\ttarget-DIALOG", log)


QUEUE_AGENT = r'''#!/usr/bin/env python3
import codecs, os, sys, tty, termios
PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"
RULE = "─" * 24

def draw(body, queued=False):
    lines = ["Queued · ctrl+enter to send now"] if queued else []
    lines += [RULE, "❯" if body == "" else "❯ " + body, RULE, "  ⏸ manual mode on · esc to interrupt"]
    if queued:
        lines.append("Queued · ctrl+enter to send now")
    sys.stdout.write("\x1b[2J\x1b[H" + "\r\n".join(lines) + "\r\n")
    sys.stdout.flush()

def read_escape(fd):
    seq = bytearray(b"\x1b")
    nxt = os.read(fd, 1)
    if not nxt:
        return bytes(seq)
    seq.extend(nxt)
    if nxt == b"[":
        while True:
            b = os.read(fd, 1)
            if not b:
                break
            seq.extend(b)
            if 0x40 <= b[0] <= 0x7E:
                break
    return bytes(seq)

fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
decoder = codecs.getincrementaldecoder("utf-8")("replace")
try:
    sys.stdout.write("\x1b[?2004h")
    sys.stdout.flush()
    draw("")
    in_paste = False
    buf = []
    while True:
        b = os.read(fd, 1)
        if not b:
            break
        if b == b"\x1b":
            seq = read_escape(fd)
            if seq == PASTE_START:
                in_paste = True
                buf = []
                decoder.reset()
            elif seq == PASTE_END:
                in_paste = False
                tail = decoder.decode(b"", final=True)
                if tail:
                    buf.append(tail)
                draw("".join(buf))
            continue
        if in_paste:
            ch = decoder.decode(b, final=False)
            if ch:
                buf.append(ch)
            continue
        if b in (b"\r", b"\n"):
            draw("", queued=True)
        elif b == b"\x03":
            break
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
'''

DIALOG_AGENT = r'''#!/usr/bin/env python3
import time
print("\n".join([
    "────────────────────────",
    " Bash command",
    " Do you want to proceed?",
    " ❯ 1. Yes",
    "   2. No",
    "",
    " Esc to cancel · Tab to amend",
]), flush=True)
time.sleep(30)
'''


if __name__ == "__main__":
    unittest.main()
