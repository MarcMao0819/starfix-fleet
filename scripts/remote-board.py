"""Read a remote Fleet board over a private local OpenSSH forward."""
import argparse
import base64
import binascii
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from urllib.parse import urlencode
_LIB_PARENT = str(Path(__file__).resolve().parent)
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.kill_audit import signal_child, summarize_command
from fleet_roster import atomic_write


class Forward(http.client.HTTPConnection):
    def __init__(self, path, port):
        super().__init__("127.0.0.1", port, timeout=5)
        self.socket_path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


def within(until, cap):
    """cap seconds, or what is left before a shared time.monotonic() deadline when that comes sooner."""
    if until is None:
        return cap
    left = until - time.monotonic()
    if left <= 0:
        raise TimeoutError("整次限时已到")
    return min(cap, left)


def _wait(sock, until, cap):
    """Before each wait on the board: at most cap seconds, and never past the shared deadline."""
    if until is not None:
        sock.settimeout(within(until, cap))


def _body(result, sock, limit, until, cap):
    """Read at most limit bytes; with a deadline, every read waits only for what is left of it."""
    if until is None:
        return result.read(limit)
    data = b""
    while len(data) < limit:
        _wait(sock, until, cap)
        chunk = result.read1(limit - len(data))
        if not chunk:
            break
        data += chunk
    return data


def fetch(path, port, route, timeout=5, until=None):
    conn = Forward(path, port)
    conn.timeout = within(until, timeout)
    try:
        conn.request("GET", route)
        sock = conn.sock  # Kept: a response that closes the connection takes it off conn.
        _wait(sock, until, timeout)
        result = conn.getresponse()
        if result.status != 200:
            raise ValueError("看板返回 HTTP %s" % result.status)
        limit = 16 << 20
        data = _body(result, sock, limit + 1, until, timeout)
        if len(data) > limit:
            raise ValueError("看板回复过大")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError("看板回复格式不对")
        return value
    finally:
        conn.close()


def emit(**fields):
    print(json.dumps(fields, ensure_ascii=True), flush=True)


def host_api():
    directory = str(Path(__file__).resolve().parent / "fleet-board")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import host_send
    return host_send


def exchange(path, port, method, route, body=None, headers=None, timeout=5, until=None):
    conn = Forward(path, port)
    conn.timeout = within(until, timeout)  # Read when the connection opens.
    try:
        conn.request(method, route, body=body, headers=headers or {})
        sock = conn.sock  # Kept: a response that closes the connection takes it off conn.
        _wait(sock, until, timeout)
        result = conn.getresponse()
        if result.status in (404, 405):
            return {"code": "unsupported"}
        data = _body(result, sock, 65537, until, timeout)
        if len(data) > 65536:
            raise ValueError("看板回复过大")
        value = json.loads(data.decode())
        if not isinstance(value, dict):
            raise ValueError("看板回复格式不对")
        if result.status != 200:
            reply = {"code": value.get("code") or "invalid"}
            if isinstance(value.get("reason"), str):
                reply["reason"] = value["reason"]  # not_authorized / revoked
            return reply
        return value
    finally:
        conn.close()


# A send stays open while the receiver types into its secretary: up to FLEET_SEND_WAIT (8 s) per terminal
# delivery, and the first sentence after an automatic pairing waits behind the B3 notice to the same secretary.
# The first poll can still have a message in flight. say's deadline still bounds it.
SEND_HTTP_WAIT = 20


def post(path, port, route, payload, timeout=5, until=None):
    return exchange(path, port, "POST", route, json.dumps(payload, ensure_ascii=False).encode(),
                    {"Content-Type": "application/json"}, timeout, until)


def signed_fields(key, alias, request_id, member, text, purpose, token, public=None, until=None):
    api = host_api()
    public = public or api.public_from_private(str(key), timeout=within(until, 10))
    fingerprint = api.fingerprint_of(public, timeout=within(until, 10))
    payload = api.canonical(alias, fingerprint, request_id, member, text, purpose)
    return dict(alias=alias, public_key=public, signature=api.sign(str(key), payload, timeout=within(until, 10)),
                request_id=request_id, member=member, text=text, purpose=purpose, token=token)


