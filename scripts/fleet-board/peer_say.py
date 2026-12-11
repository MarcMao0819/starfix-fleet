"""`fleet-peer.py say` / `report` / `log`: codes, exit codes, who a name means, and the
upstream side of say. The card side (queue, tunnel, flush) stays in fleet-peer.py, next to the tunnel.

The last stdout line of say is "CODE words". Exit 0: delivered, or safely queued to go by itself;
3: queued but waiting on the colleague or on this Mac; 4: unconfirmed; 1: not taken, nothing stored.
"""
import json
import re
import time

import host_send
import peer_chat
import peer_outbox as box
import peer_pairing

REQUEST_ID = re.compile(r"[0-9a-f]{32}")
ACK_WAIT = 12  # An upstream that pulled within ONLINE seconds gets this long to ack.
ONLINE = 15
# A queued row's reason (or, behind another row, the head's) as the code say reports.
QUEUED_CODES = {"offline": "QUEUED_OFFLINE", "off": "OFF", "not_authorized": "NOT_AUTHORIZED",
                "not_paired_legacy": "NOT_PAIRED", "no_secretary": "NO_SECRETARY", "target_busy": "TARGET_BUSY",
                "host_key_unknown": "HOST_KEY_UNKNOWN", "host_key_changed": "HOST_KEY_CHANGED"}
EXIT = {"DELIVERED": 0, "QUEUED": 0, "QUEUED_OFFLINE": 0, "OFF": 3, "NOT_AUTHORIZED": 3, "NOT_PAIRED": 3,
        "NO_SECRETARY": 3, "TARGET_BUSY": 3, "HOST_KEY_UNKNOWN": 3, "HOST_KEY_CHANGED": 3, "UNCONFIRMED": 4}
WORDS = {
    "DELIVERED": "已送到对方书记",
    "QUEUED": "对方书记正忙，话进了它的输入排队",
    "QUEUED_OFFLINE": "已排队，对方上线后自动送到",
    "OFF": "已排队：对方没开远程来话，打开后自动送到",
    "NOT_AUTHORIZED": "已排队：对方还没把本机公钥加进 ~/.ssh/authorized_keys",
    "NOT_PAIRED": "已排队：对方是旧版，要对方在设置里点同意",
    "NO_SECRETARY": "已排队：对方没有书记，或有好几位分不清",
    "TARGET_BUSY": "已排队：对方书记这次打不进，过一会儿重试",
    "HOST_KEY_UNKNOWN": "已排队：没有这台的主机指纹记录",
    "HOST_KEY_CHANGED": "已排队：对方主机钥匙变了",
    "UNCONFIRMED": "送到对方电脑了，没确认书记收到",
    "REVOKED": "发不进：对方已撤销与这台电脑的配对",
    "TOO_LONG": "发不进：这句话超过 4000 字节",
    "INVALID": "发不进",
    "NO_UPSTREAM": "没有匹配的已配对上游",
}
# On the colleague's side a sentence waits in this Mac's outbox until the upstream's board picks it
# up, which is not the other side being offline; OFF and REVOKED are about this Mac, not the other one.
UPSTREAM_WORDS = {
    "QUEUED_OFFLINE": "已进发件箱，等对方来取",
    "OFF": "已存入发件箱：本机的远程来话关着，打开后上游才拉得走",
    "REVOKED": "发不进：你已撤销这台上游，先在设置里解除",
}


def exit_code(code):
    return EXIT.get(code, 1)


def line(code, detail="", upstream=False):
    """The last line; the colleague's own text never reaches it."""
    words = (UPSTREAM_WORDS if upstream else {}).get(code) or WORDS.get(code, WORDS["INVALID"])
    detail = " ".join(str(detail).split())
    return f"{code} {words}" + (f"（{detail}）" if detail and detail not in words else "")


def text_problem(text):
    """(code, detail) when the sentence cannot be taken at all; None when it can."""
    if isinstance(text, str) and len(text.encode("utf-8")) > host_send.SAY_LIMIT:
        return "TOO_LONG", ""
    problem = host_send.say_problem(text)
    return ("INVALID", problem) if problem else None


