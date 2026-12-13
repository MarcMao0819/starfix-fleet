"""Withdraw one message that is still waiting in a member's own input queue, and hand its text back.

The queue lives in the member's program, not in Starfix:
  Claude Code (tmux or iTerm)  Up pulls every queued message back into the box; clear it, then
                               put the other messages back in their original order. The screen is
                               read first: a queued message that is not one of ours means hands off.
  Codex in a terminal          Shift+Left pulls back only the newest queued message.
  Codex desktop                thread/queue/delete on its control socket.
A send that ended as `queued` leaves one small record under $FLEET_HOME/.send-queue so the
message can be found again by its delivery id. Nothing is typed unless the screen shows the
message still queued and the input box is empty.
"""
import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat as stat_mod
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

LIB = Path(__file__).resolve().parent / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import claude_composer as claude  # noqa: E402
import codex_composer as codex  # noqa: E402
import isolation_guard  # noqa: E402
import send_feed  # noqa: E402
from lib.delivery_headers import SAFE_ID, room_delivery  # noqa: E402

KEEP_SECONDS = 48 * 3600
CODEX_HINT = "⇧← edit last queued message"
PASTE_MARK = {"claude": re.compile(r"\[Pasted text #[1-9]\d*(?: \+(\d+) lines?)?\]"),
              "codex": re.compile(r"\[Pasted Content ([1-9]\d*) chars\]")}

RECALLED, DELIVERED, FAILED, UNSUPPORTED = "RECALLED", "DELIVERED", "FAILED", "UNSUPPORTED"
EXIT = {RECALLED: 0, FAILED: 1, DELIVERED: 2, UNSUPPORTED: 3}
ABSENT = "absent"  # Screen observation, settled under the sender lock.
NOT_TAKEN = "对方没收到这句"
GONE = "已经送到，撤不回了"
UNSEEN = "对方那里排着话，但屏上认不出这句还在不在里面，没敢动"
FOREIGN = "排队里有别人打的话，这句先不撤"
DISMISSED = "dismissed"  # the owner withdrew this delivery by hand; no later take may land it

_queue_lock = threading.Lock()
_pin_local = threading.local()
_file_row_cache = {}
_queue_dir_cache = {}
_fleet_import_mod = None


@contextlib.contextmanager
def batch_pin(home):
    """Pin per-file stat rechecks within one multi-member poll while dir mtime is unchanged."""
    if not home:
        yield
        return
    folder_str = os.fspath(Path(home) / ".send-queue")
    counts = getattr(_pin_local, "counts", None)
    if counts is None:
        counts = _pin_local.counts = {}
    depth = counts.get(folder_str, 0)
    if depth == 0:
        with _queue_lock:
            state = _queue_dir_cache.get(folder_str)
            if state is not None:
                state["pin_verified"] = False
    counts[folder_str] = depth + 1
    try:
        yield
    finally:
        if depth == 0:
            counts.pop(folder_str, None)
        else:
            counts[folder_str] = depth


def _file_sig(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _row_sort_key(row):
    at = row.get("at")
    ident = row.get("id")
    return (at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0,
            ident if isinstance(ident, str) else str(ident or ""))


def _read_row_unlocked(path_str, sig):
    cached = _file_row_cache.get(path_str)
    if cached is not None and cached[0] == sig:
        return cached[1]
    actual_sig = sig
    try:
        with open(path_str, encoding="utf-8") as handle:
            actual_sig = _file_sig(os.fstat(handle.fileno()))
            parsed = json.load(handle)
    except (OSError, ValueError):
        parsed = None
    row = dict(parsed) if isinstance(parsed, dict) else None
    if path_str not in _file_row_cache and len(_file_row_cache) >= 4096:
        _file_row_cache.pop(next(iter(_file_row_cache)))
    _file_row_cache[path_str] = (actual_sig, row)
    return row


def _queue_snapshot(home):
    folder_str = os.fspath(Path(home) / ".send-queue")
    env = dict(os.environ, FLEET_HOME=str(home))
    isolated = isolation_guard.is_test_instance(env)
    if isolated and isolation_guard.record_path(folder_str, env) is None:
        return (), {}, False
    try:
        dir_st = os.stat(folder_str)
    except OSError:
        with _queue_lock:
            _queue_dir_cache.pop(folder_str, None)
        return (), {}, False
    if not stat_mod.S_ISDIR(dir_st.st_mode):
        return (), {}, False
    dir_sig = (dir_st.st_dev, dir_st.st_ino, dir_st.st_mtime_ns)
    pinned = folder_str in (getattr(_pin_local, "counts", None) or ())
    with _queue_lock:
        state = _queue_dir_cache.get(folder_str)
        if state is not None and state["dir_sig"] == dir_sig:
            if pinned and state.get("pin_verified"):
                return state["rows"], state["by_status"], bool(state["names"])
            paths = state["paths"]
            prev_sigs = state["sigs"]
            changed = False
            entries = []
            for name, full in paths:
                if isolated and isolation_guard.record_path(full, env) is None:
                    changed = True
                    continue
                try:
                    sig = _file_sig(os.stat(full))
                except OSError:
                    changed = True
                    continue
                if prev_sigs.get(name) != sig:
                    changed = True
                entries.append((name, full, sig))
            if not changed and len(entries) == len(paths):
                if pinned:
                    state["pin_verified"] = True
                return state["rows"], state["by_status"], bool(paths)
            names = tuple(item[0] for item in entries)
            path_pairs = tuple((item[0], item[1]) for item in entries)
        else:
            entries = []
            try:
                with os.scandir(folder_str) as it:
                    for entry in it:
                        name = entry.name
                        if name.startswith(".") or not name.endswith(".json"):
                            continue
                        if isolated and entry.is_symlink() and isolation_guard.record_path(entry.path, env) is None:
                            continue
                        try:
                            sig = _file_sig(entry.stat())
                        except OSError:
                            continue
                        entries.append((name, entry.path, sig))
            except OSError:
                return (), {}, False
            entries.sort(key=lambda item: item[0])
            names = tuple(item[0] for item in entries)
            path_pairs = tuple((item[0], item[1]) for item in entries)
            if state is not None and names == state["names"]:
                prev_sigs = state["sigs"]
                if all(prev_sigs.get(name) == sig for name, _, sig in entries):
                    state["dir_sig"] = dir_sig
                    state["pin_verified"] = pinned
                    return state["rows"], state["by_status"], bool(names)

        sigs = {}
        valid = []
        for name, full, sig in entries:
            sigs[name] = sig
            row = _read_row_unlocked(full, sig)
            if row is not None:
                valid.append(row)
        valid.sort(key=_row_sort_key)
        buckets = {}
        for row in valid:
            buckets.setdefault(row.get("status"), []).append(row)
        by_status = {status: tuple(items) for status, items in buckets.items()}
        rows_tuple = tuple(valid)
        if folder_str not in _queue_dir_cache and len(_queue_dir_cache) >= 128:
            _queue_dir_cache.pop(next(iter(_queue_dir_cache)))
        _queue_dir_cache[folder_str] = {
            "dir_sig": dir_sig,
            "names": names,
            "paths": path_pairs,
            "sigs": sigs,
            "rows": rows_tuple,
            "by_status": by_status,
            "pin_verified": pinned,
        }
        return rows_tuple, by_status, bool(names)


def fleet_home():
    return Path(os.environ.get("FLEET_HOME") or Path.home() / "fleet-data")


def queue_dir(home):
    path = Path(home) / ".send-queue"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def save(home, row):
    if row.get("stage"):
        status = row["status"]
        if status not in ("delivered", "queued", "unconfirmed", "deferred", "submitting"):
            row.pop("stage", None)
        elif status != "delivered" or row["stage"] != "written":
            row["stage"] = "queued" if status in ("deferred", "submitting") else status
        if row.get("stage") != "queued":
            row.pop("queue", None)
    folder = queue_dir(home)
    path = folder / (row["id"] + ".json")
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    path_str = os.fspath(path)
    folder_str = os.fspath(folder)
    with _queue_lock:
        _file_row_cache.pop(path_str, None)
        _queue_dir_cache.pop(folder_str, None)


def load(home, ident):
    if not SAFE_ID.fullmatch(ident or ""):
        return None
    path = isolation_guard.record_path(Path(home) / ".send-queue" / (ident + ".json"),
                                      dict(os.environ, FLEET_HOME=str(home)))
    if path is None:
        return None
    path_str = os.fspath(path)
    try:
        sig = _file_sig(os.stat(path_str))
    except OSError:
        return None
    with _queue_lock:
        row = _read_row_unlocked(path_str, sig)
    return dict(row) if isinstance(row, dict) and row.get("id") == ident else None


def delivery_prior(home, ident, backend, target, text, socket="", member=None, replay=None):
    """Classify an existing id while the caller holds the per-id send lock."""
    body = hashlib.sha256(text.encode()).hexdigest()
    row = load(home, ident)
    if row is None:
        return body, "new", ""
    cli = row.get("cli") or backend
    saved_socket = row.get("socket") or ""
    sockets_match = saved_socket == socket or (
        saved_socket and socket and os.path.realpath(saved_socket) == os.path.realpath(socket))
    if (row.get("backend"), row.get("target")) != (backend, target) or not sockets_match:
        return body, "conflict", cli
    if row.get("recipientKey"):
        if member is None:
            from sessions.terminal_receipts import member_for
            member = member_for(send_feed.roster(home), backend, target)
        if row["recipientKey"] != member:
            return body, "conflict", cli
    if (replay and row.get("local") and row["status"] == "deferred"
            and row.get("binding") == replay and row.get("text") == text):
        return row.get("bodyHash") or body, "new", cli
    if (row.get("bodyHash") or body) != body or (not row.get("bodyHash") and row.get("text") != text):
        return body, "conflict", cli
    return body, {"written": "delivered"}.get(row.get("stage"), row["status"]), cli


def squash(text):
    return re.sub(r"\s+", " ", text or "").strip()


# 整行相等不限长短。只作为更长文本里的连续子串时，短句（「好」「可以」）不算。
MIN_SUBSTRING = 8


def contained(want, taken):
    """Squashed want is one full line of taken, or a long enough continuous piece of it.

    Exact equality stays with the one-event-one-row match. A short phrase inside a
    longer line is not this message.
    """
    needle = squash(want if isinstance(want, str) else "")
    if not needle or not isinstance(taken, str):
        return False
    whole = squash(taken)
    if not whole or needle == whole:
        return False
    lines = [squash(line) for line in taken.splitlines() if squash(line)]
    if needle in lines:
        return True
    return len(needle) >= MIN_SUBSTRING and needle in whole


def file_born_ns(path):
    """When this session file was created, in nanoseconds, or None when that is unknown."""
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    born = getattr(stat, "st_birthtime", None)
    if isinstance(born, (int, float)) and born > 0:
        return int(born * 1_000_000_000)
    return None


def _same_cwd(left, right):
    if not isinstance(left, str) or not isinstance(right, str) or not left or not right:
        return False
    if os.path.normpath(left) == os.path.normpath(right):
        return True
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False


def as_ns(value):
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        from datetime import datetime, timezone
        when = datetime.fromisoformat(text)
    except ValueError:
        return 0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp() * 1_000_000_000)


def _same_target(saved, live):
    if not saved or not live:
        return False
    if saved == live:
        return True
    global _fleet_import_mod
    if _fleet_import_mod is None:
        from sessions.member_transcript import fleet_import
        _fleet_import_mod = fleet_import
    return _fleet_import_mod.same_iterm(saved, live) or _fleet_import_mod.same_iterm(live, saved)


def _iter_rows(home, target=None, statuses=None):
    all_rows, by_status, _ = _queue_snapshot(home)
    if not all_rows:
        return ()
    if statuses is None:
        candidates = all_rows
    elif len(statuses) == 1:
        candidates = by_status.get(next(iter(statuses)), ())
    else:
        groups = [by_status[s] for s in statuses if s in by_status]
        if not groups:
            return ()
        if len(groups) == 1:
            candidates = groups[0]
        else:
            combined = [row for group in groups for row in group]
            combined.sort(key=_row_sort_key)
            candidates = combined
    if target is None:
        return candidates
    return [row for row in candidates if _same_target(row.get("target"), target)]