def submit(path, port, key, message, tokens, *, transport=None, public=None, until=None):
    action = next((name for name in ("send", "update") if name in message), "announce")
    fields = message.get(action) if isinstance(message.get(action), dict) else {}
    alias = fields.get("alias") or ""
    # An update signs its own purpose, so the receiver never takes it for a sentence. The owner mark
    # is signed the same way; only a sender that saw peer-chat-1 asks for it.
    purpose = "update" if action == "update" else "read" if fields.get("readonly") else \
        "send-owner" if action == "send" and fields.get("owner") is True else "send"
    body = signed_fields(key, alias, fields.get("request_id") or ("announce" if action == "announce" else ""),
                         fields.get("member") or "", fields.get("text") or "", purpose,
                         fields.get("token") or tokens.get(alias, ""), public, until)
    body["action"] = action
    wait = SEND_HTTP_WAIT if action == "send" else 5
    if transport is None:
        def transport(path, port, route, payload):
            return post(path, port, route, payload, wait, until)
    reply = transport(path, port, "/api/remote-send", body)
    if isinstance(reply.get("token"), str) and reply["token"]:
        tokens[alias] = reply["token"]
    reply.pop("token", None)
    return reply


def member_view(row):
    item = {
        "key": row["key"],
        "name": row.get("name") or row["key"],
        "live": row.get("live"),
        "role": row.get("role") if isinstance(row.get("role"), str) else "",
    }
    if row.get("terminal_note"):
        item["terminal_note"] = row["terminal_note"]
    return item


def board_version(board):
    value = board.get("version") if isinstance(board, dict) else None
    return value if type(value) is int else None


def board_release(board):
    build = board_version(board)
    result = {"version": build}
    if build is not None and "app_version" in board:
        version = host_api().public_version(board["app_version"])
        if version:
            result["app_version"] = version
    return result


def load_peers(home):
    path = Path(home) / "peers.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError, UnicodeError) as error:
        raise ValueError("同事清单读不了") from error
    if not isinstance(data, list):
        raise ValueError("同事清单格式不对")
    return [row for row in data if isinstance(row, dict)]


def connection_peer(home, host, key, port, ssh_port=22, peer_id=None):
    if not home or not host or not key or not valid_port(ssh_port):
        return None
    profile = peer_id or os.environ.get("FLEET_REMOTE_PEER_ID")
    matches = [row for row in load_peers(home)
               if (row.get("address"), row.get("key_path"), row.get("port"), row.get("ssh_port", 22)) ==
               (host, str(key), port, ssh_port) and valid_port(row.get("ssh_port", 22))
               and (not profile or row.get("id") == profile)]
    return matches[0] if len(matches) == 1 else None


def registered_peer(home, host, key, port, ssh_port=22, peer_id=None):
    if os.environ.get("FLEET_BOARD_DEMO") == "1":
        return None
    peer = connection_peer(home, host, key, port, ssh_port, peer_id)
    return peer if peer and valid_id(peer.get("id")) and secretary_member(peer) else None


def outbox_request(path, port, key, alias, token, route, seq, ident=None, public=None, hint=None):
    import peer_outbox as box
    body = signed_fields(key, alias, ident or uuid.uuid4().hex, "", str(seq), route, token, public)
    if route == box.READ:
        if hint is not None:
            body["peer"] = hint  # Unsigned, display only; a 1407 colleague ignores the key.
        proof = base64.b64encode(json.dumps(body).encode()).decode()
        return exchange(path, port, "GET", route + "?" + urlencode({"since": seq}),
                        headers={"X-Peer-Proof": proof})
    return post(path, port, route, dict(body, seq=seq))


