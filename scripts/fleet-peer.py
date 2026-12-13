"""Local secretary channel: list registered colleagues, say to one of them, or push them this Mac's release.

The App starts this with the current FLEET_HOME. `say` reads an id or a unique
alias from argv and UTF-8 from a file or stdin, then reuses the remote-board
tunnel and signature. `push-update` sends the build in FLEET_HOME/release/latest.json
after uploading the verified package over the same SSH channel. The last stdout line is the result code and a short reason.
"""
import contextlib
import functools
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

_LIB_PARENT = str(Path(__file__).resolve().parent)
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.kill_audit import signal_child


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SCRIPTS = Path(__file__).resolve().parent
remote = _load("remote_board", _SCRIPTS / "remote-board.py")
host_send = remote.host_api()
import peer_chat  # noqa: E402  fleet-board is on sys.path once host_api ran.
import peer_say  # noqa: E402

_TUNNELS = []
# SIGALRM is push-update's hard deadline; held off like the others while a tunnel opens or closes.
_STOP_SIGNALS = {signal.SIGTERM, signal.SIGINT, signal.SIGALRM}
_REAP_WAIT = 2
_SSH_AUDIT_COMMAND = "ssh -N -T -L [redacted]"


def _block_stops():
    return signal.pthread_sigmask(signal.SIG_BLOCK, _STOP_SIGNALS)


def _restore_stops(previous):
    signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _child_can_be_stopped():
    # The parent blocks stop signals across spawn. The child must still die when asked.
    signal.pthread_sigmask(signal.SIG_UNBLOCK, _STOP_SIGNALS)


def _reap(ssh):
    """Stop this child only. Both waits are capped; a late reap still lets the caller drop its directory."""
    if ssh is None or ssh.poll() is not None:
        return
    signal_child(ssh, signal.SIGTERM, __file__, _SSH_AUDIT_COMMAND)
    try:
        ssh.wait(timeout=_REAP_WAIT)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        signal_child(ssh, signal.SIGKILL, __file__, _SSH_AUDIT_COMMAND)
    except ProcessLookupError:
        return
    try:
        ssh.wait(timeout=_REAP_WAIT)
    except subprocess.TimeoutExpired:
        pass


class Tunnel:
    """One SSH forward owned by this process. Closing it does not touch any other tunnel."""

    def __init__(self, peer, *, scratch="/tmp"):
        self.closed = False
        self.ssh = None
        self.directory = None
        self.path = None
        try:
            # File work may wait; it stays outside the masked part so the hard deadline still lands.
            self.directory = tempfile.mkdtemp(prefix="fleet-peer-", dir=scratch)
            self.path = str(Path(self.directory) / "board")
            args, self.staged = remote.tunnel_args(peer, self.path)
            previous = _block_stops()
            try:
                self.ssh = subprocess.Popen(
                    args, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    env=dict(os.environ, **remote.SSH_ENV), preexec_fn=_child_can_be_stopped)
                _TUNNELS.append(self)
            finally:
                _restore_stops(previous)
        except BaseException:  # Also the SystemExit a stop signal or the hard deadline raises.
            _reap(self.ssh)
            if self.ssh is not None and self.ssh.stderr is not None:
                self.ssh.stderr.close()
            self.ssh = None
            if self.directory:
                shutil.rmtree(self.directory, ignore_errors=True)
                self.directory = None
            raise

    def ready(self, until=None):
        limit = time.monotonic() + 12
        if until is not None:
            limit = min(limit, until)
        while not os.path.exists(self.path) and not self.closed and self.ssh.poll() is None and time.monotonic() < limit:
            time.sleep(0.1)
        if self.closed:
            raise OSError("SSH 连接已关闭")
        remote.finish_tunnel(self.ssh, self.staged, ready=os.path.exists(self.path) and self.ssh.poll() is None)

    def close(self):
        directory = None
        previous = _block_stops()
        try:
            if self.closed:
                return
            self.closed = True
            if self in _TUNNELS:
                _TUNNELS.remove(self)
            ssh = self.ssh
            self.ssh = None
            directory = self.directory
            self.directory = None
            _reap(ssh)
            if ssh is not None and ssh.stderr is not None:
                ssh.stderr.close()
        finally:
            try:
                _restore_stops(previous)
            finally:
                # Outside the masked part, and still done when a signal held off above lands here.
                if directory:
                    shutil.rmtree(directory, ignore_errors=True)


