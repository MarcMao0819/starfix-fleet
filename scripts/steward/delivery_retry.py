"""Retry a handoff message only after the live record and composer prove refusal."""
import os
import subprocess
import uuid

import fleet_recall
from lib import composer_state
from sessions.confirmation_files import head_floor
from sessions.send_confirmation import RECORD_VENDORS, observe, position
from sessions.terminal_receipts import binding

REFUSED = {"BUSY", "DRAFT", "SKIP", "REFUSED"}
MAX_ATTEMPTS = 3
RETRY_SECONDS = 30


def target(key, row, vendor):
    backend = row.get("backend")
    endpoint = row.get("iterm") if backend == "iterm" else row.get("session") or key
    socket = os.environ.get("FLEET_TMUX_SOCKET", "") if backend == "tmux" else ""
    cli = "codex" if vendor in ("glm", "minimax") else vendor
    return backend, endpoint, cli, socket


def live_position(home, endpoint, tty=None, *, lookup_id=None):
    backend, name, cli, socket = endpoint
    if backend not in ("tmux", "iterm") or not name or cli not in RECORD_VENDORS:
        return None
    details = {}
    try:
        current = binding(home, backend, name, cli, tty, details=details, live_only=True, socket=socket,
                          confirmation=True, lookup_id=lookup_id)
        if current.get("path"):
            proof = details.get("recordProof")
            mark = position(home, current, details.get("registered"), verified=current, head_bytes=head_floor(proof))
            if mark and proof:
                mark["recordProof"] = proof
            return mark
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def begin(home, endpoint, attempts, marker, now, *, tty=None):
    ident = uuid.uuid4().hex
    item = {"id": ident, "marker": marker, "at": now,
            "position": live_position(home, endpoint, tty, lookup_id=ident), "result": "UNCONFIRMED"}
    attempts.append(item)
    return item


def legacy_receipt(home, endpoint, item, text, status):
    """Mirror the older iTerm steward's direct submit into the common receipt."""
    backend, name, cli, socket = endpoint
    ident = item["id"]
    mark = item.get("position")
    try:
        with fleet_recall.sender_lock(home, "iterm:" + name, wait=0):
            row = fleet_recall.load(home, ident) or dict(
                id=ident, backend=backend, target=name, cli=cli, socket=socket, text=text,
                source="steward", room=False, position=mark, at=int(item["at"] * 1e9),
                recipientKey=(mark or {}).get("member"), evidence="transcript" if mark else "screen")
            if row.get("stage") == "delivered":
                return
            if proof := (mark or {}).get("recordProof"):
                row["recordProof"] = proof
            row["attempts"] = [{"id": ident, "at": row["at"], "result": status}]
            row["status"] = status
            row["stage"] = "written" if status == "delivered" and mark else status
            fleet_recall.save(home, row)
            fleet_recall.send_feed.note(home, id=ident, status=status, source="steward",
                                        to=row.get("recipientKey"), **fleet_recall.send_feed.stage_fields(row))
    except (OSError, TimeoutError):
        pass


def retry_budget(cycle):
    retries = sum(max(0, len(items) - 1) for items in cycle.get("send_attempts", {}).values())
    return MAX_ATTEMPTS - 1 - retries


def decision(home, endpoint, attempts, now, *, tty=None, retries_left=MAX_ATTEMPTS - 1):
    """Return the next action and, for a receipt that landed, its exact attempt marker."""
    backend, name, cli, socket = endpoint
    last = attempts[-1]
    current = live_position(home, endpoint, tty, lookup_id=last["id"])
    complete = bool(current)
    waiting = False
    for item in attempts:
        stage = fleet_recall.confirm(item.get("receipt") or item["id"], home=home)
        if stage == "delivered":
            return "DELIVERED", item["marker"]
        if stage in ("queued", "written", "unconfirmed"):
            complete = False
        mark = item.get("position")
        if not (mark and current and all(mark[k] == current[k] for k in ("member", "registered", "path", "dev", "ino"))):
            complete = False
            continue
        try:
            cursor, queued, taken = observe(home, {"cli": cli, "position": mark, "text": item["marker"]},
                                            (), complete=True, verified=current, marker_only=True)
        except (OSError, ValueError):
            complete = False
            continue
        if taken is not None:
            return "DELIVERED", item["marker"]
        waiting |= queued
        complete &= cursor is not None
    if waiting:
        return "WAIT", None
    if last["result"] == "DEFERRED":
        receipt = fleet_recall.load(home, last.get("receipt") or last["id"])
        return ("HOLD" if receipt and receipt["status"] not in ("deferred", "submitting", "queued") else "WAIT"), None
    if last["result"] not in REFUSED or len(attempts) >= MAX_ATTEMPTS or retries_left <= 0:
        return "HOLD", None
    if now - last.get("finishedAt", last["at"]) < RETRY_SECONDS:
        return "WAIT", None
    if complete and composer_state.empty_and_unqueued(cli, composer_state.read_retry_frame(home, backend, name, socket)):
        return "RETRY", None
    return "HOLD", None
