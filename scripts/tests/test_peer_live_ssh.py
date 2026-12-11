"""One localhost SSH pass: two private fleets, one synthetic secretary, one neighbor.

Prints status words only. Keys and authorized_keys contents stay out of the output.
The real iTerm check opens a tab in the owner's iTerm, so it runs only with PEER_LIVE_ITERM=1;
by default no tab is opened and a secretary registered on iTerm must be refused as TEST_ISOLATION_BLOCKED
(prints ITERM BLOCKED). Automated suites never set the switch.
"""
import contextlib
import json
import os
from pathlib import Path
import shlex
import site
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import socket
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
BOARD = SCRIPTS / "fleet-board"
PYTHON = sys.executable
TMUX = "/opt/homebrew/bin/tmux" if os.access("/opt/homebrew/bin/tmux", os.X_OK) else "tmux"
sys.path.insert(0, str(SCRIPTS / "tests" / "fixtures"))
import peer_live_access
import peer_report_live

MARKER = "PEER-MESSAGE-TEST"
ITERM_LIVE = os.environ.get("PEER_LIVE_ITERM") == "1"
LOCK = Path("/tmp/starfix-fe-demo.lock")
RECORD = Path(os.environ.get("PEER_LIVE_RECORD") or f"/tmp/peer-live-{os.getpid()}.log")


def fleet_env(home):
    keep = ("PATH", "TMPDIR", "LANG", "LC_ALL", "USER", "LOGNAME", "ITERM2_COOKIE", "ITERM2_KEY")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env.update(HOME=str(home), FLEET_HOME=str(home), FLEET_TABLE=str(home / "fleet-table.json"),
               PYTHONPATH=site.getusersitepackages(), FLEET_TMUX=TMUX, SHELL="/bin/bash",
               FLEET_PREFERENCES_SUITE=f"peer-ssh-suite-{os.getpid()}", FLEET_SCRIPTS_DIR=str(SCRIPTS),
               FLEET_TMUX_SOCKET=str(home / "tmux.sock"), PYTHONDONTWRITEBYTECODE="1", FLEET_TEST_ISOLATED="1")
    return env


def say(home, known, text):
    env = dict(fleet_env(home), FLEET_SSH_KNOWN_HOSTS=str(known))
    proc = subprocess.run([PYTHON, str(SCRIPTS / "fleet-peer.py"), "say", "同事机", "-"],
                          input=text, text=True, capture_output=True, env=env, timeout=60)
    line = (proc.stdout or "").strip().splitlines()
    return (line[-1] if line else "INVALID 没有输出"), proc.returncode


ITERM_HELPER = r"""
import asyncio
import json
from pathlib import Path
import sys

import iterm2


async def run(connection):
    action = sys.argv[1]
    app = await iterm2.async_get_app(connection)
    if action == "open":
        profile = iterm2.profile.LocalWriteOnlyProfile()
        profile.set_use_custom_command(iterm2.profile.Profile.USE_CUSTOM_COMMAND_ENABLED)
        profile.set_command(sys.argv[2])
        result = await iterm2.rpc.async_create_tab(connection, profile_customizations=profile.values)
        created = result.create_tab_response
        if created.status != iterm2.api_pb2.CreateTabResponse.Status.Value("OK"):
            print("FAIL")
            return
        Path(sys.argv[3]).write_text(json.dumps([created.window_id, created.session_id]))
        print(created.window_id)
        print(created.session_id)
        for _ in range(50):
            app = await iterm2.async_get_app(connection)
            session = app.get_session_by_id(created.session_id)
            if session is not None:
                contents = await session.async_get_screen_contents()
                text = "\n".join(contents.line(i).string for i in range(contents.number_of_lines))
                if "❯" in text:
                    print("READY")
                    return
            await asyncio.sleep(0.1)
        print("NOPROMPT")
    elif action == "read":
        session = app.get_session_by_id(sys.argv[2])
        if session is None:
            return
        contents = await session.async_get_screen_contents()
        sys.stdout.write("\n".join(contents.line(i).string.rstrip() for i in range(contents.number_of_lines)))
    elif action == "close":
        window = app.get_window_by_id(sys.argv[2])
        if window is None:
            print("GONE")
            return
        sessions = [s for tab in window.tabs for s in tab.sessions]
        target = next((s for s in sessions if s.session_id == sys.argv[3]), None)
        if target is not None:
            await target.async_close(force=True)
        for _ in range(30):
            await app.async_refresh()
            if app.get_session_by_id(sys.argv[3]) is None:
                print("CLOSED")
                return
            await asyncio.sleep(0.1)
        raise RuntimeError("private session still present")


iterm2.run_until_complete(run)
"""


