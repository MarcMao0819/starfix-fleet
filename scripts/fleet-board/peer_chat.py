"""Per-colleague conversation record and the colleague header.

$FLEET_HOME/peers/chat/<peer_id>.jsonl is append-only: one event per line, each with a rev that only
grows for that colleague. A message is recorded once per request_id; later lines only change its
state. Readers fold the events, so a reader asking since=<rev> also sees every state change after it.
The file is compacted in place once a colleague passes MAX_MESSAGES messages, keeping each rev.

Lock order: the host state lock (remote-send.json.lock) and a flush lock come before this chat lock;
nothing else is taken while it is held and no network call is made under it.
"""
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
DIRECTIONS = ("out", "in")
SENDERS = ("owner", "secretary", "peer_owner", "peer_secretary")
STATES = ("queued", "delivered", "unconfirmed", "dropped", "failed")
# A state only moves forward: a delivered message never reads as queued or dropped again.
RANK = {"queued": 0, "unconfirmed": 1, "failed": 2, "dropped": 2, "delivered": 3}
NOTES = ("dropped", "auto_paired", "imported")
MAX_MESSAGES = 1000
MAX_NOTES = 200
TAIL = 64 * 1024
TEXT_LIMIT = 4000


def now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def valid_id(peer_id):
    return isinstance(peer_id, str) and bool(ID.fullmatch(peer_id)) and peer_id not in (".", "..")


def private_dir(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def chat_dir(home):
    private_dir(Path(home) / "peers")
    return private_dir(Path(home) / "peers" / "chat")


def chat_path(home, peer_id):
    if not valid_id(peer_id):
        raise ValueError("同事编号不对")
    return chat_dir(home) / f"{peer_id}.jsonl"


@contextlib.contextmanager
def locked(home, peer_id):
    import host_send
    path = chat_path(home, peer_id).with_suffix(".lock")
    with path.open("a+b") as handle:
        os.chmod(path, 0o600)
        host_send.acquire_lock(handle)
        yield


def _events(path):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    events = []
    for line in raw.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue  # A torn last line from a crash is left out, never fatal.
        if isinstance(value, dict) and type(value.get("rev")) is int:
            events.append(value)
    return events


def _last_rev(path):
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TAIL))
            tail = handle.read()
    except FileNotFoundError:
        return 0
    revs = []
    for line in tail.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and type(value.get("rev")) is int:
            revs.append(value["rev"])
    return max(revs, default=0)


def _append(path, events):
    data = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events).encode("utf-8")
    try:
        with path.open("rb") as handle:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                data = b"\n" + data  # A line torn by a crash stays on its own and is skipped by readers.
    except (FileNotFoundError, OSError):
        pass
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def fold(events):
    """(messages by request_id, notes): each message carries its current state and the rev of its last change."""
    messages, notes = {}, []
    for event in events:
        kind = event.get("kind")
        if kind == "msg" and isinstance(event.get("request_id"), str):
            if event["request_id"] not in messages:
                messages[event["request_id"]] = dict(event)
        elif kind == "state" and event.get("request_id") in messages:
            current = messages[event["request_id"]]
            current.update(state=event.get("state"), reason=event.get("reason"), rev=event["rev"])
        elif kind == "note":
            notes.append(dict(event))
    return messages, notes


def _message(rev, request_id, direction, sender, text, state, reason, at, legacy, truncated):
    if direction not in DIRECTIONS or sender not in SENDERS or state not in STATES:
        raise ValueError("对话记录字段不对")
    return {"rev": rev, "kind": "msg", "seq": rev, "request_id": request_id, "dir": direction, "from": sender,
            "at": at or now_text(), "state": state, "reason": reason, "text": text,
            "legacy": bool(legacy), "truncated": bool(truncated)}