def queued_for(home, target):
    """Queued sends still waiting for this member, oldest first. The chat shows them as 排队中."""
    if not target:
        return []
    found = []
    for row in _iter_rows(home, target, ("queued", "deferred", "submitting")):
        text, ident = row.get("text"), row.get("id")
        if not isinstance(text, str) or not text.strip() or not isinstance(ident, str):
            continue
        found.append((row.get("at") or 0, ident, text))
    found.sort()
    return [{"id": ident, "text": text} for _, ident, text in found]


def _load_rows(home, target=None, statuses=None):
    return [dict(row) for row in _iter_rows(home, target, statuses)]


def _roster_owner(home, backend, target, roster=None):
    if not backend or not target:
        return None
    table = roster
    if table is None:
        table = send_feed.roster(home)
    if not isinstance(table, dict) or not table:
        return None
    from sessions.terminal_receipts import member_for
    return member_for(table, backend, target)


def _queue_is_test_instance(home):
    return isolation_guard.is_test_instance(dict(os.environ, FLEET_HOME=str(home)))


def _tmux_receipt_path(socket):
    return os.path.realpath(socket or isolation_guard.tmux_socket(["-L", "fleet"]))


def same_receipt_socket(home, backend, stored, expected):
    """The isolated sender records the checked path, which can differ from the caller's spelling."""
    if stored == expected:
        return True
    return (backend == "tmux" and isinstance(stored, str) and isinstance(expected, str)
            and _queue_is_test_instance(home) and _tmux_receipt_path(stored) == _tmux_receipt_path(expected))


def _row_matches_owner(home, row, *, recipient=None, backend=None, socket=None, roster=None):
    if backend:
        if row.get("backend") != backend:
            return False
        if backend == "tmux":
            expected = os.environ.get("FLEET_TMUX_SOCKET", "") if socket is None else socket
            if not same_receipt_socket(home, backend, row.get("socket") or "", expected):
                return False
    elif socket is not None and row.get("backend") == "tmux":
        if not same_receipt_socket(home, "tmux", row.get("socket") or "", socket):
            return False
    if recipient:
        stored = row.get("recipientKey")
        if isinstance(stored, str) and stored:
            if stored != recipient:
                return False
        else:
            owner = _roster_owner(home, row.get("backend"), row.get("target"), roster=roster)
            if owner is not None and owner != recipient:
                return False
    return True


def queued_rows(home, target, *, recipient=None, backend=None, socket=None, roster=None):
    """Queued records still waiting for this member, oldest first."""
    found = []
    for row in _iter_rows(home, target, ("queued",)):
        text, ident = row.get("text"), row.get("id")
        if not (isinstance(text, str) and text.strip() and isinstance(ident, str)):
            continue
        if not _row_matches_owner(home, row, recipient=recipient, backend=backend, socket=socket, roster=roster):
            continue
        found.append(dict(row))
    return found


def recalled_rows(home, target, *, recipient=None, backend=None, socket=None, roster=None):
    """Recalled records for this member, oldest first. A later send can still deliver them."""
    found = []
    for row in _iter_rows(home, target, ("recalled",)):
        text, ident = row.get("text"), row.get("id")
        if not (isinstance(text, str) and text.strip() and isinstance(ident, str)):
            continue
        if not _row_matches_owner(home, row, recipient=recipient, backend=backend, socket=socket, roster=roster):
            continue
        found.append(dict(row))
    return found


def _iso_ns(stamp):
    from datetime import datetime, timezone
    when = datetime.fromtimestamp(int(stamp) / 1_000_000_000, timezone.utc)
    return when.isoformat().replace("+00:00", "Z")


def delivered_rows(home, target, *, recipient=None, backend=None, socket=None, roster=None):
    """Delivered records for this member, oldest first."""
    found = []
    for row in _iter_rows(home, target, ("delivered",)):
        text, ident = row.get("text"), row.get("id")
        if not (isinstance(text, str) and text.strip() and isinstance(ident, str)):
            continue
        if not _row_matches_owner(home, row, recipient=recipient, backend=backend, socket=socket, roster=roster):
            continue
        found.append(dict(row))
    return found


def place_delivered_messages(home, target, messages, born_ns, *, recipient=None, backend=None, socket=None, roster=None):
    """Put sends taken before this session at the start, marked delivered.

    The current page only reaches the start of the session when it has no older
    page. Lines already visible, and anything queued during this session, stay out.
    """
    if not born_ns or not target or not isinstance(messages, list):
        return messages
    shown = [item.get("text") if isinstance(item, dict) else "" for item in messages]
    extras = []
    for row in delivered_rows(home, target, recipient=recipient, backend=backend, socket=socket, roster=roster):
        if row.get("stage") == "written" or row.get("evidence") == "screen":
            continue
        text, ident = row["text"], row["id"]
        at = int(row.get("at") or 0)
        if at <= 0 or at >= int(born_ns):
            continue
        if any(squash(text) == squash(body) or contained(text, body or "") for body in shown):
            continue
        extras.append({
            "id": ident, "time": _iso_ns(at), "role": "user", "type": "text",
            "text": text, "delivered": True,
        })
    return extras + messages if extras else messages


def pending_for(home, target, recipient=None, backend=None):
    """Lines the chat still draws: queued, and untracked with the gray note."""
    items = []
    for row in _iter_rows(home, target, ("queued", "untracked", "deferred", "submitting", "failed")):
        text, ident, status = row.get("text"), row.get("id"), row.get("status")
        if not isinstance(text, str) or not text.strip() or not isinstance(ident, str):
            continue
        if backend and (backend != row["backend"] or backend == "tmux" and
                        not same_receipt_socket(home, backend, row.get("socket") or "",
                                                os.environ.get("FLEET_TMUX_SOCKET", ""))):
            continue
        if recipient and row.get("recipientKey") and row["recipientKey"] != recipient:
            continue
        if status == "failed" and not (row.get("codexMark") or row.get("reason") == "not-taken"):
            continue
        if status in ("deferred", "submitting"):
            status = "queued"
        item = {"id": ident, "text": text, "status": status}
        if row.get("at") is not None:
            item["at"] = str(row["at"])
        items.append(item)
    return items


def _note_status(home, row, status, table):
    """Write a row's new status and note the event. False when the write was dropped.

    A delivery the owner withdrew by hand stays withdrawn: a later take never
    lands it, so the row on disk is the one that decides.
    """
    if status == "delivered" and isinstance(row.get("id"), str):
        current = load(home, row["id"])
        if current is not None and current.get(DISMISSED):
            return False
    if status == "delivered" and row.get("stage"):
        row["stage"] = "delivered"
    if status == "queued" and row.get("stage"):
        row["recallable"] = True
    if status == "unconfirmed" and row.get("position") and "unconfirmedAt" not in row:
        row["unconfirmedAt"] = time.time_ns()
    row["status"] = status
    save(home, row)
    if table[0] is None:
        table[0] = send_feed.roster(home)
    send_feed.note(home, id=row["id"], status=status, source=row.get("source") or "",
                   to=row.get("recipientKey") or send_feed.member_for(table[0], row.get("backend"), row.get("target")),
                   **send_feed.stage_fields(row))
    return True


def _unpack_event(entry):
    if isinstance(entry, (tuple, list)) and len(entry) >= 3:
        origin = entry[2] if isinstance(entry[2], dict) else None
        return entry[0], entry[1], origin
    when, text = entry
    return when, text, None


def _origin_key(origin):
    if isinstance(origin, dict):
        key = origin.get("key")
        if isinstance(key, str) and key:
            return key
    return None


def _unkeyed_take(origin):
    return origin.get("unkeyedTakeKey") if origin and not _origin_key(origin) else None


def _event_eligible(stamp, origin, row):
    mark = row.get("logMark")
    if isinstance(mark, dict) and isinstance(origin, dict):
        if (origin.get("dev"), origin.get("ino")) == (mark.get("dev"), mark.get("ino")):
            ev_off = origin.get("offset")
            mk_off = mark.get("offset")
            if isinstance(ev_off, int) and isinstance(mk_off, int):
                if ev_off < mk_off:
                    return False
                if stamp <= 0:
                    return True
    if stamp <= 0:
        return False
    at = int(row.get("at") or 0)
    return stamp >= at - 1_000_000_000


def _event_index(events, unkeyed=None):
    raw = []
    buckets = {}
    for entry in events:
        when, text, origin = _unpack_event(entry)
        body = text if isinstance(text, str) else ""
        key = squash(body)
        if not key:
            continue
        stamp = as_ns(when)
        if unkeyed is not None and not _origin_key(origin):
            origin = dict(origin or {})
            origin["unkeyedTakeKey"] = unkeyed.key(stamp, key, origin.get("unkeyedSource"))
        raw.append((stamp, body, origin))
        buckets.setdefault(key, []).append((stamp, origin))
    for items in buckets.values():
        items.sort(key=lambda pair: (pair[0], _origin_key(pair[1]) or ""))
    return raw, buckets


def _match_taken(rows, buckets, raw, finish, waiting, claimed_exact=None, claimed_contained=None, unkeyed=None):
    """One exact event takes one row still in `waiting`. A longer text can take every row inside it."""
    if claimed_exact is None:
        claimed_exact = set()
    if claimed_contained is None:
        claimed_contained = set()
    for row in rows:
        if row.get("status") != waiting:
            continue
        norm = squash(row.get("text") or "")
        candidates = buckets.get(norm)
        if not candidates:
            continue
        index = next(
            (i for i, (when, origin) in enumerate(candidates)
             if (not (okey := _origin_key(origin)) or okey not in claimed_exact)
             and (not (key := _unkeyed_take(origin)) or not unkeyed.has_claim(key))
             and _event_eligible(when, origin, row)),
            None,
        )
        if index is None:
            continue
        _when, origin = candidates.pop(index)
        if key := _unkeyed_take(origin):
            unkeyed.finish(row, [*key, 0, len(norm)], finish)
            continue
        okey = _origin_key(origin)
        if okey and waiting in ("queued", "recalled"):
            row["settledBy"] = okey
            claimed_exact.add(okey)
        finish(row)
    for row in rows:
        if row.get("status") != waiting:
            continue
        text = row.get("text") or ""
        norm = squash(text)
        matched_origin = None
        claim = None
        found = False
        for when, body, origin in raw:
            if not _event_eligible(when, origin, row) or not contained(text, body):
                continue
            okey = _origin_key(origin)
            if okey:
                tag = f"{okey}~{norm}"
                if tag in claimed_contained:
                    continue
                matched_origin = tag
            elif key := _unkeyed_take(origin):
                claim = unkeyed.part(key, body, norm)
                if claim is None:
                    continue
            found = True
            break
        if found:
            if claim is not None:
                unkeyed.finish(row, claim, finish)
                continue
            if matched_origin:
                row["settledBy"] = matched_origin
                claimed_contained.add(matched_origin)
            finish(row)


def _event_hash(body):
    return hashlib.sha256(squash(body).encode("utf-8")).hexdigest()[:16]


def _agy_event_slots(events):
    slots = []
    for entry in events:
        when, text, origin = _unpack_event(entry)
        body = text if isinstance(text, str) else ""
        key = squash(body)
        if not key:
            continue
        stamp = as_ns(when)
        lines = [squash(line) for line in body.splitlines() if squash(line)]
        slots.append({
            "at": stamp,
            "body": body,
            "key": key,
            "hash": _event_hash(body),
            "ref": origin.get("ref") if origin else None,
            "origin": origin,
            "lines": lines,
            "exact_used": False,
            "used_parts": {},
        })
    slots.sort(key=lambda slot: slot["at"])
    return slots


def _slot_capacity(slot, needle):
    if not needle or slot["exact_used"]:
        return 0
    if slot["key"] == needle:
        return 1
    if not contained(needle, slot["body"]):
        return 0
    line_hits = slot["lines"].count(needle)
    total = line_hits if line_hits > 0 else slot["key"].count(needle)
    return max(0, total - slot["used_parts"].get(needle, 0))


def _consume_slot(slot, needle):
    if slot["key"] == needle:
        slot["exact_used"] = True
    else:
        slot["used_parts"][needle] = slot["used_parts"].get(needle, 0) + 1


def _claim_for(slot):
    claim = {"at": slot["at"], "hash": slot["hash"]}
    if slot["ref"]:
        claim["ref"] = slot["ref"]
    return claim


