"""Copy the build 1407 correspondence log once into the conversation records.

peers/log.jsonl stays the audit ledger. Rows this build writes carry "chat": true, because their sentence
is already in a conversation record; only rows without it (written by 1407) are imported. The import runs
before the first read or write of any record, under peers/chat/.import.lock, and ends by writing
peers/chat/.imported-v1 with the counts. It never takes the remote-send state lock or a flush lock, so a
caller holding either may trigger it. A failure writes no mark and is tried again on the next access;
records dedupe by request_id, so a rerun after an interruption adds nothing twice.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time

import host_send
import peer_chat
import peer_outbox as box
import peer_pairing

MARK = ".imported-v1"
LOCK = ".import.lock"
WAIT = 5  # seconds a reader waits for another process's import before going on without it
CARD_SIDE = {"out": ("out", "secretary"), "report_in": ("in", "peer_secretary")}
UPSTREAM_SIDE = {"report_out": ("out", "secretary"), "in": ("in", "peer_secretary")}


def _state(code):
    if code in ("DELIVERED", "QUEUED"):
        return "delivered", None
    if code == "UNCONFIRMED":
        return "unconfirmed", None
    return "failed", "invalid"


def _rows(home):
    try:
        raw = (Path(home) / "peers" / "log.jsonl").read_bytes()
    except FileNotFoundError:
        return [], 0
    rows, broken = [], 0
    for line in raw.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            broken += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            broken += 1
    return rows, broken


def _upstreams(home):
    """fp8 -> peer_id for the paired upstreams; an fp8 two of them share names neither."""
    state = host_send._read_file(home) or {}
    found = {}
    for row in state.get("paired") or []:
        fingerprint = row.get("fingerprint") if isinstance(row, dict) else None
        if isinstance(fingerprint, str) and fingerprint:
            found.setdefault(host_send.fp8_of(fingerprint), []).append(fingerprint)
    return {fp8: fingerprints[0] for fp8, fingerprints in found.items() if len(fingerprints) == 1}


def _waiting(home, fingerprint):
    """request ids still in this upstream's outbox: imported as queued, the next ack marks them delivered."""
    try:
        return {row.get("request_id") for row in box.rows_of(box.box_path(home, fingerprint))}
    except ValueError:
        return set()


def run(home):
    """(imported, skipped): one pass over the log; rows already in a record are left as they are."""
    rows, skipped = _rows(home)
    upstreams = _upstreams(home)
    waiting = {}
    plan = {}  # peer_id -> [(request_id, direction, sender, text, state, reason, at)]
    for row in rows:
        if row.get("chat") is True or row.get("dir") == "push":
            continue
        rid = row.get("request_id")
        if not isinstance(rid, str) or not 0 < len(rid) <= 64:
            skipped += 1
            continue
        state, reason = _state(row.get("code"))
        if row.get("dir") in CARD_SIDE:
            peer_id = row.get("peer_id")
            direction, sender = CARD_SIDE[row["dir"]]
        elif row.get("dir") in UPSTREAM_SIDE and not row.get("peer_id"):
            fingerprint = upstreams.get(row.get("fp8")) if row.get("fp8") else None
            peer_id = peer_pairing.peer_id(fingerprint) if fingerprint else None
            direction, sender = UPSTREAM_SIDE[row["dir"]]
            if fingerprint and row["dir"] == "report_out":
                if fingerprint not in waiting:
                    waiting[fingerprint] = _waiting(home, fingerprint)
                if rid in waiting[fingerprint]:
                    state, reason = "queued", None
        else:
            peer_id = None
        if not peer_chat.valid_id(peer_id):
            skipped += 1
            continue
        text = str(row.get("preview") or "")[:80]
        at = row.get("ts") if isinstance(row.get("ts"), str) else None
        plan.setdefault(peer_id, []).append((rid, direction, sender, text, state, reason, at))
    imported = 0
    for peer_id, items in plan.items():
        with peer_chat.locked(home, peer_id):
            chat = peer_chat.Chat(home, peer_id)
            known = set(chat.messages)
            added = set()
            for rid, direction, sender, text, state, reason, at in items:
                if rid in known:
                    continue  # Already recorded, by this build or by an interrupted import.
                if rid in added:
                    chat.set_state(rid, state, reason)  # A later row for the same sentence moves it on.
                    continue
                chat.add(rid, direction, sender, text, state, reason, at=at, legacy=True, truncated=True)
                added.add(rid)
            if added:
                chat.note("imported", count=len(added))
            chat.save()
        imported += len(added)
    return imported, skipped


def _take(handle, wait):
    until = time.monotonic() + wait
    while True:
        try:
            host_send.acquire_lock(handle, wait=False)
            return True
        except OSError:
            if time.monotonic() >= until:
                return False
            time.sleep(0.05)


def ensure(home):
    """Import once, before the first read or write of a conversation record."""
    directory = peer_chat.chat_dir(home)
    mark = directory / MARK
    if mark.exists():
        return
    lock = directory / LOCK
    with lock.open("a+b") as handle:
        os.chmod(lock, 0o600)
        if not _take(handle, WAIT) or mark.exists():
            return  # Another process is importing (or just did); this access goes on without waiting longer.
        from fleet_roster import atomic_write
        try:
            imported, skipped = run(home)
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            atomic_write(mark, json.dumps({"imported": imported, "skipped": skipped, "at": stamp}).encode("utf-8"))
            os.chmod(mark, 0o600)
        except (OSError, ValueError, UnicodeError):
            return  # No mark: the next access tries again; sending and receiving are not held up.
