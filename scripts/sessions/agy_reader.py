"""Read Antigravity CLI conversations without opening the live database.

agy keeps a WAL database under ~/.gemini/antigravity-cli and writes it while
the turn is running. Opening that file directly can fail, and a read-only
connection may try to create a lock beside the original. Copy the database
and its sidecars, then read the copy.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import fleet_session_sources as sources
from sessions.desktop_snapshot import copy_file

# Cortex step kinds and statuses, from the CLI's own protobuf names.
USER_INPUT = 14
PLANNER = 15
ERROR_MESSAGE = 17
TOOL_RESULT = 132
ASK_QUESTION = 138
WAITING = 9
BUSY_RUN = {"CASCADE_RUN_STATUS_RUNNING", "CASCADE_RUN_STATUS_BUSY", "CASCADE_RUN_STATUS_CANCELING"}
IDLE_RUN = {"CASCADE_RUN_STATUS_IDLE"}
OPEN_STEP = {1, 2, 8, 9, 11}  # pending, running, generating, waiting, queued
FINISHED_STEP = {3, 4, 5, 6, 7, 12}  # done, invalid, cleared, canceled, error, interrupted
ACTION_VERBS = {
    "thinking": "思考中…",
    "replying": "写回复…",
    "shell": "跑命令…",
    "reading": "读文件…",
    "editing": "改文件…",
    "searching": "搜代码…",
    "web": "查网页…",
    "delegating": "派子代理…",
    "waiting": "等待中…",
    "planning": "列清单…",
    "tool": "用工具…",
}
TOOL_ACTIONS = {
    "run_command": "shell", "bash": "shell", "shell": "shell", "exec": "shell",
    "exec_command": "shell", "shell_command": "shell", "command_status": "shell",
    "send_command_input": "shell", "manage_task": "shell",
    "read_file": "reading", "read": "reading", "view_file": "reading",
    "view_file_outline": "reading", "view_code_item": "reading", "list_dir": "reading",
    "write_file": "editing", "write": "editing", "edit_file": "editing", "edit": "editing",
    "replace_file_content": "editing", "multi_replace_file_content": "editing",
    "multiedit": "editing", "apply_patch": "editing",
    "grep_search": "searching", "find_by_name": "searching", "grep": "searching", "glob": "searching",
    "search_web": "web", "websearch": "web", "webfetch": "web", "read_url_content": "web",
    "invoke_subagent": "delegating", "agent": "delegating", "task": "delegating",
    "spawn_agent": "delegating", "swarm": "delegating",
    "ask_question": "waiting", "askuserquestion": "waiting", "wait_agent": "waiting", "sleep": "waiting",
    "todowrite": "planning", "update_plan": "planning",
}
EFFORTS = {"minimal": "minimal", "none": "none", "low": "low", "medium": "medium",
           "high": "high", "xhigh": "xhigh", "max": "max"}
EFFORT_TAIL = re.compile(r"\(([^)]+)\)\s*$")
FRACTIONAL_SECONDS = re.compile(r"\.(\d+)(?=(?:[+-]\d{2}:?\d{2})?$)")
COMPACT_TZ = re.compile(r"([+-]\d{2})(\d{2})$")
PREVIEW_LINES = 8
PREVIEW_CHARS = 1200


def summary_file():
    return sources.agy_root() / "conversation_summaries.db"


def _copy_version(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _copy_snapshot(path, dest):
    """Accept a WAL commit after copying the main file only if that file stayed unchanged."""
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    main_version = _copy_version(path)
    if main_version is None:
        return False
    copy_file(path, dest)
    wal_version = _copy_version(wal)
    if wal_version is not None:
        copy_file(wal, dest.with_name(wal.name))
    if shm.is_file():
        copy_file(shm, dest.with_name(shm.name))
    return main_version == _copy_version(path) and wal_version == _copy_version(wal)


@contextmanager
def snapshot(path):
    """Open only a private copy. Retry checkpoint/rotation races without locking the writer."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    for delay in (0, 0.03, 0.09):
        if delay:
            time.sleep(delay)
        with tempfile.TemporaryDirectory(prefix="agy-read-") as directory:
            dest = Path(directory) / path.name
            try:
                stable = _copy_snapshot(path, dest)
            except FileNotFoundError:
                # A checkpoint may remove a sidecar after the stat and before the copy.
                continue
            if stable:
                connection = _open_copy(dest)
                try:
                    yield connection
                finally:
                    connection.close()
                return
    raise sqlite3.OperationalError("agy database changed during snapshot")