def poll_reports(home, path, port, key, host, tokens, status, stopped=None, ssh_port=22, peer_id=None):
    def lookup():
        try:
            return registered_peer(home, host, key, port, ssh_port, peer_id)
        except ValueError:
            return None  # An unreadable peers.json cannot show a colleague secretary.

    peer = lookup()
    if not peer or host_api().marked_demo(home):
        return None
    import peer_inbox
    alias = host_api().self_alias(home)
    public = host_api().public_from_private(str(key))
    fp = host_api().fingerprint_of(public)
    if not tokens.get(alias):
        reply = submit(path, port, key, {"announce": {"alias": alias}}, tokens, public=public)
        if not tokens.get(alias):
            return dict(status, last_error=peer_inbox.error_code(reply))
    hint = local_hint(home)

    def request(route, seq, ident):
        reply = outbox_request(path, port, key, alias, tokens[alias], route, seq, ident, public, hint)
        if reply.get("code") in ("off", "not_paired"):
            tokens.pop(alias, None)
        return reply

    return peer_inbox.poll(home, peer, fp, request, status,
                           registered=lambda: not (stopped and stopped.is_set()) and lookup() == peer)


def local_hint(home):
    """Return this side's secretary name and build, unsigned, so the colleague can show who pulls."""
    api = host_api()
    picked = api.resolve_secretary(api._own_roster(home), api.SECRETARY_MARK)
    name = (picked[1].get("name") or picked[0]) if picked else None
    return {"secretary": name[:40] if isinstance(name, str) else None, "build": api.installed_build()}


FEATURE = "peer-chat-1"
ROUND_BUDGET = 20  # Seconds one board round may spend flushing a card's queue.
ROUND_SECONDS = 5  # Between rounds of the report worker: flush, then pull.
SEND_ERRORS = (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError, subprocess.SubprocessError)


def legacy_board(identity):
    """A colleague board without peer-chat-1 is 1407: plain send purpose, no owner mark."""
    features = identity.get("features") if isinstance(identity, dict) else None
    return not (isinstance(features, list) and FEATURE in features)


def secretary_member(peer):
    """The member a queued sentence names: the card's registered secretary, or None without one."""
    secretary = peer.get("peer_secretary") if isinstance(peer, dict) else None
    key = secretary.get("key") if isinstance(secretary, dict) else None
    if isinstance(key, str) and key.strip():
        return host_api().SECRETARY_MARK + ":" + key.strip()
    return None


def queue_sender(home, path, port, peer, tokens, legacy, public=None, until=None, seen=None, registered=None):
    """send_one for peer_queue.flush through an open tunnel: announce while there is no token, then the
    row under its own request_id. Transport failures raise Offline, so the row stays at the head.
    Every send signs this Mac's outward name, read fresh; the card's name stays on this Mac."""
    import peer_queue
    key = peer.get("key_path")
    member = secretary_member(peer)

    def send_one(row):
        if registered is not None and not registered():
            raise peer_queue.Offline("offline")
        alias = host_api().self_alias(home)
        try:
            reply = None
            if not tokens.get(alias):
                reply = submit(path, port, key, {"announce": {"alias": alias, "request_id": "announce"}}, tokens,
                               public=public, until=until)
            if tokens.get(alias):
                owner = row.get("from") == "owner" and not legacy
                reply = submit(path, port, key, {"send": {"alias": alias, "member": member, "text": row["text"],
                                                          "request_id": row["request_id"], "owner": owner}},
                               tokens, public=public, until=until)
        except SEND_ERRORS as error:
            raise peer_queue.Offline("offline") from error
        if reply.get("code") in ("off", "not_paired", "stale"):
            tokens.pop(alias, None)
        if seen is not None:
            seen(reply)
        return reply

    return send_one


def flush_queue(home, path, port, key, host, tokens, legacy, seen=None, ssh_port=22, peer_id=None):
    """One pass over the registered card's send queue, before reports are pulled."""
    def lookup():
        try:
            return registered_peer(home, host, key, port, ssh_port, peer_id)
        except ValueError:
            return None

    peer = lookup()
    if not peer or host_api().marked_demo(home):
        return None
    import peer_queue
    send = queue_sender(home, path, port, peer, tokens, legacy, seen=seen, registered=lambda: lookup() == peer)
    peer_queue.flush(home, peer["id"], send, ROUND_BUDGET)
    return peer