def _deduct_delivered(slots, delivered):
    """Reserve events already consumed by previously delivered rows on disk."""
    legacy = []
    for row in delivered:
        claim = row.get("takenEvent")
        settled = row.get("settledBy")
        if not claim and not settled:
            legacy.append(row)
            continue
        needle = squash(row.get("text") or "")
        for slot in slots:
            if isinstance(claim, dict):
                if slot["at"] != claim.get("at") or slot["hash"] != claim.get("hash"):
                    continue
                if claim.get("ref") and slot["ref"] and slot["ref"] != claim["ref"]:
                    continue
            else:
                origin = _origin_key(slot["origin"])
                if not origin or settled not in (origin, f"{origin}~{needle}"):
                    continue
            if _slot_capacity(slot, needle) > 0:
                _consume_slot(slot, needle)
                break
    # Older receipts can predate either claim field. Keep 1175's exact-match
    # fallback for a known input, after deducting every explicit claim.
    for row in legacy:
        needle = squash(row.get("text") or "")
        for slot in slots:
            if (slot["key"] == needle and _origin_key(slot["origin"])
                    and _slot_capacity(slot, needle) and _event_eligible(slot["at"], slot["origin"], row)):
                _consume_slot(slot, needle)
                break


def _match_agy_taken(rows, slots, finish, waiting):
    """An input takes one exact receipt or each occurrence in a batch once."""
    for exact in (True, False):
        for row in rows:
            if row.get("status") != waiting:
                continue
            needle = squash(row.get("text") or "")
            for slot in slots:
                if (slot["key"] == needle) != exact or not _event_eligible(slot["at"], slot["origin"], row):
                    continue
                if _slot_capacity(slot, needle) <= 0:
                    continue
                row["takenEvent"] = _claim_for(slot)
                if finish(row):
                    _consume_slot(slot, needle)
                else:
                    row.pop("takenEvent", None)
                break


def _status_rows(home, target, status, *, recipient=None, backend=None, socket=None, roster=None):
    # Terminal transcript matches cannot settle a locally withdrawn message.
    if status == "queued":
        rows = queued_rows(home, target, recipient=recipient, backend=backend, socket=socket, roster=roster)
    elif status == "recalled":
        rows = recalled_rows(home, target, recipient=recipient, backend=backend, socket=socket, roster=roster)
    else:
        rows = [row for row in _load_rows(home, target, {status})
                if _row_matches_owner(home, row, recipient=recipient, backend=backend, socket=socket, roster=roster)]
    return [row for row in rows if not row.get("local") and not row.get("codexMark")
            and not (status == "queued" and row.get("position"))]


def settled_rows(home, target, *, recipient=None, backend=None, socket=None, roster=None):
    """Recalled rows a later take may still land. A hand withdrawal never lands."""
    return [row for row in _status_rows(home, target, "recalled", recipient=recipient,
                                        backend=backend, socket=socket, roster=roster)
            if not row.get(DISMISSED)]


def _deliver_log_events(events, rows, parked, delivered, finish, unkeyed):
    """Mark queued rows delivered when that text has been taken.

    events are (time, text) or (time, text, origin). A taken time before the row
    was written (beyond one second of clock skew) belongs to an older message;
    timeless events require a pre-enqueue byte-offset bookmark. One exact event
    delivers one row permanently via settledBy. One longer taken text can deliver
    every queued line inside it.
    """
    raw, buckets = _event_index(events, unkeyed)
    claimed_exact = set()
    claimed_contained = set()
    has_origins = any(_origin_key(origin) is not None for _s, _b, origin in raw)
    if has_origins:
        legacy_delivered = []
        for row in delivered():
            claim = row.get("settledBy")
            if isinstance(claim, str) and claim:
                if "~" in claim:
                    claimed_contained.add(claim)
                else:
                    claimed_exact.add(claim)
            else:
                legacy_delivered.append(row)
        legacy_delivered.sort(key=_row_sort_key)
        for prior in legacy_delivered:
            norm = squash(prior.get("text") or "")
            candidates = buckets.get(norm)
            if not candidates:
                continue
            idx = next(
                (i for i, (when, origin) in enumerate(candidates)
                 if (not (okey := _origin_key(origin)) or okey not in claimed_exact)
                 and (not (key := _unkeyed_take(origin))
                      or (not prior.get("unkeyedTake") and not unkeyed.has_claim(key)))
                 and _event_eligible(when, origin, prior)),
                None,
            )
            if idx is not None:
                _when, origin = candidates.pop(idx)
                okey = _origin_key(origin)
                if okey:
                    claimed_exact.add(okey)
                elif key := _unkeyed_take(origin):
                    unkeyed.remember([*key, 0, len(norm)])
    _match_taken(rows, buckets, raw, finish, "queued", claimed_exact, claimed_contained, unkeyed)
    _match_taken(parked, buckets, raw, finish, "recalled", claimed_exact, claimed_contained, unkeyed)


def deliver_taken(home, events, target=None, *, recipient=None, backend=None, socket=None, roster=None, agy=False):
    """Settle terminal takes within the receipt owner, preserving persisted event claims."""
    events = tuple(events or ())
    if not events:
        return []
    owner = dict(recipient=recipient, backend=backend, socket=socket, roster=roster)
    if not agy and any(not _origin_key(_unpack_event(event)[2]) for event in events):
        from sessions.terminal_receipts import UnkeyedTakes

        env = dict(os.environ, FLEET_HOME=str(home))
        if isolation_guard.record_path(Path(home) / ".send-drafts", env) is None:
            return []
        # `taken` and the board are separate processes and can claim the same input.
        with sender_lock(home, "unkeyed-take"):
            claims = UnkeyedTakes(_iter_rows(home, None, ("delivered", "recalled")))
            return _deliver_taken(home, events, target, owner, agy, claims)
    return _deliver_taken(home, events, target, owner, agy, None)


def _deliver_taken(home, events, target, owner, agy, unkeyed):
    rows = _status_rows(home, target, "queued", **owner)
    parked = settled_rows(home, target, **owner)
    changed = []
    table = [None]

    def delivered():
        return [row for row in _status_rows(home, target, "delivered", **owner) if not row.get("takenFrom")]

    def finish(row):
        if _note_status(home, row, "delivered", table):
            changed.append(row["id"])
            return True
        return False

    if agy:
        slots = _agy_event_slots(events)
        _deduct_delivered(slots, delivered())
        _match_agy_taken(rows, slots, finish, "queued")
        _match_agy_taken(parked, slots, finish, "recalled")
    else:
        _deliver_log_events(events, rows, parked, delivered, finish, unkeyed)
    return changed


def recall_lifted(home, events, target=None, *, recipient=None, backend=None, socket=None, roster=None):
    """Mark queued rows recalled when popAll pulled that text back and it was not sent."""
    raw, buckets = _event_index(events)
    changed = []
    table = [None]

    def finish(row):
        row.pop("settledBy", None)
        if _note_status(home, row, "recalled", table):
            changed.append(row["id"])
            return True
        return False

    _match_taken(_status_rows(home, target, "queued", recipient=recipient,
                              backend=backend, socket=socket, roster=roster),
                 buckets, raw, finish, "queued")
    return changed


def _waiting(home, target):
    return bool(target) and _queue_snapshot(home)[2]


def recall_removed(home, events, target=None, *, recipient=None, backend=None, socket=None, roster=None):
    """Mark one queued row recalled for each text Claude removed from its queue.

    Exact text wins first. A pasted wrapper still matches the shorter ledger line.
    Each removal is claimed once, the same way a take is, so a replay cannot recall
    the next copy. A paper-plane claim of that text already covers the removal.
    """
    if not events:
        return []
    from sessions.terminal_receipts import UnkeyedTakes
    sourced = []
    for index, event in enumerate(events):
        when, text, origin = _unpack_event(event)
        if not isinstance(text, str) or not text:
            continue
        origin = dict(origin or {})
        if not _origin_key(origin) and not origin.get("unkeyedSource"):
            origin["unkeyedSource"] = ["removed", index]
        sourced.append((when, text, origin))
    if not sourced:
        return []
    owner = dict(recipient=recipient, backend=backend, socket=socket, roster=roster)
    rows = _status_rows(home, target, "queued", **owner)
    rows.sort(key=lambda row: (int(row.get("at") or 0), row.get("id") or ""))
    claimed = (_status_rows(home, target, "delivered", **owner)
               + _status_rows(home, target, "recalled", **owner))
    claims = UnkeyedTakes(claimed)
    raw, buckets = _event_index(sourced, claims)
    changed = []
    table = [None]

    def finish(row):
        row["reason"] = "removed-from-queue"
        if _note_status(home, row, "recalled", table):
            changed.append(row["id"])
            return True
        row.pop("reason", None)
        row.pop("unkeyedTake", None)
        return False

    _match_taken(rows, buckets, raw, finish, "queued", unkeyed=claims)
    return changed


def _events_from_path(events, path, ino, start=0):
    for index, event in enumerate(events, start):
        when, text, origin = _unpack_event(event)
        if _origin_key(origin) or ino is None:
            yield event
        else:
            yield when, text, dict(origin or {}, unkeyedSource=[str(path), ino, index])


def deliver_from_log(home, path, target):
    """Settle this member's queued sends from the queue operations in their session log."""
    if not _waiting(home, target):
        return []
    from sessions.transcript import queue_lifted, queue_removed, queue_taken
    try:
        resolved = Path(path).resolve()
        ino = resolved.stat().st_ino
        events = list(_events_from_path(queue_taken(resolved), resolved, ino))
        lifted = queue_lifted(path)
        removed = queue_removed(path)
    except OSError:
        return []
    changed = deliver_taken(home, events, target=target)
    recall_lifted(home, lifted, target=target)
    recall_removed(home, removed, target=target)
    return changed


def deliver_from_codex(home, path, target):
    """Settle queued sends once Codex or a Codex profile has started that user text."""
    if not _waiting(home, target):
        return []
    from sessions.transcript import codex_taken
    try:
        resolved = Path(path).resolve()
        ino = resolved.stat().st_ino
        events = list(_events_from_path(codex_taken(resolved), resolved, ino))
    except OSError:
        return []
    return deliver_taken(home, events, target=target)


def deliver_from_agy(home, path, target):
    """Settle queued sends once agy has recorded that user input in its conversation DB."""
    if not _waiting(home, target):
        return []
    return deliver_paths(home, target, "agy", [path])


def _remembered(vendor, path):
    """A failed read is not remembered, so the next settle tries that file again."""
    if vendor == "agy":
        from sessions.agy_reader import conversation_remembered
        return conversation_remembered(path)
    from sessions.transcript import taken_remembered
    return taken_remembered(path, "codex" if vendor == "codex" else "claude")


def _taken_events(vendor, path):
    if vendor == "codex":
        from sessions.transcript import codex_taken
        return codex_taken(path)
    if vendor == "agy":
        from sessions.agy_reader import user_inputs_taken
        return user_inputs_taken(path)
    from sessions.transcript import queue_taken
    return queue_taken(path)


# Per target and session file: how many taken lines were already offered, so the
# next settle only matches lines appended since then.
_seen_taken = {}


def _file_state(vendor, path):
    if vendor == "agy":
        from sessions.agy_reader import db_signature
        sig = db_signature(path)
        if sig is None:
            return None, None, None, None
        base = sig[0]
        return base[2], base[1], base[0], sig
    stat = Path(path).stat()
    ino, size, mtime = stat.st_ino, stat.st_size, stat.st_mtime_ns
    return ino, size, mtime, (ino, size, mtime)


