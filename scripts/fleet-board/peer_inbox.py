"""Deliver reports to the current local secretary, retaining confirmation across reconnects."""
import hashlib
import http.client
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess

import host_send as host
import peer_chat
import peer_outbox as box
from fleet_roster import atomic_write


def error_code(reply):
    code = reply.get("code")
    if not isinstance(code, str):
        return "INVALID"
    if code == "not_paired" and reply.get("reason") in ("not_authorized", "revoked"):
        return reply["reason"].upper()
    return {"off": "OFF", "not_paired": "NOT_PAIRED", "readonly": "READ_ONLY",
            "unsupported": "UNSUPPORTED"}.get(code, "INVALID")


def deliver(home, target, text, alias, delivery_id):
    if target.get("backend") in ("tmux", "iterm"):
        return host.deliver_terminal(home, target, text, "remote:" + alias,
                                     host.member_vendor(target), delivery_id)[0]
    return host.deliver(home, target, text, alias)[0]


def prior_delivery(home, delivery_id):
    # A sender may have persisted its own receipt just before our reader exited.
    import fleet_recall
    import send_feed
    receipt = fleet_recall.load(home, delivery_id) or {}
    states = [] if receipt.get("source") == "client" else [receipt.get("status")]
    states.extend(r.get("status") for r in send_feed.feed(home, "0")["events"]
                  if r.get("id") == delivery_id and r.get("source") != "client")
    return next((s.upper() for s in states if s in ("delivered", "queued")), "UNCONFIRMED")


def _chat(home, peer, row, result):
    """The report in this card's conversation once it may have reached the secretary; later checks move it on."""
    if result not in ("DELIVERED", "QUEUED", "UNCONFIRMED") or not peer_chat.valid_id(peer.get("id")):
        return
    state, reason = ("unconfirmed", None) if result == "UNCONFIRMED" else \
        ("delivered", "queued_at_target" if result == "QUEUED" else None)
    sender = "peer_owner" if row.get("from") == "owner" else "peer_secretary"
    with peer_chat.open_chat(home, peer["id"]) as chat:
        chat.add(row["request_id"], "in", sender, row["text"], state, reason)
        chat.set_state(row["request_id"], state, reason)


def record_delivery(home, peer, fp, row, claim, send):
    alias = peer.get("alias") or peer["address"]
    if not isinstance(alias, str) or not host.plain_alias(alias):
        return "INVALID"
    ident = row["request_id"]
    try:
        previous = claim.read_text(encoding="ascii")
    except FileNotFoundError:
        previous = None
    delivery_id = "report-" + hashlib.sha256((claim.parent.name + ident + str(row["seq"])).encode()).hexdigest()[:40]
    if previous is not None:
        result = previous if previous in ("QUEUED", "DELIVERED") else prior_delivery(home, delivery_id)
        _chat(home, peer, row, result)
        return result
    roster = host._roster(home)
    if roster is None:
        return host.isolation_guard.BLOCKED
    picked = host.resolve_secretary(roster, host.SECRETARY_MARK)
    if picked is None:
        return "NO_SECRETARY"
    key, target = picked
    if host.terminal_blocker(target):
        return "NO_TARGET"

    # Before calling a nontransactional terminal, persist a claim. A reader dying
    # in that interval may leave an uncertain report but can never type it twice.
    atomic_write(claim, b"UNCONFIRMED")
    # The reply command names this card, so the secretary answers with `fleet-peer.py say <card id>`.
    message = peer_chat.framed(alias, row.get("from") == "owner", peer["id"], row["text"])
    result = send(home, dict(target, key=key), message, alias, delivery_id)
    if result == "ALREADY_DELIVERED":
        result = "DELIVERED"
    if result in ("QUEUED", "DELIVERED"):
        atomic_write(claim, result.encode())
    elif result in host.NOT_TYPED or result == host.isolation_guard.BLOCKED:
        claim.unlink()
    else:
        result = "UNCONFIRMED"
    host.append_peer_log(home, direction="report_in", peer_id=peer["id"], alias=alias, fingerprint=fp,
                         request_id=ident, code=result, preview=row["text"])
    _chat(home, peer, row, result)
    return result


