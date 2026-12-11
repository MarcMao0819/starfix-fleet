"""Hand-run only: two private boards and an HTTP upload through a forwarding-only SSH key."""
import contextlib
from datetime import datetime, timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from unittest.mock import patch
import zipfile
from zoneinfo import ZoneInfo

from test_peer_chat_live import LOCK, PYTHON, SCRIPTS, BOARD, fleet_env, start_board, write_self
import peer_live_access
import peer_report_live


def until_path(path, exists, seconds):
    deadline = time.monotonic() + seconds
    while path.exists() != exists and time.monotonic() < deadline:
        time.sleep(0.1)
    if path.exists() != exists:
        raise AssertionError("request or inbox state did not change")


def stop_cli(process):
    if process.poll() is None:
        peer_report_live.stop(process)
    elif process.stdout:
        process.stdout.close()


def authorized_keys_evidence(path, phase, note):
    note(f"AUTHORIZED_KEYS {phase}")
    for command in (("wc", "-l"), ("shasum", "-a", "256"), ("stat", "-f", "%Sp %OLp"),
                    ("grep", "-Ec", "peer-chat-live|peer-pair")):
        result = subprocess.run([*command, str(path)], capture_output=True, text=True, timeout=5)
        if result.returncode != 0 and not (command[0] == "grep" and result.returncode == 1):
            raise RuntimeError(f"authorized_keys evidence: {command[0]} returned {result.returncode}")
        note(f"{' '.join(command)} => {result.stdout.strip()}")


def run(work, cleanup, note):
    import sys
    sys.path.insert(0, str(BOARD))
    import authorized_keys
    import host_send
    from fleet_roster import atomic_write

    spec = importlib.util.spec_from_file_location("remote_board_live", SCRIPTS / "remote-board.py")
    remote_board = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(remote_board)

    sender, receiver = work / "send", work / "recv"
    for home in (sender, receiver):
        home.mkdir(mode=0o700)
        (home / "fleet-table.json").write_text("{}")
        write_self(home, "合成发方" if home == sender else "合成收方")
    private, known = work / "id", work / "known"
    known.touch(mode=0o600)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(private), "-N", "", "-C",
                    "peer-pair-push-nat-" + os.urandom(6).hex()], check=True, capture_output=True)
    env = dict(fleet_env(sender), FLEET_TEST_ISOLATED="1", FLEET_SSH_KNOWN_HOSTS=str(known))
    receiver_env = dict(fleet_env(receiver), FLEET_TEST_ISOLATED="1")
    for instance in (env, receiver_env):
        assert Path(instance["FLEET_HOME"]).parent == work
        assert all(Path(instance[name]).parent == Path(instance["FLEET_HOME"])
                   for name in ("FLEET_TABLE", "FLEET_TMUX_SOCKET"))
        note(" ".join(f"{name}={instance[name]}" for name in ("FLEET_HOME", "FLEET_TABLE", "FLEET_TMUX_SOCKET")))
    local, local_port = start_board(env)
    cleanup.callback(peer_report_live.stop, local)
    remote, port = start_board(receiver_env)
    cleanup.callback(peer_report_live.stop, remote)
    assert local_port != port
    card = {"id": "nat-live", "address": "127.0.0.1", "key_path": str(private), "port": port}
    atomic_write(sender / "peers.json", json.dumps([card]).encode())
    release = sender / "release"
    release.mkdir(mode=0o700)
    package = release / "synthetic.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("test-payload", b"PUSH-NAT test payload\n" * 100000)
    payload = package.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    (release / "latest.json").write_text(json.dumps({"build": 1573, "zip": "synthetic.zip", "zip_sha256": digest}))
    auth = Path(authorized_keys.path())
    public = private.with_suffix(".pub").read_text().strip()
    host_send.enable(receiver, host_send.CONFIRM)
    command = [PYTHON, str(SCRIPTS / "fleet-peer.py"), "push-update", card["id"]]
    pending = receiver / "update-push.json"

    authorized_keys_evidence(auth, "BEFORE", note)
    try:
        with peer_live_access.test_forward(auth, work / "authorized_keys.backup", public, port,
                                           command="/usr/bin/true"), contextlib.ExitStack() as processes:
            proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            processes.callback(stop_cli, proc)
            until_path(pending, True, 30)
            request = json.loads(pending.read_bytes())
            path = Path(request["path"])
            assert request["build"] == 1573 and request["sha256"] == digest and "url" not in request
            assert path.name == request["request_id"] + ".zip" and path.parent.parent == receiver / "peer-inbox"
            assert path.read_bytes() == payload and not list(path.parent.glob("*.part"))
            assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
            note(f"HTTP UPLOAD BYTES AND SIGNED ORDER MATCH ({len(payload)} bytes, modes 0600/0700)")
            result = {"request_id": request["request_id"], "code": "installing", "reason": None}
            atomic_write(receiver / "update-push-result.json", json.dumps(result).encode())
            assert path.exists()
            pending.unlink()
            out, _ = proc.communicate(timeout=20)
            note(f"push-update exit={proc.returncode}\n{out.rstrip()}")
            assert proc.returncode == 0 and out.split()[0] == "installing"
            until_path(path, False, 35)
            note("APP TERMINAL RESULT AND BOARD CLEANUP")

            with patch.dict(os.environ, {"FLEET_HOME": str(sender)}):
                options = remote_board.ssh_options(card)
            denied = subprocess.run(["/usr/bin/sftp", "-q", "-b", "-", *options], env=env,
                                    input="pwd\n", capture_output=True, text=True, timeout=15)
            note(f"sftp exit={denied.returncode}\n{(denied.stdout + denied.stderr).rstrip()}")
            assert denied.returncode != 0
            assert not pending.exists() and not list(path.parent.glob("*.zip"))
    finally:
        authorized_keys_evidence(auth, "AFTER", note)
    return 0


def main():
    notes = []

    def note(word):
        notes.append(word)
        print(word, flush=True)

    try:
        LOCK.mkdir()
    except FileExistsError:
        note("LOCK_BUSY")
        return 2
    owner = LOCK / "owner"
    try:
        start = datetime.now(ZoneInfo("Asia/Singapore"))
        runner = os.environ.get("PEER_TEST_OWNER", "test-runner")
        owner.write_text(f"peer-push-test {runner} {os.getpid()} Asia/Singapore "
                         f"{start:%H:%M:%S}–{start + timedelta(minutes=10):%H:%M:%S}\n")
        with contextlib.ExitStack() as cleanup:
            work = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="pn-live-", dir="/tmp"))).resolve()
            return run(work, cleanup, note)
    finally:
        owner.unlink(missing_ok=True)
        LOCK.rmdir()
        note("LOCK RELEASED")
        record = os.environ.get("PEER_LIVE_RECORD")
        if record:
            Path(record).write_text("\n".join(notes) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