def _fresh_events(vendor, path, target, rows, *, recipient=None, backend=None, socket=None):
    """New taken lines for this target, and the cursor to store after a successful settle.

    An unchanged file with no new queue row is not read. A queue row that appears
    after the scan can still match a take from the last second. A rewritten file
    is read from the start.
    """
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        resolved = str(path)
    try:
        ino, size, mtime, sig = _file_state(vendor, path)
    except OSError:
        ino = size = mtime = sig = None
    expected_socket = (os.environ.get("FLEET_TMUX_SOCKET", "") if socket is None else socket) if backend == "tmux" else (socket or "")
    key = (str(target), resolved, vendor, recipient or "", backend or "", expected_socket)
    state = _seen_taken.get(key)
    ids = {row.get("id") for row in rows if isinstance(row.get("id"), str)}
    new_ids = ids - (state["ids"] if state else set())
    if state and sig is not None and state.get("sig") == sig and not new_ids and _remembered(vendor, path):
        return [], None
    events = _taken_events(vendor, path)
    if not events and not _remembered(vendor, path):
        return [], None
    replay = 0
    if state and ino is not None and state["ino"] == ino and state["n"] <= len(events):
        prefix_ok = state["n"] == 0 or events[state["n"] - 1] == state["tail"]
        grown = vendor == "agy" or size == state["size"] or (size or 0) > (state["size"] or 0)
        if prefix_ok and grown:
            replay = state["n"]
            if new_ids:
                cutoff = min(int(row.get("at") or 0) for row in rows if row.get("id") in new_ids) - 1_000_000_000
                while replay > 0 and events[replay - 1][0] >= cutoff:
                    replay -= 1
    cursor = {
        "ino": ino, "size": size, "mtime": mtime, "sig": sig, "n": len(events),
        "tail": events[-1] if events else None, "ids": ids,
    }
    fresh = events[replay:]
    if vendor == "agy":
        name = Path(resolved).name
        fresh = []
        for index, entry in enumerate(events[replay:], start=replay):
            when, text, origin = _unpack_event(entry)
            origin = dict(origin or {})
            origin["ref"] = f"{name}:{origin.get('step', index)}"
            fresh.append((when, text, origin))
    elif fresh:
        fresh = list(_events_from_path(fresh, resolved, ino, replay))
    return fresh, (key, cursor)


def settle_codex_receipts(home, target, path, screen=None):
    from sessions.codex_queue import decisions, observations
    path = str(Path(path).resolve())
    try:
        stat = Path(path).stat()
    except OSError:
        return []
    isolated = _queue_is_test_instance(home)
    def binding(row):
        if row.get("position"):
            return None
        mark = row.get("codexMark") or {}
        if (mark.get("path"), mark.get("dev"), mark.get("ino")) == (path, stat.st_dev, stat.st_ino):
            socket = row.get("socket") or ""
            if isolated and row.get("backend") == "tmux":
                socket = _tmux_receipt_path(socket)
            return socket, row.get("recipientKey")
        return None

    groups = {binding(row) for row in queued_rows(home, target)} - {None}
    changed = []
    for socket, member in groups:
        try:
            with sender_lock(home, f"tmux:{socket or 'fleet'}:{target}", wait=0):
                rows = [r for r in _load_rows(home, target, {"queued", "delivered"})
                        if binding(r) == (socket, member)]
                waiting = [r for r in rows if r["status"] == "queued"]
                if not waiting:
                    continue
                first = waiting[0]["at"]
                bodies = {squash(r["text"]) for r in rows if r["at"] >= first}
                rows = [r for r in rows if r["at"] >= first or squash(r["text"]) in bodies]
                events = observations(path, rows)
                if events is None:
                    continue
                statuses = decisions(rows, events)
                shown = None
                if screen and "failed" in statuses.values():
                    shown = visible_queued_texts("codex", screen())
                table = [None]
                for row in rows:
                    if statuses.get(row["id"]) == "failed" and any(
                            _still_shown(row["text"], entry, "codex") for entry in shown or []):
                        continue
                    if row["id"] in statuses and _note_status(home, row, statuses[row["id"]], table):
                        changed.append(row["id"])
        except (OSError, TimeoutError):
            continue
    return changed


def deliver_paths(home, target, vendor, paths, *, screen=None, recipient=None, backend=None, socket=None, roster=None):
    """Settle from these session logs. One path is read once, and only its new takes are matched.

    A popAll seen on this read is recalled. An unchanged file is not opened again.
    """
    from sessions.transcript import queue_lifted, queue_removed
    if target is not None:
        rows = queued_rows(home, target, recipient=recipient, backend=backend, socket=socket, roster=roster)
    else:
        rows = [row for row in _load_rows(home, None, {"queued"})
                if isinstance(row.get("text"), str) and isinstance(row.get("id"), str)
                and _row_matches_owner(home, row, recipient=recipient, backend=backend, socket=socket, roster=roster)]
    if vendor == "codex" and target and rows and all(r.get("codexMark") for r in rows):
        if not _status_rows(home, target, "recalled", recipient=recipient, backend=backend, socket=socket, roster=roster):
            candidates = {r["codexMark"]["path"] for r in rows}
            paths_here = {str(Path(p).resolve()) for p in paths if p}
            return [ident for path in candidates & paths_here
                    for ident in settle_codex_receipts(home, target, path, screen)]
    events = []
    lifted = []
    removed = []
    seen = set()
    cursors = []
    claude = vendor not in ("codex", "agy")
    for path in paths:
        if not path:
            continue
        try:
            resolved = str(Path(path).resolve())
        except OSError:
            resolved = str(path)
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            fresh, cursor = _fresh_events(
                vendor, path, target, rows, recipient=recipient, backend=backend, socket=socket)
        except OSError:
            continue
        events.extend(fresh)
        if cursor:
            cursors.append(cursor)
            if claude:
                try:
                    lifted.extend(queue_lifted(path))
                    removed.extend(queue_removed(path))
                except OSError:
                    pass
    changed = deliver_taken(home, events, target=target, recipient=recipient,
                            backend=backend, socket=socket, roster=roster, agy=vendor == "agy")
    if vendor == "codex" and target:
        for path in seen:
            changed.extend(settle_codex_receipts(home, target, path, screen))
    if lifted:
        recall_lifted(home, lifted, target=target, recipient=recipient,
                      backend=backend, socket=socket, roster=roster)
    if removed:
        changed.extend(recall_removed(home, removed, target=target, recipient=recipient,
                                      backend=backend, socket=socket, roster=roster))
    for key, cursor in cursors:
        _seen_taken.pop(key, None)
        if len(_seen_taken) >= 8192:
            _seen_taken.pop(next(iter(_seen_taken)))
        _seen_taken[key] = cursor
    return changed


def visible_queued_texts(cli, lines):
    """Texts still drawn as queued. None when the screen was not read."""
    if lines is None:
        return None
    if isinstance(lines, str):
        lines = lines.splitlines()
    if not isinstance(lines, list):
        return None
    if cli == "codex":
        entries, _hint = codex_queue(lines)
        if not entries:
            return []
        return ["\n".join(entry) for entry in entries]
    if cli == "agy":
        import agy_composer
        return list(agy_composer.queue_entries(lines))
    import claude_composer as claude_ui
    mark = claude_ui.queue_marker(lines)
    if mark is None:
        return []
    return [body for _, body in claude_ui.prompt_blocks(lines, mark)]


def _still_shown(text, entry, cli):
    if not isinstance(entry, str) or not entry.strip():
        return False
    if squash(text) == squash(entry) or contained(text, entry):
        return True
    if cli == "codex":
        return codex_entry_is(entry.split("\n"), text)
    if cli == "agy":
        import agy_composer
        return agy_composer.queue_entry_matches(entry, text)
    import claude_composer as claude_ui
    return claude_ui.matches(entry, text)


def mark_untracked(home, target, *, shown, cli, recipient=None, backend=None, socket=None, roster=None,
                   screen_at=None, only_ids=None):
    """Stop tracking queued rows that an idle screen no longer shows (or superseded-session rows).

    `shown` is None when the screen was not read: leave normal rows queued.
    When `only_ids` is passed for proven superseded-session rows, a missing screen
    defaults to empty because the prior session's queue is already gone.
    A screen captured before a row was queued cannot prove it disappeared.
    A row that is still visible stays queued. Others become untracked.
    """
    if not target:
        return []
    if shown is None:
        if only_ids is None:
            return []
        shown = []
    allowed = set(only_ids) if only_ids is not None else None
    changed = []
    table = [None]
    for row in queued_rows(home, target, recipient=recipient, backend=backend, socket=socket, roster=roster):
        # A codex bookmark expires and leaves the screen on the same rules as any other queued row.
        if row.get("position") or row.get("cli") != cli:
            continue
        if allowed is not None and row.get("id") not in allowed:
            continue
        if isinstance(screen_at, int):
            cutoff = int(row.get("at") or 0)
            try:
                mtime = (Path(home) / ".send-queue" / (row["id"] + ".json")).stat().st_mtime_ns
                if mtime > cutoff:
                    cutoff = mtime
            except OSError:
                pass
            if cutoff and screen_at <= cutoff:
                continue
        if any(_still_shown(row.get("text") or "", entry, cli) for entry in shown):
            continue
        try:
            with sender_lock(home, terminal_lock_name(row, home=home), wait=0):
                current = load(home, row["id"])
                if current == row:
                    _note_status(home, row, "untracked", table)
                    changed.append(row["id"])
        except TimeoutError:
            continue
    return changed


def _dismiss_owner(home, row):
    """The member key that owns this delivery, or "" when it cannot be pinned down.

    A stored recipient key decides on its own. An older row without one is only
    owned when the roster names exactly one member for that terminal.
    """
    stored = row.get("recipientKey")
    if isinstance(stored, str) and stored:
        return stored
    backend, target = row.get("backend"), row.get("target")
    if not backend or not target:
        return ""
    from sessions.terminal_receipts import member_for
    try:
        return member_for(send_feed.roster(home), backend, target)
    except (OSError, ValueError):
        return ""


def _dismiss_lock(home, row):
    """The lock the queue settlement holds for this delivery's terminal."""
    if row.get("backend") in ("tmux", "iterm") and row.get("target"):
        return terminal_lock_name(row, home=home)
    return "delivery:" + str(row.get("id") or "")


def dismiss_untracked(home, ident, member_key=None):
    """Settle one untracked delivery as withdrawn, by hand.

    Only a row that is genuinely `untracked` changes, and only to `recalled`:
    the original text, its line breaks and every other field stay as they are.
    A row in any other state is left alone, and a delivery that belongs to
    another member is not found at all. Nothing is typed into the other
    terminal, and no send is repeated.

    Returns {"outcome": "recalled" | "not_untracked" | "not_found" | "busy", ...}.
    """
    if not SAFE_ID.fullmatch(ident or ""):
        return {"outcome": "not_found"}
    row = load(home, ident)
    if row is None:
        return {"outcome": "not_found"}
    owner = _dismiss_owner(home, row)
    if not owner or (member_key and owner != member_key):
        return {"outcome": "not_found"}
    try:
        with sender_lock(home, _dismiss_lock(home, row)):
            row = load(home, ident)
            if row is None:
                return {"outcome": "not_found"}
            owner = _dismiss_owner(home, row)
            if not owner or (member_key and owner != member_key):
                return {"outcome": "not_found"}
            status = row.get("status")
            if status != "untracked":
                return {"outcome": "not_untracked", "status": status if isinstance(status, str) else ""}
            settled = dict(row, status="recalled", dismissed=time.time_ns())
            if not settled.get("recipientKey"):
                # An older row may carry no member key. Keep the one this call
                # checked, so the board can name the owner by delivery id and
                # member key alone.
                settled["recipientKey"] = owner
            _note_status(home, settled, "recalled", [None])
            return {"outcome": "recalled", "id": ident, "text": settled.get("text") or ""}
    except TimeoutError:
        # The lock stayed busy. Say so, unless the record changed under us anyway.
        current = load(home, ident)
        status = current.get("status") if isinstance(current, dict) else None
        if status == "recalled":
            return {"outcome": "not_untracked", "status": "recalled"}
        return {"outcome": "busy"}
    except (OSError, ValueError):
        return {"outcome": "not_found"}


def settle_queue(home, target, vendor, current, *, earlier=(), idle=None, screen_lines=None):
    """Deliver from the current log and any earlier ones, then untrack what is idle and gone."""
    changed = deliver_paths(home, target, vendor, [*(earlier or ()), current], screen=lambda: screen_lines)
    released = []
    if idle is True:
        released = mark_untracked(home, target, shown=visible_queued_texts(vendor, screen_lines), cli=vendor)
    return changed, released


def history_ids(home, key):
    """Session ids recorded for this member, oldest first. Empty when there is no list."""
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
        return []
    path = Path(home) / ".tmux-sessions" / (key + ".json")
    try:
        ids = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(ids, list):
        return []
    return [sid for sid in ids if isinstance(sid, str) and sid]