def valid_row(row, since):
    return (isinstance(row, dict) and type(row.get("seq")) is int and since < row["seq"] < 10**19
            and isinstance(row.get("request_id"), str) and re.fullmatch("[0-9a-f]{32}", row["request_id"])
            and not host.say_problem(row.get("text")))


def valid_page(page):
    rows = page.get("rows")
    count = page.get("pending")
    return isinstance(rows, list) and len(rows) <= box.PAGE and type(count) is int and len(rows) <= count <= box.MAX_ROWS


def poll(home, peer, fp, request, status, registered, send=deliver):
    # Profiles may reach the same board under two different SSH addresses. The
    # authenticated mailbox ID survives reconnects, re-pairing and renames.
    page = request(box.READ, 0, None)
    if page.get("ok") is not True:
        return dict(status, last_error=error_code(page))
    mailbox = page.get("mailbox")
    if not valid_page(page) or not isinstance(mailbox, str) or not re.fullmatch("[0-9a-f]{32}", mailbox):
        return dict(status, last_error="INVALID")
    scope = json.dumps([mailbox, fp]).encode()
    directory = Path(home) / "peers" / "receipts" / hashlib.sha256(scope).hexdigest()
    if page["pending"] == 0:
        if not directory.exists() or not any(directory.glob("*.receipt")):
            return dict(pending=0, last_ok_at=datetime.now(timezone.utc).isoformat(), last_error=None)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # mkdir(parents=True) applies the mode only to the last level.
    for parent in (directory.parent.parent, directory.parent):
        parent.chmod(0o700)
    with (directory / ".lock").open("a+b") as lock:
        host.acquire_lock(lock)
        state = dict(status, pending=page["pending"])
        try:
            # Re-read under the lock. Another reader may already have consumed the discovery page.
            return poll_locked(home, peer, fp, directory, mailbox, request, state, registered, send)
        except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
            return dict(state, last_error="UNREACHABLE")


def poll_locked(home, peer, fp, directory, mailbox, request, state, registered, send):
    cursor = 0
    active = set()
    state["last_error"] = None
    # A bounded pass also lets later messages through if one terminal result is uncertain.
    for _ in range(1 + box.MAX_ROWS // box.PAGE):
        if not registered():
            return dict(state, last_error="UNREGISTERED")
        page = request(box.READ, cursor, None)
        if page.get("ok") is not True:
            return dict(state, last_error=error_code(page))
        rows = page.get("rows")
        if page.get("mailbox") != mailbox or not valid_page(page):
            return dict(state, last_error="INVALID")
        state["pending"] = page["pending"]
        for row in rows:
            if not valid_row(row, cursor):
                return dict(state, last_error="INVALID")
            cursor = row["seq"]
            if not registered():
                return dict(state, last_error="UNREGISTERED")
            ident = row["request_id"]
            claim = directory / f"{cursor}-{ident}.receipt"
            active.add(claim)
            result = record_delivery(home, peer, fp, row, claim, send)
            if result == "UNCONFIRMED":
                # Settled for ordering, as on the push side: never retyped, never acked, the next one goes.
                state["last_error"] = result
                continue
            if result not in ("DELIVERED", "QUEUED"):
                # Not delivered (no secretary, say): stop here so nothing after it overtakes it.
                return dict(state, last_error=result)
            reply = request(box.ACK, cursor, ident)
            if reply.get("ok") is not True or type(reply.get("pending")) is not int:
                return dict(state, last_error=error_code(reply))
            state["pending"] = reply["pending"]
            claim.unlink(missing_ok=True)
        if len(rows) < box.PAGE:
            # A lost ack reply can leave a confirmed receipt with no remote row.
            for old in directory.glob("*.receipt"):
                if old not in active:
                    old.unlink()
            break
    if state["last_error"] is None:
        state["last_ok_at"] = datetime.now(timezone.utc).isoformat()
    return state