def _open_copy(dest):
    def connect():
        connection = sqlite3.connect(dest)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    try:
        return connect()
    except sqlite3.DatabaseError:
        shm = Path(str(dest) + "-shm")
        if shm.exists():
            shm.unlink()
        return connect()


def proto_values(buf):
    """Top-level protobuf fields as (number, 'v' or 'b', value). Nested messages stay bytes."""
    if not isinstance(buf, (bytes, bytearray, memoryview)):
        return []
    buf = bytes(buf)
    out = []
    index = 0
    size = len(buf)

    def varint():
        nonlocal index
        value = 0
        shift = 0
        while index < size and shift <= 63:
            byte = buf[index]
            index += 1
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return value
            shift += 7
        raise ValueError("截断的数字")

    try:
        while index < size:
            key = varint()
            field, wire = key >> 3, key & 7
            if field == 0:
                break
            if wire == 0:
                out.append((field, "v", varint()))
            elif wire == 1:
                if index + 8 > size:
                    break
                index += 8
            elif wire == 5:
                if index + 4 > size:
                    break
                index += 4
            elif wire == 2:
                length = varint()
                if length < 0 or index + length > size:
                    break
                out.append((field, "b", buf[index:index + length]))
                index += length
            else:
                break
    except (ValueError, IndexError):
        pass
    return out


def descend(blobs, field):
    found = []
    for blob in blobs:
        for number, kind, value in proto_values(blob):
            if number == field and kind == "b":
                found.append(value)
    return found


def text_at(buf, *path):
    blobs = [buf]
    for field in path:
        blobs = descend(blobs, field)
        if not blobs:
            return None
    for blob in blobs:
        text = as_text(blob)
        if text and text.strip():
            return text
    return None


def as_text(blob):
    try:
        text = bytes(blob).decode("utf-8")
    except (UnicodeError, TypeError):
        return None
    if any(ord(ch) < 32 and ch not in "\n\t\r" for ch in text):
        return None
    return text


def varint_at(buf, field):
    for number, kind, value in proto_values(buf):
        if number == field and kind == "v":
            return value
    return None


def step_timestamp_ns(payload):
    stamps = descend(descend([payload], 5), 1)
    if not stamps:
        return None
    seconds = varint_at(stamps[0], 1)
    if not (isinstance(seconds, int) and 1_500_000_000 < seconds < 2_200_000_000):
        return None
    nanos = varint_at(stamps[0], 2)
    if not (isinstance(nanos, int) and 0 <= nanos < 1_000_000_000):
        nanos = 0
    return seconds * 1_000_000_000 + nanos


def step_seconds(payload):
    ns = step_timestamp_ns(payload)
    return ns // 1_000_000_000 if ns is not None else None


_cache_lock = threading.RLock()
_conversation_cache = {}


def action_for_tool(name):
    if not isinstance(name, str) or not name.strip():
        return "tool"
    verb = name.strip().rsplit(".", 1)[-1].rsplit("__", 1)[-1].rsplit(":", 1)[-1].lower()
    return TOOL_ACTIONS.get(verb, "tool")


def _usage_of(usage_blob):
    """Extract (response_id, total_output_tokens, context_input_tokens) from a usage message."""
    fresh = varint_at(usage_blob, 2)
    cached = varint_at(usage_blob, 5)
    total_out = varint_at(usage_blob, 3)
    if not total_out:
        total_out = (varint_at(usage_blob, 9) or 0) + (varint_at(usage_blob, 10) or 0)
    rid = text_at(usage_blob, 7)
    inputs = None if fresh is None and cached is None else (fresh or 0) + (cached or 0)
    return rid, total_out or 0, inputs


def _step_response_id(payload):
    return (
        text_at(payload, 20, 6)
        or text_at(payload, 5, 35)
        or text_at(payload, 20, 15)
        or text_at(payload, 5, 9, 7)
    )


