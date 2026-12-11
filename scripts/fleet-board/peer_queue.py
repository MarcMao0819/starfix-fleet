"""This Mac's send queue to one colleague and the flush that empties it in order.

$FLEET_HOME/peers/queue/<peer_id>.json holds the sentences not yet settled. Each row is also a message
in the colleague's conversation record; when a row settles (delivered, unconfirmed, failed, dropped)
it leaves the queue and its final state stays in the record. Only one process flushes a colleague at
a time (<peer_id>.flush.lock); the head that cannot go yet stops the whole queue, so order holds, and
a resend after a crash reuses the request_id, which the receiver deduplicates.
"""
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time

import host_send
import peer_chat

TTL = 7 * 24 * 3600
MAX_ROWS = 500
HOLD = 60
BUSY_RETRY = 30
NOT_TYPED = host_send.NOT_TYPED


class Offline(Exception):
    """The colleague could not be reached; reason is offline, host_key_unknown or host_key_changed."""

    def __init__(self, reason="offline"):
        super().__init__(reason)
        self.reason = reason


def queue_dir(home):
    peer_chat.private_dir(Path(home) / "peers")
    return peer_chat.private_dir(Path(home) / "peers" / "queue")


def queue_path(home, peer_id):
    if not peer_chat.valid_id(peer_id):
        raise ValueError("同事编号不对")
    return queue_dir(home) / f"{peer_id}.json"