class Chat:
    """One colleague's record while its lock is held."""

    def __init__(self, home, peer_id):
        self.home = home
        self.peer_id = peer_id
        self.path = chat_path(home, peer_id)
        self.messages, self.notes = fold(_events(self.path))
        self.rev = max([_last_rev(self.path), *[m["rev"] for m in self.messages.values()]], default=0)
        self.pending = []

    def get(self, request_id):
        return self.messages.get(request_id)

    def add(self, request_id, direction, sender, text, state, reason=None, at=None, legacy=False, truncated=False):
        """Record a message once; a known request_id changes nothing and returns the message as it stands."""
        if request_id in self.messages:
            return self.messages[request_id]
        self.rev += 1
        event = _message(self.rev, request_id, direction, sender, text, state, reason, at, legacy, truncated)
        self.messages[request_id] = dict(event)
        self.pending.append(event)
        return self.messages[request_id]

    def set_state(self, request_id, state, reason=None):
        """Move a message forward; going back (delivered to queued, say) is ignored. True when it changed."""
        current = self.messages.get(request_id)
        if current is None or state not in STATES:
            return False
        old = current.get("state")
        if (state, reason) == (old, current.get("reason")):
            return False
        if RANK.get(state, 0) < RANK.get(old, 0) or (old in ("failed", "dropped") and state != "delivered"):
            return False
        self.rev += 1
        event = {"rev": self.rev, "kind": "state", "request_id": request_id, "at": now_text(),
                 "state": state, "reason": reason}
        current.update(state=state, reason=reason, rev=self.rev)
        self.pending.append(event)
        return True

    def note(self, note, count=None, reason=None, **extra):
        if note not in NOTES:
            raise ValueError("系统提示不对")
        self.rev += 1
        event = {"rev": self.rev, "kind": "note", "seq": self.rev, "at": now_text(), "note": note,
                 "count": count, "reason": reason}
        event.update({key: value for key, value in extra.items() if value is not None})
        self.notes.append(dict(event))
        self.pending.append(event)

    def save(self):
        if not self.pending:
            return
        _append(self.path, self.pending)
        self.pending = []
        if len(self.messages) > MAX_MESSAGES:
            self.compact()

    def compact(self):
        """Keep the newest MAX_MESSAGES messages and MAX_NOTES notes, each folded, each with its last rev."""
        from fleet_roster import atomic_write
        kept = sorted(self.messages.values(), key=lambda m: m["seq"])[-MAX_MESSAGES:]
        notes = self.notes[-MAX_NOTES:]
        lines = sorted([dict(m, kind="msg") for m in kept] + notes, key=lambda event: event["rev"])
        atomic_write(self.path, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lines).encode("utf-8"))
        os.chmod(self.path, 0o600)
        self.messages = {m["request_id"]: m for m in kept}
        self.notes = notes


def _imported(home):
    """The build 1407 log is copied in once, before the first read or write of any record."""
    import peer_import
    peer_import.ensure(home)


@contextlib.contextmanager
def open_chat(home, peer_id):
    """The colleague's record under its lock; whatever was added is written when the block ends normally."""
    chat_path(home, peer_id)
    _imported(home)
    with locked(home, peer_id):
        chat = Chat(home, peer_id)
        yield chat
        chat.save()


def read(home, peer_id, since=0, limit=100):
    """{peer, messages, next, more}: folded items whose last change is after since, oldest first."""
    path = chat_path(home, peer_id)
    _imported(home)
    messages, notes = fold(_events(path))
    items = [dict(m, kind="msg") for m in messages.values()] + notes
    changed = sorted((item for item in items if item["rev"] > since), key=lambda item: item["rev"])
    page = changed[:limit]
    following = page[-1]["rev"] if page else max([since, *[item["rev"] for item in items]], default=since)
    return {"peer": peer_id, "messages": sorted(page, key=lambda item: item["seq"]),
            "next": following, "more": len(changed) > len(page)}


def header(alias, owner, reply_ref, scripts_dir=None):
    """【外舰·<称呼>】 (·负责人 when their owner wrote it) and the reply command for this side's secretary."""
    import host_send
    scripts = Path(scripts_dir or os.environ.get("FLEET_SCRIPTS_DIR") or Path(__file__).resolve().parents[1])
    mark = "·负责人" if owner else ""
    return (f"【外舰·{host_send.header_name(alias)}{mark}】回话：python3 {_shown(scripts / 'fleet-peer.py')} say "
            f"{reply_ref} -（正文走标准输入，单条不超过 4000 字节）")


def _shown(path):
    """The script path with the account home written as ~, so no user name reaches the header."""
    import authorized_keys
    try:
        home = Path(authorized_keys.home())
        real = Path(path).resolve()
        # As given first: a link inside the home to a folder outside it still reads as ~/…
        for shown, base in ((Path(path), home), (real, home.resolve())):
            try:
                return "~/" + str(shown.relative_to(base))
            except ValueError:
                continue
        return str(real)
    except (OSError, KeyError):
        return str(path)


def framed(alias, owner, reply_ref, text, scripts_dir=None):
    return header(alias, owner, reply_ref, scripts_dir) + "\n" + text