def earlier_claude_files(current, born_ns, oldest_ns):
    """Other logs in this project folder that already existed and were still being written."""
    current = Path(current)
    if not born_ns or not oldest_ns:
        return []
    try:
        current_resolved = current.resolve()
        siblings = list(current.parent.glob("*.jsonl"))
    except OSError:
        return []
    floor = int(oldest_ns) - 1_000_000_000
    found = []
    for path in siblings:
        try:
            if path.resolve() == current_resolved:
                continue
            born = file_born_ns(path)
            if born is None or born > born_ns:
                continue
            if path.stat().st_mtime_ns < floor:
                continue
        except OSError:
            continue
        found.append(path)
    return found


# The working directory is in the first lines. Cache it while the file is unchanged.
_cwd_cache = {}


def _codex_cwd(path):
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    key = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if key in _cwd_cache:
        _cwd_cache[key] = _cwd_cache.pop(key)
        return _cwd_cache[key]
    found = None
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as handle:
            for _ in range(30):
                line = handle.readline()
                if not line:
                    break
                if "session_meta" not in line:
                    continue
                row = json.loads(line)
                payload = row.get("payload") if isinstance(row, dict) else None
                if (isinstance(row, dict) and row.get("type") == "session_meta"
                        and isinstance(payload, dict) and isinstance(payload.get("cwd"), str)):
                    found = payload["cwd"]
                    break
    except (OSError, ValueError):
        return None
    if found:
        _cwd_cache.pop(key, None)
        if len(_cwd_cache) >= 4096:
            _cwd_cache.pop(next(iter(_cwd_cache)))
        _cwd_cache[key] = found
    return found


def earlier_codex_files(root, current, cwd, born_ns, oldest_ns, limit=80):
    """Rollouts in the same working directory, created no later than this session."""
    if not cwd or not born_ns or not oldest_ns:
        return []
    root = Path(root)
    if not root.is_dir():
        return []
    try:
        current_resolved = Path(current).resolve() if current else None
        paths = root.glob("**/*.jsonl")
    except OSError:
        return []
    floor = int(oldest_ns) - 1_000_000_000
    candidates = []
    for path in paths:
        try:
            if current_resolved is not None and path.resolve() == current_resolved:
                continue
            stat = path.stat()
            if stat.st_mtime_ns < floor:
                continue
            born = file_born_ns(path)
            if born is None or born > born_ns:
                continue
        except OSError:
            continue
        candidates.append((stat.st_mtime_ns, path))
    candidates.sort(reverse=True)
    return [path for _, path in candidates[:limit] if _same_cwd(_codex_cwd(path), cwd)]


_summary_cache = {}


def _agy_summary_cwds(summary, ids):
    import sqlite3
    from sessions import agy_reader
    found = {}
    if not ids:
        return found
    db_sig = agy_reader.db_signature(summary)
    sig = (db_sig, tuple(ids)) if db_sig is not None else None
    cached = _summary_cache.get(str(summary))
    if sig and cached and cached[0] == sig:
        return dict(cached[1])
    try:
        from fleet_session_sources import agy_working_directory
        with agy_reader.snapshot(summary) as connection:
            marks = ",".join("?" for _ in ids)
            rows = connection.execute(
                f"SELECT conversation_id, workspace_uris FROM conversation_summaries WHERE conversation_id IN ({marks})",
                list(ids))
            for sid, uris in rows:
                found[sid] = agy_working_directory(uris)
    except (OSError, sqlite3.Error):
        return {}
    if sig:
        if str(summary) not in _summary_cache and len(_summary_cache) >= 64:
            _summary_cache.pop(next(iter(_summary_cache)))
        _summary_cache[str(summary)] = (sig, dict(found))
    return found


def earlier_agy_files(folder, summary, current, cwd, born_ns, oldest_ns, limit=40, exclude_ids=None):
    """Conversation files in the same working directory, created no later than this one."""
    if not cwd or not born_ns or not oldest_ns:
        return []
    from sessions import agy_reader
    folder = Path(folder)
    if not folder.is_dir():
        return []
    excluded = {sid for sid in (exclude_ids or ()) if isinstance(sid, str) and sid}
    try:
        current_resolved = Path(current).resolve() if current else None
        paths = list(folder.glob("*.db"))
    except OSError:
        return []
    floor = int(oldest_ns) - 1_000_000_000
    candidates = []
    for path in paths:
        try:
            if path.stem in excluded:
                continue
            if current_resolved is not None and path.resolve() == current_resolved:
                continue
            mtime = agy_reader.db_mtime_ns(agy_reader.db_signature(path))
            if mtime is None:
                mtime = path.stat().st_mtime_ns
            if mtime < floor:
                continue
            born = file_born_ns(path)
            if born is None or born > born_ns:
                continue
        except OSError:
            continue
        candidates.append((mtime, path))
    candidates.sort(reverse=True)
    chosen = [path for _, path in candidates[:limit]]
    if not chosen or not Path(summary).is_file():
        return []
    cwds = _agy_summary_cwds(summary, [path.stem for path in chosen])
    return [path for path in chosen if _same_cwd(cwds.get(path.stem), cwd)]


def _sweep_keeps(prior):
    """Whether a receipt older than KEEP_SECONDS stays on disk.

    A codex bookmark keeps a finished receipt. One that is still queued expires
    on the same clock as any other queued receipt. Local copies, take claims,
    and an unread recall stay regardless.
    """
    if (prior.get("local") or prior.get("takenFrom") or prior.get("settledBy")
            or prior.get("unkeyedTake") or prior.get("reason") == "not-taken"):
        return True
    return bool(prior.get("codexMark")) and prior.get("status") != "queued"


def _capture_log_mark(home, backend, target, cli):
    if cli in ("claude", "codex", "opencode", "zcode", "agy") or not cli:
        return None
    with contextlib.suppress(Exception):
        from sessions.terminal_receipts import binding
        bound = binding(home, backend, target, cli, os.environ.get("FLEET_DRAFT_TTY"))
        path = bound.get("path")
        if path:
            st = os.stat(path)
            return {"path": path, "dev": st.st_dev, "ino": st.st_ino, "offset": st.st_size}
    return None


def record(home, backend, target, cli, text, source="", ident=None, now=None, status="queued", *, outcome=None):
    """Note one message that reached a member, and remember it while it is queued. Returns its delivery id."""
    if now is None:
        raw_at = os.environ.get("FLEET_SUBMIT_AT_NS", "")
        stamp = int(raw_at) if raw_at.isascii() and raw_at.isdigit() and int(raw_at) > 0 else time.time_ns()
    else:
        stamp = now
    prepared = json.loads(os.environ.get("FLEET_SEND_PREPARED") or "{}") if outcome is not None else {}
    context = json.loads(os.environ.get("FLEET_RECEIPT_CONTEXT") or "{}")
    ident = prepared.get("id") or ident or context.get("lookupId")
    room = room_delivery(source, ident, text)
    if not SAFE_ID.fullmatch(ident or ""):
        ident = f"q-{stamp // 1_000_000:x}-{os.getpid():x}"
    mark = None
    bound = context.get("binding")
    changed = False
    if bound is not None and cli in ("claude", "codex"):
        mark = context.get("mark")
        if mark and not verified_send_mark(home, backend, target, cli, context):
            mark = None
            changed = True
        stamp = context["at"]
    unconfirmed = changed or (cli == "codex" and status == "queued" and not mark)
    if unconfirmed:
        status = "unconfirmed"
    table = send_feed.roster(home)
    required_receipt = status in ("queued", "unconfirmed") or bool(mark)
    if required_receipt or outcome is not None:
        log_mark = _capture_log_mark(home, backend, target, cli) if status == "queued" else None
        folder = queue_dir(home)
        for old in folder.glob("*.json"):   # bounded: records are only useful while the message waits
            with contextlib.suppress(OSError):
                if stamp / 1e9 - old.stat().st_mtime > KEEP_SECONDS:
                    # Local receipts also supply the final status of the owner-chat row.
                    prior = load(home, old.stem) or {}
                    if not _sweep_keeps(prior):
                        old.unlink()
        if bound is not None:
            member = bound["member"]
        else:
            from sessions.terminal_receipts import member_for
            member = member_for(table, backend, target)
        row = dict(id=ident, backend=backend, target=target, cli=cli, text=text, source=source,
                        **({"recipientKey": member} if member else {}),
                        socket=os.environ.get("FLEET_TMUX_SOCKET", "") if backend == "tmux" else "",
                        **({"sessionBinding": bound} if bound is not None else {}),
                        at=stamp, status=status, **({"codexMark": mark} if mark else {}),
                        **({"logMark": log_mark} if log_mark else {}))
        previous = (load(home, ident) or {}) if outcome is not None else {}
        if proof := previous.get("recordProof", context.get("recordProof")):
            row["recordProof"] = proof
        if outcome is not None:
            if os.environ.get("FLEET_DEFERRED_RETRY") == "1":
                row = {**previous, **row}
                if status == "queued":
                    row.pop("local", None)
            position = prepared.get("position") if not changed else None
            evidence = "transcript" if position else "screen"
            stage = "written" if status == "delivered" and position else status
            submitted_at = prepared.get("at") or stamp
            attempt = {"at": submitted_at, "id": prepared.get("attempt") or uuid.uuid4().hex, "result": outcome}
            attempts = [item for item in previous.get("attempts", []) if item["id"] != attempt["id"]]
            recallable = bool(mark or row.get("local") or status == "queued"
                              or previous.get("recallable", previous.get("status") == "queued"))
            row.update(stage=stage, evidence=evidence, room=room, position=position,
                       at=submitted_at, attempts=[*attempts, attempt], recallable=recallable)
            if os.environ.get("FLEET_SEND_BODY"):
                row["bodyHash"] = os.environ["FLEET_SEND_BODY"]
            if stage == "unconfirmed" and position:
                row["unconfirmedAt"] = time.time_ns()
            if status == "queued":
                row["queue"] = "cli"
        try:
            save(home, row)
        except OSError:
            if required_receipt:
                raise
    else:
        row = {}
    send_feed.note(home, id=ident, status=status, to=send_feed.member_for(table, backend, target), source=source,
                   **{"from": send_feed.caller(table)}, **({"text": text} if status == "queued" else {}),
                   **send_feed.stage_fields(row))
    if unconfirmed:
        raise ValueError("missing or changed pre-submit bookmark")
    return ident


def desktop_status(home, backend, target, ident, status, *, initial=None, reason=None):
    """Mirror the provider's receipt without changing its native queue or recall."""
    if status not in ("queued", "delivered", "unconfirmed", "recalled", "failed") or not SAFE_ID.fullmatch(ident or ""):
        return
    if initial is None and not (Path(home) / ".send-queue" / (ident + ".json")).is_file():
        return
    with contextlib.suppress(OSError, TimeoutError), sender_lock(home, "desktop-delivery:" + ident):
        current = load(home, ident)
        if current is None:
            if initial is None:
                return
            text, source, member = initial
            stamp = time.time_ns()
            row = dict(id=ident, backend=backend, target=target, text=text, source=source,
                       recipientKey=member, at=stamp, stage=status, status=status,
                       evidence="desktop", room=room_delivery(source, ident, text), position=None,
                       attempts=[{"at": stamp, "id": uuid.uuid4().hex, "result": status}])
            if status == "queued":
                row["queue"] = "cli"
            if reason:
                row["reason"] = str(reason)
            save(home, row)
            send_feed.note(home, id=ident, status=status, source=source, to=member,
                           **send_feed.stage_fields(row))
        elif (current.get("backend"), current.get("target"), current.get("status")) == (backend, target, "queued"):
            if status != "queued":
                if reason:
                    current["reason"] = str(reason)
                _note_status(home, current, status, [None])


def peers(home, row):
    """This terminal's messages still believed queued, oldest first."""
    queue_dir(home)
    found = [
        dict(other) for other in _iter_rows(home, None, ("queued",))
        if all(other.get(k) == row.get(k) for k in ("backend", "target", "socket", "cli"))
    ]
    return sorted(found, key=lambda r: (r.get("at", 0), r.get("id", "")))[-24:]