def message_code(message, head_reason=None):
    """The code for a message's current state in the conversation record."""
    state, reason = message.get("state"), message.get("reason")
    if state == "delivered":
        return "QUEUED" if reason == "queued_at_target" else "DELIVERED"
    if state == "unconfirmed":
        return "UNCONFIRMED"
    if state == "failed":
        return {"revoked": "REVOKED", "too_long": "TOO_LONG"}.get(reason, "INVALID")
    if state == "dropped":
        return "INVALID"
    return QUEUED_CODES.get(reason or head_reason, "QUEUED_OFFLINE")


def _state(home):
    """remote-send.json as it is on disk, read only (no migration write); {} without one."""
    try:
        return host_send._read_file(home) or {}
    except (OSError, ValueError, UnicodeError):
        return {}


def upstream_matches(home, target):
    """Paired and revoked upstream rows a name, fp8 or up- id means."""
    state = _state(home)
    rows = [row for name in ("paired", "revoked") for row in box.pairing_rows(state, name)]
    return [row for row in rows if box._matches(row, target)]


def resolve(home, who, cards):
    """("card", peer) or ("upstream", who). A card id or up- id wins (an up- id nothing matches is the
    outbox's NO_UPSTREAM; card ids never start with up-); otherwise the one name that matches.
    ValueError (INVALID) when nothing or more than one thing matches."""
    by_id = [card for card in cards if card.get("id") == who]
    if len(by_id) == 1:
        return "card", by_id[0]
    if who.startswith("up-"):
        return "upstream", who
    named = [card for card in cards if card.get("alias") == who]
    ups = upstream_matches(home, who)
    if len(named) + (1 if ups else 0) > 1 or len(ups) > 1:
        raise ValueError("称呼不唯一，请用编号")
    if named:
        return "card", named[0]
    if ups:
        return "upstream", who
    raise ValueError("没有这个同事")


def current(home, peer_id, request_id):
    """The message as the record holds it, read without the chat lock (for the deadline handler)."""
    messages, _ = peer_chat.fold(peer_chat._events(peer_chat.chat_path(home, peer_id)))
    return messages.get(request_id)


def chat_message(home, peer_id, request_id):
    with peer_chat.open_chat(home, peer_id) as chat:
        found = chat.get(request_id)
        return dict(found) if found else None


def online(home, fingerprint, now=None):
    entry = box.read_upstreams(home).get(fingerprint)
    pulled = entry.get("pulled") if isinstance(entry, dict) else None
    return isinstance(pulled, (int, float)) and (now or time.time()) - pulled <= ONLINE


def say_upstream(home, target, text, sender, request_id, on_selected=None):
    """(code, detail): the sentence into this upstream's outbox; while the upstream pulls, wait for its ack."""
    try:
        result = box.report(home, target, text, sender, request_id, on_selected=on_selected)
    except ValueError as error:
        return "INVALID", str(error)
    code = result["code"]
    if code in ("NO_UPSTREAM", "INVALID", "REVOKED"):
        return code, result.get("detail") or ""
    peer_id = result["peer_id"]
    if result.get("known"):
        message = chat_message(home, peer_id, request_id)
        code = message_code(message) if message else code
    if code == "QUEUED_OFFLINE" and online(home, result["fingerprint"]):
        until = time.monotonic() + ACK_WAIT
        while time.monotonic() < until:
            message = chat_message(home, peer_id, request_id)
            if message and message.get("state") == "delivered":
                return "DELIVERED", ""
            time.sleep(0.2)
    return code, ""


def peer_id_for(home, who, cards):
    """The conversation id a name means, for `log`."""
    kind, found = resolve(home, who, cards)
    if kind == "card":
        return found["id"]
    rows = upstream_matches(home, found)
    if not rows:
        raise ValueError("没有这个同事")
    return peer_pairing.peer_id(rows[0]["fingerprint"])


def log_lines(page):
    """One plain line per message or note, oldest change first; the last line is the next since."""
    out = []
    for item in page["messages"]:
        if item.get("kind") == "note":
            out.append(f"#{item['rev']} 提示 {item.get('note')} {item.get('count') or ''} {item.get('reason') or ''}".rstrip())
            continue
        first = (item.get("text") or "").splitlines()[0][:80] if item.get("text") else ""
        out.append(f"#{item['rev']} {item.get('dir')} {item.get('from')} {item.get('state')}"
                   f"{'/' + item['reason'] if item.get('reason') else ''} {first}".rstrip())
    out.append(f"NEXT {page['next']}{' MORE' if page['more'] else ''}")
    return out


def log_json(page):
    return json.dumps(page, ensure_ascii=False)
