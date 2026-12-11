"""Private return mail for paired upstream keys. All spool changes take the pairing lock."""
import base64
import binascii
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
import uuid
from urllib.parse import parse_qs

import authorized_keys
import host_send as host
from fleet_roster import atomic_write
import peer_chat
import peer_pairing

READ = "/api/peer-outbox"
ACK = READ + "/ack"
MAX_ROWS = 500
TTL = 7 * 24 * 3600
PAGE = 8


def box_path(home, fingerprint):
    # Hex encodes the complete digest, including on case-insensitive filesystems.
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint):
        raise ValueError("上游指纹格式有误")
    digest = base64.b64decode(fingerprint[7:] + "=", validate=True)
    directory = Path(home) / "peer-outbox"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory / ("SHA256-" + digest.hex() + ".jsonl")


def mailbox_id(path):
    identity = path.with_suffix(".id")
    try:
        return identity.read_text(encoding="ascii")
    except FileNotFoundError:
        value = uuid.uuid4().hex
        atomic_write(identity, value.encode())
        return value


def rows_of(path):
    try:
        with path.open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream]
    except FileNotFoundError:
        return []


def save_rows(path, rows):
    atomic_write(path, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode())


def _matches(row, target):
    fingerprint = row.get("fingerprint") or ""
    return target in (row.get("alias"), host.fp8_of(fingerprint), peer_pairing.peer_id(fingerprint))


def pairing_rows(state, name):
    rows = state.get(name)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError("配对记录格式不对")
    for row in rows:
        fingerprint = row.get("fingerprint") if isinstance(row, dict) else None
        if not isinstance(fingerprint, str) or not peer_pairing.FINGERPRINT.fullmatch(fingerprint):
            raise ValueError("配对记录的指纹不对")
    return rows


def report(home, target, text, sender="secretary", request_id=None, on_selected=None):
    """Queue one sentence for an upstream (`say <upstream>`, alias `report`). Returns a result dict:
    code (QUEUED_OFFLINE / OFF / REVOKED / NO_UPSTREAM / INVALID), detail, and for a stored sentence
    request_id, peer_id, fingerprint and whether it was already there."""
    issue = host.say_problem(text)
    if issue:
        raise ValueError(issue)
    request_id = request_id or uuid.uuid4().hex
    with host._lock(home):
        state = host._read_file(home) or host._blank()
        paired = pairing_rows(state, "paired")
        pairing_rows(state, "pending")
        pairing_rows(state, "revoked")
        host._migrate(state)
        upstreams = [r for r in paired
                     if r["fingerprint"] not in (state.get("readonly") or [])]
        if target is not None:
            upstreams = [r for r in upstreams if _matches(r, target)]
            if not upstreams and any(_matches(r, target) for r in state.get("revoked") or []):
                return dict(code="REVOKED", detail="你已撤销这台上游，先在设置里解除")
        if not upstreams:
            return dict(code="NO_UPSTREAM", detail="没有匹配的已配对上游")
        if len(upstreams) != 1:
            return dict(code="INVALID", detail="上游不唯一，请用 --to 指明")
        up = upstreams[0]
        peer_id = peer_pairing.peer_id(up["fingerprint"])
        path = box_path(home, up["fingerprint"])
        rows = rows_of(path)
        result = dict(code="OFF" if not state.get("enabled") else "QUEUED_OFFLINE", request_id=request_id,
                      peer_id=peer_id, fingerprint=up["fingerprint"], alias=up["alias"], known=False)
        if on_selected is not None:
            on_selected(up["fingerprint"], result["code"])
        with peer_chat.open_chat(home, peer_id) as chat:
            known = chat.get(request_id)
            if known is not None:
                return dict(result, known=True, detail="这句话已经存过")
            counter = path.with_suffix(".seq")
            last = int(counter.read_bytes()) if counter.exists() else 0
            seq = max(last, rows[-1]["seq"] if rows else 0) + 1
            now = time.time()
            row = dict(seq=seq, at=now, request_id=request_id, text=text, **{"from": sender})
            kept = [r for r in rows if r["at"] > now - TTL]
            expired = [r for r in rows if r not in kept]
            over = kept[:max(0, len(kept) - (MAX_ROWS - 1))]
            kept = kept[len(over):]
            atomic_write(counter, str(seq).encode())
            save_rows(path, kept + [row])
            chat.add(request_id, "out", sender, text, "queued", "off" if result["code"] == "OFF" else None)
            for gone, reason in [(r, "expired") for r in expired] + [(r, "over_limit") for r in over]:
                chat.set_state(gone.get("request_id"), "dropped", reason)
            for reason, count in (("expired", len(expired)), ("over_limit", len(over))):
                if count:
                    chat.note("dropped", count=count, reason=reason)
        host.append_peer_log(home, direction="report_out", peer_id="", alias=up["alias"],
                             fingerprint=up["fingerprint"], request_id=request_id,
                             code="QUEUED", preview=text)
    detail = f"已存入上游发件箱，序号 {seq}"
    if expired or over:
        detail += f"，已清掉 {len(expired) + len(over)} 条过期或超量的话"
    return dict(result, detail=detail)


UPSTREAMS = "upstreams.json"
TOUCH_EVERY = 5


def upstreams_path(home):
    return peer_chat.private_dir(Path(home) / "peers") / UPSTREAMS


