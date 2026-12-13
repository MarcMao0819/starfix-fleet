"""同事机上的发话口。

装上就是关的。打开、配对、撤掉都只由这台电脑上的人做，不从看板端口进来。
Mac 默认也关着。本人在本机确认后才收，仍只认经 SSH 隧道来的回环请求，不另开监听口。
Windows 主机沿用原来的收话；同事入口只投当前名册里的书记。
"""
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse
import base64
import contextlib
import hashlib
import hmac
import json
import os
import plistlib
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from xml.parsers.expat import ExpatError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from fleet_roster import atomic_write, member_vendor
import authorized_keys
import peer_pairing
import threading
import isolation_guard

LOCAL_JSON_BYTES = 64 * 1024
PEER_LOG_ROWS = 2000
REVISION = peer_pairing.MAC_REVISION
WINDOWS_REVISION = 1  # A Windows host (FLEET_HOST_SEND=1) keeps the 1407 record and flow unchanged.
NAMESPACE = "fleet-host-send"
STATE_NAME = "remote-send.json"
CONFIRM = "打开以后，配对过的那台 Mac 上的 Fleet 能往这台电脑的舰队里发话，等于能让它们干活。确定打开吗？"
NOT_PAIRED = "那台电脑还没允许这台电脑发话，到那台上点允许"
PORT_OFF = "那台电脑还没打开发话"
UNSUPPORTED = "这种终端接不了，换 WezTerm 或 WSL"
READ_ONLY = "这把钥匙只能看，不能发话"
STALE = "这台电脑的旧凭据已经作废"
UNUSABLE = {"windows-terminal", "wt", "powershell", "conpty"}
HOST_BACKENDS = {"wezterm", *UNUSABLE}
FIELDS = {"action", "alias", "public_key", "signature", "request_id", "member", "text", "token", "purpose"}
ACTIONS = {"announce", "send", "update"}
SAY_LIMIT = 4000
# Results the receiver reports when the text certainly never reached the composer; the sender may resend.
NOT_TYPED = frozenset({"SESSION_GONE", "TARGET_INTERACTIVE", "TARGET_STATE_UNKNOWN", "TARGET_RATE_LIMITED",
                       "SESSION_MISMATCH", "COMPOSER_BUSY_ABORT", "UNSUPPORTED", "NO_TARGET"})
SEEN_SECONDS = 8 * 24 * 3600  # A Mac keeps a request id at least as long as a sender may still resend it.
SEEN_LIMIT = 5000
NOTICE_IN_BACKGROUND = True
SECRETARY_MARK = "@secretary"
PUSH_REQUEST = "update-push.json"
PUSH_RESULT = "update-push-result.json"
PUSH_FEATURE = "peer-push-nat-2"
PUSH_MAX_BYTES = 64 * 1024 * 1024
UPLOAD_ROUTE = "/api/peer-inbox/upload"
UPLOAD_HEADER = "X-Starfix-Upload"
UPLOAD_READ_TIMEOUT = 15
UPLOAD_DURATION = 120
# Same per-read ceiling as the upload route. A JSON body is at most LOCAL_JSON_BYTES.
# The upload route does not use this; it keeps UPLOAD_READ_TIMEOUT and UPLOAD_DURATION.
BODY_READ_TIMEOUT = 15
# A client that connects and sends nothing. StreamRequestHandler.setup applies this
# before the request line is read. Upload and body reads put their own timeout on the
# socket and restore this value afterwards.
HEADER_READ_TIMEOUT = 30
# The 15s value above is only the gap between packets. This caps the whole JSON body
# so a slow drip cannot hold a slot. The upload route keeps its own 120s budget.
BODY_READ_DEADLINE = 60
UPLOAD_CHUNK = 1024 * 1024
_UPLOAD_LOCK = threading.Lock()
_ACTIVE_UPLOADS = set()
PUSH_PACKAGE_TTL = 24 * 60 * 60
PUSH_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
PUSH_DIGEST = re.compile(r"[0-9a-f]{64}")
PUSH_INBOX_ID = re.compile(r"SHA256-[0-9a-f]{64}")
PUSH_PACKAGE_NAME = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.zip|\.[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.part)")
PUSH_TERMINAL = {"installing", "failed", "up_to_date"}
PUSH_ANSWERS = ("prompted", "installing", "up_to_date", "failed")
PUSH_WAIT = 20
BUILD_LIMIT = 2 ** 31 - 1
WINDOWS_NO_UPDATE = "对方是 Windows 收话机，不能推更新"


def marked_demo(root):
    return bool(root and os.path.lexists(os.path.join(root, ".starfix-demo")))


def state_path(root):
    return os.path.join(root, STATE_NAME)


def windows_host():
    """The Windows host board keeps the 1407 pending/allow pairing; every Mac pairs by authorized_keys."""
    return delivery_mode() == "member"


def current_revision():
    return WINDOWS_REVISION if windows_host() else REVISION


def _blank():
    state = {
        "revision": current_revision(), "enabled": False, "epoch": 1,
        "readonly": [], "paired": [], "seen": {}, "recent": [],
    }
    if windows_host():
        state["pending"] = []
    else:
        state["revoked"] = []
    return state


class MigrationError(OSError):
    """The revision 2 upgrade could not be written; nothing was delivered."""


def _read_file(root):
    path = state_path(root)
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("发话记录不是对象")
    return data


def _migrate(state):
    """没有版本号或比 1 还旧的记录，一律关掉，并让已经发出的凭据失效。
    Mac 上第 1 版再升第 2 版：开关和凭据都保留（peer_pairing.migrate）。Windows 停在第 1 版。"""
    changed = False
    if state.get("revision") not in (WINDOWS_REVISION, REVISION):
        if state.get("enabled"):
            state["epoch"] = int(state.get("epoch") or 1) + 1
            for row in state.get("paired") or []:
                if isinstance(row, dict):
                    row["token"] = ""
        state["enabled"] = False
        state["revision"] = WINDOWS_REVISION
        changed = True
    if not windows_host() and peer_pairing.migrate(state):
        changed = True
    return changed


def load(root):
    """给外面看的状态。缺文件、坏文件、旧版本都是关。"""
    try:
        state = _read_file(root)
    except (OSError, json.JSONDecodeError, ValueError, UnicodeError):
        return _blank()
    if state is None:
        return _blank()
    if _migrate(json.loads(json.dumps(state))):
        with _lock(root):
            current = _read_file(root) or _blank()
            if _migrate(current):
                _migrated_write(root, current)
            return current
    return state


def _migrated_write(root, state):
    try:
        _write(root, state)
    except OSError as error:
        raise MigrationError("收话升级没写成，稍后再试") from error


def acquire_lock(handle, wait=True):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        flags = fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB)
        fcntl.flock(handle, flags)