def _read_conversation(path, *, cache=True):
    """Single-snapshot reader cached by (mtime_ns, size) of the DB and its WAL."""
    path = Path(path)
    sig = db_signature(path)
    if sig is None:
        raise FileNotFoundError(path)
    cache_key = str(path)
    if cache:
        with _cache_lock:
            cached = _conversation_cache.get(cache_key)
            if cached is not None and cached[0] == sig:
                _conversation_cache[cache_key] = _conversation_cache.pop(cache_key)
                return cached[1]
    fallback_ns = db_mtime_ns(sig) or 0
    with snapshot(path) as connection:
        step_rows = list(connection.execute(
            "SELECT idx, step_type, status, step_payload FROM steps ORDER BY idx"
        ))
        try:
            meta_rows = list(connection.execute("SELECT idx, data FROM gen_metadata ORDER BY idx"))
        except sqlite3.Error:
            meta_rows = []

    by_rid = {}
    context_used = None
    settings = {"model": None, "effort": None}
    for row in meta_rows:
        blob = row["data"]
        if not blob:
            continue
        for inner in descend([blob], 1):
            for usage_blob in descend([inner], 4):
                rid, out_tokens, inp_tokens = _usage_of(usage_blob)
                if rid:
                    by_rid[rid] = (out_tokens, inp_tokens)
                if inp_tokens is not None:
                    context_used = inp_tokens
            model = text_at(inner, 19)
            if isinstance(model, str) and model.strip() and " " not in model and "\n" not in model:
                display = text_at(inner, 21)
                settings = {"model": model.strip(), "effort": effort_of(model, display)}

    found = []
    taken = []
    open_steps = []
    pending_questions = []
    turn_start = 0
    turn_since = None
    fallback_since = None
    for pos, row in enumerate(step_rows):
        if row["status"] in OPEN_STEP:
            open_steps.append(row["idx"])
        pending_item = _pending_question_from_row(row)
        if pending_item is not None:
            pending_questions.append(pending_item)
        payload = row["step_payload"] or b""
        step_ns = step_timestamp_ns(payload)
        sec = step_ns // 1_000_000_000 if step_ns is not None else None
        if fallback_since is None and sec is not None:
            fallback_since = sec
        when = iso(step_ns / 1_000_000_000) if step_ns is not None else None
        kind = row["step_type"]
        pieces = []
        if kind == USER_INPUT:
            text = text_at(payload, 19, 2)
            turn_start = pos
            turn_since = sec
            if text and text.strip():
                pieces.append(("user", "text", text.strip(), None))
                taken.append((step_ns or 0, text.strip(), {
                    "key": f"agy:{sig[0][2]}::{row['idx']}",
                    "ino": sig[0][2],
                    "step": row["idx"],
                }))
        elif kind == PLANNER:
            # Field 3 is thinking (kept as its own collapsible type). Field 1 is the visible reply.
            thinking = text_at(payload, 20, 3)
            if thinking and thinking.strip():
                pieces.append(("assistant", "thinking", thinking.strip(), None))
            text = text_at(payload, 20, 1)
            if text and text.strip():
                pieces.append(("assistant", "text", text.strip(), None))
            for call in descend(descend([payload], 20), 7):
                name = text_at(call, 2)
                if not name:
                    continue
                call_id = text_at(call, 1)
                summary = tool_summary(name, text_at(call, 3) or "")
                tool = {"name": name, "summary": summary, "call_id": call_id,
                        "status": "pending", "preview": ""}
                pieces.append(("tool", "tool_call", "", tool))
        elif kind == ERROR_MESSAGE:
            text = text_at(payload, 24, 3, 2)
            if text and text.strip():
                pieces.append(("assistant", "text", text.strip(), None))
        elif kind == TOOL_RESULT:
            meta = descend([payload], 5)
            info = descend(meta, 4)
            name = text_at(info[0], 2) if info else None
            if not name:
                continue
            call_id = text_at(info[0], 1) if info else None
            body = text_at(payload, 140, 2, 1) or ""
            status = "failed" if row["status"] in (6, 7) else "ok"
            tool = {"name": name, "summary": name, "call_id": call_id,
                    "status": status, "preview": clip(body) if body else ""}
            pieces.append(("tool", "tool_result", "", tool))
        for sub, (role, message_type, text, tool) in enumerate(pieces):
            item = {"step": row["idx"], "sub": sub, "time": when, "role": role,
                    "type": message_type, "text": text}
            if tool:
                item["tool"] = tool
            found.append(item)

    turn_rows = step_rows[turn_start:]
    has_waiting = False
    has_open = False
    open_tool_action = None
    finished_call_ids = set()
    pending_calls = []
    seen_rids = set()
    turn_tokens = 0
    planner_input = None
    for row in turn_rows:
        payload = row["step_payload"] or b""
        kind = row["step_type"]
        status = row["status"]
        is_waiting = status == WAITING or (kind == ASK_QUESTION and status not in FINISHED_STEP)
        if is_waiting:
            has_waiting = True
            has_open = True
        elif status in OPEN_STEP:
            has_open = True
        if kind == PLANNER:
            rid = _step_response_id(payload)
            usage_blobs = descend(descend([payload], 5), 9)
            step_out = 0
            if rid and rid in by_rid:
                if rid not in seen_rids:
                    seen_rids.add(rid)
                    step_out = by_rid[rid][0]
            elif usage_blobs:
                u_rid, u_out, u_inp = _usage_of(usage_blobs[0])
                key = rid or u_rid
                if not key or key not in seen_rids:
                    if key:
                        seen_rids.add(key)
                    step_out = u_out
                if u_inp is not None:
                    planner_input = u_inp
            turn_tokens += step_out
            for call in descend(descend([payload], 20), 7):
                call_name = text_at(call, 2)
                if call_name:
                    pending_calls.append((text_at(call, 1), call_name))
        elif kind == TOOL_RESULT:
            info = descend(descend([payload], 5), 4)
            tool_name = text_at(info[0], 2) if info else None
            call_id = text_at(info[0], 1) if info else None
            if status in FINISHED_STEP and call_id:
                finished_call_ids.add(call_id)
            elif status in OPEN_STEP and tool_name:
                open_tool_action = action_for_tool(tool_name)

    if has_waiting:
        action = "waiting"
    elif open_tool_action is not None:
        action = open_tool_action
    else:
        unresolved = [name for cid, name in pending_calls if cid and cid not in finished_call_ids]
        action = action_for_tool(unresolved[-1]) if unresolved else "thinking"

    since = turn_since if turn_since is not None else fallback_since
    turn_info = {
        "has_open": has_open,
        "since": since,
        "tokens": turn_tokens,
        "action": action,
        "verb": ACTION_VERBS.get(action, "思考中…"),
    }
    if context_used is None:
        context_used = planner_input
    context = {"used": context_used, "window": None} if context_used is not None else None
    parsed = {
        "messages": found,
        "taken": taken,
        "open_steps": open_steps,
        "pending_questions": pending_questions,
        "turn": turn_info,
        "context": context,
        "settings": settings,
    }
    if not cache:
        return parsed
    with _cache_lock:
        _conversation_cache.pop(cache_key, None)
        if len(_conversation_cache) >= 16:
            _conversation_cache.pop(next(iter(_conversation_cache)))
        _conversation_cache[cache_key] = (sig, parsed)
    return parsed