def iterm_call(args, timeout=20):
    return subprocess.run([PYTHON, "-c", ITERM_HELPER, *args], capture_output=True, text=True, timeout=timeout)


def capture(socket_path, session):
    # -J joins wrapped lines: the 【外舰·…】 header line is wider than the pane.
    proc = subprocess.run([TMUX, "-S", str(socket_path), "capture-pane", "-J", "-p", "-S", "-1000",
                           "-t", f"={session}:"], capture_output=True, text=True)
    return proc.stdout, proc.returncode


def write_self(home, alias):
    """本机对外称呼: the name this home signs with, so no real computer name is read."""
    (home / "peers").mkdir(mode=0o700, exist_ok=True)
    (home / "peers" / "self.json").write_text(json.dumps({"alias": alias}, ensure_ascii=False), encoding="utf-8")
    os.chmod(home / "peers" / "self.json", 0o600)


def wait_head_due(home, card):
    """A head held by OFF waits 60 seconds; say flushes again only once it is due."""
    try:
        rows = json.loads((home / "peers" / "queue" / f"{card}.json").read_text(encoding="utf-8"))["rows"]
    except FileNotFoundError:
        return
    due = rows[0].get("next_at") if rows else None
    if due:
        moment = datetime.strptime(due, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        time.sleep(max(0.0, (moment - datetime.now(timezone.utc)).total_seconds()) + 1)


def other_port_reachable(private, known, work):
    """True when this key can forward to a port it was not granted."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(2)
    remote_port = listener.getsockname()[1]
    local_sock = work / "wrong.sock"
    proc = subprocess.Popen(
        ["/usr/bin/ssh", "-F", "/dev/null", "-N", "-T", "-o", "BatchMode=yes",
         "-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey",
         "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(known),
         "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=5",
         "-i", str(private), "-L", f"{local_sock}:127.0.0.1:{remote_port}", "--", "127.0.0.1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = None
    try:
        for _ in range(30):
            if local_sock.exists() or proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is not None or not local_sock.exists():
            raise RuntimeError("forward probe failed to start")
        client = socket.socket(socket.AF_UNIX)
        client.settimeout(2)
        client.connect(str(local_sock))
        client.sendall(b"x")
        accepted, _ = listener.accept()
        accepted.close()
        return True
    except OSError:
        return False
    finally:
        if client is not None:
            client.close()
        listener.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


def main():
    lines = []

    def note(word):
        lines.append(word)
        print(word, flush=True)

    try:
        LOCK.mkdir()
    except FileExistsError:
        note("LOCK_BUSY")
        return 2
    owner = LOCK / "owner"
    with contextlib.ExitStack() as cleanup:
        cleanup.callback(LOCK.rmdir)
        cleanup.callback(owner.unlink, missing_ok=True)
        now = datetime.now(ZoneInfo("Asia/Singapore"))
        runner = os.environ.get("PEER_TEST_OWNER", "test-runner")
        owner.write_text(f"peer-ssh-test {runner} {os.getpid()} Asia/Singapore "
                         f"{now:%H:%M:%S}–{now+timedelta(minutes=15):%H:%M:%S}\n")
        work = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="peer-live-", dir="/tmp")))
        try:
            result = run_fixture(work, cleanup, note)
        finally:
            RECORD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    note("LOCK RELEASED")
    RECORD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def run_fixture(work, cleanup, note):
    sender = work / "sender"
    receiver = work / "receiver"
    sender.mkdir(mode=0o700)
    receiver.mkdir(mode=0o700)
    auth = Path.home() / ".ssh" / "authorized_keys"
    marker = "peer-ssh-" + uuid.uuid4().hex[:12]
    private = work / "id_ed25519"
    known = work / "known_hosts"
    private_tab = work / "private-tab.json"
    fixture = contextlib.ExitStack()
    try:
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(private), "-N", "", "-C", marker],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["ssh-keyscan", "-T", "3", "-t", "ed25519,rsa", "127.0.0.1"],
                       check=False, stdout=known.open("w"), stderr=subprocess.DEVNULL)
        if known.stat().st_size == 0:
            note("NO_HOST_KEY")
            return 2
        demo = SCRIPTS / "tmux" / "demo-agent.py"
        roster = {
            "sec": {"name": "合成书记", "role": "secretary", "backend": "tmux",
                    "cmd": shlex.join([PYTHON, str(demo)])},
            "neighbor": {"name": "邻居", "role": "crew", "backend": "tmux",
                         "cmd": shlex.join([PYTHON, str(demo)])},
        }
        (receiver / "fleet-table.json").write_text(json.dumps(roster), encoding="utf-8")
        (sender / "fleet-table.json").write_text("{}", encoding="utf-8")
        write_self(sender, "测试发方")
        write_self(receiver, "同事机")
        sock = work / "tmux.sock"
        if ITERM_LIVE:
            # The synthetic HOME can reach the already-approved iTerm API socket only.
            api_socket = Path("Library/Application Support/iTerm2/private/socket")
            local_socket = receiver / api_socket
            local_socket.parent.mkdir(parents=True)
            local_socket.symlink_to(Path.home() / api_socket)
        tmux_env = dict(fleet_env(receiver), FLEET_TMUX_SOCKET=str(sock), FLEET_TMUX=TMUX,
                        FLEET_SEND_WAIT="8")
        subprocess.run(["bash", str(SCRIPTS / "tmux" / "fleet-tmux.sh"), "up"],
                       env=tmux_env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cleanup.callback(subprocess.run, ["bash", str(SCRIPTS / "tmux" / "fleet-tmux.sh"), "stop", "--all"],
                         env=tmux_env, capture_output=True)
        board = subprocess.Popen([PYTHON, str(BOARD / "server.py"), "--port", "0"],
                                 env=tmux_env, stdout=subprocess.PIPE, text=True)
        cleanup.callback(peer_report_live.stop, board)
        port_line = board.stdout.readline().strip()
        if not port_line.startswith("PORT "):
            note("BOARD_FAIL")
            return 2
        port = int(port_line.split()[1])
        if not (1 <= port <= 65535):
            note("BOARD_FAIL")
            return 2
        probe = socket.create_connection(("127.0.0.1", port), timeout=2)
        local = probe.getsockname()
        peer = probe.getpeername()
        probe.close()
        if local[0] != "127.0.0.1" or peer[0] != "127.0.0.1":
            note("BOARD_NOT_LOOPBACK")
            return 2
        public = (private.with_suffix(".pub")).read_text(encoding="utf-8").strip()
        sender_env = fixture.enter_context(peer_report_live.local_fleet(sender, fleet_env(sender), known, port))
        note("TWO ISOLATED BOARDS")
        fixture.enter_context(peer_live_access.test_forward(auth, work / "authorized_keys.backup", public, port))
        try:
            interactive = subprocess.run(
                ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes",
                 "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                 "-o", "UserKnownHostsFile=" + str(known), "-i", str(private),
                 "127.0.0.1", "true"],
                capture_output=True, text=True, timeout=8)
        except subprocess.TimeoutExpired:
            note("KEY_COULD_RUN_A_COMMAND")
            return 2
        if interactive.returncode != 1:
            note("KEY_COULD_RUN_A_COMMAND")
            return 2
        note("KEY_NOT_INTERACTIVE")
        if other_port_reachable(private, known, work):
            note("FORWARD_OTHER_ALLOWED")
            return 2
        note("FORWARD_OTHER_DENIED")
        peers = [{
            "id": "peer-1", "alias": "同事机", "address": "127.0.0.1", "port": port,
            "key_path": str(private), "peer_secretary": {"key": "sec", "name": "合成书记"},
            "registered_at": "1999-01-02T00:00:00Z",
        }]
        (sender / "peers.json").write_text(json.dumps(peers), encoding="utf-8")
        os.chmod(sender / "peers.json", 0o600)
        # A key in authorized_keys is paired automatically;
        # while remote-send is off a sentence waits in the sender's queue and goes once it is turned on.
        peer_report_live.check_list(sender_env, "off")
        note("LIST BEFORE ENABLE")
        first, first_exit = say(sender, known, f"关着的时候先排队 {MARKER}")
        note("OFF " + first.split()[0])
        sys.path.insert(0, str(BOARD))
        import host_send
        import peer_chat
        import peer_pairing
        view = host_send.public_view(host_send.load(receiver))
        if view["enabled"] or "pending" in view:
            note("PAIR_STATE_UNEXPECTED")
            return 2
        host_send.enable(receiver, host_send.CONFIRM)
        peer_report_live.check_list(sender_env, "paired")
        note("LIST PAIRED")
        wait_head_due(sender, "peer-1")
        third, _ = say(sender, known, f"合成书记收到 {MARKER}")
        note("SAY " + third.split()[0])
        time.sleep(0.4)
        sec_pane, _ = capture(sock, "sec")
        neighbor, _ = capture(sock, "neighbor")
        fingerprint = host_send.fingerprint_of(host_send.public_from_private(str(private)))
        ack = "收到：" + peer_chat.header("测试发方", False, peer_pairing.peer_id(fingerprint), SCRIPTS)
        queued_first = sec_pane.find(ack + "\n关着的时候先排队 " + MARKER)
        assert sec_pane.count(ack + "\n关着的时候先排队 " + MARKER) == 1
        assert sec_pane.count(ack + "\n合成书记收到 " + MARKER) == 1
        assert 0 <= queued_first < sec_pane.find(ack + "\n合成书记收到 " + MARKER), "the queued sentence goes first"
        note("PANE " + ("IN_ORDER_ONCE" if sec_pane.count(ack) == 2 else "MISS"))
        note("NEIGHBOR " + ("CLEAN" if MARKER not in neighbor else "TOUCHED"))
        sender_log = (sender / "peers" / "log.jsonl").read_text(encoding="utf-8")
        receiver_log = (receiver / "peers" / "log.jsonl").read_text(encoding="utf-8")
        sender_ids = [json.loads(row)["request_id"] for row in sender_log.splitlines() if row.strip()]
        receiver_ids = {json.loads(row)["request_id"] for row in receiver_log.splitlines() if row.strip()}
        shared = [item for item in sender_ids if item in receiver_ids]
        secret = private.read_text(encoding="utf-8")
        leaked = "BEGIN OPENSSH PRIVATE KEY" in sender_log or "BEGIN OPENSSH PRIVATE KEY" in receiver_log
        leaked = leaked or secret.splitlines()[1] in sender_log or secret.splitlines()[1] in receiver_log
        note("LOG " + ("SHARED" if shared and not leaked else "BAD"))
        if not ITERM_LIVE:
            # A test instance never types into a real iTerm session: the receiver refuses a secretary
            # registered on iTerm, the sentence fails instead of waiting to be resent, and no pane changes.
            # No tab is opened; the session id is made up for this run.
            roster["itermsec"] = {"name": "合成书记", "role": "secretary", "backend": "iterm",
                                  "iterm": str(uuid.uuid4()).upper()}
            (receiver / "fleet-table.json").write_text(json.dumps(roster), encoding="utf-8")
            peers[0]["peer_secretary"] = {"key": "itermsec", "name": "合成书记"}
            (sender / "peers.json").write_text(json.dumps(peers), encoding="utf-8")
            refused, _ = say(sender, known, f"iTerm 不该打进去 {MARKER}")
            dispatch = receiver / "dispatch.log"
            rows = dispatch.read_text(encoding="utf-8").splitlines() if dispatch.exists() else []
            blocked = [row for row in rows if row.split("\t")[1:2] == ["itermsec"]
                       and row.endswith("\t" + host_send.isolation_guard.BLOCKED)]
            claims = [entry for entry in (host_send.load(receiver).get("seen") or {}).values()
                      if entry.get("result") == "UNCONFIRMED"]
            del roster["itermsec"]
            (receiver / "fleet-table.json").write_text(json.dumps(roster), encoding="utf-8")
            peers[0]["peer_secretary"] = {"key": "sec", "name": "合成书记"}
            (sender / "peers.json").write_text(json.dumps(peers), encoding="utf-8")
            held, _ = capture(sock, "sec")
            note("ITERM " + ("BLOCKED" if len(blocked) == 1 and not claims else "NOT_BLOCKED"))
            assert refused.split()[0] == "INVALID" and len(blocked) == 1 and not claims
            assert held.count(ack) == 2 and "iTerm 不该打进去" not in held
        else:
            demo = str(SCRIPTS / "tmux" / "demo-agent.py")
            try:
                opened = iterm_call(["open", shlex.join([PYTHON, demo]), str(private_tab)])
            except subprocess.TimeoutExpired:
                opened = None
            opened_lines = [] if opened is None else [line for line in opened.stdout.splitlines() if line.strip()]
            if opened is None or opened.returncode != 0 or len(opened_lines) < 3 or opened_lines[2] != "READY":
                err = "" if opened is None else (opened.stderr or "")
                if opened is None:
                    kind = "TIMEOUT"
                elif "ModuleNotFoundError" in err or "ImportError" in err:
                    kind = "NO_MODULE"
                elif "CreateWindow" in err:
                    kind = "CREATE"
                elif "not running" in err.lower() or "Connection refused" in err:
                    kind = "APP_DOWN"
                elif opened_lines and opened_lines[-1] in ("FAIL", "NOPROMPT", "READY"):
                    kind = opened_lines[-1]
                else:
                    kind = "RC" + str(opened.returncode)
                note("ITERM_OPEN_FAIL " + kind)
            else:
                roster["itermsec"] = {"name": "合成书记", "role": "secretary", "backend": "iterm",
                                      "iterm": opened_lines[1]}
                (receiver / "fleet-table.json").write_text(json.dumps(roster), encoding="utf-8")
                peers[0]["peer_secretary"] = {"key": "itermsec", "name": "合成书记"}
                (sender / "peers.json").write_text(json.dumps(peers), encoding="utf-8")
                fifth, _ = say(sender, known, f"iTerm 合成书记收到 {MARKER}")
                note("ITERM_SAY " + fifth.split()[0])
                try:
                    screen = iterm_call(["read", opened_lines[1]])
                    body = screen.stdout if screen.returncode == 0 else ""
                except subprocess.TimeoutExpired:
                    body = ""
                # iTerm wraps the long header line, so only its start and the body line are matched.
                assert body.count("iTerm 合成书记收到 " + MARKER) == 1 and "收到：【外舰·测试发方】" in body
                note("ITERM ONCE")
                held, _ = capture(sock, "sec")
                note("TMUX_HELD " + ("UNCHANGED" if held.count(ack) == 2 else "CHANGED"))
            assert opened and opened.returncode == 0 and opened_lines[-1] == "READY", "private iTerm did not open"
        def second_line(public):
            return peer_live_access.test_forward(auth, work / "authorized_keys.second.backup", public, port)

        peer_report_live.check_reports(sender, receiver, known, tmux_env, sender_env, note, second_line)
        host_send.revoke(receiver, fingerprint)
        fourth, fourth_exit = say(sender, known, f"撤销之后不送 {MARKER}")
        note("REVOKE " + fourth.split()[0])
        still, _ = capture(sock, "sec")
        note("PANE_STILL " + ("UNCHANGED" if still.count(ack) == 2 else "CHANGED"))
        assert third.startswith("DELIVERED ") and (not ITERM_LIVE or fifth.startswith("DELIVERED "))
        assert still.count(ack) == 2 and MARKER not in neighbor
        assert shared and not leaked and (fourth.split()[0], fourth_exit) == ("REVOKED", 1)
        assert (first.split()[0], first_exit) == ("OFF", 3)
        return 0
    finally:
        try:
            if private_tab.exists():
                window, session = json.loads(private_tab.read_text())
                closed = iterm_call(["close", window, session], timeout=15)
                if closed.returncode or closed.stdout.strip() not in ("CLOSED", "GONE"):
                    raise RuntimeError("private iTerm cleanup failed")
                note("ITERM CLOSED")
        finally:
            fixture.close()
        if private.exists() and auth.exists() and marker.encode() in auth.read_bytes():
            raise RuntimeError("test authorization line remains")
        note("AUTH GONE")


if __name__ == "__main__":
    raise SystemExit(main())