def _lock(root, until=None, *, confined=False):
    path = Path(state_path(root) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    opener = (lambda path, flags: os.open(path, flags | os.O_NOFOLLOW, 0o600)) if confined else None
    handle = open(path, "a+b", opener=opener)
    try:
        if until is None:
            acquire_lock(handle)
        else:
            _lock_before(handle, until)
    except BaseException:
        handle.close()
        raise
    return handle


def _write(root, state):
    path = Path(state_path(root))
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".remote-send.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _update(root, change, *, confined=False):
    with _lock(root, confined=confined):
        try:
            state = _read_file(root) or _blank()
        except (OSError, json.JSONDecodeError, ValueError, UnicodeError):
            state = _blank()
        if _migrate(state):
            # Written on its own first: a failed upgrade stops here, before anything is delivered.
            _migrated_write(root, state)
        result = change(state)
        _write(root, state)
        return result


def _kept_time(value):
    return value if isinstance(value, str) and value else None


def public_view(state):
    if not windows_host():
        status, keys = authorized_keys.load()
        return peer_pairing.view(state, status, keys)
    paired = [{"alias": row.get("alias") or "", "fingerprint": row.get("fingerprint") or "",
               "paired_at": _kept_time(row.get("paired_at"))}
              for row in state.get("paired") or [] if isinstance(row, dict)]
    pending = [{"alias": row.get("alias") or "", "fingerprint": row.get("fingerprint") or "",
                "at": _kept_time(row.get("at"))}
               for row in state.get("pending") or [] if isinstance(row, dict)]
    recent = [row for row in (state.get("recent") or []) if isinstance(row, dict)][-20:]
    return {"enabled": bool(state.get("enabled")), "paired": paired, "pending": pending, "recent": recent}


def enable(root, confirm):
    if confirm != CONFIRM:
        raise ValueError("要先确认才打得开")
    def change(state):
        state["enabled"] = True
        state["revision"] = current_revision()
    _update(root, change)


def disable(root):
    def change(state):
        state["enabled"] = False
        state["epoch"] = int(state.get("epoch") or 1) + 1
        for row in state.get("paired") or []:
            if isinstance(row, dict):
                row["token"] = ""
    _update(root, change)


def allow(root, fingerprint):
    def change(state):
        if fingerprint in set(state.get("readonly") or []):
            raise ValueError(READ_ONLY)
        pending = [row for row in state.get("pending") or [] if row.get("fingerprint") == fingerprint]
        if not pending:
            raise ValueError("没有这台电脑的配对请求")
        alias = pending[-1].get("alias") or fingerprint
        state["pending"] = [row for row in state["pending"] if row.get("fingerprint") != fingerprint]
        state["paired"] = [row for row in state.get("paired") or [] if row.get("fingerprint") != fingerprint]
        state["paired"].append({
            "alias": alias, "fingerprint": fingerprint, "token": "", "epoch": state["epoch"],
            "paired_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    _update(root, change)


def revoke(root, fingerprint):
    if not windows_host():
        return _update(root, lambda state: peer_pairing.revoke(state, fingerprint))

    def change(state):
        state["paired"] = [row for row in state.get("paired") or [] if row.get("fingerprint") != fingerprint]
        state["pending"] = [row for row in state.get("pending") or [] if row.get("fingerprint") != fingerprint]
    _update(root, change)


def unblock(root, fingerprint):
    if windows_host():
        raise ValueError("Windows 收话机没有黑名单")
    _update(root, lambda state: peer_pairing.unblock(state, fingerprint))


def fingerprint_of(public_line, timeout=10):
    if len(public_line.splitlines()) != 1 or "\x00" in public_line:
        raise ValueError("需要单行 SSH 公钥")
    try:
        proc = subprocess.run(["ssh-keygen", "-lf", "-"], input=public_line.strip() + "\n",
                              encoding="utf-8", errors="replace", capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError("核对钥匙超时") from error
    if proc.returncode != 0:
        raise ValueError("钥匙格式不对")
    for part in proc.stdout.split():
        if part.startswith("SHA256:"):
            return part
    raise ValueError("钥匙格式不对")


def canonical(alias, fingerprint, request_id, member, text, purpose):
    fields = [alias, fingerprint, request_id, member, text, purpose]
    if any(not isinstance(field, str) or "\n" in field or "\r" in field for field in (alias, fingerprint, request_id, member, purpose)):
        raise ValueError("字段里不能换行")
    if not isinstance(text, str):
        raise ValueError("正文格式不对")
    if "\n" in text or "\r" in text:
        return b"fleet-host-send-v2\n" + json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()
    return ("fleet-host-send\n" + "\n".join(fields) + "\n").encode()


def sign(private_key, payload, timeout=10):
    try:
        proc = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", private_key, "-n", NAMESPACE],
            input=payload, capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError("钥匙签字超时") from error
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError("钥匙签不了字")
    return proc.stdout.decode()


def public_from_private(private_key, timeout=10):
    try:
        proc = subprocess.run(["ssh-keygen", "-y", "-f", private_key],
                              text=True, capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError("读取公钥超时") from error
    if proc.returncode != 0:
        raise ValueError("读不出公钥")
    return proc.stdout.strip()


def verify(public_line, fingerprint, payload, signature, *, scratch=None):
    if not signature.startswith("-----BEGIN SSH SIGNATURE-----"):
        return False
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        allowed = Path(directory) / "allowed"
        sig = Path(directory) / "sig"
        allowed.write_bytes(f'{fingerprint} namespaces="{NAMESPACE}" {public_line.strip()}\n'.encode())
        sig.write_bytes(signature.replace("\r\n", "\n").encode())
        try:
            proc = subprocess.run(
                ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", fingerprint, "-n", NAMESPACE, "-s", str(sig)],
                input=payload, capture_output=True, check=False, timeout=10)
        except subprocess.TimeoutExpired:
            return False
    return proc.returncode == 0


def _one_line(value, limit):
    text = value if isinstance(value, str) else ""
    text = text.strip()
    if not text or "\n" in text or "\r" in text or len(text) > limit:
        return None
    return text


def _remember(state, alias, fingerprint):
    state.setdefault("pending", [])
    state["pending"] = [row for row in state["pending"] if row.get("fingerprint") != fingerprint]
    state["pending"].append({
        "alias": alias, "fingerprint": fingerprint,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    if len(state["pending"]) > 20:
        state["pending"] = state["pending"][-20:]


def _paired(state, fingerprint):
    for row in state.get("paired") or []:
        if isinstance(row, dict) and row.get("fingerprint") == fingerprint:
            return row
    return None


def valid_token(state, row, token):
    saved = row.get("token") if row else None
    return bool(saved and isinstance(token, str) and token.isascii()
                and row.get("epoch") == state.get("epoch") and hmac.compare_digest(token, saved))


def _issue(state, row):
    saved = row.get("token") or ""
    if isinstance(saved, str) and saved and row.get("epoch") == state.get("epoch"):
        return saved
    token = hashlib.sha256(os.urandom(32)).hexdigest()
    row["token"] = token
    row["epoch"] = state.get("epoch")
    return token


def _log(root, member, alias, result):
    alias = "".join(ch for ch in alias if ch not in "\t\r\n")[:40] or "mac"
    member = "".join(ch for ch in member if ch not in "\t\r\n")[:80]
    result = "".join(ch for ch in result if ch not in "\t\r\n")[:80]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = os.path.join(root, "dispatch.log")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{stamp}\t{member}\tremote:{alias}\t{result}\n")


def _recent(state, alias, member, result):
    state.setdefault("recent", [])
    state["recent"].append({
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "alias": alias, "member": member, "result": result,
    })
    state["recent"] = state["recent"][-30:]


def _roster(root, *, own_only=False):
    """Read a checked delivery roster. None means the isolation guard refused the path."""
    default = os.path.join(root, "fleet-table.json")
    configured = os.environ.get("FLEET_TABLE")
    candidate = default if own_only else configured or default
    entry = "host_send._own_roster" if own_only else "host_send._roster"
    path = isolation_guard.roster_path(candidate, entry, dict(os.environ, FLEET_HOME=str(root)))
    if path is None:
        return None
    if own_only and configured and os.path.realpath(configured) != os.path.realpath(path):
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def attach_host_members(payload, table):
    """主机看板上补出 WezTerm，以及明说接不了的终端。不猜。"""
    if not isinstance(table, dict):
        return
    members = payload.setdefault("members", [])
    have = {row.get("key") for row in members if isinstance(row, dict)}
    for key, row in table.items():
        if not key or str(key).startswith("_") or key in have or not isinstance(row, dict):
            continue
        backend = row.get("backend")
        if backend not in HOST_BACKENDS:
            continue
        item = {
            "key": key, "name": row.get("name") or key,
            "role": row.get("role") or "crew", "backend": backend, "live": None,
        }
        if backend in UNUSABLE:
            item["terminal_note"] = UNSUPPORTED
        members.append(item)


def _keyword(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("没有要发的话")
    return lines[-1][-48:]


def say_problem(text):
    """Same limits the Mac window uses before a colleague message is sent."""
    if not isinstance(text, str) or not text.strip():
        return "没有要发的话"
    if len(text.encode("utf-8")) > SAY_LIMIT:
        return "这句话太长（超过 4000 字节），未发送"
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        return "这句话里有不能发的控制符，未发送"
    return None


def delivery_mode():
    """Where a tunneled sentence lands on this host. Delivery and the board snapshot both read only this.

    "secretary": always this host's own secretary (every Mac, and any host without FLEET_HOST_SEND=1).
    "member": the listed member the sender picked (the Windows host that set FLEET_HOST_SEND=1).
    """
    return "member" if os.environ.get("FLEET_HOST_SEND") == "1" else "secretary"


def colleague_member(member):
    return member == SECRETARY_MARK or (
        isinstance(member, str) and member.startswith(SECRETARY_MARK + ":"))


def _secretaries(roster):
    found = []
    if not isinstance(roster, dict):
        return found
    for key, row in roster.items():
        if not key or str(key).startswith("_") or not isinstance(row, dict) or "import_token" in row:
            continue
        if row.get("role") == "secretary":
            found.append((str(key), row))
    return found


def resolve_secretary(roster, member):
    """Pick the one current secretary. A registered key breaks a tie; anything else is none."""
    chosen = ""
    if member.startswith(SECRETARY_MARK + ":"):
        chosen = member[len(SECRETARY_MARK) + 1:]
    rows = _secretaries(roster)
    if chosen:
        rows = [item for item in rows if item[0] == chosen]
    if len(rows) != 1:
        return None
    return rows[0]


def plain_alias(alias):
    """No control characters (C0, DEL, C1). Header brackets are filtered by colleague_header."""
    return not any(ord(ch) < 32 or 0x7f <= ord(ch) <= 0x9f for ch in alias)


def header_name(alias):
    """The name shown inside a colleague header: no control characters and no header brackets."""
    return "".join(ch for ch in (alias or "") if plain_alias(ch) and ch not in "【】")[:40] or "同事"


def colleague_header(alias, text):
    return f"【同事书记·{header_name(alias)}】\n{text}"


SELF_ALIAS_LIMIT = 40


def self_alias(home):
    """本机对外称呼: the name every announce and signature carries, read fresh on each send.

    $FLEET_HOME/peers/self.json {"alias"} (the App writes it), trimmed, 1-40 characters, no control
    characters. With no valid alias, headers use 同事. Card names identify peers on this Mac."""
    alias = ""
    if home:
        try:
            value = json.loads((Path(home) / "peers" / "self.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            value = None
        raw = value.get("alias") if isinstance(value, dict) else None
        alias = raw.strip() if isinstance(raw, str) else ""
    if alias and len(alias) <= SELF_ALIAS_LIMIT and plain_alias(alias):
        return alias
    return header_name("")


def terminal_blocker(row):
    """Refuse a secretary who has no verified terminal, or only a bare command left."""
    backend = row.get("backend")
    if backend == "iterm":
        ident = row.get("iterm")
        if not isinstance(ident, str) or not ident.strip():
            return "缺少会话号"
        return None
    if backend in ("tmux", "wezterm"):
        return None
    return "只剩命令行，没有可投递的终端"


def fp8_of(fingerprint):
    text = fingerprint or ""
    if text.startswith("SHA256:"):
        text = text[7:]
    return text[:8]


def outcome_code(result):
    code = result.get("code") if isinstance(result, dict) else ""
    if code == "not_paired":
        reason = result.get("reason")
        return {"not_authorized": "NOT_AUTHORIZED", "revoked": "REVOKED"}.get(reason, "NOT_PAIRED")
    if code == "off":
        return "OFF"
    if code == "no_secretary":
        return "NO_SECRETARY"
    if code == "test_isolation_blocked":
        return isolation_guard.BLOCKED
    if code in ("sent", "duplicate"):
        word = str(result.get("result") or "").split()
        word = word[0] if word else ""
        if word in ("DELIVERED", "ALREADY_DELIVERED"):
            return "DELIVERED"
        if word == "QUEUED":
            return "QUEUED"
        if word.startswith("UNCONFIRMED"):
            return "UNCONFIRMED"
    return "INVALID"


def _lock_before(handle, until):
    """Take the lock without blocking, retrying until the time.monotonic() deadline; TimeoutError after."""
    while True:
        try:
            acquire_lock(handle, wait=False)
            return
        except OSError:
            if time.monotonic() >= until:
                raise TimeoutError("记录被占用") from None
            time.sleep(0.05)


def append_peer_log(root, *, direction, peer_id, alias, fingerprint, request_id, code, preview, until=None, app_version=None):
    """One truncated correspondence row. Tokens, keys and the rest of the body stay out.

    With until, the lock is waited for only until that deadline and TimeoutError leaves the row out."""
    row = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dir": direction if direction in ("out", "in", "report_in", "report_out", "push") else "in",
        "peer_id": str(peer_id or ""),
        "alias": "".join(ch for ch in str(alias or "") if ch not in "\r\n")[:40],
        "fp8": fp8_of(fingerprint),
        "request_id": str(request_id or "")[:64],
        "code": str(code or "")[:40],
        "preview": str(preview or "")[:80],
        "chat": True,  # This build keeps the sentence in a conversation record; only 1407 rows are imported.
    }
    if direction == "push" and public_version(app_version):
        row["app_version"] = app_version
    directory = Path(root) / "peers"
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    path = directory / "log.jsonl"
    line = json.dumps(row, ensure_ascii=False) + "\n"
    with (directory / "log.lock").open("a+b") as lock:
        if until is None:
            acquire_lock(lock)
        else:
            _lock_before(lock, until)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(path, 0o600)
        try:
            rows = path.read_bytes().splitlines(keepends=True)
            if len(rows) > PEER_LOG_ROWS:
                atomic_write(path, b"".join(rows[-PEER_LOG_ROWS:]))
        except OSError:
            pass  # A failed trim leaves the appended log as it was.


def public_version(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value) else None


def installed_release():
    """只在程序包内读取本机版本和构建号。"""
    scripts = Path(os.environ.get("FLEET_SCRIPTS_DIR") or Path(__file__).resolve().parents[1]).resolve()
    contents = scripts.parent.parent
    if scripts.parent.name != "Resources" or contents.name != "Contents":
        return None, None
    try:
        with open(contents / "Info.plist", "rb") as handle:
            value = plistlib.load(handle)
    except (OSError, ValueError, ExpatError):
        return None, None
    text = value.get("CFBundleVersion") if isinstance(value, dict) else None
    text = text.strip() if isinstance(text, str) else ""
    if not (text.isascii() and text.isdigit()) or not 0 < int(text) <= BUILD_LIMIT:
        return None, None
    return int(text), public_version(value.get("CFBundleShortVersionString"))


def installed_build():
    return installed_release()[0]


def push_inbox_id(fingerprint):
    if not isinstance(fingerprint, str) or not peer_pairing.FINGERPRINT.fullmatch(fingerprint):
        raise ValueError("上游指纹格式有误")
    return "SHA256-" + base64.b64decode(fingerprint[7:] + "=", validate=True).hex()


def push_storage(root, exit_name, *paths):
    """Return the private scratch root in tests, or None for the regular storage rules."""
    env = dict(os.environ, FLEET_HOME=str(root))
    if not isolation_guard.is_test_instance(env):
        return None
    private = isolation_guard.private_root(env)
    for path in (paths or (root,)):
        if private is None or not Path(os.path.realpath(path)).is_relative_to(private):
            isolation_guard.refuse(exit_name, str(path), "推送测试的文件只在本实例私有目录内")
            raise PermissionError(isolation_guard.BLOCKED)
    return private


def _push_inbox_storage(root, exit_name):
    return push_storage(root, exit_name, Path(root) / "peer-inbox", state_path(root) + ".lock")


@contextlib.contextmanager
def push_inbox(root, name, *, create=False):
    if not PUSH_INBOX_ID.fullmatch(name):
        raise ValueError("收包目录格式有误")
    parent = Path(root).resolve() / "peer-inbox"
    if create:
        parent.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent_fd = os.open(parent, flags)
    try:
        if create:
            os.fchmod(parent_fd, 0o700)
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, mode=0o700, dir_fd=parent_fd)
        fd = os.open(name, flags, dir_fd=parent_fd)
        try:
            if create:
                os.fchmod(fd, 0o700)
            yield parent / name, fd
        finally:
            os.close(fd)
    finally:
        os.close(parent_fd)


def _remove_package(fd, filename):
    try:
        os.unlink(filename, dir_fd=fd)
    except (FileNotFoundError, IsADirectoryError):
        pass


def _clean_packages(fd, *, keep=None, replace=False, finished=None, now=None):
    cutoff = (time.time() if now is None else now) - PUSH_PACKAGE_TTL
    for filename in os.listdir(fd):
        if filename == keep or not PUSH_PACKAGE_NAME.fullmatch(filename):
            continue
        try:
            info = os.stat(filename, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if replace or filename == finished or info.st_mtime <= cutoff:
            _remove_package(fd, filename)


def _sweep_packages(root, request_id, answer):
    # A malformed pending file is still a pending request. Leave the inbox alone until the App resolves it.
    if request_id == "":
        return
    keep = request_id + ".zip" if request_id and PUSH_REQUEST_ID.fullmatch(request_id) else None
    answered = answer.get("request_id") if answer and answer.get("code") in PUSH_TERMINAL else None
    finished = answered + ".zip" if isinstance(answered, str) and PUSH_REQUEST_ID.fullmatch(answered) else None
    parent = Path(root).resolve() / "peer-inbox"
    try:
        names = os.listdir(parent) if not parent.is_symlink() else []
    except FileNotFoundError:
        return
    for name in names:
        if PUSH_INBOX_ID.fullmatch(name) and not _upload_active(root, name):
            with contextlib.suppress(OSError):
                with push_inbox(root, name) as (_, fd):
                    _clean_packages(fd, keep=keep, finished=finished)


def _package_version(package, build):
    # 只读校验过的包里的一小份清单，不解压文件。旧包缺字段仍按构建号显示。
    try:
        with zipfile.ZipFile(package) as archive:
            entry = archive.getinfo("Fleet.app/Contents/Info.plist")
            if not 0 < entry.file_size <= LOCAL_JSON_BYTES:
                return None
            with archive.open(entry) as stream:
                info = plistlib.loads(stream.read(LOCAL_JSON_BYTES + 1))
            if isinstance(info, dict) and info.get("CFBundleVersion") == str(build):
                return public_version(info.get("CFBundleShortVersionString"))
    except (KeyError, ValueError, OSError, RuntimeError, ExpatError, zipfile.BadZipFile, zlib.error):
        pass
    return None


def _verified_package(fd, filename, order):
    sha256 = order["sha256"]
    if not isinstance(sha256, str) or not PUSH_DIGEST.fullmatch(sha256):
        return None
    try:
        before = os.stat(filename, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= PUSH_MAX_BYTES:
            return None
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(filename, flags, dir_fd=fd), "rb") as package:
            package_fd = package.fileno()
            opened = os.fstat(package_fd)
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                return None
            digest = hashlib.sha256()
            remaining = before.st_size
            while remaining:
                block = package.read(min(remaining, 1024 * 1024))
                if not block:
                    return None
                digest.update(block)
                remaining -= len(block)
            after = os.stat(filename, dir_fd=fd, follow_symlinks=False)
            expected = before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
            actual = after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
            if actual != expected or digest.hexdigest() != sha256:
                return None
            os.fchmod(package_fd, 0o600)
            result = {"build": order["build"], "sha256": sha256}
            version = _package_version(package, order["build"])
            if version:
                result["version"] = version
            return result
    except OSError:
        return None


def push_order(text):
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    if "url" in value or value == {"stage": "upload"}:
        return {"stage": "legacy"}
    if set(value) != {"build", "sha256", "file"}:
        return None
    build = value["build"]
    return value if type(build) is int and 0 < build <= BUILD_LIMIT else None


def _push_file(root, name):
    """(request_id, value) of one push file; ("", None) for anything unreadable, (None, None) when absent."""
    path = Path(root) / name
    try:
        if not os.path.lexists(path):
            return None, None
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LOCAL_JSON_BYTES:
            return "", None
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError, UnicodeError):
        return "", None
    if not isinstance(value, dict) or not isinstance(value.get("request_id"), str):
        return "", None
    return value["request_id"], value


def _push_reply(answer):
    code = answer.get("code")
    reason = answer.get("reason") if isinstance(answer.get("reason"), str) else None
    if code == "failed":
        return {"ok": False, "code": "failed", "reason": reason or "unknown", "text": "对方没装上"}
    return {"ok": True, "code": code, "reason": reason, "text": ""}


def _push_answer(root, request_id):
    """The App's answer to this very request as a reply, or None while it has written none."""
    answered, answer = _push_file(root, PUSH_RESULT)
    if answered == request_id and answer.get("code") in PUSH_ANSWERS:
        return _push_reply(answer)
    return None


def _push_failed(reason, text):
    return {"ok": False, "code": "failed", "reason": reason, "text": text}


def upload_payload(alias, fingerprint, request_id, build, sha256, size):
    text = json.dumps(dict(build=build, sha256=sha256, size=size), separators=(",", ":"), sort_keys=True)
    return canonical(alias, fingerprint, request_id, "", text, "upload")


def _upload_fields(headers):
    lengths = headers.get_all("Content-Length", [])
    encoded = headers.get_all(UPLOAD_HEADER, [])
    if (headers.get_all("Transfer-Encoding") or len(lengths) != 1 or len(encoded) != 1
            or not re.fullmatch(r"[0-9]{1,10}", lengths[0]) or len(encoded[0]) > 16384):  # 非端口：首段字节上限
        raise ValueError("收包请求缺少有效的长度或签名头")
    length = int(lengths[0])
    if not 0 < length <= PUSH_MAX_BYTES:
        raise ValueError("安装包大小不在允许范围内")
    order = json.loads(base64.b64decode(encoded[0], validate=True))
    if not isinstance(order, dict) or order.keys() != {
        "alias", "fingerprint", "public_key", "request_id", "build", "sha256", "size", "purpose", "signature", "token",
    }:
        raise ValueError("收包签名字段不全")
    for name in ("alias", "fingerprint", "public_key", "request_id", "sha256", "signature", "token"):
        if not isinstance(order[name], str):
            raise ValueError("收包签名字段有误")
    alias, public = order["alias"], order["public_key"]
    if (order["purpose"] != "upload" or not 0 < len(alias) <= 40 or not plain_alias(alias)
            or not PUSH_REQUEST_ID.fullmatch(order["request_id"]) or not PUSH_DIGEST.fullmatch(order["sha256"])
            or type(order["build"]) is not int or not 0 < order["build"] <= BUILD_LIMIT
            or type(order["size"]) is not int or not 0 < order["size"] <= PUSH_MAX_BYTES
            or not re.fullmatch(r"[A-Za-z0-9@._-]+ [A-Za-z0-9+/=]+", public)
            or not peer_pairing.FINGERPRINT.fullmatch(order["fingerprint"])
            or authorized_keys.line_fingerprint(public.encode("ascii")) != order["fingerprint"]):
        raise ValueError("收包签名字段有误")
    return order, length


def _upload_active(root, name):
    with _UPLOAD_LOCK:
        return (Path(root).resolve(), name) in _ACTIVE_UPLOADS


def _stream_upload(handler, fd, order, until):
    request_id = order["request_id"]
    part, final = f".{request_id}.part", f"{request_id}.zip"
    digest = hashlib.sha256()
    remaining = order["size"]
    keep_partial = False
    timeout = handler.connection.gettimeout()
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(part, flags, 0o600, dir_fd=fd), "wb") as package:
            os.fchmod(package.fileno(), 0o600)
            if handler.headers.get("Expect", "").lower() == "100-continue":
                handler.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            while remaining:
                budget = until - time.monotonic()
                if budget <= 0:
                    raise TimeoutError()
                handler.connection.settimeout(min(budget, UPLOAD_READ_TIMEOUT))
                try:
                    block = handler.rfile.read1(min(remaining, UPLOAD_CHUNK))
                except ConnectionError:
                    keep_partial = True  # The next authorized upload clears an interrupted stream.
                    return _push_failed("bad_package", "安装包传输中断")
                if not block:
                    return _push_failed("bad_package", "安装包长度不符")
                package.write(block)
                digest.update(block)
                remaining -= len(block)
            if digest.hexdigest() != order["sha256"]:
                return _push_failed("bad_package", "安装包校验不符")
            package.flush()
            os.fsync(package.fileno())
        if time.monotonic() >= until:
            raise TimeoutError()
        os.replace(part, final, src_dir_fd=fd, dst_dir_fd=fd)
        return {"ok": True}
    finally:
        handler.connection.settimeout(timeout)
        if not keep_partial:
            _remove_package(fd, part)


def receive_upload(handler, root, until):
    try:
        order, length = _upload_fields(handler.headers)
    except (ValueError, RecursionError):
        return _push_failed("upload_denied", "收包请求的长度或签名头有误")
    fingerprint = order["fingerprint"]
    public = order["public_key"]
    name = push_inbox_id(fingerprint)
    slot = (Path(root).resolve(), name)
    try:
        scratch = _push_inbox_storage(root, "host_send.receive_upload")
        with contextlib.ExitStack() as resources:
            with _lock(root, until, confined=scratch is not None):
                state = _read_file(root) or _blank()
                keys = authorized_keys.load()[1]
                row = _paired(state, fingerprint)
                if (not state.get("enabled") or fingerprint in (state.get("readonly") or [])
                        or peer_pairing.check(state, fingerprint, keys) or not valid_token(state, row, order["token"])):
                    return _push_failed("upload_denied", "对方没有允许这把钥匙传包")
                payload = upload_payload(order["alias"], fingerprint, order["request_id"],
                                         order["build"], order["sha256"], order["size"])
                if not verify(public, fingerprint, payload, order["signature"], scratch=scratch):
                    return _push_failed("upload_denied", "收包签名错了")
                if time.monotonic() >= until:
                    raise TimeoutError()
                if length != order["size"]:
                    return _push_failed("bad_package", "安装包长度不符")
                pending, request = _push_file(root, PUSH_REQUEST)
                if pending == "" or (request and request.get("fingerprint") == fingerprint):
                    return _push_failed("busy", "这个上游还有一笔推送没处理完")
                if order["request_id"] in (state.get("seen") or {}):
                    return _push_failed("upload_denied", "这个请求号已经用过")
                with _UPLOAD_LOCK:
                    if slot in _ACTIVE_UPLOADS or len(_ACTIVE_UPLOADS) >= 2:
                        return _push_failed("busy", "收包正在忙")
                    _ACTIVE_UPLOADS.add(slot)
                resources.callback(_release_upload, slot)
                _, fd = resources.enter_context(push_inbox(root, name, create=True))
                _clean_packages(fd, replace=True)
            return _stream_upload(handler, fd, order, until)
    except (socket.timeout, TimeoutError):
        return _push_failed("upload_timeout", "接收安装包超过限时")
    except (OSError, ValueError, TypeError):
        return _push_failed("upload_denied", "对方没有收下安装包")


def _release_upload(slot):
    with _UPLOAD_LOCK:
        _ACTIVE_UPLOADS.remove(slot)


class _PushWait:
    """A request filed for the App; its answer is awaited outside the state lock."""

    def __init__(self, request_id):
        self.request_id = request_id


def _push_gate(root, state, row, fingerprint, alias, request_id, token, order):
    """Under the state lock: check the upstream, then file the request or reuse what this request already has."""
    if row is None:
        _remember(state, alias, fingerprint)
        return _fail("not_paired", NOT_PAIRED)
    if not state.get("enabled"):
        return _fail("off", PORT_OFF)
    if not valid_token(state, row, token):
        return _fail("stale", STALE)
    seen = state.setdefault("seen", {})
    previous = seen.get(request_id)
    if previous is not None:
        if previous.get("fingerprint") != fingerprint or previous.get("result") != "update":
            return _fail("bad_request", "这个请求号已经用过")
        reply = _push_answer(root, request_id)
        if reply is not None:
            return reply
        if _push_file(root, PUSH_REQUEST)[0] == request_id:
            return _PushWait(request_id)
        # The App writes its answer before it removes the request, so a request just gone may just be answered.
        reply = _push_answer(root, request_id)
        if reply is not None:
            return reply
        return _push_failed("unknown", "这笔推送的结果已被后来的推送盖掉，查不到了")
    pending, _ = _push_file(root, PUSH_REQUEST)
    if pending is not None:
        return _push_failed("busy", "对方还有一笔推送没处理完")
    name = push_inbox_id(fingerprint)
    if _upload_active(root, name):
        return _push_failed("busy", "对方正在接收这个上游的安装包")
    filename = request_id + ".zip"
    try:
        with push_inbox(root, name) as (directory, fd):
            package = _verified_package(fd, filename, order) if order["file"] == filename else None
            if package is None:
                _remove_package(fd, filename)
                return _push_failed("bad_package", "对方没有收到可核验的安装包")
            local = installed_build()
            if local is not None and local >= order["build"]:
                _remove_package(fd, filename)
                return {"ok": True, "code": "up_to_date", "reason": None, "text": ""}
            _clean_packages(fd, replace=True, keep=filename)
            request = {
                "request_id": request_id, "alias": row.get("alias") or alias, "fingerprint": fingerprint,
                "path": str(directory / filename), **package,
                "requested_at": _stamp(),
            }
            atomic_write(Path(root) / PUSH_REQUEST, json.dumps(request, ensure_ascii=False).encode("utf-8"))
    except OSError:
        return _push_failed("bad_package", "对方没有收到可核验的安装包")
    seen[request_id] = {"fingerprint": fingerprint, "result": "update", "at": _stamp()}
    _keep_seen(seen)
    return _PushWait(request_id)


def sweep_push_packages(root):
    if not os.path.lexists(Path(root) / "peer-inbox"):
        return
    try:
        scratch = _push_inbox_storage(root, "host_send.sweep_push_packages")
    except PermissionError:
        return
    with _lock(root, confined=scratch is not None):
        pending, _ = _push_file(root, PUSH_REQUEST)
        _, answer = _push_file(root, PUSH_RESULT)
        _sweep_packages(root, pending, answer)


def watch_push_packages(root):
    """Reap packages whose App answer arrived after the sender left, or whose retention expired."""
    while True:
        try:
            sweep_push_packages(root)
        except OSError as error:
            sys.stderr.write(f"peer package cleanup failed ({type(error).__name__})\n")
        time.sleep(30)


def _await_push(root, request_id):
    """Only an answer the App wrote for this very request id counts; none in time is no_answer, never prompted."""
    deadline = time.monotonic() + PUSH_WAIT
    while True:
        reply = _push_answer(root, request_id)
        if reply is not None:
            return reply
        if time.monotonic() >= deadline:
            return _push_failed("no_answer", "对方 Starfix 没有及时弹出；请求留在对方，打开 Starfix 后会弹")
        time.sleep(0.2)


def _keep_seen(seen):
    if not windows_host():
        cutoff = datetime.now(timezone.utc).timestamp() - SEEN_SECONDS
        for old in [key for key, entry in seen.items() if _seen_time(entry) < cutoff]:
            seen.pop(old, None)
    limit = 2000 if windows_host() else SEEN_LIMIT
    if len(seen) > limit:
        for old in list(seen)[:len(seen) - limit]:
            seen.pop(old, None)


def _seen_time(entry):
    stamp = entry.get("at") if isinstance(entry, dict) else None
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return float("inf")  # Without a time it is kept until the count limit removes it.


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record_inbound(root, fingerprint, request_id, owner, text, word):
    """The colleague's sentence in this side's conversation record, once it may have reached the secretary."""
    import peer_chat
    state, reason = ("delivered", None) if word in ("DELIVERED", "ALREADY_DELIVERED") else \
        ("delivered", "queued_at_target") if word == "QUEUED" else ("unconfirmed", None)
    with peer_chat.open_chat(root, peer_pairing.peer_id(fingerprint)) as chat:
        chat.add(request_id, "in", "peer_owner" if owner else "peer_secretary", text, state, reason)


def _own_roster(root):
    """The roster under this fleet home and nothing else. A FLEET_TABLE naming any other file gives no
    secretary, so a board on an isolated home never falls back to another fleet's roster."""
    return _roster(root, own_only=True)


def notify_secretary(root, text, alias):
    """One line to this side's secretary; best effort, the conversation note is the record."""
    picked = resolve_secretary(_own_roster(root), SECRETARY_MARK)
    if picked is None or terminal_blocker(picked[1]):
        return
    key, target = picked
    try:
        deliver(root, dict(target, key=key), text, alias)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


def _new_upstream(root, fingerprint, alias):
    """Record an automatic pairing in the conversation and notify the local secretary."""
    import peer_chat
    fp8 = fp8_of(fingerprint)
    with peer_chat.open_chat(root, peer_pairing.peer_id(fingerprint)) as chat:
        chat.note("auto_paired", alias=alias, fp8=fp8)
    text = f"【外舰提示】新上游 {header_name(alias)}（{fp8}）已自动配对，不认识就去设置里撤销"
    if NOTICE_IN_BACKGROUND:
        threading.Thread(target=notify_secretary, args=(root, text, alias), name="peer-new-upstream",
                         daemon=True).start()
    else:
        notify_secretary(root, text, alias)


def deliver_tmux(root, row, text, alias):
    source = "remote:" + "".join(ch for ch in alias if ch not in "\t\r\n")[:40]
    return deliver_terminal(root, row, text, source, member_vendor(row))


def deliver_terminal(root, row, text, source, vendor, delivery_id=None):
    scripts = Path(os.environ.get("FLEET_SCRIPTS_DIR") or Path(__file__).resolve().parents[1])
    vendor = {"claude": "Claude", "codex": "Codex", "cursor-agent": "Cursor", "agy": "agy"}.get(
        (vendor or "").casefold(), vendor)
    flags = {"Claude": ["--queue-ok"], "Codex": ["--codex"], "agy": ["--queue-ok"]}.get(vendor, [])
    if row.get("backend") == "iterm":
        if not row.get("iterm"):
            return "FAILED", "缺少会话号"
        args = [scripts / "send-to-session.sh", "--verbatim", *flags, row["iterm"]]
    else:
        session = row.get("session")
        target = session if isinstance(session, str) and session.strip() else row["key"]
        args = [scripts / "send-to-tmux.sh", *flags, "--", target]
    env = dict(os.environ, FLEET_HOME=str(root), FLEET_DISPATCH_SOURCE=source, FLEET_TARGET_VENDOR=vendor or "")
    env.pop("FLEET_ROOM", None)
    if delivery_id:
        env["FLEET_DELIVERY_ID"] = delivery_id
    env.setdefault("FLEET_SEND_WAIT", "8")
    if row.get("backend") == "iterm":
        blocked = isolation_guard.check_iterm_runner("host_send.deliver_terminal", row["iterm"], args[0], env)
    else:
        blocked = isolation_guard.check_tmux("host_send.deliver_terminal", target,
                                             isolation_guard.fleet_tmux_options(env), env)
    if blocked:
        return isolation_guard.BLOCKED, blocked
    proc = subprocess.run(["bash", *args, text, _keyword(text)], capture_output=True, text=True, env=env,
                          timeout=int(env["FLEET_SEND_WAIT"]) + 30, check=False)
    line = next((item.strip() for item in proc.stdout.splitlines()
                 if item.strip() and item.strip() not in ("STEP1_OK", "STEP2_OK")), "")
    word = line.split()[0] if line else "UNCONFIRMED"
    if proc.returncode and word in ("QUEUED", "DELIVERED", "ALREADY_DELIVERED"):
        word = "UNCONFIRMED"
    return word, line or "没送到"


def deliver_wezterm(root, row, text, alias):
    from wezterm_backend import send_member
    try:
        word = send_member(root, row, text)
    except (OSError, ValueError, subprocess.SubprocessError):
        word = "UNCONFIRMED"
    _log(root, row["key"], alias, word)
    return word, word


def deliver(root, row, text, alias):
    backend = row.get("backend")
    if backend in UNUSABLE:
        return "UNSUPPORTED", UNSUPPORTED
    if backend == "wezterm":
        return deliver_wezterm(root, row, text, alias)
    if backend == "tmux":
        return deliver_tmux(root, row, text, alias)
    if backend == "iterm":
        source = "remote:" + "".join(ch for ch in alias if ch not in "\t\r\n")[:40]
        return deliver_terminal(root, row, text, source, member_vendor(row))
    return "UNSUPPORTED", UNSUPPORTED


def _fail(code, text):
    return {"ok": False, "code": code, "text": text}


def handle(root, body, sender=None, app=True):
    if not isinstance(body, dict) or set(body) - FIELDS:
        return _fail("bad_request", "只接受给某位成员发一句话")
    action = body.get("action")
    if action not in ACTIONS:
        return _fail("bad_request", "只接受给某位成员发一句话")
    if action == "update" and (not app or windows_host()):
        # Only the Mac App shows and installs a pushed update; a Windows host board has none, so nothing is filed.
        return _fail("unsupported", WINDOWS_NO_UPDATE)
    alias = _one_line(body.get("alias"), 40)
    public = body.get("public_key") if isinstance(body.get("public_key"), str) else ""
    signature = body.get("signature") if isinstance(body.get("signature"), str) else ""
    request_id = _one_line(body.get("request_id"), 64)
    member = body.get("member") if isinstance(body.get("member"), str) else ""
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    token = body.get("token") if isinstance(body.get("token"), str) else ""
    mac = not windows_host()
    # send-owner signs that the colleague's owner wrote the sentence; a Windows host keeps the 1407 purposes.
    purposes = ("send", "read", "update", "send-owner") if mac else ("send", "read", "update")
    purpose = body.get("purpose") if body.get("purpose") in purposes else None
    if not alias or not public or not signature or not request_id or purpose is None:
        return _fail("bad_request", "发话缺了该有的字段")
    if purpose == "send-owner" and action != "send":
        return _fail("bad_request", "负责人标记只用于发话")
    owner = purpose == "send-owner"
    if (action == "update") != (purpose == "update"):
        # The purpose is signed, so a signed sentence can never be replayed as an update or back.
        return _fail("bad_request", "推送更新要单独签字")
    if not plain_alias(alias):
        return _fail("bad_request", "称呼里有不能用的字符")
    order = None
    if action == "send":
        problem = say_problem(text)
        if problem:
            return _fail("bad_request", problem)
    elif action == "update":
        order = push_order(text)
        if order is None:
            return _fail("bad_request", "推送的包资料或版本号不对")
        if order.get("stage") == "legacy":
            return _fail("unsupported", "对方的 Starfix 还不支持这版传包")
        if not PUSH_REQUEST_ID.fullmatch(request_id):
            return _fail("bad_request", "推送的请求号不对")
    elif any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        return _fail("bad_request", "这句话里有不能发的控制符")
    elif len(text) > LOCAL_JSON_BYTES:  # The HTTP request, including its signature, must fit in 64 KiB.
        return _fail("bad_request", "这句话太长")
    try:
        fingerprint = fingerprint_of(public)
        payload = canonical(alias, fingerprint, request_id, member, text, purpose)
    except ValueError as error:
        return _fail("bad_request", str(error))
    scratch = None
    try:
        if action == "update":
            scratch = _push_inbox_storage(root, "host_send.handle_update")
        elif action == "announce" and mac:
            scratch = push_storage(root, "host_send.handle_announce", state_path(root) + ".lock")
    except PermissionError:
        return _fail("test_isolation_blocked", isolation_guard.BLOCKED)
    if not verify(public, fingerprint, payload, signature, scratch=scratch):
        return _fail("bad_request", "钥匙对不上")
    # Read once per request, outside the state lock; a Windows host never reads it (1407 pairing).
    keys = authorized_keys.load()[1] if mac else frozenset()
    fresh = []

    def finish(state):
        trusted = False

        def note(result, shown=None):
            if action == "send":
                # Only a sentence whose token was verified records its body; any earlier reply keeps the code alone.
                append_peer_log(root, direction="in", peer_id="", alias=shown or alias,
                                fingerprint=fingerprint, request_id=request_id,
                                code=outcome_code(result), preview=text if trusted else "")
            return result

        if fingerprint in set(state.get("readonly") or []):
            return _fail("readonly", READ_ONLY)
        if purpose == "read":
            state.setdefault("readonly", []).append(fingerprint)
            state["paired"] = [row for row in state.get("paired") or [] if row.get("fingerprint") != fingerprint]
            state["pending"] = [row for row in state.get("pending") or [] if row.get("fingerprint") != fingerprint]
            return _fail("readonly", READ_ONLY)
        if mac:
            row, refused, created = peer_pairing.gate(state, fingerprint, alias, keys)
            if refused is not None:
                if action == "send":
                    _log(root, member, alias, outcome_code(refused))
                return note(refused)
            if created:
                fresh.append(alias)
            elif row.get("alias") != alias and alias == header_name(alias):
                # Signed with this request, past the blacklist and authorized_keys: the newest outward name
                # shows here, so a 1407 pairing made under a card's name takes the real one. A name that
                # header_name would change (control characters, 【】, over 40) keeps the old one.
                row["alias"] = alias
        else:
            row = _paired(state, fingerprint)
        if action == "announce":
            if row is None:
                _remember(state, alias, fingerprint)
                return _fail("not_paired", NOT_PAIRED)
            if not state.get("enabled"):
                return _fail("off", PORT_OFF)
            issued = _issue(state, row)
            return {"ok": True, "code": "paired", "token": issued, "text": ""}
        if action == "update":
            return _push_gate(root, state, row, fingerprint, alias, request_id, token, order)
        if not member:
            return note(_fail("bad_request", "要写明发给谁、发什么"))
        seen = state.setdefault("seen", {})
        if request_id in seen:
            previous = seen[request_id]
            if previous.get("fingerprint") != fingerprint:
                return note(_fail("bad_request", "这个请求号已经用过"))
            return note({"ok": True, "code": "duplicate", "result": previous.get("result") or "", "text": "这句话已经发过"})
        if row is None:
            _remember(state, alias, fingerprint)
            _log(root, member, alias, "NOT_PAIRED")
            return note(_fail("not_paired", NOT_PAIRED))
        if not state.get("enabled"):
            _log(root, member, alias, "OFF")
            return note(_fail("off", PORT_OFF))
        if not valid_token(state, row, token):
            _log(root, member, alias, "STALE")
            return note(_fail("stale", STALE))
        trusted = True
        shown = row.get("alias") or alias
        roster = _roster(root)
        if roster is None:
            _log(root, member, alias, isolation_guard.BLOCKED)
            return note(_fail("test_isolation_blocked", isolation_guard.BLOCKED + " 测试实例的名册不在本测试目录下，未投递"))
        # Only the Windows host keeps the old any-listed-member delivery; a Mac
        # resolves every colleague sentence to its own secretary.
        if colleague_member(member) or delivery_mode() == "secretary":
            picked = resolve_secretary(roster, member)
            if picked is None:
                _log(root, member, shown, "NO_SECRETARY")
                return note(_fail("no_secretary", "对方还没有书记，或有多位却没指明是哪一位"), shown)
            key, target = picked
            target = dict(target, key=key)
            blocked = terminal_blocker(target)
            if blocked:
                _log(root, key, shown, "NO_TARGET")
                return note(_fail("bad_request", blocked), shown)
            if mac:
                import peer_chat
                deliver_text = peer_chat.framed(shown, owner, peer_pairing.peer_id(fingerprint), text)
            else:
                deliver_text = colleague_header(shown, text)
            deliver_name = shown
        else:
            target = roster.get(member)
            if member.startswith("wez-"):
                from wezterm_backend import member_for_key
                target = member_for_key(member) or target
            if not isinstance(target, dict):
                _log(root, member, alias, "NO_MEMBER")
                return note(_fail("bad_request", "清单里没有这个人"))
            key = member
            target = dict(target, key=member)
            deliver_text = text
            deliver_name = alias
        if target.get("backend") in UNUSABLE:
            _log(root, key, deliver_name, "UNSUPPORTED")
            _recent(state, alias, key, "UNSUPPORTED")
            return note(_fail("unsupported", UNSUPPORTED), deliver_name)
        send = sender or deliver
        if mac:
            # Claimed on disk before the terminal is touched: a board dying mid-delivery never types it twice.
            seen[request_id] = {"fingerprint": fingerprint, "result": "UNCONFIRMED", "at": _stamp()}
            _write(root, state)
        try:
            word, detail = send(root, target, deliver_text, deliver_name)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            word, detail = "UNCONFIRMED", str(error) or "没送到"
        if word == isolation_guard.BLOCKED:
            if mac:
                seen.pop(request_id, None)  # Refused before the terminal: drop the claim written above.
            _log(root, key, deliver_name, word)
            return note(_fail("test_isolation_blocked", detail), deliver_name)
        if mac and word in NOT_TYPED:
            seen.pop(request_id, None)  # Certainly not typed: the sender resends this same id later.
        else:
            seen[request_id] = {"fingerprint": fingerprint, "result": word}
            if mac:
                seen[request_id]["at"] = _stamp()
                _record_inbound(root, fingerprint, request_id, owner, text, word)
        _keep_seen(seen)
        _recent(state, deliver_name, key, word)
        return note({"ok": True, "code": "sent", "result": word, "text": detail}, deliver_name)

    try:
        outcome = _update(root, finish, confined=scratch is not None)
    except MigrationError as error:
        return _fail("bad_request", str(error))
    if fresh:
        _new_upstream(root, fingerprint, fresh[0])
    if isinstance(outcome, _PushWait):
        reply = _await_push(root, outcome.request_id)
        if reply["code"] in PUSH_TERMINAL:
            try:
                sweep_push_packages(root)
            except OSError:
                pass  # The board sweeps again even if an immediate cleanup cannot run.
        return reply
    return outcome


def json_bytes(payload, *, strict=False):
    return json.dumps(payload, ensure_ascii=False, allow_nan=not strict).encode("utf-8", errors="backslashreplace")


class BoardTransport(BaseHTTPRequestHandler):
    timeout = HEADER_READ_TIMEOUT

    def setup(self):
        # A real connection has settimeout, and setup applies the header timeout there.
        # Test stand-ins are not sockets; leaving the timeout unset lets them run.
        if not hasattr(self.request, "settimeout"):
            self.timeout = None
        super().setup()

    def handle_expect_100(self):
        # This route accepts the body only after its own authentication, even on an HTTP/1.1 handler.
        if urlparse(self.path).path == UPLOAD_ROUTE:
            return True
        return super().handle_expect_100()

    def management_write(self):
        return self.command == "POST" and urlparse(self.path).path != "/api/remote-send"

    def send_error(self, code, message=None, explain=None):
        if self.management_write():
            errors = {400: "invalid_request", 403: "read_only", 405: "method_not_allowed",
                      413: "request_too_large", 415: "unsupported_media_type"}
            return self._send_json_body({"error": errors.get(code, "request_failed")}, code)
        return super().send_error(code, message, explain)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/api/peer-outbox/ack":
            import peer_outbox
            return peer_outbox.serve(self, url)
        if url.path == UPLOAD_ROUTE:
            return self._peer_upload()
        if url.path == "/api/remote-send":
            if self.demo_read_only():
                return self._send_json_body({"error": "read_only"}, 403)
            # Mac and Windows both accept a tunneled sentence. Opening, pairing and
            # auto-install stay on the local owner entry and never travel through here.
            return self._remote_send()
        self.send_error(405)

    def do_PUT(self):
        self.send_error(405)

    def do_DELETE(self):
        self.send_error(405)

    def log_message(self, fmt, *args):
        return

    def local_host(self):
        port = self.server.server_port
        return self.headers.get('Host', '').lower() in ('localhost', '127.0.0.1',
                                                         f'127.0.0.1:{port}', f'localhost:{port}')

    def _send_json_body(self, payload, code=200):
        if self.management_write():
            try:
                body = json_bytes(payload, strict=True)
                if len(body) > LOCAL_JSON_BYTES:
                    code, body = 500, b'{"error":"response_too_large"}'
            except (TypeError, ValueError, OverflowError, RecursionError):
                code, body = 500, b'{"error":"invalid_response"}'
        else:
            body = json_bytes(payload)
        self._send(code, 'application/json; charset=utf-8', body)

    def _send_file(self, path, content_type):
        try:
            with open(path, 'rb') as handle:
                body = handle.read()
        except OSError:
            self.send_error(404)
            return
        self._send(200, content_type, body)

    def _remote_send(self):
        # 回环区分不了本机进程和 SSH 转发过来的连接，所以这里只收「发一句话」。
        # 打开、允许、撤掉不走这个口，只写在主机自己的文件里。
        body = self._read_json(same_origin=False)
        if body is None:
            return
        root = (self.paths or {}).get("root") or os.environ.get("FLEET_HOME") or ""
        self._send_json_body(handle(root, body, app=self.app_host()))

    def _peer_upload(self):
        self.close_connection = True
        root = (self.paths or {}).get("root")
        if (not root or not self.local_host() or self.client_address[0] not in ("127.0.0.1", "::1")
                or self.demo_read_only() or not self.app_host() or windows_host()
                or self.headers.get("Origin") is not None or self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site"):
            return self._send_json_body(_push_failed("upload_denied", "对方没有开放收包"), code=403)
        result = receive_upload(self, root, time.monotonic() + UPLOAD_DURATION)
        self._send_json_body(result)

    def app_host(self):
        """Whether a Starfix App runs beside this board. server.py also runs on a Windows host, which has none."""
        return os.name != "nt"

    def demo_read_only(self):
        return self.paths.get("demo") or marked_demo(self.paths.get("root"))

    def local_owner(self):
        # A TCP forward also arrives on loopback. The owner receives this
        # per-instance capability only through the mode-0600 discovery file.
        expected = getattr(self.server, "owner_token", None)
        provided = self.headers.get_all("X-Starfix-Owner", [])
        return bool(expected and self.local_host() and not self.demo_read_only()
                    and os.environ.get("FLEET_HOST_SEND") != "1"
                    and len(provided) == 1 and provided[0].isascii()
                    and hmac.compare_digest(provided[0], expected))

    def read_local_json(self, same_origin=True):
        if not self.local_owner():
            self.send_error(403)
            return
        return self._read_json(same_origin)

    def _read_limited(self, length):
        """Read one POST body. A stall or a drip past the deadline answers 408 and frees the thread.

        The upload route never calls this. It sets its own socket timeout around the stream.
        The saved timeout is the header timeout, and restoring it leaves that value in place.
        """
        previous = self.connection.gettimeout()
        deadline = time.monotonic() + BODY_READ_DEADLINE
        chunks = []
        got = 0
        try:
            while got < length:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self.connection.settimeout(min(BODY_READ_TIMEOUT, remaining))
                block = self.rfile.read1(min(length - got, 65536))
                if not block:
                    break
                chunks.append(block)
                got += len(block)
            return b"".join(chunks)
        except (socket.timeout, TimeoutError):
            self.close_connection = True
            self.send_error(408)
            return None
        finally:
            try:
                self.connection.settimeout(previous)
            except OSError:
                pass

    def _read_json(self, same_origin):
        if not self.local_host() or self.demo_read_only():
            self.send_error(403)
            return
        origin = self.headers.get("Origin")
        site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        allowed = same_origin and origin == "http://" + self.headers.get("Host", "")
        if (origin is not None and not allowed) or site == "cross-site":
            self.send_error(403)
            return
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            self.send_error(415)
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length < 2 or length > LOCAL_JSON_BYTES:
            self.send_error(413 if length > LOCAL_JSON_BYTES else 400)
            return
        raw = self._read_limited(length)
        if raw is None:
            return
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError):
            self._send_json_body({"ok": False, "code": "bad_request", "text": "发话内容读不了"}, code=400)
            return
        if same_origin and not isinstance(body, dict):
            self._send_json_body({"error": "bad-case"}, code=400)
            return
        return body if body is not None else {}

    def _send(self, code, content_type, body):
        try:
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


def main(argv):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("status", "migrate", "enable", "disable", "allow", "revoke", "unblock"))
    parser.add_argument("--home", required=True)
    parser.add_argument("--confirm")
    parser.add_argument("--fingerprint")
    args = parser.parse_args(argv)
    root = args.home
    try:
        if args.command == "enable":
            enable(root, args.confirm or "")
        elif args.command == "disable":
            disable(root)
        elif args.command == "allow":
            allow(root, args.fingerprint or "")
        elif args.command == "revoke":
            revoke(root, args.fingerprint or "")
        elif args.command == "unblock":
            unblock(root, args.fingerprint or "")
        view = public_view(load(root))
    except MigrationError:
        # The App keeps the list it read last.
        print(json.dumps({"error": "migrate_failed"}))
        return 1
    print(json.dumps(view, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(None))