def conversation_remembered(path):
    """True when this conversation was parsed and its database has not changed."""
    path = Path(path)
    sig = db_signature(path)
    with _cache_lock:
        cached = _conversation_cache.get(str(path))
    return cached is not None and sig is not None and cached[0] == sig


def user_inputs_taken(path):
    """User inputs recorded in agy's conversation DB, oldest first: (time_ns, text)."""
    try:
        return list(_read_conversation(path)["taken"])
    except (OSError, sqlite3.Error):
        return []


def iso(seconds):
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def clip(text):
    lines = text.splitlines()
    preview = "\n".join(lines[:PREVIEW_LINES])
    if len(lines) > PREVIEW_LINES:
        preview += "\n…"
    if len(preview) > PREVIEW_CHARS:
        preview = preview[:PREVIEW_CHARS] + "…"
    return preview


def tool_summary(name, args_text):
    verb = name.rsplit(".", 1)[-1].lower()
    label = {"read_file": "读文件", "write_file": "改文件", "replace_file_content": "改文件",
             "run_command": "跑命令", "shell": "跑命令"}.get(verb, name)
    detail = ""
    try:
        args = json.loads(args_text) if isinstance(args_text, str) else {}
    except ValueError:
        args = {}
    if isinstance(args, dict):
        detail = args.get("path") or args.get("Path") or args.get("command") or args.get("cmd") or ""
    if isinstance(detail, str) and detail.strip():
        detail = " ".join(detail.split())
        if len(detail) > 100:
            detail = detail[:100] + "…"
        return label + " " + detail
    return label