def _stamp(moment=None):
    return (moment or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def load(home, peer_id):
    try:
        value = json.loads(queue_path(home, peer_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "next_seq": 1, "rows": []}
    except (OSError, ValueError, UnicodeError) as error:
        raise ValueError("待发队列读不了") from error
    if not isinstance(value, dict) or not isinstance(value.get("rows"), list):
        raise ValueError("待发队列格式不对")
    return value


def save(home, peer_id, queue):
    from fleet_roster import atomic_write
    path = queue_path(home, peer_id)
    atomic_write(path, json.dumps(queue, ensure_ascii=False).encode("utf-8"))
    os.chmod(path, 0o600)


def trim(chat, queue, now=None):
    """Drop rows older than 7 days, then the oldest beyond 500; never the one being sent. Returns how many."""
    now = now or datetime.now(timezone.utc)
    kept, dropped = [], {"expired": 0, "over_limit": 0}
    for row in queue["rows"]:
        created = _parse(row.get("created_at"))
        if row.get("state") != "sending" and (created is None or now - created > timedelta(seconds=TTL)):
            chat.set_state(row["request_id"], "dropped", "expired")
            dropped["expired"] += 1
        else:
            kept.append(row)
    while len(kept) > MAX_ROWS:
        victim = next((row for row in kept if row.get("state") != "sending"), None)
        if victim is None:
            break
        kept.remove(victim)
        chat.set_state(victim["request_id"], "dropped", "over_limit")
        dropped["over_limit"] += 1
    queue["rows"] = kept
    for reason, count in dropped.items():
        if count:
            chat.note("dropped", count=count, reason=reason)
    return sum(dropped.values())


def enqueue(home, peer_id, request_id, sender, text):
    """(message, dropped): the message as recorded; an existing request_id is returned unchanged."""
    with peer_chat.open_chat(home, peer_id) as chat:
        known = chat.get(request_id)
        if known is not None:
            return known, 0
        queue = load(home, peer_id)
        chat.add(request_id, "out", sender, text, "queued", None)
        seq = max([queue.get("next_seq") or 1, *[row["seq"] + 1 for row in queue["rows"]]])
        queue["rows"].append({"seq": seq, "request_id": request_id, "created_at": _stamp(), "from": sender,
                              "text": text, "state": "queued", "reason": None, "attempts": 0,
                              "last_attempt_at": None, "next_at": None})
        queue["next_seq"] = seq + 1
        dropped = trim(chat, queue)
        save(home, peer_id, queue)
        return chat.get(request_id), dropped


def classify(reply):
    """What the receiver's reply means for the head row: (state, reason, keep_going)."""
    code = reply.get("code") if isinstance(reply, dict) else None
    word = str(reply.get("result") or "").split()[0] if isinstance(reply, dict) and reply.get("result") else ""
    if code in ("sent", "duplicate"):
        if word in ("DELIVERED", "ALREADY_DELIVERED"):
            return "delivered", None, True
        if word == "QUEUED":
            return "delivered", "queued_at_target", True
        if word in NOT_TYPED:
            return "queued", "target_busy", False
        return "unconfirmed", None, True
    if code == "off":
        return "queued", "off", False
    if code == "not_paired":
        reason = reply.get("reason")
        if reason == "revoked":
            return "failed", "revoked", False
        return "queued", "not_authorized" if reason == "not_authorized" else "not_paired_legacy", False
    if code == "no_secretary":
        return "queued", "no_secretary", False
    if code == "unsupported":
        return "queued", "target_busy", False
    if code == "readonly":
        return "failed", "read_only", True
    if code == "stale":
        return "queued", "offline", False  # A fresh announce on the next pass mends the token.
    return "failed", "invalid", True


def _due(row, now):
    moment = _parse(row.get("next_at")) if row.get("next_at") else None
    return moment is None or moment <= now


@contextlib.contextmanager
def flush_lock(home, peer_id, wait):
    """Yields True when this process may flush; wait is how many seconds to wait for another flusher."""
    import host_send
    path = queue_path(home, peer_id).with_suffix(".flush.lock")
    with path.open("a+b") as handle:
        os.chmod(path, 0o600)
        until = time.monotonic() + wait
        while True:
            try:
                host_send.acquire_lock(handle, wait=False)
                break
            except OSError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.05)
        yield True


def _take_head(home, peer_id):
    """Under the chat lock: trim, then mark the first due row sending. None when empty or the head must wait."""
    now = datetime.now(timezone.utc)
    with peer_chat.open_chat(home, peer_id) as chat:
        queue = load(home, peer_id)
        trim(chat, queue, now)
        head = queue["rows"][0] if queue["rows"] else None
        if head is not None and _due(head, now):
            head.update(state="sending", attempts=int(head.get("attempts") or 0) + 1, last_attempt_at=_stamp(now))
        else:
            head = None
        save(home, peer_id, queue)
        return dict(head) if head else None


def _settle(home, peer_id, row, state, reason):
    """Record what happened to the row sent; a failed revoked head takes every row behind it with it."""
    now = datetime.now(timezone.utc)
    with peer_chat.open_chat(home, peer_id) as chat:
        queue = load(home, peer_id)
        mine = next((item for item in queue["rows"] if item["request_id"] == row["request_id"]), None)
        if state == "queued":
            chat.set_state(row["request_id"], "queued", reason)
            if mine is not None:
                wait = {"target_busy": BUSY_RETRY, "offline": None, "host_key_unknown": None,
                        "host_key_changed": None}.get(reason, HOLD)
                mine.update(state="queued", reason=reason,
                            next_at=_stamp(now + timedelta(seconds=wait)) if wait else None)
        else:
            chat.set_state(row["request_id"], state, reason)
            gone = [row["request_id"]]
            if (state, reason) == ("failed", "revoked"):
                gone = [item["request_id"] for item in queue["rows"]]
                for ident in gone:
                    chat.set_state(ident, "failed", "revoked")
            queue["rows"] = [item for item in queue["rows"] if item["request_id"] not in gone]
        save(home, peer_id, queue)


def flush(home, peer_id, send_one, budget, wait=0):
    """Send due rows head first until the queue is empty, the head has to wait, or budget seconds pass.

    send_one(row) returns the receiver's reply or raises Offline. Returns False when another
    process held the flush lock for longer than wait."""
    until = time.monotonic() + budget
    with flush_lock(home, peer_id, wait) as mine:
        if not mine:
            return False
        while time.monotonic() < until:
            head = _take_head(home, peer_id)
            if head is None:
                break
            try:
                reply = send_one(head)
            except Offline as error:
                _settle(home, peer_id, head, "queued", error.reason)
                break
            state, reason, keep_going = classify(reply)
            _settle(home, peer_id, head, state, reason)
            if not keep_going:
                break
        return True


def hold(home, peer_id, reason):
    """The colleague could not be reached before anything was sent: the head waits with this reason."""
    with peer_chat.open_chat(home, peer_id) as chat:
        queue = load(home, peer_id)
        if queue["rows"]:
            head = queue["rows"][0]
            head.update(reason=reason, next_at=None)
            if head.get("state") != "sending":
                head["state"] = "queued"
            chat.set_state(head["request_id"], "queued", reason)
            save(home, peer_id, queue)


def summary(home, peer_id):
    """(queued count, reason the head waits on or None)."""
    try:
        rows = load(home, peer_id)["rows"]
    except ValueError:
        return 0, None
    return len(rows), (rows[0].get("reason") if rows else None)


LIVE = ("busy", "waiting", "idle", "exited")


def link_path(home, peer_id):
    if not peer_chat.valid_id(peer_id):
        raise ValueError("同事编号不对")
    peer_chat.private_dir(Path(home) / "peers")
    return peer_chat.private_dir(Path(home) / "peers" / "links") / f"{peer_id}.json"


def write_link(home, peer_id, link):
    """peers/links/<card id>.json: what remote-board saw of this card on its last round."""
    from fleet_roster import atomic_write
    path = link_path(home, peer_id)
    atomic_write(path, json.dumps(link, ensure_ascii=False).encode("utf-8"))
    os.chmod(path, 0o600)


def read_link(home, peer_id):
    try:
        value = json.loads(link_path(home, peer_id).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}