class PeerWatch:
    """One tunnel's 5-second worker: flush the card's send queue, then pull its reports. Called,
    it returns the report status; board_seen adds the card's link file and the snapshot's peer_chat."""

    def __init__(self, home, path, port, key, host, legacy, ssh_port=22, peer_id=None):
        self.home, self.path, self.port, self.key, self.host, self.legacy = home, path, port, key, host, legacy
        self.ssh_port, self.peer_id = ssh_port, peer_id
        self.status = None
        self.revoked = False
        self.stopped = threading.Event()

    def __call__(self):
        return self.status

    def seen(self, reply):
        if reply.get("reason") == "revoked":
            self.revoked = True
        elif reply.get("code") in ("paired", "sent", "duplicate"):
            self.revoked = False

    def connected(self):
        try:
            return connection_peer(self.home, self.host, self.key, self.port, self.ssh_port, self.peer_id) is not None
        except ValueError:
            return False

    def run(self):
        tokens = {}
        empty = dict(pending=0, last_error=None, last_ok_at=None)
        options = {"ssh_port": self.ssh_port, "peer_id": self.peer_id} if self.peer_id else {}
        while not self.stopped.is_set():
            if self.peer_id and not self.connected():
                self.status = dict(self.status or empty, last_error="UNREGISTERED")
                return
            try:
                flush_queue(self.home, self.path, self.port, self.key, self.host, tokens, self.legacy, self.seen, **options)
            except (OSError, ValueError):
                pass  # Rows stay queued with their state on disk; the next round tries again.
            try:
                self.status = poll_reports(self.home, self.path, self.port, self.key, self.host, tokens,
                                           self.status or empty, self.stopped, **options)
            except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
                self.status = dict(self.status or empty, last_error="UNREACHABLE")
            if isinstance(self.status, dict) and self.status.get("last_error") == "REVOKED":
                self.revoked = True
            self.stopped.wait(ROUND_SECONDS)

    def board_seen(self, board):
        """peers/links/<card id>.json for this round, and {"peer_chat": …} for the snapshot."""
        try:
            peer = registered_peer(self.home, self.host, self.key, self.port, self.ssh_port, self.peer_id)
        except ValueError:
            return {}
        if not peer:
            return {}
        import peer_queue
        wanted = peer["peer_secretary"]["key"]
        live = next((row.get("live") for row in board.get("members", [])
                     if isinstance(row, dict) and row.get("key") == wanted), None)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            peer_queue.write_link(self.home, peer["id"], {
                "last_ok_at": now, "secretary_live": live if live in peer_queue.LIVE else None,
                "build": board_version(board), "legacy": self.legacy, "revoked_by_peer": self.revoked})
            queued, blocked = peer_queue.summary(self.home, peer["id"])
        except (OSError, ValueError):
            return {}
        return {"peer_chat": {"queued": queued, "blocked": blocked, "last_ok_at": now}}


@contextlib.contextmanager
def report_watch(path, port, key, host, legacy=False, ssh_port=22, peer_id=None):
    home = os.environ.get("FLEET_HOME")
    if not (home and host and key):
        yield lambda: None
        return
    watch = PeerWatch(home, path, port, key, host, legacy, ssh_port, peer_id)
    worker = threading.Thread(target=watch.run, name="peer-reports")
    worker.start()
    try:
        yield watch
    finally:
        watch.stopped.set()
        worker.join()


def observe(path, port, inputs, publish, key=None, host=None, ssh_port=22, peer_id=None):
    identity = fetch(path, port, "/api/identity")
    if identity.get("service") != "fleet-board-v1" or identity.get("port") != port or not identity.get("instance"):
        raise ValueError("远端端口不是指定的 Fleet 看板")
    with report_watch(path, port, key, host, legacy_board(identity), ssh_port, peer_id) as report_status:
        observe_board(path, port, inputs, publish, key, report_status)