def load_steps(path):
    with snapshot(path) as connection:
        rows = list(connection.execute(
            "SELECT idx, step_type, status, step_payload FROM steps ORDER BY idx"))
        return rows


def messages_of(path):
    """User text, thinking, model text, and tool calls in step order. System reminders are left out."""
    return list(_read_conversation(path)["messages"])


def stream_for(vendor, path, stat):
    identity = f"{vendor}:{path}:{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime', '')}"
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


def cursor(stream, offset, index):
    return f"{stream}:{offset}:{index}"


def parse_cursor(value, stream):
    match = re.fullmatch(r"([0-9a-f]{24}):(\d{1,20}):(-1|\d{1,10})", value or "")
    if not match:
        raise ValueError("游标格式无效")
    found, offset, index = match.group(1), int(match.group(2)), int(match.group(3))
    if found != stream:
        return (-1, -1), True
    return (offset, index), False


def _cursor_holding_open(stream, step, sub, raw, open_steps):
    """Stay on the newest open step so a later piece of it is still fetched.

    Older open steps are not a pin. Holding the cursor there would hide anything
    newer than one page.
    """
    if not open_steps or not raw:
        return cursor(stream, step, sub)
    newest_open = max(open_steps)
    last = raw[-1]
    if last["step"] == newest_open and (newest_open < step or (newest_open == step and sub < 0)):
        return cursor(stream, last["step"], last["sub"])
    return cursor(stream, step, sub)


def _reply_version(item):
    return hashlib.sha256(item["text"].encode()).hexdigest()[:16]


def split_after(value):
    """Separate the normal forward position from unfinished reply versions."""
    if not value:
        return value, {}
    position, *versions = value.split("~")
    watched = {}
    for version in versions:
        match = re.fullmatch(r"(\d{1,20})\.(\d{1,10})\.([0-9a-f]{16})", version)
        if not match:
            raise ValueError("游标格式无效")
        watched[int(match[1]), int(match[2])] = match[3]
    return position, watched