def _close_tunnels():
    previous = _block_stops()
    try:
        for tunnel in list(_TUNNELS):
            tunnel.close()
    finally:
        _restore_stops(previous)


def _stop(signum, _frame):
    _close_tunnels()
    raise SystemExit(128 + signum)


def _upload_deadline(_signum, _frame):
    print(f"failed:upload_timeout {LOCAL_FAILURES['upload_timeout']}", flush=True)
    _close_tunnels()
    raise SystemExit(1)


def _hard_deadline(_signum, _frame):
    """push-update is still waiting somewhere as the App's minute runs out: report timeout first, then clean up."""
    print(f"failed:timeout {LOCAL_FAILURES['timeout']}", flush=True)
    _close_tunnels()
    raise SystemExit(1)


@contextlib.contextmanager
def ssh_tunnel(peer, until=None, *, scratch="/tmp"):
    tunnel = Tunnel(peer, scratch=scratch)
    try:
        tunnel.ready(until)
        yield tunnel.path, peer["port"]
    finally:
        tunnel.close()


load_peers = remote.load_peers


def find_peer(peers, token):
    by_id = [row for row in peers if row.get("id") == token]
    if len(by_id) > 1:
        raise ValueError("编号重复")
    if len(by_id) == 1:
        return by_id[0]
    by_alias = [row for row in peers if row.get("alias") == token]
    if len(by_alias) > 1:
        raise ValueError("称呼不唯一")
    if not by_alias:
        raise ValueError("没有这台同事")
    return by_alias[0]


def read_utf8(source):
    try:
        if source == "-":
            raw = sys.stdin.buffer.read()
        else:
            raw = Path(source).read_bytes()
    except OSError as error:
        raise ValueError("正文读不了") from error
    try:
        return raw.decode("utf-8")
    except UnicodeError as error:
        raise ValueError("正文不是 UTF-8") from error


def signing_fingerprint(key_path):
    try:
        public = host_send.public_from_private(str(key_path))
        return host_send.fingerprint_of(public)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def _checked_identity(path, port, timeout=5, until=None):
    identity = remote.fetch(path, port, "/api/identity", timeout, until)
    if identity.get("service") != "fleet-board-v1" or identity.get("port") != port or not identity.get("instance"):
        raise ValueError("远端端口不是指定的 Fleet 看板")
    return identity


def _checked_board(path, port):
    _checked_identity(path, port)
    return remote.fetch(path, port, "/api/board")


def outward_alias():
    """本机对外称呼, read fresh for every send. The card's own name never goes over the wire."""
    return host_send.self_alias(os.environ.get("FLEET_HOME") or "")


def _announce_and_submit(path, port, peer, action, fields, alias, transport=None, public=None, until=None):
    tokens = {}
    remote.submit(path, port, peer.get("key_path"),
                  {"announce": {"alias": alias, "request_id": "announce"}}, tokens, public=public, until=until)
    reply = remote.submit(path, port, peer.get("key_path"), {action: dict(fields, alias=alias)}, tokens,
                          transport=transport, public=public, until=until)
    reply.pop("token", None)
    return reply


SAY_LIMIT_SECONDS = 50  # the last line comes before the App's 60-second wait ends.
SAY_BUDGET = 40  # seconds say may spend flushing.
SAY_FLUSH_WAIT = 15  # how long say waits while remote-board holds the flush lock.
_SAY = {}  # home, request_id, and peer_id (a card) or the upstream selected before the spool write.