@contextlib.contextmanager
def sender_lock(home, ident, wait=12.0):
    """The same per-terminal lock the send scripts hold while they paste and submit."""
    base = Path(home) / ".send-drafts"
    base.mkdir(parents=True, exist_ok=True)
    path = base / (hashlib.sha256(ident.encode()).hexdigest() + ".lock")
    with path.open("a") as handle:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError from None
                time.sleep(0.2)
        yield handle


class Tmux:
    KEYS = {"up": "Up", "back": "BSpace", "enter": "Enter", "tab": "Tab", "shift-left": "S-Left"}

    def __init__(self, row):
        self.target = "=" + row["target"] + ":"
        self.socket = row.get("socket") or ""
        self.ident = f"tmux:{self.socket or 'fleet'}:{row['target']}"
        self.bin = os.environ.get("FLEET_TMUX") or shutil.which("tmux") or "/opt/homebrew/bin/tmux"

    def options(self):
        return ["-S", self.socket] if self.socket else ["-L", "fleet"]

    def call(self, *args):
        return subprocess.run([self.bin, *self.options(), *args], capture_output=True, text=True, timeout=2)

    def run(self, *args, stdin=None):
        base = [self.bin] + self.options()
        return subprocess.run(base + list(args), input=stdin, capture_output=True, text=True, timeout=10, check=True).stdout

    def capture_rows(self, joined=True):
        screen = self.screen = self.run("capture-pane", "-e", "-p", *(["-J"] if joined else []), "-t", self.target)
        plain = not re.search(r"\x1b\[(?:[0-9;]*;)?(?:2|3[0-9]|9[0-7])(?:;|m)", screen)
        return claude.tmux_rows(screen), plain

    async def rows(self, joined=True):
        return self.capture_rows(joined)

    def waiting(self, lines, end):
        """Rows of the prompts above row `end` drawn like the nearest one, which is surely still queued:
        Claude greys the text of a queued message and whitens it once taken. None when every prompt on
        the screen looks alike, so the colours tell nothing."""
        look = tints(self.screen)
        prompts = [i for i in range(end) if lines[i].startswith(("❯ ", "❯\xa0")) and len(lines[i]) > 2]
        alike = {i for i in prompts if look[i][2] == look[prompts[-1]][2]}
        return alike if len(alike) < len(prompts) else None

    async def key(self, name, count=1):
        while count > 0:
            batch = min(count, 80)
            self.run("send-keys", "-t", self.target, *([self.KEYS[name]] * batch))
            count -= batch

    async def paste(self, text):
        buffer = f"fleetrecall-{os.getpid()}"
        self.run("load-buffer", "-b", buffer, "-", stdin=text)
        self.run("paste-buffer", "-p", "-d", "-b", buffer, "-t", self.target)


class ITerm:
    KEYS = {"up": "\x1b[A", "back": "\x7f", "enter": "\r", "tab": "\t", "shift-left": "\x1b[1;2D"}

    def __init__(self, row, session):
        self.session = session
        self.ident = "iterm:" + row["target"]

    def waiting(self, lines, end):
        return None

    async def rows(self, joined=True):
        from iterm_draft import cells
        screen = await self.session.async_get_screen_contents()
        rows = [cells(screen.line(i)) for i in range(screen.number_of_lines)]
        return rows, not any(faint for row in rows for _, faint in row)

    async def key(self, name, count=1):
        await self.session.async_send_text(self.KEYS[name] * count, suppress_broadcast=True)

    async def paste(self, text):
        await self.session.async_send_text("\x1b[200~" + text + "\x1b[201~", suppress_broadcast=True)


def tints(screen):
    """How every cell of a styled tmux capture is drawn (foreground colour, faint), row by row."""
    colour, faint, rows = None, False, []
    for line in screen.splitlines():
        cells, start = [], 0
        for match in claude.SGR.finditer(line):
            cells += [(colour, faint)] * (match.start() - start)
            codes = [int(n or 0) for n in match[1].split(";")]
            while codes:
                code = codes.pop(0)
                if code in (38, 48, 58):
                    size = {5: 2, 2: 4}.get(codes[0] if codes else 0, 1)
                    if code == 38:
                        colour = tuple(codes[:size])
                    del codes[:size]
                elif code == 0:
                    colour, faint = None, False
                elif code == 39:
                    colour = None
                elif 30 <= code <= 37 or 90 <= code <= 97:
                    colour = (code,)
                elif code in (2, 22):
                    faint = code == 2
            start = match.end()
        rows.append(cells + [(colour, faint)] * (len(line) - start))
    return rows


def screen_queue(blocks, queued, waiting):
    """Pair the prompts shown above the queue marker (nearest first) with our records.

    Returns (ids of ours that are shown waiting, True when a waiting prompt is not one of ours).
    Without `waiting` the screen cannot tell a queued prompt from the one just taken, so prompts
    above our topmost message are left out of the verdict."""
    spare, pairs = list(queued), []
    for line, body in blocks:
        if waiting is not None and line not in waiting:
            break
        mine = next((p for p in reversed(spare) if claude.matches(body, p["text"])), None)
        if mine is not None:
            spare.remove(mine)
        pairs.append(mine)
    while waiting is None and pairs and pairs[-1] is None:
        pairs.pop()
    return [p["id"] for p in pairs if p is not None], any(p is None for p in pairs)


def lines_of(rows):
    return ["".join(ch.replace("\0", " ") for ch, _ in row).rstrip() for row in rows]


def in_box(cli, draft, text):
    """The box shows exactly this text (wrapped), or the one folded-paste marker that stands for it."""
    if claude.matches(draft, text):
        return True
    mark = PASTE_MARK[cli].fullmatch(draft)
    if not mark:
        return False
    return int(mark[1] or 0) == text.count("\n") if cli == "claude" else int(mark[1]) == len(text)


async def until(read, accept, delays=(0.12, 0.2, 0.3, 0.4, 0.5)):
    seen = None
    for delay in delays:
        await asyncio.sleep(delay)
        seen = await read()
        if accept(seen):
            return seen, True
    return seen, False


async def clear_box(term, read, count):
    """Backspace our own text out of the box. Extra presses are harmless in an empty box."""
    for _ in range(2):
        await term.key("back", max(1, count))
        seen, empty = await until(read, lambda s: s[0] in ("IDLE", "WORKING") and not s[1], (0.15, 0.25, 0.4))
        if empty:
            return True
        count = len(seen[1])
    return False


def prompt_rows(lines, text):
    """How many ordinary prompt rows above the input box show exactly this message."""
    bottom = next((i for i in reversed(range(len(lines))) if claude.BOTTOM_RULE.fullmatch(lines[i])), len(lines))
    top = next((i for i in reversed(range(bottom)) if claude.TOP_RULE.fullmatch(lines[i])), bottom)
    count = 0
    for i, line in enumerate(lines[:top]):
        if not line.startswith(("❯ ", "❯\xa0")):
            continue
        body = [line[2:]]
        for extra in lines[i + 1:top]:
            if not extra.startswith("  ") or not extra.strip() or extra.lstrip().startswith("⎿"):
                break
            body.append(extra[2:])
        count += claude.matches("\n".join(body), text)
    return count


def stayed(before, after, text):
    """A message pulled out of the queue disappears from the screen. One that was already taken stays."""
    had = prompt_rows(before, text)
    return had > 0 and prompt_rows(after, text) >= had


async def recall_claude(term, row, queued):
    text = row["text"]

    async def box():
        rows, plain = await term.rows()
        return (*claude.inspect(rows, plain, report_rate_limit=False), lines_of(rows))

    rows, plain = await term.rows()
    lines = lines_of(rows)
    state, typed = claude.inspect(rows, plain, report_rate_limit=False)
    if typed or state not in ("WORKING", "IDLE"):
        # With text in the box the screen cannot even show whether the queue is current.
        return FAILED, "对方输入框里有字，或者正在确认、选择，没敢动", []
    mark = claude.queue_marker(lines)
    if mark is None:
        return ABSENT, "", []
    if not claude.shown_prompt(lines, mark, text):
        blocks = list(claude.prompt_blocks(lines, mark))
        if blocks and not any(PASTE_MARK["claude"].search(body) for _, body in blocks):
            return ABSENT, "", []
        return FAILED, UNSEEN, []
    shown, stranger = screen_queue(list(claude.prompt_blocks(lines, mark)), queued, term.waiting(lines, mark))
    if stranger:
        return FAILED, FOREIGN, []
    if row["id"] not in shown:
        return ABSENT, "", []          # still on the screen, but as a prompt already taken
    await term.key("up")
    seen, pulled = await until(box, lambda s: bool(s[1]))
    if not pulled:
        if seen[0] not in ("IDLE", "WORKING") or claude.queue_marker(seen[2]) is not None:
            return FAILED, "按了取回键没反应，这句还在排队", []
        return ABSENT, "", []
    draft, after = seen[1], seen[2]
    texts = [p["text"] for p in queued]
    start = next((i for i in reversed(range(len(texts))) if in_box("claude", draft, "\n".join(texts[i:]))), None)
    ours = queued[start:] if start is not None else []
    if any(stayed(lines, after, p["text"]) for p in ours) if ours else stayed(lines, after, text):
        # The turn boundary won the race: Up recalled a history entry, not the queue.
        # (What the box holds decides: messages pulled out of the queue leave the screen.)
        if not await clear_box(term, box, len(draft)):
            return FAILED, "取回后没能清空对方的输入框", []
        return ABSENT, "", []
    if not any(p["id"] == row["id"] for p in ours):
        # Text we cannot attribute line by line (typed in the terminal, or a folded paste):
        # submit the box as it is, which puts every message back in the queue as one.
        await term.key("enter")
        _, back = await until(box, lambda s: not s[1], (0.15, 0.3, 0.5))
        if start is not None and back:
            return ABSENT, "", []
        return FAILED, ("排队里还有不是从这边发的话，分不清哪句是哪句；已原样放回排队（并成了一条）" if back
                        else "取回后没能放回排队，请到对方终端里看一眼输入框"), []
    if not await clear_box(term, box, len("\n".join(p["text"] for p in ours))):
        return FAILED, "取回后没能清空对方的输入框，请到对方终端里看一眼", []
    lost = []
    for other in ours:
        if other["id"] == row["id"]:
            continue
        if lost:   # keep the order: once one is stuck, hand the rest back too
            lost.append(other)
            continue
        await term.paste(other["text"])
        _, typed = await until(box, lambda s, want=other["text"]: bool(s[1]) and in_box("claude", s[1], want), (0.12, 0.2, 0.3, 0.4))
        if typed:
            await term.key("enter")
            _, typed = await until(box, lambda s: not s[1], (0.12, 0.2, 0.3, 0.5, 0.8))
        if not typed:
            seen = await box()
            await clear_box(term, box, len(seen[1]))
            lost.append(other)
    return RECALLED, text, lost


codex_queue = codex.queue_entries


def codex_entry_is(entry, text):
    if entry and entry[-1].strip() == "…":   # a long message is shown cut short
        pattern = r"(?: |\n)?".join(re.escape(part) for part in entry[:-1])
        return re.match(pattern, text) is not None
    return claude.matches("\n".join(entry), text)