def read_upstreams(home):
    try:
        value = json.loads(upstreams_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _hint(raw):
    """The unsigned display hint a new upstream adds to its proof: a cleaned name and a build, nothing else."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("secretary")
    name = "".join(ch for ch in name if host.plain_alias(ch) and ch not in "【】")[:40] if isinstance(name, str) else ""
    build = raw.get("build") if type(raw.get("build")) is int and 0 < raw["build"] <= host.BUILD_LIMIT else None
    return {"secretary": name or None, "build": build}


def touch_upstream(home, fingerprint, raw_hint):
    """Remember when this upstream last pulled (at most every TOUCH_EVERY seconds) and what it said about itself."""
    hint = _hint(raw_hint)
    now = time.time()
    path = upstreams_path(home)
    with path.with_suffix(".lock").open("a+b") as lock:
        host.acquire_lock(lock)
        table = read_upstreams(home)
        entry = {"last_pull_at": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "pulled": now, "secretary_name": (hint or {}).get("secretary"),
                 "build": (hint or {}).get("build"), "legacy": hint is None}
        old = table.get(fingerprint) if isinstance(table.get(fingerprint), dict) else {}
        same = all(old.get(key) == entry[key] for key in ("secretary_name", "build", "legacy"))
        if same and isinstance(old.get("pulled"), (int, float)) and now - old["pulled"] < TOUCH_EVERY:
            return
        table[fingerprint] = entry
        atomic_write(path, json.dumps(table, ensure_ascii=False).encode("utf-8"))
        os.chmod(path, 0o600)


def authorized(home, route, cursor, body):
    if not isinstance(body, dict):
        return 403, {"code": "not_paired"}
    try:
        if any(not isinstance(body[k], str) for k in ("public_key", "signature", "request_id", "alias", "token")):
            raise ValueError
        ident = body["request_id"]
        if not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise ValueError
        public = body["public_key"]
        fp = host.fingerprint_of(public)
        payload = host.canonical(body["alias"], fp, ident, "", str(cursor), route)
        if not host.verify(public, fp, payload, body["signature"]):
            raise ValueError
    except (ValueError, KeyError):
        return 403, {"code": "not_paired"}
    mac = not host.windows_host()
    keys = authorized_keys.load()[1] if mac else frozenset()
    with host._lock(home):
        state = host._read_file(home) or host._blank()
        host._migrate(state)
        # Same judgement as /api/remote-send on a Mac: revoked, then authorized_keys, then the switch, then the token.
        refused = peer_pairing.check(state, fp, keys) if mac else None
        if refused is not None:
            return 403, {"code": "not_paired", "reason": refused["reason"]}
        up = host._paired(state, fp)
        if not state.get("enabled"):
            return 403, {"code": "off"}
        if fp in (state.get("readonly") or []) or not host.valid_token(state, up, body["token"]):
            return 403, {"code": "not_paired"}
        path = box_path(home, fp)
        rows = rows_of(path)
        cutoff = time.time() - TTL
        kept = [r for r in rows if r["at"] > cutoff]
        acked = False
        if route == ACK:
            before = len(kept)
            kept = [r for r in kept if (r["seq"], r["request_id"]) != (cursor, ident)]
            acked = len(kept) != before
        expired = [r for r in rows if r["at"] <= cutoff]
        if acked or expired:
            with peer_chat.open_chat(home, peer_pairing.peer_id(fp)) as chat:
                # Written once the record is open: its one-time 1407 import has seen this outbox as it was,
                # so an old report still here is imported as queued and then moves on to delivered or dropped.
                save_rows(path, kept)
                if acked:
                    chat.set_state(ident, "delivered")
                for gone in expired:
                    chat.set_state(gone.get("request_id"), "dropped", "expired")
                if expired:
                    chat.note("dropped", count=len(expired), reason="expired")
        result = dict(ok=True, pending=len(kept))
        if route == READ:
            touch_upstream(home, fp, body.get("peer"))
            result["mailbox"] = mailbox_id(path)
            result["rows"] = [r for r in kept if r["seq"] > cursor][:PAGE]
        return 200, result


def serve(handler, url):
    if (not handler.local_host() or handler.client_address[0] not in ("127.0.0.1", "::1")
            or handler.demo_read_only() or "Origin" in handler.headers
            or (handler.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site"):
        return handler._send_json_body({"code": "read_only"}, 403)
    if url.path == READ:
        headers = handler.headers.get_all("X-Peer-Proof", [])
        if len(headers) != 1 or len(headers[0]) > 16 * 1024:
            return handler._send_json_body({"code": "not_paired"}, 403)
        try:
            body = json.loads(base64.b64decode(headers[0], validate=True))
        except (ValueError, binascii.Error, RecursionError):
            return handler._send_json_body({"code": "not_paired"}, 403)
        query = parse_qs(url.query, keep_blank_values=True)
        values = query.get("since", [])
        if set(query) != {"since"} or len(values) != 1 or not re.fullmatch(r"[0-9]{1,19}", values[0]):
            return handler._send_json_body({"code": "invalid"}, 400)
        cursor = int(values[0])
    else:
        body = handler._read_json(same_origin=False)
        if body is None:
            return
        cursor = body.get("seq") if isinstance(body, dict) else None
        if type(cursor) is not int or not 0 < cursor < 10**19 or url.query:
            return handler._send_json_body({"code": "invalid"}, 400)
    status, result = authorized(handler.paths["root"], url.path, cursor, body)
    handler._send_json_body(result, status)