def say_card(home, peer, text, sender, request_id, opener=None, start=None):
    """(code, detail): queue the sentence for this card, then flush once through a tunnel."""
    import peer_queue
    until = (start or time.monotonic()) + SAY_LIMIT_SECONDS - 3
    pid = peer["id"]
    message, dropped = peer_queue.enqueue(home, pid, request_id, sender, text)
    _SAY.update(home=home, peer_id=pid, request_id=request_id)
    if message["state"] == "queued":
        opener = opener or functools.partial(ssh_tunnel, until=until)
        try:
            with opener(peer) as (path, port):
                legacy = remote.legacy_board(_checked_identity(path, port, 5, until))
                send_one = remote.queue_sender(home, path, port, peer, {}, legacy, until=until)
                budget = max(0.0, min(SAY_BUDGET, until - time.monotonic()))
                peer_queue.flush(home, pid, send_one, budget, wait=min(SAY_FLUSH_WAIT, budget))
        except remote.HostKeyChanged:
            peer_queue.hold(home, pid, "host_key_changed")
        except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException, json.JSONDecodeError):
            peer_queue.hold(home, pid, "offline")
    message = peer_say.chat_message(home, pid, request_id) or message
    _, head_reason = peer_queue.summary(home, pid)
    return peer_say.message_code(message, head_reason), (f"已丢掉最旧 {dropped} 条" if dropped else "")


def _say_line(code, detail="", upstream=False):
    """The last line; say's deadline is cancelled first, so it cannot print a second one."""
    signal.setitimer(signal.ITIMER_REAL, 0)
    print(peer_say.line(code, detail, upstream), flush=True)
    return peer_say.exit_code(code)


NOT_STORED = ("INVALID", "没有存下：50 秒内没读完正文或没落盘")


def _selected_upstream(fingerprint, queued_code):
    _SAY.update(fingerprint=fingerprint, queued_code=queued_code)


def _stored_code():
    """(code, detail) for this request id as it is stored, read without the lock this process may hold: the
    conversation record first, then an upstream's outbox. Stored nowhere is NOT_STORED, never a 0 code."""
    home, request_id = _SAY.get("home"), _SAY.get("request_id")
    if not home or not request_id:
        return NOT_STORED
    fingerprint = _SAY.get("fingerprint")
    peer_id = _SAY.get("peer_id")
    ids = [peer_id] if peer_id else [peer_say.peer_pairing.peer_id(fingerprint)] if fingerprint else []
    for peer_id in ids:
        try:
            message = peer_say.current(home, peer_id, request_id)
        except (OSError, ValueError):
            message = None
        if message:
            head = None
            if peer_id == _SAY.get("peer_id"):
                import peer_queue
                _, head = peer_queue.summary(home, peer_id)  # As say_card reports it; a plain file read.
            return peer_say.message_code(message, head), ""
    if _SAY.get("peer_id"):
        import peer_queue
        try:
            rows = peer_queue.load(home, _SAY["peer_id"])["rows"]
        except ValueError:
            rows = []
        row = next((row for row in rows if row.get("request_id") == request_id), None)
        if row:  # Queued before its record line was written: as say_card would report it.
            return peer_say.message_code(row, rows[0].get("reason")), ""
    if fingerprint:
        try:
            if any(row.get("request_id") == request_id
                   for row in peer_say.box.rows_of(peer_say.box.box_path(home, fingerprint))):
                # In the outbox before its record line: OFF while this side's switch is off, as report says.
                return _SAY["queued_code"], ""
        except (OSError, ValueError):
            pass
    return NOT_STORED


def _say_deadline(_signum, _frame):
    """say or report is still working as its 50 seconds run out: report the sentence as it is stored
    under this request id, a failure when it is stored nowhere, then close the tunnel."""
    code, detail = _stored_code()
    print(peer_say.line(code, detail, bool(_SAY.get("upstream"))), flush=True)
    _close_tunnels()
    raise SystemExit(peer_say.exit_code(code))


# The board waits PUSH_WAIT for the App; the request itself may take that long plus the signature check.
PUSH_HTTP_WAIT = host_send.PUSH_WAIT + 10
# The upload and the signed install request have separate budgets inside the App's 190-second wait.
UPLOAD_BUDGET = 120
UPLOAD_HARD_LIMIT = 126
PUSH_BUDGET = 50
PUSH_HARD_LIMIT = 54