async def recall_codex(term, row, queued):
    text = row["text"]

    async def box():
        rows, _ = await term.rows(joined=False)
        return (*codex.inspect(rows), lines_of(rows))

    seen = await box()
    entries, hint = codex_queue(seen[2])
    if seen[1]:
        return FAILED, "对方输入框里有字，没敢动", []
    if seen[0] not in ("WORKING", "IDLE") or codex.queue_count("\n".join(seen[2]), text) < 0:
        return FAILED, UNSEEN, []
    if entries == []:
        return FAILED, UNSEEN, []
    if not entries:
        return ABSENT, "", []
    if not any(codex_entry_is(entry, text) for entry in entries):
        if all(entry and entry[-1].strip() != "…" for entry in entries):
            return ABSENT, "", []
        return FAILED, UNSEEN, []
    if any(p["id"] != row["id"] and p["at"] >= row["at"] and p["text"] == text for p in queued):
        return UNSUPPORTED, "后面还有同文投递，先撤后面的", []
    if not codex_entry_is(entries[-1], text):
        behind = len(entries) - 1 - max(i for i, entry in enumerate(entries) if codex_entry_is(entry, text))
        return UNSUPPORTED, f"Codex 只能撤回最后排进去的那条，这句后面还排着 {behind} 条，先撤后面的", []
    if hint != CODEX_HINT:
        return UNSUPPORTED, "认不出这个版本的 Codex 取回排队用哪个键，没敢动", []
    await term.key("shift-left")
    seen, pulled = await until(box, lambda s: bool(s[1]))
    if not pulled:
        if seen[0] in ("WORKING", "IDLE") and codex.queue_count("\n".join(seen[2]), text) == 0:
            return ABSENT, "", []
        return FAILED, "按了取回键没反应，这句还在排队", []
    if not in_box("codex", seen[1], text):
        await term.key("tab")   # not what we expected: queue it again, last in line as before
        return FAILED, "取回的不是这句，已原样放回排队", []
    folded = PASTE_MARK["codex"].fullmatch(seen[1]) and not claude.matches(seen[1], text)
    if not await clear_box(term, box, 1 if folded else len(text)):
        return FAILED, "取回后没能清空对方的输入框，请到对方终端里看一眼", []
    return RECALLED, text, []


def desktop_row(home, ident):
    for backend, folder in (("codex", ".codex-desktop-receipts"), ("gemini", ".gemini-desktop-receipts")):
        for path in sorted((Path(home) / folder).glob("*.json")):
            with contextlib.suppress(OSError, ValueError):
                if any(isinstance(r, dict) and r.get("id") == ident for r in json.loads(path.read_text())):
                    return backend, path.stem
    return None


def recall_desktop(home, target, ident):
    backend, sid = target if isinstance(target, tuple) else ("codex", target)
    if backend == "gemini":
        from sessions import gemini_desktop
        return gemini_desktop.recall(home, sid, ident)
    from sessions import codex_desktop as desk, codex_receipts as receipts
    with receipts.ledger(home, sid) as rows:
        receipts.reconcile(rows, sid)
        row = next((r for r in rows if r.get("id") == ident), None)
        if row is None or row.get("status") != "queued":
            return (DELIVERED, GONE) if row and row["status"] == "delivered" else (FAILED, NOT_TAKEN)
        try:
            with desk.control() as api:
                waiting, cursor = [], None
                for _ in range(8):
                    page = api.call("thread/queue/list", threadId=sid, **({"cursor": cursor} if cursor else {}))
                    if not isinstance(page.get("data"), list):
                        return FAILED, UNSEEN
                    waiting += page["data"]
                    cursor = page.get("nextCursor")
                    if not cursor:
                        break
                entry = next((q for q in waiting if q.get("id") == row["queue"]), None)
                if entry is None:
                    if cursor:
                        return FAILED, UNSEEN
                    receipts.reconcile(rows, sid)
                    if row["status"] == "delivered":
                        return DELIVERED, GONE
                    row["status"] = "failed"
                    return FAILED, NOT_TAKEN
                text = "\n".join(part.get("text", "") for part in entry.get("input") or [] if part.get("type") == "text")
                removed = api.call("thread/queue/delete", threadId=sid, queuedSubmissionId=row["queue"]).get("deleted")
        except Exception as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            return FAILED, "连不上 Codex 桌面版，或者这个版本不支持撤回排队"
        if removed is not True:
            receipts.reconcile(rows, sid)
            return (DELIVERED, GONE) if row["status"] == "delivered" else (FAILED, "撤回未确认，请稍后再试")
        rows.remove(row)
        return RECALLED, text


def run_terminal(row, procedure, queued):
    if row["backend"] == "tmux":
        term = Tmux(row)
        pane = term.run("display-message", "-p", "-t", term.target, "#{pane_id}").strip()
        if not re.fullmatch(r"%[0-9]+", pane):
            raise OSError("找不到对方的窗格")
        term.target = pane
        return term.ident, lambda: asyncio.run(procedure(term, row, queued))
    session_id = row["target"].split(":")[-1]

    def through_iterm():
        import iterm2
        answer = []

        async def main(connection):
            app = await iterm2.async_get_app(connection)
            session = app.get_session_by_id(session_id)
            answer.append(await procedure(ITerm(row, session), row, queued) if session is not None
                          else (FAILED, "找不到对方的 iTerm 会话", []))

        with contextlib.redirect_stdout(sys.stderr):
            iterm2.run_until_complete(main)
        return answer[0] if answer else (FAILED, "连不上 iTerm2", [])

    return "iterm:" + row["target"], through_iterm


def verified_send_mark(home, backend, target, cli, context):
    from sessions import confirmation_files
    from sessions.codex_queue import valid
    from sessions.terminal_receipts import binding
    try:
        saved = context["binding"]
        mark = context.get("mark")
        if not mark:
            return False
        external = confirmation_files.private_path(home, mark["path"]) is None
        row = dict(backend=backend, target=target, cli=cli, socket=os.environ.get("FLEET_TMUX_SOCKET", ""))
        # Right after a submit the lookup under a busy Codex can miss for a moment (a slow
        # process listing, a half-written line). Ask again briefly before calling the
        # binding changed; a binding that names another member or file is final at once.
        current = None
        details = {}
        for attempt in range(3):
            try:
                if external:
                    details = {}
                    current = binding(home, backend, target, cli, os.environ.get("FLEET_DRAFT_TTY"),
                                      live_only=True, confirmation=True, details=details,
                                      socket=row["socket"] if backend == "tmux" else None,
                                      lookup_id=context.get("lookupId"))
                else:
                    current = (recall_binding(home, row) if backend == "tmux"
                               else binding(home, backend, target, cli, os.environ.get("FLEET_DRAFT_TTY")))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                current = None
            if current and (current.get("path") or current.get("member") != saved.get("member")):
                break
            if attempt < 2:
                time.sleep(0.4)
        if current != saved:
            return False
        if not all(mark.get(k) == saved.get(k) for k in ("path", "dev", "ino")):
            return False
        with confirmation_files.open_record(home, saved, verified=current) as handle:
            info = os.fstat(handle.fileno())
            if external and mark.get("provedRollout") and (details.get("recordProof") or {}).get("match"):
                return confirmation_files.head_floor(details["recordProof"]) <= mark["offset"] <= info.st_size
            return valid(handle, mark, info)
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def terminal_lock_name(row, *, home=None):
    if row["backend"] != "tmux":
        return "iterm:" + row["target"]
    if home is not None and _queue_is_test_instance(home):
        # Take the same lock as send-to-tmux.sh, which uses the guard's checked path.
        row = dict(row, socket=_tmux_receipt_path(row.get("socket") or ""))
    return Tmux(row).ident


def receipt_context(home, backend, target, cli, tty, before="", wait=0.0):
    """The member, its open transcript and a bookmark just before a submit.

    A bound Codex whose rollout ends in a half-written line gets a few more looks inside
    this one process. An unlisted session has no path to wait for."""
    from sessions.terminal_receipts import binding
    from sessions.confirmation_files import open_record, rollout_bookmark
    from sessions.codex_queue import bookmark_open
    from sessions.send_confirmation import RECORD_VENDORS
    before = json.loads(before or "{}")
    context = {"at": time.time_ns(), "binding": {"member": ""}}
    if cli == "codex" and isolation_guard.is_test_instance(dict(os.environ, FLEET_HOME=str(home))):
        ident = os.environ.get("FLEET_DELIVERY_ID") or before.get("lookupId")
        context["lookupId"] = ident if SAFE_ID.fullmatch(ident or "") else uuid.uuid4().hex
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        try:
            details = {}
            bound = binding(home, backend, target, cli, tty, details=details, confirmation=True,
                            lookup_id=context.get("lookupId"))
            context["binding"] = bound
            if proof := details.get("recordProof"):
                context["recordProof"] = proof
            context.pop("live", None)
            if cli in RECORD_VENDORS and details.get("live") and bound.get("path"):
                context["live"] = {"registered": details.get("registered")}
            if cli == "codex" and bound.get("path") and (not before or before["binding"] == bound):
                if proof and proof.get("match"):
                    context["mark"] = rollout_bookmark(home, bound, proof)
                else:
                    with open_record(home, bound, verified=bound) as handle:
                        context["mark"] = bookmark_open(bound["path"], handle)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            context.pop("mark", None)
        if (cli != "codex" or context.get("mark") or not context["binding"].get("member")
                or time.monotonic() >= deadline):
            return context
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))


def confirm(ident, **options):
    from sessions.send_confirmation import confirm as confirm_receipt
    return confirm_receipt(ident, **options)


def recall_binding(home, row):
    from sessions.terminal_receipts import binding
    tty = None
    if row["backend"] == "tmux":
        term = Tmux(row)
        tty = term.run("display-message", "-p", "-t", term.target, "#{pane_tty}").strip()
    return binding(home, row["backend"], row["target"], row["cli"], tty)