def page(path, stream, created, after, before, limit, *, summary_path=None, visible_at=None, historical=False):
    if after is not None and before is not None:
        raise ValueError("after 和 before 只能选一个")
    if not 1 <= limit <= 200:
        raise ValueError("limit 必须在 1 到 200 之间")
    parsed = _read_conversation(path, cache=False) if historical else _read_conversation(path)
    raw = parsed["messages"]
    end = max((item["step"] for item in raw), default=-1) + 1
    if visible_at:
        raw = [item for item in raw if visible_at(item["time"])]
    if after is True:
        after = cursor(stream, 0, -1)
    since = until = None
    changed = False
    watched = {}
    if after is not None:
        position, watched = split_after(after)
        since, foreign = parse_cursor(position, stream)
        changed = foreign or since[0] < 0 or since[0] > end
    if before is not None:
        until, foreign = parse_cursor(before, stream)
        if foreign or not 0 <= until[0] <= end:
            raise ValueError("较早记录的游标已失效")
    open_steps = set(parsed["open_steps"])
    next_versions = {}
    if since is not None and not changed:
        # A planner rewrites the same SQLite row while answering. Carry the versions
        # already read independently of the forward position, even across later steps.
        rows = []
        if watched:
            for item in raw:
                key = (item["step"], item["sub"])
                previous = watched.get(key)
                if previous is None or key > since:
                    continue
                if _reply_version(item) != previous:
                    rows.append(item)
                    next_versions[key] = previous  # Keep it owed until this page delivers it.
                elif key[0] in open_steps:
                    next_versions[key] = previous
        rows.extend(item for item in raw if (item["step"], item["sub"]) > since)
        more = len(rows) > limit
        picked = rows[:limit]
    else:
        bound = until if until is not None else (end, -1)
        rows = [item for item in raw if (item["step"], item["sub"]) < bound]
        more = len(rows) > limit
        picked = rows[-limit:]
    messages = []
    for item in picked:
        message = dict(id=cursor(stream, item["step"], item["sub"]), time=item["time"],
                       role=item["role"], type=item["type"], text=item["text"])
        if not changed and (item["step"], item["sub"]) in watched:
            message["revised"] = True
        if item.get("tool"):
            message["tool"] = item["tool"]
        messages.append(message)
    if changed:
        messages.insert(0, dict(id=f"{stream}:notice", time=None, role="assistant",
                                type="notice", text="从这里起是新的一段对话"))
    if more and since is not None and not changed and picked:
        proposed = max(since, (picked[-1]["step"], picked[-1]["sub"]))
    elif until is None:
        proposed = (end, -1)
    else:
        proposed = None
    next_after = (_cursor_holding_open(stream, proposed[0], proposed[1], raw, parsed["open_steps"])
                  if proposed is not None else None)
    if next_after is not None:
        for item in picked:
            key = (item["step"], item["sub"])
            if item["step"] in open_steps and item["role"] == "assistant" and item["type"] == "text":
                next_versions[key] = _reply_version(item)
            else:
                next_versions.pop(key, None)
        next_after += "".join(f"~{step}.{sub}.{version}" for (step, sub), version in next_versions.items())
    next_before = cursor(stream, picked[0]["step"], picked[0]["sub"]) if picked and (until is None or more) else None
    turn = parsed["turn"]
    working = turn["has_open"]
    if not working and not historical:
        summary = Path(summary_path) if summary_path is not None else summary_file()
        run, _ = read_summary(summary, Path(path).stem)
        working = run in BUSY_RUN
    if working:
        activity = dict(working=True, since=turn["since"], tokens=turn["tokens"],
                        action=turn["action"], verb=turn["verb"])
    else:
        activity = dict(working=False, since=None, tokens=None)
    return dict(messages=messages, after=next_after, before=next_before, has_more=more,
                switched=changed, record_created=created, vendor="agy", activity=activity)


def effort_of(model, display):
    if isinstance(display, str):
        match = EFFORT_TAIL.search(display.strip())
        if match:
            word = re.sub(r"[\s_-]", "", match.group(1)).casefold()
            if word in EFFORTS:
                return EFFORTS[word]
    if isinstance(model, str) and "-" in model:
        word = model.rsplit("-", 1)[-1].casefold()
        if word in EFFORTS:
            return word
    return None


def context_of(path):
    """Current input context usage from the newest generation/planner usage record."""
    try:
        found = _read_conversation(path)["context"]
        return dict(found) if found else None
    except (OSError, sqlite3.Error):
        return None


def _pending_question_from_row(row):
    kind, status = row["step_type"], row["status"]
    is_waiting = status == WAITING or (kind == ASK_QUESTION and status not in FINISHED_STEP)
    if not is_waiting:
        return None
    payload = row["step_payload"] or b""
    sec = step_seconds(payload)
    asked_at = iso(sec)
    title = None
    if kind == ASK_QUESTION:
        title = (
            text_at(payload, 141, 1)
            or text_at(payload, 20, 1)
            or text_at(payload, 19, 2)
            or text_at(payload, 1)
        )
        if not title:
            # Fallback: first readable string field in the protobuf payload
            for _, wire, val in proto_values(payload):
                if wire == "b":
                    txt = as_text(val)
                    if txt and len(txt.strip()) >= 4:
                        title = txt.strip()
                        break
    else:
        info = descend(descend([payload], 5), 4)
        tool_name = text_at(info[0], 2) if info else None
        if tool_name:
            title = f"等待批准操作：{tool_name}"
    return {
        "call_id": f"agy-step-{row['idx']}",
        "index": 0,
        "tool": "agy_ask" if kind == ASK_QUESTION else "agy_approval",
        "question": (title or "在终端里等你确认").strip(),
        "options": [],
        "asked_at": asked_at,
        "terminal_only": True,
        "grouped": False,
        "multi": False,
    }