def observe_board(path, port, inputs, publish, key, report_status):
    member = ""
    tokens = {}
    while True:
        board = fetch(path, port, "/api/board")
        roster = [member_view(row) for row in board.get("members", [])
                  if isinstance(row, dict) and isinstance(row.get("key"), str)]
        snapshot = dict(members=roster, **board_release(board))
        if "delivery" in board:
            # Passed through as the host gave it; an older host without it stays without it.
            snapshot["delivery"] = board["delivery"]
        current = report_status()
        if current is not None:
            snapshot["peer_outbox"] = current
        board_seen = getattr(report_status, "board_seen", None)
        if board_seen is not None:
            snapshot.update(board_seen(board))
        publish(**snapshot)
        if member and member in {row["key"] for row in roster}:
            page = fetch(path, port, "/api/transcript?" + urlencode({"member": member, "limit": 100}))
            publish(member=member, messages=page.get("messages", []), reason=page.get("reason") or "")
        ready, _, _ = select.select([inputs], [], [], 5)
        if ready:
            line = inputs.readline()
            if not line:
                return
            message = json.loads(line)
            if key and ("announce" in message or "send" in message):
                fields = message.get("send" if "send" in message else "announce")
                if isinstance(fields, dict):
                    # Whatever name the App put in, the wire carries this Mac's outward name.
                    fields["alias"] = host_api().self_alias(os.environ.get("FLEET_HOME") or "")
                try:
                    publish(send_status=submit(path, port, key, message, tokens))
                except (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError) as error:
                    publish(send_status={"ok": False, "code": "bad_request", "text": str(error)})
                continue
            member = message.get("member", "") if isinstance(message, dict) else ""


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ADDRESS = re.compile(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*")
SSH_ENV = {"LANG": "C", "LC_ALL": "C"}


class HostKeyChanged(OSError):
    def __init__(self):
        super().__init__("对方主机钥匙变了")


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def valid_port(value):
    return type(value) is int and 1 <= value <= 65535


def host_of(address):
    if not isinstance(address, str) or not ADDRESS.fullmatch(address):
        raise ValueError("SSH 地址请填 用户@主机 或主机名")
    return address.rsplit("@", 1)[-1]


def ssh_port(peer):
    port = peer.get("ssh_port", 22)
    if not valid_port(port):
        raise ValueError("SSH 端口须在 1 到 65535 之间")
    return port


def key_rows(output):
    keys = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0].startswith(("#", "@")):
            continue
        kind, blob = parts[1:3]
        try:
            if base64.b64decode(blob, validate=True):
                keys.add((kind, blob))
        except (ValueError, binascii.Error):
            continue
    return keys