def _member_from_roster(home, key):
    if not isinstance(key, str) or not key:
        return None
    try:
        table = json.loads((Path(home) / "fleet-table.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    row = table.get(key) if isinstance(table, dict) else None
    return row if isinstance(row, dict) else None


def _history_logs(member):
    """Claude session files named by this member's session_history."""
    history = member.get("session_history") if isinstance(member, dict) else None
    if not isinstance(history, list):
        return []
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not root.is_dir():
        return []
    found = []
    for item in history:
        if not isinstance(item, dict) or item.get("vendor") not in (None, "claude"):
            continue
        sid = item.get("agent_session")
        if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", sid):
            continue
        for path in root.glob("*/" + sid + ".jsonl"):
            if path.is_file():
                found.append(path)
    return found


def _absent_logs(row, current, member):
    """The bound session file, a receipt's own binding, and earlier history files."""
    found = []
    seen = set()

    def add(path):
        if not isinstance(path, str) or not path:
            return
        try:
            resolved = Path(path).resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_file():
            return
        seen.add(resolved)
        found.append(resolved)

    if isinstance(current, dict):
        add(current.get("path"))
    saved = row.get("sessionBinding") if isinstance(row, dict) else None
    if isinstance(saved, dict):
        add(saved.get("path"))
    for path in _history_logs(member):
        add(str(path))
    return found


def _stored_row(home, row):
    ident = row.get("id") if isinstance(row, dict) else None
    loaded = load(home, ident) if isinstance(ident, str) else None
    return loaded if isinstance(loaded, dict) else row


def settle_absent(home, row, current=None, *, reason="not-taken", member=None):
    """Close one queued receipt when its terminal can no longer be asked.

    A queue remove is recalled, whether or not the member is still on the
    roster. A dequeue followed by the same user text is delivered. Anything
    else fails. One remove claims one receipt.
    """
    from sessions.terminal_receipts import file_binding, matches_binding, receipt_rows, taken_ids
    from sessions.transcript import queue_removed
    fresh = _stored_row(home, row)
    if fresh.get("status") == "recalled":
        return RECALLED, fresh.get("text") or ""
    if fresh.get("status") == "delivered":
        return DELIVERED, GONE
    try:
        if current is None:
            current = recall_binding(home, row)
        if member is None:
            member = _member_from_roster(home, fresh.get("recipientKey") or (current or {}).get("member"))
        if fresh.get("cli") == "claude":
            recipient = fresh.get("recipientKey") or (current or {}).get("member")
            for path in _absent_logs(fresh, current, member):
                try:
                    removed = queue_removed(path)
                except OSError:
                    continue
                if removed:
                    recall_removed(home, removed, target=fresh.get("target"), recipient=recipient,
                                   backend=fresh.get("backend"), socket=fresh.get("socket") or "")
        fresh = _stored_row(home, row)
        if fresh.get("status") == "recalled":
            return RECALLED, fresh.get("text") or ""
        if fresh.get("status") == "delivered":
            return DELIVERED, GONE
        taken = None
        owner = (current or {}).get("member") or fresh.get("recipientKey") or ""
        bindings = []
        if isinstance(current, dict) and current.get("path"):
            bindings.append(current)
        for path in _absent_logs(fresh, current, member):
            if isinstance(current, dict) and current.get("path"):
                try:
                    if Path(path) == Path(current["path"]).resolve():
                        continue
                except OSError:
                    continue
            bindings.append(file_binding(path, owner))
        for binding in bindings:
            if not binding.get("path") or not matches_binding(fresh, binding):
                continue
            found = taken_ids(receipt_rows(home, fresh, binding), binding["path"], fresh.get("cli")).get(fresh["id"])
            if found:
                taken = found
                current = binding
                break
        if isinstance(current, dict) and current.get("member") and not fresh.get("recipientKey"):
            fresh["recipientKey"] = current["member"]
        if taken:
            fresh["takenFrom"] = taken
            if _note_status(home, fresh, "delivered", [None]):
                return DELIVERED, GONE
            fresh = _stored_row(home, row)
            if fresh.get("status") == "recalled":
                return RECALLED, fresh.get("text") or ""
            if fresh.get("status") == "delivered":
                return DELIVERED, GONE
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        fresh = _stored_row(home, row)
        if fresh.get("status") == "recalled":
            return RECALLED, fresh.get("text") or ""
        if fresh.get("status") == "delivered":
            return DELIVERED, GONE
    fresh = dict(_stored_row(home, row))
    fresh["reason"] = reason
    _note_status(home, fresh, "failed", [None])
    return FAILED, NOT_TAKEN if reason == "not-taken" else reason


def _member_endpoint(key, member):
    backend = member.get("backend") or ("iterm" if member.get("iterm") else None)
    if backend == "iterm":
        target = member.get("iterm") or key
    elif backend == "gemini-desktop":
        target = member.get("agent_session") or key
    else:
        target = member.get("session") or key
    return backend, target


def queued_for_member(home, key, member):
    """Queued receipts this roster row still owns, oldest first."""
    backend, target = _member_endpoint(key, member)
    found = []
    for row in _iter_rows(home, None, ("queued",)):
        text, ident = row.get("text"), row.get("id")
        if not (isinstance(text, str) and text.strip() and isinstance(ident, str)):
            continue
        if row.get("recipientKey") == key:
            found.append(dict(row))
            continue
        if row.get("recipientKey"):
            continue
        if row.get("backend") != backend or not _same_target(row.get("target"), target):
            continue
        if _roster_owner(home, backend, row.get("target")) == key:
            found.append(dict(row))
    return found


def _current_for_departing(home, row):
    """The transcript binding, even after the pane itself is already gone."""
    try:
        return recall_binding(home, row)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        from sessions.terminal_receipts import binding
        try:
            return binding(home, row.get("backend"), row.get("target"), row.get("cli"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return {"member": row.get("recipientKey") or ""}


def _settle_departing_gemini_row(home, row):
    """Sync already-settled Gemini receipts; never force still-queued or unreadable items to failed."""
    backend = row.get("backend") or ""
    target = row.get("target") or ""
    ident = row.get("id") or ""
    from sessions import gemini_desktop
    live = gemini_desktop.receipt(home, target, ident)
    if isinstance(live, dict):
        live_status = live.get("status")
        if live_status in ("delivered", "recalled"):
            desktop_status(home, backend, target, ident, live_status)
            return True
        if live_status == "failed":
            reason = str(live.get("error") or live.get("note") or gemini_desktop.MCP_SESSION_CLEARED_ERROR)
            desktop_status(home, backend, target, ident, "failed", reason=reason)
            return True
    return False


def settle_departing_member(home, key, member):
    """Settle this member's queued receipts before the roster row is deleted.

    A queue remove is recalled. A transcript take is delivered. Anything else
    fails as terminal-and-member-gone. Returns False when a row could not be
    written; the caller still removes the member and logs one line.
    """
    try:
        rows = queued_for_member(home, key, member)
    except Exception:
        return False
    failed = False
    for row in rows:
        try:
            if row.get("backend") == "gemini-desktop":
                if not _settle_departing_gemini_row(home, row):
                    failed = True
            else:
                settle_absent(home, row, _current_for_departing(home, row),
                              reason="terminal-and-member-gone", member=member)
        except Exception:
            failed = True
    return not failed


def recall(home, ident):
    """Returns (status, detail): RECALLED with the original text, otherwise a plain reason."""
    row = load(home, ident)
    if row is None or row.get("recallable") is False:
        sid = desktop_row(home, ident) if SAFE_ID.fullmatch(ident or "") else None
        if sid:
            return recall_desktop(home, sid, ident)
        return FAILED, "没有这个投递号的排队记录"
    if row.get("evidence") == "desktop":
        backend, sid = row["backend"].removesuffix("-desktop"), row["target"]
        status, detail = recall_desktop(home, (backend, sid), ident)
        if status in (RECALLED, DELIVERED):
            desktop_status(home, row["backend"], sid, ident, status.lower())
        return status, detail
    if row.get("local"):
        try:
            with sender_lock(home, "deferred:" + ident):
                row = load(home, ident)
                if row and row["status"] == "deferred":
                    save(home, dict(row, status="recalled"))
                    return RECALLED, row["text"]
                if not row or row["status"] != "delivered":
                    return FAILED, "这句话现在不能撤回"
        except TimeoutError:
            return FAILED, "正在确认投递结果"
    if row.get("status") == "failed":
        return FAILED, NOT_TAKEN if row.get("reason") == "not-taken" else "没送到，点重发"
    if row.get("status") == "recalled":
        return FAILED, "这句已经撤回过了"
    if row.get("status") not in ("queued", "untracked"):
        return (DELIVERED, GONE) if row.get("status") == "delivered" else (FAILED, "这句话现在不能撤回")
    procedure = {"claude": recall_claude, "codex": recall_codex}.get(row.get("cli"))
    if procedure is None or row.get("backend") not in ("tmux", "iterm"):
        return UNSUPPORTED, "这家的排队撤不回"
    env = dict(os.environ, FLEET_HOME=str(home))
    blocked = (isolation_guard.check_tmux("fleet_recall.recall", row["target"], Tmux(row).options(), env)
               if row["backend"] == "tmux" else
               isolation_guard.check_iterm("fleet_recall.recall", row["target"], env, osascript=None,
                                           iterm2=isolation_guard.iterm2_origin()))
    if blocked:
        return FAILED, blocked
    lock_name = terminal_lock_name(row, home=home)
    try:
        with sender_lock(home, lock_name):
            row = load(home, ident)
            if not row or row["status"] not in ("queued", "untracked"):
                return (DELIVERED, GONE) if row and row["status"] == "delivered" else (FAILED, "这句话现在不能撤回")
            from sessions.terminal_receipts import matches_binding, member_for
            current_member = member_for(send_feed.roster(home), row["backend"], row["target"])
            if row.get("recipientKey") and current_member != row["recipientKey"]:
                return settle_absent(home, row, {"member": current_member})
            current = None
            if row.get("codexMark") or (row.get("sessionBinding") or {}).get("path"):
                current = recall_binding(home, row)
                if current.get("path") and not matches_binding(row, current):
                    return settle_absent(home, row, current)
            waiting = [p for p in peers(home, row) if not p.get("recipientKey") or p["recipientKey"] == current_member]
            if row["status"] == "untracked":
                waiting = sorted([*waiting, row], key=lambda r: (r["at"], r["id"]))
            _, attempt = run_terminal(row, procedure, waiting)
            status, detail, lost = attempt()
            if status == ABSENT:
                return settle_absent(home, row)
            if status in (RECALLED, DELIVERED):
                row["status"] = "recalled" if status == RECALLED else "delivered"
                save(home, row)
            for other in lost:
                save(home, dict(other, status="recalled"))
                detail += "\n" + other["text"]
    except TimeoutError:
        return FAILED, "对方窗口正有别的投递在进行，稍后再试"
    except (OSError, subprocess.SubprocessError, ImportError, RuntimeError) as error:
        return FAILED, "连不上对方的终端：" + (str(error).splitlines() or ["未知原因"])[0][:120]
    if lost:
        print(f"WARNING 后面 {len(lost)} 条没能放回排队，原文一起还给你了：{' '.join(o['id'] for o in lost)}", file=sys.stderr)
    return status, detail


def main(argv):
    if argv[:1] == ["cancel-submission"]:
        from sessions.send_confirmation import cancel_submission
        cancel_submission(fleet_home(), json.loads(os.environ.get("FLEET_SEND_PREPARED") or "{}"))
        return 0
    if argv[:1] == ["prepare-submission"]:
        from sessions.send_confirmation import prepare_submission
        context = json.loads(os.environ.get("FLEET_RECEIPT_CONTEXT") or "{}")
        result = prepare_submission(fleet_home(), *argv[1:4], sys.stdin.read(), argv[4],
                                    os.environ.get("FLEET_DELIVERY_ID"), context)
        print(json.dumps(result))
        return 0
    if argv[:1] == ["delivery-prior"]:
        backend, target = argv[1:3]
        socket = os.environ.get("FLEET_TMUX_SOCKET", "") if backend == "tmux" else ""
        replay = os.environ.get("FLEET_DEFERRED_BINDING") if os.environ.get("FLEET_DEFERRED_RETRY") == "1" else None
        print(*delivery_prior(fleet_home(), os.environ["FLEET_DELIVERY_ID"], backend, target,
                              sys.stdin.read(), socket, replay=replay))
        return 0
    if argv[:1] == ["submitted-input"]:
        from sessions.send_confirmation import submitted_input
        prepared = json.loads(os.environ.get("FLEET_SEND_PREPARED") or "{}")
        print("delivered" if submitted_input(fleet_home(), prepared) else "")
        return 0
    if argv[:1] == ["receipt-context"]:
        backend, target, cli = argv[1:4]
        wait = 0.0
        if argv[4:5] == ["--wait"]:
            wait = min(10.0, max(0.0, float(argv[5])))
        context = receipt_context(fleet_home(), backend, target, cli, os.environ.get("FLEET_DRAFT_TTY"),
                                  os.environ.get("FLEET_RECEIPT_CONTEXT"), wait)
        print(json.dumps(context))
        return 1 if cli == "codex" and not context.get("mark") else 0
    if argv[:1] == ["codex-took"]:
        from sessions import confirmation_files
        from sessions.codex_queue import observations
        context = json.loads(os.environ["FLEET_RECEIPT_CONTEXT"])
        mark = context.get("mark")
        if not verified_send_mark(fleet_home(), argv[3], argv[1], "codex", context):
            return 1
        if any(r["text"] == argv[2] for r in queued_rows(fleet_home(), argv[1])):
            return 1
        if confirmation_files.private_path(fleet_home(), mark["path"]) is None:
            from sessions.send_confirmation import submitted_input
            try:
                prepared = json.loads(os.environ.get("FLEET_SEND_PREPARED") or "{}")
                return 0 if submitted_input(fleet_home(), prepared) else 1
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return 1
        events = observations(mark["path"], [{"codexMark": mark}])
        return 0 if any(body == argv[2] for _, _, body in events or []) else 1
    if len(argv) >= 4 and argv[0] == "record":
        ident = record(fleet_home(), argv[1], argv[2], argv[3], sys.stdin.read(),
                       argv[4] if len(argv) > 4 else "", os.environ.get("FLEET_DELIVERY_ID"),
                       status=argv[5] if len(argv) > 5 else "queued",
                       outcome=argv[6] if len(argv) > 6 else None)
        print(ident)
        return 0
    if argv and argv[0] == "taken":
        try:
            payload = json.loads(sys.stdin.read() or "[]")
        except ValueError:
            print("FAILED taken 记录不是清单", file=sys.stderr)
            return 1
        if not isinstance(payload, list):
            print("FAILED taken 记录不是清单", file=sys.stderr)
            return 1
        events = [(item.get("time"), item.get("text") or "") for item in payload if isinstance(item, dict)]
        changed = deliver_taken(fleet_home(), events)
        print("DELIVERED " + " ".join(changed))
        return 0
    if len(argv) == 2 and argv[0] == "recall":
        status, detail = recall(fleet_home(), argv[1])
        if status in (RECALLED, DELIVERED):     # Starfix shoots the plane down, or lets it land
            send_feed.note(fleet_home(), id=argv[1], status="recalled" if status == RECALLED else "delivered",
                           **{"from": send_feed.caller(send_feed.roster(fleet_home()))})
        print(f"{status} {argv[1]}" + ("" if status == RECALLED else " " + " ".join(detail.splitlines())))
        if status == RECALLED:
            print(detail)
        return EXIT[status]
    print("USAGE: fleet_recall.py recall <投递号>", file=sys.stderr)
    return 64


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
