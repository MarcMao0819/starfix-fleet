"""The board's side of the colleague conversations, local owner only.

GET /api/peer-chat/peers lists every colleague this Mac talks to: its cards (this Mac's queue and the
links file remote-board writes) and its upstreams (remote-send.json paired rows, upstreams.json, the
outbox). GET /api/peer-chat/log?peer=&since=&limit= reads one folded conversation record. A Mac board
also advertises peer-chat-1 in /api/identity; a Windows host board (FLEET_HOST_SEND=1) uses the existing manual pairing protocol.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs

import authorized_keys
import host_send
import peer_chat
import peer_outbox as box
import peer_pairing
import peer_queue

FEATURE = "peer-chat-1"
PEERS = "/api/peer-chat/peers"
LOG = "/api/peer-chat/log"
ROUTES = (PEERS, LOG)
CONNECTED = 15  # A card's last_ok_at or an upstream's last pull within this many seconds
LOG_LIMIT = 200


def features():
    """What /api/identity adds on this board."""
    if host_send.windows_host():
        return {}
    features = [FEATURE]
    if host_send.BoardTransport.app_host(None):
        features.append(host_send.PUSH_FEATURE)
    return {"features": features}


def migrate(root):
    """Bring remote-send.json to this build's revision as the board starts. A failed write leaves the
    old file for the next load to try again; the board starts either way."""
    try:
        host_send.load(root)
    except (OSError, ValueError) as error:
        sys.stderr.write("remote-send upgrade not written (%s); retried on the next request\n" % type(error).__name__)


def _cards(home):
    """peers.json rows; an unreadable file lists no cards (the board view never fails on it)."""
    try:
        rows = json.loads((Path(home) / "peers.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _within(stamp, now):
    moment = peer_queue._parse(stamp) if isinstance(stamp, str) else None
    return moment is not None and 0 <= (now - moment).total_seconds() <= CONNECTED


def card_rows(home, now):
    rows = []
    for card in _cards(home):
        secretary = card.get("peer_secretary")
        ident = card.get("id")
        if not (isinstance(secretary, dict) and secretary.get("key") and peer_chat.valid_id(ident)):
            continue
        link = peer_queue.read_link(home, ident)
        queued, blocked = peer_queue.summary(home, ident)
        last = link.get("last_ok_at") if isinstance(link.get("last_ok_at"), str) else None
        live = link.get("secretary_live")
        rows.append({
            "id": ident, "kind": "card", "alias": str(card.get("alias") or ""), "fp8": None,
            "secretary_name": secretary.get("name") if isinstance(secretary.get("name"), str) else None,
            "connection": "connected" if _within(last, now) else "disconnected",
            "secretary_live": live if live in peer_queue.LIVE else None,
            "last_connected_at": last, "queued": queued, "blocked": blocked,
            "revoked_by_peer": link.get("revoked_by_peer") is True, "legacy": link.get("legacy") is True,
        })
    return rows


def upstream_rows(home):
    """Paired upstreams on a Mac (a Windows host board pairs the 1407 way and has no conversation list)."""
    if host_send.windows_host():
        return []
    try:
        state = host_send._read_file(home) or {}
    except (OSError, ValueError, UnicodeError):
        return []
    readonly = set(state.get("readonly") or [])
    table = box.read_upstreams(home)
    keys = authorized_keys.load()[1]
    rows = []
    for row in state.get("paired") or []:
        fingerprint = row.get("fingerprint") if isinstance(row, dict) else None
        if not isinstance(fingerprint, str) or fingerprint in readonly:
            continue
        try:
            path = box.box_path(home, fingerprint)
        except ValueError:
            continue
        try:
            waiting = len(box.rows_of(path))
        except ValueError:
            waiting = 0
        entry = table.get(fingerprint) if isinstance(table.get(fingerprint), dict) else {}
        pulled = entry.get("pulled")
        connected = isinstance(pulled, (int, float)) and 0 <= time.time() - pulled <= CONNECTED
        blocked = None
        if waiting and not state.get("enabled"):
            blocked = "off"
        elif waiting and fingerprint not in keys:
            blocked = "not_authorized"
        elif waiting and not connected:
            blocked = "offline"
        rows.append({
            "id": peer_pairing.peer_id(fingerprint), "kind": "upstream", "alias": str(row.get("alias") or ""),
            "fp8": host_send.fp8_of(fingerprint), "secretary_name": entry.get("secretary_name") or None,
            "connection": "connected" if connected else "disconnected", "secretary_live": None,
            "last_connected_at": entry.get("last_pull_at") if isinstance(entry.get("last_pull_at"), str) else None,
            "queued": waiting, "blocked": blocked, "revoked_by_peer": False, "legacy": entry.get("legacy") is True,
        })
    return rows


def peers(home):
    now = datetime.now(timezone.utc)
    return {"peers": card_rows(home, now) + upstream_rows(home), "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def log_page(home, query):
    """(status, body) for one conversation: peer, since (a rev, default 0), limit (1..200, default 100)."""
    params = parse_qs(query, keep_blank_values=True)
    if set(params) - {"peer", "since", "limit"} or any(len(value) != 1 for value in params.values()):
        return 400, {"error": "invalid_request"}
    peer = params.get("peer", [""])[0]
    since = params.get("since", ["0"])[0]
    limit = params.get("limit", ["100"])[0]
    numbers = all(text.isascii() and text.isdigit() and len(text) <= 12 for text in (since, limit))
    if not peer_chat.valid_id(peer) or not numbers or not 1 <= int(limit) <= LOG_LIMIT:
        return 400, {"error": "invalid_request"}
    return 200, peer_chat.read(home, peer, int(since), int(limit))


def serve(handler, url):
    """Both routes answer only the local owner's token."""
    if not handler.local_owner():
        return handler.send_error(403)
    home = (handler.paths or {}).get("root")
    if url.path == PEERS:
        return handler._send_json_body(peers(home))
    status, body = log_page(home, url.query)
    return handler._send_json_body(body, status)