def _push_alias(home):
    """A push uses only a sender-chosen name or the generic colleague name."""
    try:
        value = json.loads((Path(home) / "peers" / "self.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = None
    raw = value.get("alias") if isinstance(value, dict) else None
    alias = raw.strip() if isinstance(raw, str) else ""
    if alias and len(alias) <= host_send.SELF_ALIAS_LIMIT and host_send.plain_alias(alias):
        return alias
    return host_send.header_name("")


def perform_push(peer, build, digest, request_id, opener, until, public, alias):
    text = json.dumps({"build": build, "sha256": digest, "file": request_id + ".zip"},
                      separators=(",", ":"), sort_keys=True)

    def post_update(path, port, route, payload):
        return remote.post(path, port, route, payload, PUSH_HTTP_WAIT, until)

    with opener(peer) as (path, port):
        _checked_identity(path, port, 5, until)
        return _announce_and_submit(path, port, peer, "update", {"text": text, "request_id": request_id}, alias,
                                    transport=post_update, public=public, until=until)


@contextlib.contextmanager
def verified_release(home, until, build_limit):
    """Use a private copy whose bytes are exactly the ones verified against latest.json."""
    published = Path(home) / "release"
    parent = host_send.push_storage(home, "fleet-peer.py.verified_release") or "/tmp"
    with tempfile.TemporaryDirectory(prefix="fleet-upload-", dir=parent) as scratch:
        copy = Path(scratch) / "release.zip"
        try:
            with (published / "latest.json").open("rb") as manifest:
                data = json.loads(manifest.read(64 * 1024 + 1))
            build, name, digest = data["build"], data["zip"], data["zip_sha256"]
            if (type(build) is not int or not 0 < build <= build_limit
                    or not isinstance(name, str) or Path(name).name != name or not name.endswith(".zip")
                    or not isinstance(digest, str) or not host_send.PUSH_DIGEST.fullmatch(digest)):
                raise ValueError("发布清单不完整")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(published / name, flags), "rb") as source, copy.open("xb") as target:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= host_send.PUSH_MAX_BYTES:
                    raise ValueError("发布包大小不对")
                hasher = hashlib.sha256()
                left = info.st_size
                while left:
                    remote.upload_remaining(until)
                    block = source.read(min(left, 1024 * 1024))
                    if not block:
                        raise ValueError("发布包不完整")
                    left -= len(block)
                    hasher.update(block)
                    target.write(block)
                if source.read(1) or hasher.hexdigest() != digest:
                    raise ValueError("发布包校验不符")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise remote.UploadFailure("bad_release") from error
        yield copy, build, digest, host_send.public_version(data.get("version"))


def _prepare_upload(peer, package, build, digest, request_id, opener, until, public, fingerprint, alias):
    """Announce and upload on the same already-open forward."""
    with opener(peer) as (path, port):
        identity = _checked_identity(path, port, 5, until)
        features = identity.get("features")
        if not isinstance(features, list) or host_send.PUSH_FEATURE not in features:
            return {"code": "unsupported"}
        if not public or not fingerprint:
            raise ValueError("读不出公钥")
        tokens = {}
        remote.submit(path, port, peer["key_path"], {"announce": {"alias": alias, "request_id": "announce"}},
                      tokens, public=public, until=until)
        token = tokens.get(alias)
        if not token:
            raise remote.UploadFailure("upload_denied")
        remote.send_package(path, port, peer["key_path"], package, alias=alias, fingerprint=fingerprint,
                            public=public, token=token, request_id=request_id, build=build, sha256=digest, until=until)
    return None


def probe(peer, opener=ssh_tunnel):
    with opener(peer) as (path, port):
        board = _checked_board(path, port)
        alias = outward_alias()
        tokens = {}
        reply = remote.submit(path, port, peer.get("key_path"),
                              {"announce": {"alias": alias, "request_id": "announce"}}, tokens)
        reply.pop("token", None)
        return board, reply


def pairing_of(reply):
    code = reply.get("code") if isinstance(reply, dict) else ""
    if code in ("paired", "not_paired", "off", "readonly"):
        return code
    return "unreachable"


# Reasons the colleague's board or App gave. The App's own words (unreachable, bad_url, ...) are about
# reaching this Mac's release, so they never share text with this side's failures below.
PUSH_REASONS = {
    "busy": "对方还有一笔推送没处理完",
    "no_answer": "对方 Starfix 没有及时弹出；请求留在对方，对方打开 Starfix 后会弹",
    "unknown": "查不到这笔推送的结果",
    "expired": "这笔推送已过期",
    "invalid": "对方读不懂这笔推送",
    "stale": "对方的旧凭据已作废，请重新配对",
    "readonly": host_send.READ_ONLY,
    "bad_request": "对方拒收了这笔推送（对方的 Starfix 可能还不支持推送更新）",
    "unsupported": "对方的 Starfix 还不支持推送更新",
    "unreachable": "对方连不上本机的发布地址",
    "bad_url": "对方认不出本机的发布地址",
    "bad_signature": "安装包校验没过，对方没装",
    "bad_package": "对方收到的安装包校验没过",
    "upload_denied": "对方看板拒收",
}
LOCAL_FAILURES = {
    "timeout": "整次推送超过限时，已停下；对方可能已经收到这笔推送",
    "unreachable": "连不上对方",
    "bad_release": "本机发布包缺失或校验没过",
    "upload_denied": "对方看板拒收",
    "upload_timeout": "传包超过限时",
}


def push_line(reply):
    """prompted / installing / up_to_date / not_paired / off / failed:<reason>, then a plain reason."""
    code = reply.get("code") if isinstance(reply, dict) else ""
    reason = reply.get("reason") if isinstance(reply, dict) and isinstance(reply.get("reason"), str) else ""
    if code == "prompted":
        return "prompted " + ("对方选了稍后" if reason == "later" else "已弹给对方确认")
    if code == "installing":
        return "installing 对方正在安装"
    if code == "up_to_date":
        return "up_to_date 对方已是这一版或更新的版本"
    if code == "not_paired":
        return "not_paired " + host_send.NOT_PAIRED
    if code == "off":
        return "off " + host_send.PORT_OFF
    if code == "unsupported" and isinstance(reply, dict) and reply.get("text") == host_send.WINDOWS_NO_UPDATE:
        return "failed:unsupported " + host_send.WINDOWS_NO_UPDATE
    word = reason if code == "failed" else code
    if not isinstance(word, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", word):
        word = "unknown"
    return f"failed:{word} {PUSH_REASONS.get(word, '对方没装上')}"


def record(home, peer, request_id, code, preview, fingerprint="", direction="out", until=None, app_version=None):
    host_send.append_peer_log(
        home, direction=direction, peer_id=peer.get("id") or "", alias=peer.get("alias") or "",
        fingerprint=fingerprint, request_id=request_id, code=code, preview=preview, until=until, app_version=app_version)


def cmd_list(home, opener=ssh_tunnel):
    rows = []
    for peer in load_peers(home):
        if not isinstance(peer.get("peer_secretary"), dict):
            continue
        secretary = peer.get("peer_secretary") or {}
        item = {
            "id": peer.get("id") or "",
            "alias": peer.get("alias") or "",
            "address": peer.get("address") or "",
            "secretary": secretary.get("name") or "",
            "online": False,
            "version": None,
            "pairing": "unreachable",
        }
        try:
            board, reply = probe(peer, opener)
        except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException, json.JSONDecodeError):
            rows.append(item)
            continue
        item["online"] = True
        item.update(remote.board_release(board))
        item["pairing"] = pairing_of(reply)
        rows.append(item)
    print(json.dumps(rows, ensure_ascii=False))
    return 0


def cmd_say(home, who, source, opener=None, sender="secretary", request_id=None):
    """Send to a card (queue and flush) or to an upstream (outbox), by id or the one name that matches."""
    start = time.monotonic()
    request_id = request_id or uuid.uuid4().hex
    _SAY.clear()
    _SAY.update(home=home, request_id=request_id)  # Before the body is read: the deadline reports this id.
    try:
        text = read_utf8(source)
        kind, found = peer_say.resolve(home, who, load_peers(home))
    except ValueError as error:
        return _say_line("INVALID", str(error))
    problem = peer_say.text_problem(text)
    if kind == "upstream":
        _SAY.update(upstream=True)
        return _say_line(*(problem or peer_say.say_upstream(home, found, text, sender, request_id, _selected_upstream)), upstream=True)
    peer = found
    _SAY["peer_id"] = peer.get("id")
    fingerprint = signing_fingerprint(peer.get("key_path") or "")
    if problem is None and remote.secretary_member(peer) is None:
        problem = ("INVALID", "这张卡没登记对方书记")
    if problem is None and not remote.valid_id(peer.get("id")):
        problem = ("INVALID", "这张卡的编号不对")
    if problem is None:
        try:
            remote.host_of(peer.get("address"))
            remote.ssh_port(peer)
        except ValueError as error:
            problem = ("INVALID", str(error))
    if problem:
        record(home, peer, request_id, problem[0], text, fingerprint)
        return _say_line(*problem)
    code, detail = say_card(home, peer, text, sender, request_id, opener, start)
    record(home, peer, request_id, code, text, fingerprint)
    return _say_line(code, detail)


def cmd_report(home, target, source, sender="secretary", request_id=None):
    """`report` is say to an upstream with the old arguments."""
    request_id = request_id or uuid.uuid4().hex
    _SAY.clear()
    _SAY.update(home=home, request_id=request_id, upstream=True)
    try:
        text = read_utf8(source)
    except ValueError as error:
        return _say_line("INVALID", str(error))
    problem = peer_say.text_problem(text)
    return _say_line(*(problem or peer_say.say_upstream(home, target, text, sender, request_id, _selected_upstream)), upstream=True)


def cmd_check_address(home, peer_id, address, port_text):
    ssh = remote
    try:
        if not ssh.valid_id(peer_id) or not re.fullmatch(r"[0-9]{1,5}", port_text):
            raise ValueError("同事编号或 SSH 端口不对")
        matches = [row for row in load_peers(home) if row.get("id") == peer_id]
        if len(matches) > 1:
            raise ValueError("同事编号重复")
        code, detail = ssh.check_address(home, peer_id, address, int(port_text), matches[0] if matches else None)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        code, detail = "INVALID", str(error)
    print(code + " " + " ".join(detail.split()))
    return {"OK": 0, "INVALID": 1, "UNREACHABLE": 2, "HOST_KEY_CHANGED": 3, "HOST_KEY_UNKNOWN": 4}[code]


def cmd_log(home, who, since=0, as_json=False):
    """Read the same folded record the board's /api/peer-chat/log serves."""
    try:
        peer_id = peer_say.peer_id_for(home, who, load_peers(home))
    except ValueError as error:
        print("INVALID " + " ".join(str(error).split()))
        return 1
    page = peer_chat.read(home, peer_id, since, 200)
    print(peer_say.log_json(page) if as_json else "\n".join(peer_say.log_lines(page)))
    return 0


def parse_options(rest, *, to=False, log=False):
    """(words, options) for say/report/log: --from, --request-id, and --to (report) or --since/--json (log)."""
    words, options = [], {"sender": "secretary", "request_id": None, "to": None, "since": 0, "json": False}
    items = iter(rest)
    for item in items:
        if item == "--from" and not log:
            options["sender"] = next(items, None)
            if options["sender"] not in ("owner", "secretary"):
                raise ValueError("--from 只认 owner 或 secretary")
        elif item == "--request-id" and not log:
            value = next(items, None)
            if not isinstance(value, str) or not peer_say.REQUEST_ID.fullmatch(value):
                raise ValueError("--request-id 要 32 位小写十六进制")
            options["request_id"] = value
        elif item == "--to" and to:
            options["to"] = next(items, None)
            if not options["to"]:
                raise ValueError("--to 后面要写上游")
        elif item == "--since" and log:
            value = next(items, "")
            if not value.isdigit():
                raise ValueError("--since 要写非负整数")
            options["since"] = int(value)
        elif item == "--json" and log:
            options["json"] = True
        elif item.startswith("--") and item != "-":
            raise ValueError("不认识的参数 " + item[:20])
        else:
            words.append(item)
    return words, options


def _signing_key(key_path, until):
    """Read the key and fingerprint within the deadline, omitting its local comment."""
    try:
        public = host_send.public_from_private(str(key_path), timeout=remote.within(until, 10))
        public = " ".join(public.split(maxsplit=2)[:2])
        return public, host_send.fingerprint_of(public, timeout=remote.within(until, 10))
    except (OSError, ValueError, subprocess.SubprocessError):
        return "", ""


def _push_result(line):
    """The last line. The hard deadline is cancelled first, so it cannot print a second one."""
    signal.setitimer(signal.ITIMER_REAL, 0)
    print(line)


def cmd_push_update(home, who, opener=None, *, timed=False):
    until = time.monotonic() + UPLOAD_BUDGET
    logs = Path(home) / "peers"
    log_paths = (logs / "log.lock", logs / "log.jsonl")
    try:
        scratch = host_send.push_storage(home, "fleet-peer.py.push_update", *log_paths)
    except PermissionError as blocked:
        _push_result(f"failed:test_isolation_blocked {blocked}")
        return 1
    tunnel = functools.partial(ssh_tunnel, scratch=scratch or "/tmp")
    try:
        peer = find_peer(load_peers(home), who)
    except ValueError as error:
        _push_result("failed:invalid " + " ".join(str(error).split()))
        return 1
    request_id = uuid.uuid4().hex
    public = fingerprint = ""
    build = app_version = None
    deadline_code = "upload_timeout"
    failure = None
    try:
        with verified_release(home, until, host_send.BUILD_LIMIT) as (package, build, digest, app_version):
            public, fingerprint = _signing_key(peer.get("key_path") or "", until)
            alias = _push_alias(home)
            reply = _prepare_upload(peer, package, build, digest, request_id,
                                    opener or functools.partial(tunnel, until=until), until, public, fingerprint, alias)
        if reply is None:
            if timed:
                signal.signal(signal.SIGALRM, _hard_deadline)
                signal.setitimer(signal.ITIMER_REAL, PUSH_HARD_LIMIT)
            until = time.monotonic() + PUSH_BUDGET
            deadline_code = "timeout"
            reply = perform_push(peer, build, digest, request_id, opener or functools.partial(tunnel, until=until),
                                 until, public, alias)
        line = push_line(reply)
    except remote.UploadFailure as error:
        failure = error.reason
    except remote.HostKeyChanged:
        line = "failed:host_key_changed 对方主机钥匙变了"
    except remote.SEND_ERRORS:
        failure = deadline_code if time.monotonic() >= until - 0.05 else "unreachable"
    if failure is not None:
        line = f"failed:{failure} {LOCAL_FAILURES[failure]}"
    if scratch is not None:
        try:
            host_send.push_storage(home, "fleet-peer.py.push_update", *log_paths)
        except PermissionError as blocked:
            _push_result(f"failed:test_isolation_blocked {blocked}")
            return 1
    try:
        record(home, peer, request_id, line.split()[0], str(build or ""), fingerprint, direction="push",
               until=until, app_version=app_version)
    except TimeoutError:
        print("推送记录没写上（记录被占用）", file=sys.stderr)
    _push_result(line)
    return 0 if line.startswith(("prompted ", "installing ", "up_to_date ")) else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    usage = ("INVALID 用法：fleet-peer.py list | say <同事> <文件或-> [--from owner|secretary] [--request-id 32位hex]"
             " | report [--to 上游] <文件或-> | log <同事> [--since N] [--json] | check-address <编号> <地址> <SSH端口> | push-update <同事>")
    if not argv or argv[0] not in ("list", "say", "report", "log", "check-address", "push-update"):
        print(usage)
        return 1
    home = os.environ.get("FLEET_HOME") or ""
    if not home:
        print("INVALID 没有舰队目录")
        return 1
    try:
        if argv[0] in ("say", "report"):
            words, options = parse_options(argv[1:], to=argv[0] == "report")
            if len(words) != (2 if argv[0] == "say" else 1):
                raise ValueError(usage[len("INVALID "):])
            signal.signal(signal.SIGALRM, _say_deadline)
            signal.setitimer(signal.ITIMER_REAL, SAY_LIMIT_SECONDS)
            if argv[0] == "report":
                return cmd_report(home, options["to"], words[0], options["sender"], options["request_id"])
            return cmd_say(home, words[0], words[1], sender=options["sender"], request_id=options["request_id"])
        if argv[0] == "log":
            words, options = parse_options(argv[1:], log=True)
            if len(words) == 1:
                return cmd_log(home, words[0], options["since"], options["json"])
        if len(argv) == 4 and argv[0] == "check-address":
            return cmd_check_address(home, *argv[1:])
        if argv == ["list"]:
            return cmd_list(home)
        if len(argv) == 2 and argv[0] == "push-update":
            signal.signal(signal.SIGALRM, _upload_deadline)
            signal.setitimer(signal.ITIMER_REAL, UPLOAD_HARD_LIMIT)
            return cmd_push_update(home, argv[1], timed=True)
    except ValueError as error:
        print("INVALID " + " ".join(str(error).split()))
        return 1
    print(usage)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        _stop(signal.SIGINT, None)
