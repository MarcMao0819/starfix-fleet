"""Return-channel checks inside the owner of the live SSH fixture's demonstration lock."""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[2]


def cli(env, *args, body=None):
    result = subprocess.run([sys.executable, str(SCRIPTS / "fleet-peer.py"), *args],
                            env=env, input=body, text=True, capture_output=True, timeout=50)
    if result.returncode:
        raise AssertionError("live CLI failed: " + args[0])
    return result.stdout


def check_list(env, pairing):
    row, = json.loads(cli(env, "list"))
    assert row["online"] and row["pairing"] == pairing and row["secretary"] == "合成书记"


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    finally:
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()


def one_reader(env, peer, expected):
    reader = subprocess.Popen([sys.executable, str(SCRIPTS / "remote-board.py"),
                               peer["address"], peer["key_path"], str(peer["port"]),
                               "--ssh-port", str(peer.get("ssh_port", 22))],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, env=env)
    try:
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            if not select.select([reader.stdout], [], [], 2)[0]:
                continue
            line = reader.stdout.readline()
            if not line:
                raise AssertionError("reader exited")
            snapshot = json.loads(line)
            if snapshot.get("error"):
                raise AssertionError("reader error: " + str(snapshot.get("code") or snapshot["error"]))
            status = snapshot.get("peer_outbox")
            if status and status["pending"] == expected and not status["last_error"] and status["last_ok_at"]:
                return
            if status and status["last_error"]:
                raise AssertionError("reader status: " + status["last_error"])
        raise AssertionError("reader timeout")
    finally:
        stop(reader)


def assert_one(env, message):
    import peer_chat
    result = subprocess.run([env["FLEET_TMUX"], "-S", env["FLEET_TMUX_SOCKET"], "capture-pane", "-J",
                             "-p", "-S", "-1000", "-t", "=sender-sec:"], env=env, text=True,
                            capture_output=True, check=True)
    # The colleague signs as 同事机 (its self.json); the reply command names card peer-1.
    header = peer_chat.header("同事机", False, "peer-1", SCRIPTS)
    assert result.stdout.count("收到：" + header + "\n" + message) == 1


@contextlib.contextmanager
def local_fleet(sender, env, known, remote_port):
    demo = SCRIPTS / "tmux" / "demo-agent.py"
    roster = {"sender-sec": {"backend": "tmux", "role": "secretary", "name": "本机书记",
                             "cmd": f'{sys.executable} "{demo}"'}}
    table = sender / "fleet-table.json"
    table.write_text(json.dumps(roster))
    env = dict(env, FLEET_REMOTE_PEER_ID="peer-1", FLEET_SSH_KNOWN_HOSTS=str(known))
    launch = ["bash", str(SCRIPTS / "tmux" / "fleet-tmux.sh")]
    with contextlib.ExitStack() as stack:
        subprocess.run([*launch, "up"], env=env, check=True, capture_output=True)
        stack.callback(subprocess.run, [*launch, "stop", "--all"], env=env, capture_output=True)
        board = subprocess.Popen([sys.executable, str(SCRIPTS / "fleet-board/server.py"), "--port", "0"],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        stack.callback(stop, board)
        label, value = board.stdout.readline().split()
        assert label == "PORT" and int(value) != remote_port
        yield env


def check_reports(sender, receiver, known, receiver_env, env, note, authorize):
    """authorize(public) adds one more temporary authorized_keys line for the second upstream's key."""
    spec = importlib.util.spec_from_file_location("peer_cli", SCRIPTS / "fleet-peer.py")
    peer_program = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(peer_program)
    import host_send as host
    import peer_outbox as box
    peer, = json.loads((sender / "peers.json").read_bytes())
    second_key = sender / "second-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(second_key), "-N", "", "-C", "test-up"],
                   check=True, capture_output=True)
    with patch.dict(os.environ, env):
        first = "本轮汇报甲"
        second = "离线期间汇报乙"
        # DELIVERED when the upstream pulled within 15 seconds and acked within 12.
        assert cli(receiver_env, "report", "-", body=first).startswith(("QUEUED_OFFLINE ", "DELIVERED "))
        one_reader(env, peer, 0)
        assert_one(env, first)
        note("REPORT ACK ONCE")
        assert cli(receiver_env, "report", "-", body=second).startswith("QUEUED_OFFLINE ")
        first_fp = peer_program.signing_fingerprint(peer["key_path"])
        path = box.box_path(receiver, first_fp)
        row, = box.rows_of(path)
        assert row["text"] == second
        note("DISCONNECTED BACKLOG")
        remote = peer_program.remote
        alias = "second-up"
        tokens = {}
        fp = peer_program.signing_fingerprint(second_key)
        second_public = Path(str(second_key) + ".pub").read_text(encoding="utf-8").strip()
        with peer_program.ssh_tunnel(peer) as (sock, port), contextlib.ExitStack() as access:
            def operate(route, seq, ident=None):
                return remote.outbox_request(sock, port, second_key, alias, tokens[alias], route, seq, ident)
            request = {"announce": {"alias": alias}}
            refused = remote.submit(sock, port, second_key, request, tokens)
            assert (refused["code"], refused.get("reason")) == ("not_paired", "not_authorized")
            access.enter_context(authorize(second_public))  # The authorized key pairs automatically
            assert remote.submit(sock, port, second_key, request, tokens)["code"] == "paired"
            assert cli(receiver_env, "report", "--to", alias, "-", body="第二上游专属").startswith("QUEUED_OFFLINE ")
            page = operate(box.READ, 0)
            other, = page["rows"]
            assert other["text"] == "第二上游专属"
            assert operate(box.ACK, row["seq"], row["request_id"])["pending"] == 1
            assert box.rows_of(path) == [row]
            host.revoke(receiver, fp)
            assert operate(box.READ, 0)["code"] == "not_paired"
            assert operate(box.ACK, other["seq"], other["request_id"])["code"] == "not_paired"
            note("FINGERPRINT ISOLATION AND REVOKED READ ACK")
        one_reader(env, peer, 0)
        assert_one(env, first)
        assert_one(env, second)
        assert box.rows_of(path) == []
        one_reader(env, peer, 0)
        assert_one(env, first)
        assert_one(env, second)
        note("RECONNECTED ACK RESTART ONCE")
