"""Seven peer conversation checks on two private fleets over localhost SSH. Prints status words only.

Run by hand, holding the demonstration lock: python3 scripts/tests/test_peer_chat_live.py
① a key in authorized_keys is paired by its first sentence, no approval
② three sentences said while the colleague board is down arrive 1, 2, 3, once each, on the next round
③ the colleague's say reaches this side's record and this side's secretary under 【外舰·…】
④ --from owner shows 【外舰·…·负责人】 on the colleague's secretary
⑤ a fresh key on the colleague's own loopback is refused as not_authorized and nothing is typed
⑥ revoke answers REVOKED; unblock lets the next sentence through
⑦ the host pin survives localhost → 127.0.0.1 and both directions still deliver
"""
import contextlib
from datetime import datetime, timedelta
import http.client
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "fixtures"))
import peer_live_access  # noqa: E402
import peer_report_live  # noqa: E402
from test_peer_live_ssh import (BOARD, LOCK, PYTHON, SCRIPTS, TMUX, fleet_env, wait_head_due,  # noqa: E402
                                write_self)

MARKER = "PEER-DELIVERY-TEST"
CARD = "peer-1"
HERE_NAME = "本机测试"
THERE_NAME = "同事测试"
RECORD = Path(os.environ.get("PEER_LIVE_RECORD") or f"/tmp/peer-chat-live-{os.getpid()}.log")


def say(home, known, who, text, *options):
    env = dict(fleet_env(home), FLEET_SSH_KNOWN_HOSTS=str(known))
    proc = subprocess.run([PYTHON, str(SCRIPTS / "fleet-peer.py"), "say", who, "-", *options],
                          input=text, text=True, capture_output=True, env=env, timeout=70)
    lines = (proc.stdout or "").strip().splitlines()
    return (lines[-1] if lines else "INVALID"), proc.returncode


def pane(socket_path, session):
    proc = subprocess.run([TMUX, "-S", str(socket_path), "capture-pane", "-J", "-p", "-S", "-1000",
                           "-t", f"={session}:"], capture_output=True, text=True)
    return proc.stdout