def pending_questions_of(path):
    """Return open ASK_QUESTION or WAITING steps as unified question dicts."""
    try:
        rows = _read_conversation(path)["pending_questions"]
    except (OSError, sqlite3.Error):
        return []
    return [dict(item, options=list(item["options"])) for item in rows]


def settings_of(path):
    """Model id and reasoning effort from the newest generation record."""
    try:
        return dict(_read_conversation(path)["settings"])
    except (OSError, sqlite3.Error):
        return {"model": None, "effort": None}


def parse_timestamp_ns(value):
    """Parse an ISO-8601 timestamp (including non-3/6 fractional digits) to unix nanoseconds, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    text = FRACTIONAL_SECONDS.sub(lambda m: "." + (m.group(1) + "000000")[:6], text)
    text = COMPACT_TZ.sub(r"\1:\2", text)
    try:
        moment = datetime.fromisoformat(text)
        seconds = int(moment.timestamp())
    except (ValueError, OSError, OverflowError):
        return None
    return seconds * 1_000_000_000 + moment.microsecond * 1_000


def parse_timestamp(value):
    ns = parse_timestamp_ns(value)
    return ns // 1_000_000_000 if ns is not None else None


def read_summary_detail(path, conversation_id, *, summary_cache=None):
    """Return (run status or None, unix seconds or None, unix ns or None, step_count or None)."""
    path = Path(path)
    sig = db_signature(path)
    if sig is None:
        return None, None, None, None
    cache_key = str(path)
    if summary_cache is not None:
        entry = summary_cache.get(cache_key)
        if entry is not None and entry[0] == sig and conversation_id in entry[1]:
            return entry[1][conversation_id]
    try:
        with snapshot(path) as connection:
            try:
                row = connection.execute(
                    "SELECT status, not_fully_idle, last_modified_time, step_count "
                    "FROM conversation_summaries WHERE conversation_id = ?",
                    (conversation_id,),
                ).fetchone()
                has_step_count = True
            except sqlite3.OperationalError:
                row = connection.execute(
                    "SELECT status, not_fully_idle, last_modified_time "
                    "FROM conversation_summaries WHERE conversation_id = ?",
                    (conversation_id,),
                ).fetchone()
                has_step_count = False
    except (OSError, sqlite3.Error):
        return None, None, None, None
    if row is None:
        result = (None, None, None, None)
    else:
        status = row["status"].strip() if isinstance(row["status"], str) else ""
        if not status and row["not_fully_idle"]:
            status = "CASCADE_RUN_STATUS_RUNNING"
        since_ns = parse_timestamp_ns(row["last_modified_time"])
        since = since_ns // 1_000_000_000 if since_ns is not None else None
        step_count = row["step_count"] if has_step_count and isinstance(row["step_count"], int) else None
        result = (status or None, since, since_ns, step_count)
    if summary_cache is not None:
        entry = summary_cache.get(cache_key)
        if entry is None or entry[0] != sig:
            rows = {}
            if len(summary_cache) > 8:
                summary_cache.pop(next(iter(summary_cache)))
            summary_cache[cache_key] = (sig, rows)
        else:
            rows = entry[1]
            if len(rows) > 64:
                rows.pop(next(iter(rows)))
        rows[conversation_id] = result
    return result


def read_summary(path, conversation_id):
    """Return (run status name or None, unix seconds or None)."""
    status, since, _, _ = read_summary_detail(path, conversation_id)
    return status, since


def inspect_steps(path):
    """Return (selected_step, step_count, turn_since) from one snapshot.

    Prefer waiting / unfinished ask-question steps, then any open step (covering
    parallel tool calls where a higher-idx step already finished), else the newest step.
    turn_since is the unix-second timestamp of the latest USER_INPUT step, or None.
    """
    with snapshot(path) as connection:
        step_count = connection.execute("SELECT COUNT(*) FROM steps").fetchone()[0]
        row = connection.execute(
            "SELECT step_type, status FROM steps "
            "WHERE status = ? OR (step_type = ? AND status NOT IN (3, 4, 5, 6, 7, 12)) "
            "ORDER BY idx DESC LIMIT 1",
            (WAITING, ASK_QUESTION),
        ).fetchone()
        if row is None:
            row = connection.execute(
                "SELECT step_type, status FROM steps "
                "WHERE status IN (1, 2, 8, 9, 11) "
                "ORDER BY idx DESC LIMIT 1",
            ).fetchone()
        if row is None:
            row = connection.execute(
                "SELECT step_type, status FROM steps ORDER BY idx DESC LIMIT 1",
            ).fetchone()
        user_row = connection.execute(
            "SELECT step_payload FROM steps WHERE step_type = ? ORDER BY idx DESC LIMIT 1",
            (USER_INPUT,),
        ).fetchone()
    step = (row["step_type"], row["status"]) if row is not None else None
    turn_since = step_seconds(user_row["step_payload"] or b"") if user_row is not None else None
    return step, step_count, turn_since


def last_step(path):
    return inspect_steps(path)[0]


def judge(run, step):
    """Open steps beat a stale idle summary; waiting beats busy."""
    if step is not None:
        step_type, step_status = step
        waiting = step_status == WAITING or (step_type == ASK_QUESTION and step_status not in FINISHED_STEP)
        if waiting:
            return "waiting"
        if step_status in OPEN_STEP:
            return "busy"
    if run in BUSY_RUN:
        return "busy"
    if run in IDLE_RUN:
        return "idle"
    if step is not None and step[1] in FINISHED_STEP:
        return "idle"
    return None


def activity_for(conversation_id, conversation_path, summary_path=None, *, step_cache=None, summary_cache=None):
    summary_path = Path(summary_path) if summary_path is not None else summary_file()
    run, since, since_ns, summary_steps = read_summary_detail(
        summary_path, conversation_id, summary_cache=summary_cache
    )
    summary_mtime_ns = db_mtime_ns(db_signature(summary_path))
    conv_sig = db_signature(conversation_path)
    conv_mtime_ns = db_mtime_ns(conv_sig)
    step = None
    conv_steps = None
    turn_since = None
    if conv_sig is not None:
        cache_key = (conversation_id, str(conversation_path))
        cached = step_cache.get(cache_key) if step_cache is not None else None
        if cached is not None and cached[0] == conv_sig:
            step, conv_steps = cached[1], cached[2]
            turn_since = cached[3] if len(cached) > 3 else None
        else:
            try:
                inspected = inspect_steps(conversation_path)
                step, conv_steps = inspected[0], inspected[1]
                turn_since = inspected[2] if len(inspected) > 2 else None
            except (OSError, sqlite3.Error):
                step, conv_steps, turn_since = None, None, None
            else:
                if step_cache is not None:
                    if len(step_cache) > 32:
                        step_cache.pop(next(iter(step_cache)))
                    step_cache[cache_key] = (conv_sig, step, conv_steps, turn_since)
    stale_summary = False
    if run in IDLE_RUN and conv_mtime_ns is not None:
        if summary_mtime_ns is None or conv_mtime_ns > summary_mtime_ns:
            stale_summary = True
        elif since_ns is None or conv_mtime_ns > since_ns:
            stale_summary = True
        elif summary_steps is not None and conv_steps is not None and conv_steps != summary_steps:
            stale_summary = True
    effective_step = step if (run not in IDLE_RUN or stale_summary) else None
    status = judge(run, effective_step)
    if status is None:
        return None
    found = {"status": status}
    effective_since = turn_since if status in ("busy", "waiting") and isinstance(turn_since, int) else since
    if isinstance(effective_since, int):
        found["since"] = effective_since
    return found


def file_signature(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None, None, None, b""
    head = b""
    if stat.st_size >= 40:
        try:
            with open(path, "rb") as handle:
                head = handle.read(56)[16:56]
        except OSError:
            head = b""
    return stat.st_mtime_ns, stat.st_size, stat.st_ino, head


def db_signature(path):
    """Return (db_sig, wal_sig) or None if the main file is absent."""
    base = file_signature(path)
    if base[0] is None:
        return None
    wal = file_signature(str(path) + "-wal")
    return base, wal


def db_mtime_ns(signature):
    if signature is None:
        return None
    mtimes = [part[0] for part in signature if part and part[0] is not None]
    return max(mtimes) if mtimes else None