def find_keys(name, path):
    if not path.is_file():
        return set()
    found = subprocess.run(["/usr/bin/ssh-keygen", "-F", name, "-f", str(path)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=5)
    if found.returncode not in (0, 1) or found.stderr:
        raise OSError("主机指纹文件读不了")
    return key_rows(found.stdout)


class HostKeys:
    def __init__(self, home, peer_id):
        if not valid_id(peer_id):
            raise ValueError("这张卡的编号不对")
        if not home:
            raise ValueError("没有舰队目录")
        self.alias = f"fleet-peer-{peer_id}"
        self.path = Path(home).resolve() / "peers" / "known_hosts"

    @contextlib.contextmanager
    def locked(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        fd = os.open(self.path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def lookup(self):
        return find_keys(self.alias, self.path)

    def _append(self, keys):
        previous = self.path.read_bytes() if self.path.exists() else b""
        if previous and not previous.endswith(b"\n"):
            previous += b"\n"
        pins = "".join(f"{self.alias} {kind} {blob}\n" for kind, blob in sorted(keys))
        atomic_write(self.path, previous + pins.encode("ascii"))

    def migrate(self, *addresses):
        source = Path(os.environ.get("FLEET_SSH_KNOWN_HOSTS") or Path.home() / ".ssh" / "known_hosts")
        with self.locked():
            known = self.lookup()
            if known:
                return known
            for address, port in addresses:
                host = host_of(address)
                name = host if port == 22 else f"[{host}]:{port}"
                known = find_keys(name, source)
                if known:
                    self._append(known)
                    return known
            return set()

    def pin(self, keys):
        """Publish OpenSSH's first key atomically, before any traffic uses its tunnel."""
        if not keys:
            raise OSError("SSH 没有返回主机指纹")
        with self.locked():
            known = self.lookup()
            if known and not keys.intersection(known):
                raise HostKeyChanged()
            if not known:
                self._append(keys)


def scan(host, port):
    try:
        result = subprocess.run(["/usr/bin/ssh-keyscan", "-T", "5", "-p", str(port), "-t",
                                 "ed25519,ecdsa,rsa", host], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return key_rows(result.stdout)


def fingerprint8(keys):
    for preferred in ("ssh-ed25519", "ecdsa-"):
        for kind, blob in sorted(keys):
            if kind.startswith(preferred):
                digest = hashlib.sha256(base64.b64decode(blob)).digest()
                return base64.b64encode(digest).decode("ascii")[:8]
    return ""


def check_address(home, peer_id, address, port, current=None):
    pins = HostKeys(home, peer_id)
    host = host_of(address)
    if not valid_port(port):
        raise ValueError("SSH 端口须在 1 到 65535 之间")
    scanned = scan(host, port)
    if not scanned:
        return "UNREACHABLE", "没有扫到主机钥匙"
    addresses = []
    if current is not None:
        addresses.append((current.get("address"), ssh_port(current)))
    known = pins.migrate(*addresses, (address, port))
    if known:
        if scanned.intersection(known):
            return "OK", "主机指纹一致"
        return "HOST_KEY_CHANGED", "主机钥匙与记录不一致"
    fingerprint = fingerprint8(scanned)
    return "HOST_KEY_UNKNOWN", f"{fingerprint} 首次连接时自动记下".strip()


def ssh_options(peer):
    """Options followed by the SSH destination."""
    address, key = peer.get("address"), peer.get("key_path") or ""
    host_of(address)
    port = ssh_port(peer)
    if not Path(key).is_absolute() or not Path(key).is_file():
        raise ValueError("请选择钥匙文件")
    keys = HostKeys(os.environ.get("FLEET_HOME"), peer.get("id"))
    return ["-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "PreferredAuthentications=publickey", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
            "-o", f"Port={port}", "-o", f"HostKeyAlias={keys.alias}", "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "CheckHostIP=no", "-o", "UpdateHostKeys=no", "-o", "HashKnownHosts=no",
            "-o", "StrictHostKeyChecking=yes", "-o", known_hosts_option(keys.path),
            "-i", str(key), "--", address]


def known_hosts_option(path):
    value = str(path).replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    return f'UserKnownHostsFile="{value}"'


def tunnel_args(peer, path):
    port = peer.get("port")
    if not valid_port(port):
        raise ValueError("请填写主机实际看板端口")
    options = ssh_options(peer)
    keys = HostKeys(os.environ.get("FLEET_HOME"), peer.get("id"))
    staging = None
    if not keys.migrate((peer["address"], ssh_port(peer))):
        # OpenSSH writes only this attempt's private file. Compare and publish it under the shared lock.
        staging = Path(path).with_name("first-host-key")
        options[options.index("StrictHostKeyChecking=yes")] = "StrictHostKeyChecking=accept-new"
        options[options.index(known_hosts_option(keys.path))] = known_hosts_option(staging)
    command = ["/usr/bin/ssh", "-N", "-T", "-o", "ExitOnForwardFailure=yes",
               "-L", f"{path}:127.0.0.1:{port}", *options]
    return command, (keys, staging) if staging else None


def finish_tunnel(process, staged, *, ready):
    if staged:
        keys, path = staged
        found = find_keys(keys.alias, path)
        if ready or found:
            keys.pin(found)
    if ready:
        return
    output = b""
    if process.poll() is not None:
        fd = process.stderr.fileno()
        os.set_blocking(fd, False)
        with contextlib.suppress(BlockingIOError):
            output = os.read(fd, 4096)
    if b"Host key verification failed" in output or b"REMOTE HOST IDENTIFICATION HAS CHANGED" in output:
        raise HostKeyChanged()
    raise OSError("SSH 连接失败，请核对主机指纹、钥匙和转发权限")


class UploadFailure(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def upload_remaining(until):
    delay = until - time.monotonic()
    if delay <= 0:
        raise UploadFailure("upload_timeout")
    return delay


class _UploadResponse(http.client.HTTPResponse):
    """Send the package after http.client consumes the 100 Continue headers."""

    def __init__(self, *args, transmit, **kwargs):
        super().__init__(*args, **kwargs)
        self.transmit = transmit
        self.continued = False

    def _read_status(self):
        if self.continued and self.transmit is not None:
            transmit, self.transmit = self.transmit, None
            transmit()
        reply = super()._read_status()
        self.continued = reply[1] == http.client.CONTINUE
        return reply


def send_package(path, port, key, package, *, alias, fingerprint, public, token, request_id, build, sha256, until):
    api = host_api()
    conn = Forward(path, port)
    try:
        with package.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            payload = api.upload_payload(alias, fingerprint, request_id, build, sha256, size)
            signature = api.sign(str(key), payload, timeout=min(10, upload_remaining(until)))
            fields = dict(alias=alias, fingerprint=fingerprint, public_key=public, token=token, request_id=request_id,
                          build=build, sha256=sha256, size=size, purpose="upload", signature=signature)
            header = base64.b64encode(json.dumps(fields, ensure_ascii=False).encode()).decode("ascii")
            conn.timeout = upload_remaining(until)
            conn.request("POST", api.UPLOAD_ROUTE, headers={
                api.UPLOAD_HEADER: header, "Content-Length": str(size), "Content-Type": "application/octet-stream",
                "Expect": "100-continue",
            })
            sock = conn.sock

            def transmit():
                remaining = size
                while remaining:
                    sock.settimeout(upload_remaining(until))
                    block = source.read(min(remaining, api.UPLOAD_CHUNK))
                    if not block:
                        raise UploadFailure("bad_release")
                    try:
                        conn.send(block)
                    except ConnectionError:
                        break  # The peer may already have sent a final refusal or read timeout.
                    remaining -= len(block)
                sock.settimeout(upload_remaining(until))

            conn.response_class = lambda *args, **kwargs: _UploadResponse(*args, transmit=transmit, **kwargs)
            sock.settimeout(upload_remaining(until))
            with conn.getresponse() as response:
                data = _body(response, sock, 65537, until, api.UPLOAD_DURATION)
                reply = json.loads(data) if len(data) <= 65536 else None
                if isinstance(reply, dict) and response.status == 200 and reply.get("ok") is True:
                    return
                if isinstance(reply, dict) and reply.get("reason") == "upload_timeout":
                    raise UploadFailure("upload_timeout")
                raise UploadFailure("upload_denied")
    except (socket.timeout, TimeoutError) as error:
        raise UploadFailure("upload_timeout") from error
    except (OSError, ValueError, http.client.HTTPException) as error:
        upload_remaining(until)
        raise UploadFailure("upload_denied") from error
    finally:
        conn.close()


def run(host, key, port, ssh_port=22):
    host_of(host)
    if not valid_port(ssh_port):
        raise ValueError("SSH 端口须在 1 到 65535 之间")
    peer = connection_peer(os.environ.get("FLEET_HOME"), host, key, port, ssh_port)
    if peer is None:
        emit(error="连接资料与登记不符", code="UNREGISTERED", peer_outbox={"last_error": "UNREGISTERED"})
        return
    with tempfile.TemporaryDirectory(prefix="fleet-read-", dir="/tmp") as directory:
        path = Path(directory) / "board"
        command, staged = tunnel_args(peer, path)
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              env=dict(os.environ, **SSH_ENV)) as ssh:
            try:
                until = time.monotonic() + 12
                while not path.exists() and ssh.poll() is None and time.monotonic() < until:
                    time.sleep(.1)
                finish_tunnel(ssh, staged, ready=path.exists() and ssh.poll() is None)
                observe(path, port, sys.stdin, emit, key, host, ssh_port, peer["id"])
            finally:
                if ssh.poll() is None:
                    signal_child(ssh, signal.SIGTERM, __file__, summarize_command(ssh.args, "ssh"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("host")
    parser.add_argument("key")
    parser.add_argument("port", type=int)
    parser.add_argument("--ssh-port", type=int, default=22)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        run(args.host, args.key, args.port, args.ssh_port)
    except HostKeyChanged as error:
        emit(error=str(error), code="HOST_KEY_CHANGED", peer_outbox={"last_error": "HOST_KEY_CHANGED"})
    except ValueError as error:
        emit(error=str(error), code="INVALID")
    except (OSError, http.client.HTTPException, subprocess.SubprocessError) as error:
        emit(error=str(error))