def start_board(env, port=None):
    board = subprocess.Popen([PYTHON, str(BOARD / "server.py"), "--port", str(port or 0)],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    label, _, value = board.stdout.readline().strip().partition(" ")
    if label != "PORT" or not value.isdigit():
        peer_report_live.stop(board)
        raise RuntimeError("board did not start")
    return board, int(value)


def in_order_once(text, header, bodies):
    spots = [text.find(header + "\n" + body) for body in bodies]
    return all(text.count(header + "\n" + body) == 1 for body in bodies) and spots == sorted(spots) and spots[0] >= 0


def loopback_post(port, body):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", "/api/remote-send", json.dumps(body), {"Content-Type": "application/json"})
        return json.loads(conn.getresponse().read())
    finally:
        conn.close()


def run(work, cleanup, note):
    sys.path.insert(0, str(BOARD))  # Only when run by hand; discovery imports this module and must stay clean.
    import authorized_keys
    import host_send
    import peer_chat
    import peer_pairing
    here, there = work / "here", work / "there"
    for home in (here, there):
        home.mkdir(mode=0o700)
    # The file sshd and the receiver both read (passwd home), not $HOME: this runs under env -i with a private HOME.
    auth = Path(authorized_keys.path())
    private, known = work / "id_ed25519", work / "known_hosts"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(private), "-N", "", "-C",
                    "peer-chat-live-" + os.urandom(6).hex()], check=True, capture_output=True)
    with known.open("w") as stream:
        subprocess.run(["ssh-keyscan", "-T", "3", "-t", "ed25519,rsa", "127.0.0.1"], stdout=stream,
                       stderr=subprocess.DEVNULL, check=False)
    if known.stat().st_size == 0:
        note("NO_HOST_KEY")
        return 2
    demo = shlex.join([PYTHON, str(SCRIPTS / "tmux" / "demo-agent.py")])
    (there / "fleet-table.json").write_text(json.dumps({
        "sec": {"name": "合成书记", "role": "secretary", "backend": "tmux", "cmd": demo},
        "neighbor": {"name": "邻居", "role": "crew", "backend": "tmux", "cmd": demo}}), encoding="utf-8")
    write_self(here, HERE_NAME)
    write_self(there, THERE_NAME)
    sock = work / "tmux.sock"
    there_env = dict(fleet_env(there), FLEET_TMUX_SOCKET=str(sock), FLEET_SEND_WAIT="8")
    launch = ["bash", str(SCRIPTS / "tmux" / "fleet-tmux.sh")]
    subprocess.run([*launch, "up"], env=there_env, check=True, capture_output=True)
    cleanup.callback(subprocess.run, [*launch, "stop", "--all"], env=there_env, capture_output=True)
    boards = {}
    boards["there"], port = start_board(there_env)
    cleanup.callback(lambda: peer_report_live.stop(boards["there"]))
    here_env = cleanup.enter_context(peer_report_live.local_fleet(here, fleet_env(here), known, port))
    public = private.with_suffix(".pub").read_text(encoding="utf-8").strip()
    cleanup.enter_context(peer_live_access.test_forward(auth, work / "authorized_keys.backup", public, port,
                                                        loopback_v6=True))
    card = {"id": CARD, "alias": "同事机", "address": "localhost", "port": port, "key_path": str(private),
            "peer_secretary": {"key": "sec", "name": "合成书记"}}
    (here / "peers.json").write_text(json.dumps([card], ensure_ascii=False), encoding="utf-8")
    os.chmod(here / "peers.json", 0o600)
    fingerprint = host_send.fingerprint_of(host_send.public_from_private(str(private)))
    up = peer_pairing.peer_id(fingerprint)
    to_there = "收到：" + peer_chat.header(HERE_NAME, False, up, SCRIPTS)
    to_there_owner = "收到：" + peer_chat.header(HERE_NAME, True, up, SCRIPTS)
    # A pulled report is headed with this side's card name; the colleague's own name never crosses.
    to_here = "收到：" + peer_chat.header(card["alias"], False, CARD, SCRIPTS)
    results = {}

    # ① No approval: the key is in authorized_keys and remote-send is on.
    host_send.enable(there, host_send.CONFIRM)
    line, code = say(here, known, CARD, f"第一句 {MARKER}")
    view = host_send.public_view(host_send.load(there))
    results[1] = line.startswith("DELIVERED ") and code == 0 and "pending" not in view
    time.sleep(0.4)
    results[1] = results[1] and pane(sock, "sec").count(to_there + "\n第一句 " + MARKER) == 1
    note("① " + ("DELIVERED_NO_APPROVAL" if results[1] else "FAIL " + line.split()[0]))

    # ② The colleague board is down: three sentences queue, the next round brings them in order.
    peer_report_live.stop(boards["there"])
    offline = [say(here, known, CARD, f"离线第{n}句 {MARKER}") for n in ("一", "二", "三")]
    boards["there"], again = start_board(there_env, port)
    wait_head_due(here, CARD)
    peer_report_live.one_reader(here_env, card, 0)
    time.sleep(0.4)
    bodies = [f"离线第{n}句 {MARKER}" for n in ("一", "二", "三")]
    results[2] = (again == port and all(line.startswith("QUEUED_OFFLINE ") and code == 0 for line, code in offline)
                  and in_order_once(pane(sock, "sec"), to_there, bodies))
    note("② " + ("QUEUED_THEN_IN_ORDER_ONCE" if results[2] else "FAIL " + " ".join(l.split()[0] for l, _ in offline)))

    # ③ The colleague speaks first: this side's record and this side's secretary both have it.
    line, code = say(there, known, HERE_NAME, f"同事先开口 {MARKER}")
    peer_report_live.one_reader(here_env, card, 0)
    time.sleep(0.4)
    record = [m for m in peer_chat.read(here, CARD)["messages"] if m["kind"] == "msg" and m["dir"] == "in"]
    here_pane = pane(Path(here_env["FLEET_TMUX_SOCKET"]), "sender-sec")
    results[3] = (code == 0 and any(m["text"] == f"同事先开口 {MARKER}" for m in record)
                  and here_pane.count(to_here + "\n同事先开口 " + MARKER) == 1)
    note("③ " + ("RECORD_AND_SECRETARY" if results[3] else "FAIL " + line.split()[0]))

    # ④ The owner's own sentence is marked on the colleague's side.
    line, code = say(here, known, CARD, f"负责人亲发 {MARKER}", "--from", "owner")
    time.sleep(0.4)
    results[4] = line.startswith("DELIVERED ") and pane(sock, "sec").count(to_there_owner + "\n负责人亲发 " + MARKER) == 1
    note("④ " + ("OWNER_MARK" if results[4] else "FAIL " + line.split()[0]))

    # ⑤ A process on the colleague's machine with a key of its own goes straight to the loopback.
    forged = work / "forged"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(forged), "-N", "", "-C", "forged"],
                   check=True, capture_output=True)
    before = pane(sock, "sec")
    replies = []
    for action, rid in (("announce", "announce"), ("send", "a" * 32)):
        forged_public = host_send.public_from_private(str(forged))
        forged_fp = host_send.fingerprint_of(forged_public)
        text = f"伪造 {MARKER}" if action == "send" else ""
        member = "@secretary" if action == "send" else ""
        payload = host_send.canonical("伪造", forged_fp, rid, member, text, "send")
        replies.append(loopback_post(port, {"action": action, "alias": "伪造", "public_key": forged_public,
                                            "signature": host_send.sign(str(forged), payload), "request_id": rid,
                                            "member": member, "text": text, "token": "", "purpose": "send"}))
    time.sleep(0.4)
    results[5] = (all((r.get("code"), r.get("reason")) == ("not_paired", "not_authorized") for r in replies)
                  and pane(sock, "sec") == before and "伪造" not in pane(sock, "sec"))
    note("⑤ " + ("FORGED_REFUSED" if results[5] else "FAIL"))

    # ⑥ Revoked is refused even with the key still authorized; unblocked goes through again.
    host_send.revoke(there, fingerprint)
    refused, refused_code = say(here, known, CARD, f"撤销后 {MARKER}")
    host_send.unblock(there, fingerprint)
    back, back_code = say(here, known, CARD, f"解除后 {MARKER}")
    time.sleep(0.4)
    sec = pane(sock, "sec")
    results[6] = ((refused.split()[0], refused_code) == ("REVOKED", 1) and back.startswith("DELIVERED ")
                  and back_code == 0 and f"撤销后 {MARKER}" not in sec
                  and sec.count(to_there + "\n解除后 " + MARKER) == 1)  # The demo pane shows each sentence twice.
    note("⑥ " + ("REVOKED_THEN_UNBLOCKED" if results[6] else "FAIL " + refused.split()[0] + " " + back.split()[0]))

    # ⑦ The first handshake pinned localhost. Change only the SSH address on the same running sshd.
    pins = here / "peers" / "known_hosts"
    before = pins.read_bytes()
    checked = peer_report_live.cli(here_env, "check-address", CARD, "127.0.0.1", "22")
    check_only = json.loads((here / "peers.json").read_bytes()) == [card] and pins.read_bytes() == before
    card["address"] = "127.0.0.1"
    (here / "peers.json").write_text(json.dumps([card], ensure_ascii=False), encoding="utf-8")
    peer_report_live.one_reader(here_env, card, 0)
    forward = f"换地址去程 {MARKER}"
    backward = f"换地址回程 {MARKER}"
    sent, sent_code = say(here, known, CARD, forward)
    report, report_code = say(there, known, HERE_NAME, backward)
    peer_report_live.one_reader(here_env, card, 0)
    time.sleep(0.4)
    results[7] = (checked.startswith("OK ") and check_only and sent_code == report_code == 0
                  and sent.startswith("DELIVERED ") and report.startswith(("QUEUED_OFFLINE ", "DELIVERED "))
                  and pane(sock, "sec").count(to_there + "\n" + forward) == 1
                  and pane(Path(here_env["FLEET_TMUX_SOCKET"]), "sender-sec").count(to_here + "\n" + backward) == 1
                  and pins.read_bytes() == before)
    note("⑦ " + ("ADDRESS_CHANGED_WITH_SAME_HOST_PIN_AND_ROUND_TRIP" if results[7] else "FAIL"))
    note("NEIGHBOR " + ("CLEAN" if MARKER not in pane(sock, "neighbor") else "TOUCHED"))
    return 0 if all(results.values()) and MARKER not in pane(sock, "neighbor") else 1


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
        owner.write_text(f"peer-chat-test {runner} {os.getpid()} Asia/Singapore "
                         f"{now:%H:%M:%S}–{now + timedelta(minutes=15):%H:%M:%S}\n")
        work = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="peer-chat-live-", dir="/tmp")))
        try:
            result = run(work, cleanup, note)
        finally:
            RECORD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    note("LOCK RELEASED")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
