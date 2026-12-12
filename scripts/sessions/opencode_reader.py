"""Read OpenCode's database via a private APFS copy-on-write snapshot.

OpenCode keeps a SQLite WAL database and writes to it while a turn is running.
Cloning the database and its -wal sidecar via desktop_snapshot.database_copy
avoids locking the live database and keeps uncheckpointed WAL pages visible
regardless of database size.
"""

import calendar
import hashlib
import json
import os
import re
import sqlite3
import stat as stat_mod
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import fleet_session_sources as sources
from sessions.desktop_snapshot import database_copy
QUESTION = "question"
FINISHED = {"completed", "error", "cancelled", "canceled"}
SKIPPED = {"system", "synthetic", "compaction", "idle", "shell", "model-switched"}
EFFORTS = {"minimal", "none", "low", "medium", "high", "xhigh", "max"}
PREVIEW_LINES = 8
PREVIEW_CHARS = 1200
LSTART = "%a %b %d %H:%M:%S %Y"

INJECTED = (
    "system-reminder", "environment_context", "user_instructions",
    "local-command-caveat", "local-command-stdout", "local-command-stderr",
    "command-name", "command-message", "command-args", "subagent_notification",
    "task-notification", "collaboration_message", "hook_output",
)
_TAGS = "|".join(INJECTED)
_BLOCK = re.compile(rf"<({_TAGS})(?:\s[^>]*)?>.*?(?:</\1>|\Z)", re.S | re.I)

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
    "bash": "shell", "shell": "shell", "exec": "shell", "exec_command": "shell",
    "read": "reading", "read_file": "reading", "list": "reading", "ls": "reading",
    "edit": "editing", "write": "editing", "patch": "editing", "multiedit": "editing", "apply_patch": "editing",
    "grep": "searching", "glob": "searching", "codesearch": "searching",
    "webfetch": "web", "websearch": "web",
    "task": "delegating", "agent": "delegating",
    "question": "waiting",
    "todowrite": "planning", "todoread": "planning",
}


def database_path(profile=None):
    if profile is not None:
        from lib.opencode_profiles import database
        return database(profile)
    return sources.opencode_database()


def _file_sig(file_path, read_edges=False):
    try:
        st = os.stat(file_path)
    except OSError:
        return None
    if not stat_mod.S_ISREG(st.st_mode):
        return None
    edges = b""
    if read_edges and st.st_size > 0:
        try:
            with open(file_path, "rb") as handle:
                head = handle.read(min(64, st.st_size))
                if st.st_size > 64:
                    handle.seek(max(0, st.st_size - 32))
                    tail = handle.read(32)
                else:
                    tail = b""
                edges = (head[24:40] if len(head) >= 40 else head) + tail
        except OSError:
            pass
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, edges)


def _db_sig(path):
    try:
        p_str = os.path.realpath(os.fspath(path))
    except (TypeError, OSError):
        return None
    main = _file_sig(p_str, read_edges=True)
    if main is None:
        return None
    wal = _file_sig(p_str + "-wal", read_edges=True)
    journal = _file_sig(p_str + "-journal", read_edges=False)
    return (p_str, main, wal, journal)


@contextmanager
def connect(path):
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with database_copy(path) as connection:
        yield connection


def decode(value):
    if isinstance(value, dict):
        return value
    try:
        found = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def visible(value):
    if not isinstance(value, str):
        return ""
    if not _BLOCK.search(value):
        return value if value.strip() else ""
    cleaned = _BLOCK.sub("", value)
    return cleaned if cleaned.strip() else ""


def clip_preview(value):
    text = visible(value)
    if not text:
        return ""
    lines = text.splitlines()
    preview = "\n".join(lines[:PREVIEW_LINES])
    if len(lines) > PREVIEW_LINES:
        preview += "\n…"
    if len(preview) > PREVIEW_CHARS:
        preview = preview[:PREVIEW_CHARS] + "…"
    return preview


def seconds_of(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    if number <= 0:
        return None
    if number > 100_000_000_000:
        number //= 1000
    return number


def millis_of(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    if number <= 0:
        return None
    return number if number > 100_000_000_000 else number * 1000


def iso(value):
    seconds = seconds_of(value)
    if seconds is None:
        return None
    try:
        when = value / 1000 if value > 100_000_000_000 else value
        return datetime.fromtimestamp(when, timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def tool_name_of(item):
    for key in ("name", "tool"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def action_for_tool(name):
    if not isinstance(name, str) or not name.strip():
        return "tool"
    verb = name.strip().rsplit("__", 1)[-1].rsplit(".", 1)[-1].lower()
    return TOOL_ACTIONS.get(verb, "tool")


def tool_summary(name, payload, title=None):
    data = payload if isinstance(payload, dict) else decode(payload)
    detail = ""
    if isinstance(data, dict):
        detail = (data.get("path") or data.get("filePath") or data.get("file_path")
                  or data.get("command") or data.get("cmd") or data.get("pattern")
                  or data.get("url") or "")
    if (not isinstance(detail, str) or not detail.strip()) and isinstance(title, str):
        detail = title
    if not isinstance(detail, str):
        detail = ""
    detail = " ".join(visible(detail).split())
    verb = name.rsplit("__", 1)[-1].lower()
    label = {
        "bash": "跑命令", "shell": "跑命令",
        "read": "读文件", "read_file": "读文件",
        "edit": "改文件", "write": "改文件", "patch": "改文件", "multiedit": "改文件", "apply_patch": "改文件",
        "grep": "搜代码", "glob": "搜代码",
        "webfetch": "查网页", "websearch": "查网页",
        "question": "提问",
    }.get(verb, name)
    if len(detail) > 100:
        detail = detail[:100] + "…"
    return label + (" " + detail if detail else "")


def _error_text(data):
    err = decode(data.get("error"))
    if not err:
        return ""
    msg = err.get("message") or decode(err.get("data")).get("message")
    return visible(msg).strip() if isinstance(msg, str) else ""


def parts_of(kind, data, step=0):
    if kind == "user":
        text = data.get("text")
        if isinstance(text, str):
            body = visible(text).strip()
            if body:
                yield 0, "user", "text", body, None
                return
        content = data.get("content")
        if isinstance(content, list):
            chunks = [
                cleaned for item in content
                if isinstance(item, dict) and item.get("type") in ("text", "input_text")
                and not (item.get("synthetic") or item.get("ignored"))
                and (cleaned := visible(item.get("text")).strip())
            ]
            if chunks:
                yield 0, "user", "text", "\n".join(chunks), None
        return
    if kind != "assistant":
        return
    content = data.get("content")
    if isinstance(content, str):
        body = visible(content).strip()
        if body:
            yield 0, "assistant", "text", body, None
            return
    emitted = False
    if isinstance(content, list):
        for part_idx, item in enumerate(content):
            if not isinstance(item, dict) or item.get("synthetic") or item.get("ignored"):
                continue
            part = item.get("type")
            base_sub = part_idx * 2
            if part in ("reasoning", "thinking"):
                body = visible(item.get("text")).strip()
                if body:
                    emitted = True
                    yield base_sub, "assistant", "thinking", body, None
            elif part in ("text", "output_text"):
                body = visible(item.get("text")).strip()
                if body:
                    emitted = True
                    yield base_sub, "assistant", "text", body, None
            elif part == "tool":
                name = tool_name_of(item)
                if not name:
                    continue
                emitted = True
                state = item.get("state") if isinstance(item.get("state"), dict) else {}
                status = state.get("status")
                raw_call = item.get("callID") or item.get("call_id") or item.get("id")
                call = str(raw_call) if isinstance(raw_call, str) and raw_call else f"oc-{step}-{part_idx}"
                summary = tool_summary(name, state.get("input") if "input" in state else item.get("input"),
                                       state.get("title"))
                call_tool = {"name": name, "summary": summary, "call_id": call,
                             "status": "pending", "preview": ""}
                yield base_sub, "tool", "tool_call", "", call_tool
                if status in FINISHED:
                    raw_out = state.get("error") if status == "error" else state.get("output")
                    preview = clip_preview(raw_out) if isinstance(raw_out, str) else ""
                    done_status = "failed" if status in ("error", "cancelled", "canceled") else "ok"
                    done_tool = {"name": name, "summary": summary, "call_id": call,
                                 "status": done_status, "preview": preview}
                    yield base_sub + 1, "tool", "tool_result", "", done_tool
    if not emitted:
        err = _error_text(data)
        if err:
            yield 0, "assistant", "text", err, None


def message_tables(connection):
    return {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name IN "
        "('session','session_v2','session_message','session_part','message','part')")}


def table_columns(connection, table):
    try:
        return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def modern_messages(connection, tables, session):
    if "session_message" not in tables:
        return False
    if "message" not in tables:
        return True
    if "session_v2" in tables and connection.execute(
            "SELECT 1 FROM session_v2 WHERE id = ? LIMIT 1", (session,)).fetchone() is not None:
        return True
    if "session" in tables and connection.execute(
            "SELECT 1 FROM session WHERE id = ? LIMIT 1", (session,)).fetchone() is not None:
        return False
    return connection.execute(
        "SELECT 1 FROM session_message WHERE session_id = ? LIMIT 1", (session,)).fetchone() is not None


def token_sample(data):
    tokens = decode(data.get("tokens"))
    fresh = tokens.get("input")
    cache = decode(tokens.get("cache"))
    values = [fresh, cache.get("read", 0), cache.get("write", 0)]
    if not all(type(n) is int and n >= 0 for n in values):
        return None
    return sum(values)


def output_token_sample(data):
    tokens = decode(data.get("tokens"))
    out = tokens.get("output")
    reasoning = tokens.get("reasoning", 0)
    if type(out) is int and out >= 0 and type(reasoning) is int and reasoning >= 0:
        return out + reasoning
    return None


@lru_cache(maxsize=128)
def _context_of_cached(sig, session):
    path = sig[0]
    with connect(path) as connection:
        tables = message_tables(connection)
        modern = modern_messages(connection, tables, session)
        if modern:
            columns = table_columns(connection, "session_message")
            order = "seq" if "seq" in columns else "time_created"
            rows = connection.execute(
                "SELECT id, data FROM session_message WHERE session_id=? AND type='assistant' "
                f"ORDER BY {order} DESC, id DESC", (session,))
        elif "message" in tables:
            rows = connection.execute(
                "SELECT id, data FROM message WHERE session_id=? ORDER BY time_created DESC, id DESC", (session,))
        else:
            return None
        for row in rows:
            data = decode(row["data"])
            if (not modern and data.get("role") != "assistant") or data.get("error") or data.get("finish") == "error":
                continue
            used = token_sample(data)
            # Legacy step-finish records carry individual requests. An assistant may span several.
            if not modern and "part" in tables:
                parts = connection.execute(
                    "SELECT data FROM part WHERE session_id=? AND message_id=? ORDER BY time_created DESC, id DESC",
                    (session, row["id"]))
                for part in parts:
                    step = decode(part["data"])
                    if step.get("type") == "step-finish":
                        last = token_sample(step)
                        if last is not None:
                            used = last
                            break
            if used is None:
                continue
            model = data.get("model")
            model_info = model if isinstance(model, dict) else {}
            model_id = data.get("modelID") or model_info.get("id") or model_info.get("modelID") or model
            provider = data.get("providerID") or model_info.get("providerID")
            limit = decode(model_info.get("limit"))
            window = limit.get("context")
            result = {"used": used, "window": window if type(window) is int and window > 0 else None}
            if isinstance(model_id, str) and model_id:
                result["model"] = model_id
            if isinstance(provider, str) and provider:
                result["provider"] = provider
            return result
    return None


def context_of(path, session):
    """Return input for the last valid assistant step in exactly one session."""
    if not session:
        return None
    sig = _db_sig(path)
    if sig is None:
        return None
    try:
        res = _context_of_cached(sig, session)
    except (sqlite3.Error, OSError):
        return None
    return dict(res) if res is not None else None


def _parts_by_message(connection, tables, modern, session):
    by_message = {}
    if modern and "session_part" in tables:
        parts = connection.execute(
            "SELECT message_id,type,data FROM session_part WHERE session_id=? ORDER BY message_id,ordinal", (session,))
        for part in parts:
            by_message.setdefault(part["message_id"], []).append(dict(decode(part["data"]), type=part["type"]))
    elif not modern and "part" in tables:
        cols = table_columns(connection, "part")
        if "session_id" in cols:
            parts = connection.execute(
                "SELECT message_id,data FROM part WHERE session_id=? ORDER BY message_id,time_created,id", (session,))
        else:
            parts = connection.execute(
                "SELECT p.message_id,p.data FROM part p JOIN message m ON m.id=p.message_id "
                "WHERE m.session_id=? ORDER BY p.message_id,p.time_created,p.id", (session,))
        for part in parts:
            by_message.setdefault(part["message_id"], []).append(decode(part["data"]))
    return by_message


def conversation_rows(connection, session, *, tables=None, modern=None, include_id=False):
    """Yield (kind, created, data) for one session, merging separately stored parts."""
    if tables is None:
        tables = message_tables(connection)
    if modern is None:
        modern = modern_messages(connection, tables, session)
    by_message = _parts_by_message(connection, tables, modern, session)
    if modern and "session_message" in tables:
        rows = connection.execute(
            "SELECT id,type,time_created,data FROM session_message WHERE session_id=? ORDER BY time_created,id",
            (session,))
    elif "message" in tables:
        rows = connection.execute(
            "SELECT id,time_created,data FROM message WHERE session_id=? ORDER BY time_created,id", (session,))
    else:
        return
    for row in rows:
        data = dict(decode(row["data"]))
        kind = row["type"] if modern else data.get("role")
        parts = by_message.get(row["id"])
        if parts and not data.get("content"):
            if kind == "user" and not data.get("text"):
                chunks = [
                    cleaned for p in parts
                    if isinstance(p, dict) and p.get("type") in ("text", "input_text")
                    and not (p.get("synthetic") or p.get("ignored"))
                    and (cleaned := visible(p.get("text")).strip())
                ]
                data["text"] = "\n".join(chunks)
            else:
                data["content"] = parts
        created = row["time_created"]
        if not created:
            created = decode(data.get("time")).get("created")
        if include_id:
            yield row["id"], kind, created, data
        else:
            yield kind, created, data


def _skipped_message(kind, data):
    if kind in SKIPPED or kind not in ("user", "assistant"):
        return True
    if data.get("summary") is True or data.get("isMeta") is True or data.get("synthetic") is True:
        return True
    if data.get("mode") == "compaction" or data.get("agent") == "compaction":
        return True
    return False


def _has_open_tool(data):
    content = data.get("content")
    if not isinstance(content, list):
        return False
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool" or not tool_name_of(item):
            continue
        state = item.get("state") if isinstance(item.get("state"), dict) else {}
        if state.get("status") not in FINISHED:
            return True
    return False


def _legacy_assistant_open(data):
    if data.get("error") or data.get("finish") in ("stop", "error", "canceled", "cancelled", "length"):
        return False
    clock = decode(data.get("time"))
    return clock.get("completed") in (None, "")


def _session_v2_state(connection, tables, session):
    if "session_v2" not in tables:
        return None
    cols = table_columns(connection, "session_v2")
    needed = {"id", "time_busy", "time_idle", "idle_outcome"}
    if not needed.issubset(cols):
        return None
    return connection.execute(
        "SELECT time_busy, time_idle, idle_outcome FROM session_v2 WHERE id = ?", (session,)).fetchone()


@lru_cache(maxsize=128)
def _inspect_session_cached(sig, session):
    path = sig[0]
    with connect(path) as connection:
        tables = message_tables(connection)
        modern = modern_messages(connection, tables, session)
        v2_row = _session_v2_state(connection, tables, session) if modern else None
        v2_busy = False
        busy_at = idle_at = None
        if v2_row is not None:
            busy_at, idle_at = seconds_of(v2_row["time_busy"]), seconds_of(v2_row["time_idle"])
            v2_busy = busy_at is not None and (idle_at is None or busy_at > idle_at)

        raw_rows = list(conversation_rows(connection, session, tables=tables, modern=modern))
        found = []
        open_steps = set()
        pending_calls = set()
        turn_start_sec = None
        turn_tokens = 0
        has_turn_tokens = False
        open_action = None
        waiting_question = False
        last_valid_idx = None
        last_valid_kind = None
        for index, (kind, created, data) in enumerate(raw_rows):
            if _skipped_message(kind, data):
                continue
            last_valid_idx = index
            last_valid_kind = kind
            sec = seconds_of(created)
            when = iso(created)
            if kind == "user":
                turn_start_sec = sec
                turn_tokens = 0
                has_turn_tokens = False
                open_action = None
            elif kind == "assistant":
                out_tok = output_token_sample(data)
                if out_tok is not None:
                    turn_tokens += out_tok
                    has_turn_tokens = True

            step_open = False
            if kind == "assistant":
                if _has_open_tool(data):
                    step_open = True
                elif not modern and _legacy_assistant_open(data):
                    step_open = True
            emitted_subs = set()
            call_subs = []
            last_part_action = None
            for sub, role, message_type, text, tool in parts_of(kind, data, step=index):
                item = {"step": index, "sub": sub, "time": when, "role": role,
                        "type": message_type, "text": text}
                if tool:
                    item["tool"] = tool
                found.append(item)
                emitted_subs.add(sub)
                if message_type == "tool_call" and tool:
                    call_subs.append((sub, tool["name"]))
                elif message_type == "text" and role == "assistant":
                    last_part_action = "replying"
                elif message_type == "thinking":
                    last_part_action = last_part_action or "thinking"
            for call_sub, tname in call_subs:
                if (call_sub + 1) not in emitted_subs:
                    pending_calls.add((index, call_sub + 1))
                    step_open = True
                    if tname == QUESTION:
                        waiting_question = True
                    open_action = action_for_tool(tname)
            if step_open:
                open_steps.add(index)
                if open_action is None:
                    open_action = last_part_action or "thinking"

        if modern and v2_busy and last_valid_idx is not None:
            open_steps.add(last_valid_idx)
        working = False
        since = None
        if waiting_question:
            working = True
            open_action = "waiting"
            since = busy_at or turn_start_sec or idle_at
        elif modern and v2_row is not None:
            if v2_busy:
                working = True
                since = busy_at or turn_start_sec
            elif open_steps:
                working = True
                since = busy_at or turn_start_sec
        elif not modern and raw_rows:
            if open_steps or last_valid_kind == "user":
                working = True
                since = turn_start_sec

        if working:
            action = open_action or "thinking"
            activity = {
                "working": True,
                "since": since,
                "tokens": turn_tokens if has_turn_tokens and turn_tokens > 0 else None,
                "action": action,
                "verb": ACTION_VERBS.get(action, "思考中…"),
            }
        elif v2_row is not None or (not modern and raw_rows):
            activity = {"working": False, "since": None, "tokens": None}
        else:
            activity = None
    return {
        "messages": tuple(found),
        "open_steps": frozenset(open_steps),
        "pending_calls": frozenset(pending_calls),
        "activity": activity,
    }


def _inspect_session(path, session):
    if not session:
        return {"messages": [], "open_steps": set(), "pending_calls": set(), "activity": None}
    sig = _db_sig(path)
    if sig is None:
        raise FileNotFoundError(path)
    cached = _inspect_session_cached(sig, session)
    return {
        "messages": [
            dict(item, tool=dict(item["tool"])) if "tool" in item else dict(item)
            for item in cached["messages"]
        ],
        "open_steps": set(cached["open_steps"]),
        "pending_calls": set(cached["pending_calls"]),
        "activity": dict(cached["activity"]) if cached["activity"] is not None else None,
    }


def messages_of(path, session):
    return _inspect_session(path, session)["messages"]


def _recent_assistant_tools(connection, tables, modern, session, limit=20):
    by_message = _parts_by_message(connection, tables, modern, session)
    if modern and "session_message" in tables:
        rows = connection.execute(
            "SELECT id, time_created, data FROM session_message "
            "WHERE session_id = ? AND type = 'assistant' ORDER BY time_created DESC, id DESC LIMIT ?",
            (session, limit))
    elif "message" in tables:
        rows = connection.execute(
            "SELECT id, time_created, data FROM message "
            "WHERE session_id = ? ORDER BY time_created DESC, id DESC LIMIT ?",
            (session, limit))
    else:
        return
    for row in rows:
        data = decode(row["data"])
        if not modern and data.get("role") != "assistant":
            continue
        items = data.get("content")
        if not isinstance(items, list) or not items:
            items = by_message.get(row["id"]) or []
        created = row["time_created"] or decode(data.get("time")).get("created")
        yield row["id"], created, items


def question_waiting(connection, session, *, tables=None, modern=None):
    if tables is None:
        tables = message_tables(connection)
    if modern is None:
        modern = modern_messages(connection, tables, session)
    for _, _, items in _recent_assistant_tools(connection, tables, modern, session):
        for item in items:
            if not isinstance(item, dict) or item.get("type") != "tool" or tool_name_of(item) != QUESTION:
                continue
            state = item.get("state") if isinstance(item.get("state"), dict) else {}
            return state.get("status") not in FINISHED
    return False


@lru_cache(maxsize=128)
def _pending_questions_cached(sig, session):
    path = sig[0]
    found = []
    with connect(path) as connection:
        tables = message_tables(connection)
        modern = modern_messages(connection, tables, session)
        for msg_id, created, items in _recent_assistant_tools(connection, tables, modern, session):
            asked_at = iso(created)
            for item in items:
                if not isinstance(item, dict) or item.get("type") != "tool" or tool_name_of(item) != QUESTION:
                    continue
                state = item.get("state") if isinstance(item.get("state"), dict) else {}
                if state.get("status") in FINISHED:
                    continue
                call_id = item.get("callID") or item.get("call_id") or item.get("id") or f"opencode-{msg_id}"
                inp = state.get("input") if isinstance(state.get("input"), dict) else {}
                batch = inp.get("questions") if isinstance(inp.get("questions"), list) else []
                if batch:
                    for idx, q in enumerate(batch):
                        if not isinstance(q, dict):
                            continue
                        title = q.get("question") or q.get("header") or "在终端里等你确认"
                        opts = [
                            opt if isinstance(opt, str) else (opt.get("label") if isinstance(opt, dict) else "")
                            for opt in (q.get("options") if isinstance(q.get("options"), list) else [])
                        ]
                        opts = [o for o in opts if isinstance(o, str) and o]
                        found.append({
                            "call_id": str(call_id),
                            "index": idx,
                            "tool": "opencode_question",
                            "question": str(title).strip(),
                            "options": tuple(opts),
                            "asked_at": asked_at,
                            "terminal_only": True,
                            "grouped": len(batch) > 1,
                            "multi": bool(q.get("multiple")),
                        })
                else:
                    title = inp.get("question") or inp.get("prompt") or "在终端里等你确认"
                    found.append({
                        "call_id": str(call_id),
                        "index": 0,
                        "tool": "opencode_question",
                        "question": str(title).strip(),
                        "options": (),
                        "asked_at": asked_at,
                        "terminal_only": True,
                        "grouped": False,
                        "multi": False,
                    })
            if found:
                break
    return tuple(found)


def pending_questions_of(path, session):
    """Return unfinished OpenCode question tool calls as unified question dicts."""
    if not session:
        return []
    sig = _db_sig(path)
    if sig is None:
        return []
    try:
        items = _pending_questions_cached(sig, session)
    except (OSError, sqlite3.Error):
        return []
    return [dict(q, options=list(q["options"])) for q in items]


@lru_cache(maxsize=128)
def _activity_for_cached(sig, session):
    path = sig[0]
    with connect(path) as connection:
        tables = message_tables(connection)
        modern = modern_messages(connection, tables, session)
        waiting = question_waiting(connection, session, tables=tables, modern=modern)
        row = _session_v2_state(connection, tables, session) if modern else None
        if row is not None:
            busy_at, idle_at = seconds_of(row["time_busy"]), seconds_of(row["time_idle"])
            if waiting:
                status, since = "waiting", busy_at or idle_at
            elif busy_at is not None and (idle_at is None or busy_at > idle_at):
                status, since = "busy", busy_at
            elif idle_at is not None or row["idle_outcome"]:
                status, since = "idle", idle_at or busy_at
            else:
                return None
            found = {"status": status}
            if isinstance(since, int):
                found["since"] = since
            return found
        if "message" not in tables:
            return None
        if "session" in tables and connection.execute(
                "SELECT 1 FROM session WHERE id = ? LIMIT 1", (session,)).fetchone() is None:
            return None
        recent = list(connection.execute(
            "SELECT id, time_created, data FROM message WHERE session_id = ? "
            "ORDER BY time_created DESC, id DESC LIMIT 8", (session,)))
        if not recent:
            return {"status": "waiting"} if waiting else {"status": "idle"}
        by_msg = _parts_by_message(connection, tables, False, session) if not waiting else {}
        newest_data = decode(recent[0]["data"])
        newest_created = seconds_of(recent[0]["time_created"] or decode(newest_data.get("time")).get("created"))
        if waiting:
            found = {"status": "waiting"}
            if isinstance(newest_created, int):
                found["since"] = newest_created
            return found
        if newest_data.get("role") == "user":
            found = {"status": "busy"}
            if isinstance(newest_created, int):
                found["since"] = newest_created
            return found
        for r in recent:
            data = dict(decode(r["data"]))
            if data.get("role") != "assistant" or _skipped_message("assistant", data):
                continue
            if not data.get("content") and r["id"] in by_msg:
                data["content"] = by_msg[r["id"]]
            if _legacy_assistant_open(data) or _has_open_tool(data):
                since = seconds_of(r["time_created"] or decode(data.get("time")).get("created"))
                found = {"status": "busy"}
                if isinstance(since, int):
                    found["since"] = since
                return found
            return {"status": "idle"}
        return {"status": "idle"}


def activity_for(session, path=None):
    if not session:
        return None
    path = Path(path) if path is not None else database_path()
    sig = _db_sig(path)
    if sig is None:
        return None
    try:
        res = _activity_for_cached(sig, session)
    except (OSError, sqlite3.Error):
        return None
    return dict(res) if res is not None else None


def _clean_effort(value):
    if not isinstance(value, str):
        return None
    cleaned = value.strip().casefold().replace("_", "").replace("-", "").replace(" ", "")
    return cleaned if cleaned in EFFORTS else None


def model_fields(raw):
    data = decode(raw)
    nested = decode(data.get("model"))
    model = data.get("id") or data.get("modelID") or nested.get("modelID") or nested.get("id")
    if not isinstance(model, str) and isinstance(data.get("model"), str):
        model = data.get("model")
    effort = data.get("variant") or nested.get("variant") or data.get("reasoningEffort")
    model = model.strip() if isinstance(model, str) and model.strip() else None
    return model, _clean_effort(effort)


@lru_cache(maxsize=128)
def _settings_of_cached(sig, session):
    path = sig[0]
    values = {"model": None, "effort": None}
    with connect(path) as connection:
        tables = message_tables(connection)
        if "session_v2" in tables and "model" in table_columns(connection, "session_v2"):
            row = connection.execute("SELECT model FROM session_v2 WHERE id = ?", (session,)).fetchone()
            if row is not None and row["model"]:
                model, effort = model_fields(row["model"])
                values["model"], values["effort"] = model, effort
                if values["model"] and values["effort"]:
                    return values
        modern = modern_messages(connection, tables, session)
        msg_table = "session_message" if modern and "session_message" in tables else (
            "message" if "message" in tables else None)
        if msg_table:
            rows = connection.execute(
                f"SELECT data FROM {msg_table} WHERE session_id = ? ORDER BY time_created DESC, id DESC LIMIT 12",
                (session,))
            for r in rows:
                model, effort = model_fields(r["data"])
                if not values["model"] and model:
                    values["model"] = model
                if not values["effort"] and effort:
                    values["effort"] = effort
                if values["model"] and values["effort"]:
                    break
    return values


def settings_of(path, session):
    if not session:
        return {"model": None, "effort": None}
    sig = _db_sig(path)
    if sig is None:
        return {"model": None, "effort": None}
    try:
        return dict(_settings_of_cached(sig, session))
    except (OSError, sqlite3.Error):
        return {"model": None, "effort": None}


@lru_cache(maxsize=256)
def _has_session_cached(sig, session):
    path = sig[0]
    with connect(path) as connection:
        tables = message_tables(connection)
        for table in ("session_v2", "session"):
            if table in tables:
                if connection.execute(f"SELECT 1 FROM {table} WHERE id = ? LIMIT 1", (session,)).fetchone() is not None:
                    return True
        if "session_v2" not in tables and "session" not in tables:
            for table in ("session_message", "message"):
                if table in tables:
                    if connection.execute(f"SELECT 1 FROM {table} WHERE session_id = ? LIMIT 1",
                                          (session,)).fetchone() is not None:
                        return True
    return False


def has_session(path, session):
    if not isinstance(session, str) or not session:
        return False
    sig = _db_sig(path)
    if sig is None:
        return False
    try:
        return _has_session_cached(sig, session)
    except (OSError, sqlite3.Error):
        return False


def _directory_candidates(directory):
    if not isinstance(directory, str) or not directory:
        return []
    candidates = [directory]
    stripped = directory.rstrip("/") or "/"
    if stripped not in candidates:
        candidates.append(stripped)
    try:
        resolved = str(Path(directory).resolve())
        if resolved not in candidates:
            candidates.append(resolved)
    except OSError:
        pass
    return candidates


def _session_rows_in(connection, tables, directory):
    dirs = _directory_candidates(directory)
    if not dirs:
        return []
    placeholders = ",".join("?" for _ in dirs)
    ranked = []
    seen = set()
    for table in ("session_v2", "session"):
        if table not in tables:
            continue
        cols = table_columns(connection, table)
        if not {"id", "directory"}.issubset(cols):
            continue
        order = "time_updated DESC, id DESC" if "time_updated" in cols else "id DESC"
        parent_clause = " AND (parent_id IS NULL OR parent_id = '')" if "parent_id" in cols else ""
        created_expr = "time_created" if "time_created" in cols else ("time_updated" if "time_updated" in cols else "0")
        updated_expr = "time_updated" if "time_updated" in cols else created_expr
        query = (f"SELECT id, {updated_expr} AS updated, {created_expr} AS created FROM {table} "
                 f"WHERE directory IN ({placeholders}){parent_clause} ORDER BY {order}")
        for row in connection.execute(query, dirs):
            sid = row["id"]
            if not isinstance(sid, str) or not sid or sid in seen:
                continue
            seen.add(sid)
            updated = millis_of(row["updated"]) or 0
            created = millis_of(row["created"]) or updated
            ranked.append((updated, created, sid))
    ranked.sort(key=lambda item: (item[0], item[2]), reverse=True)
    return ranked


@lru_cache(maxsize=128)
def _ranked_sessions_cached(sig, directory):
    path = sig[0]
    with connect(path) as connection:
        tables = message_tables(connection)
        return tuple(_session_rows_in(connection, tables, directory))


def _ranked_sessions_in(path, directory):
    if not isinstance(directory, str) or not directory:
        return ()
    sig = _db_sig(path)
    if sig is None:
        return ()
    try:
        return _ranked_sessions_cached(sig, directory)
    except (OSError, sqlite3.Error):
        return ()


def sessions_in(path, directory):
    """Ids of top-level sessions stored for this working directory, newest first."""
    return [sid for _, _, sid in _ranked_sessions_in(path, directory)]


def newer_session_in(path, directory, current_sid, proc_started=None, *, exclude_sids=()):
    """Return a newer root session in directory created after current_sid and proc_started, if unambiguous."""
    if not directory or not current_sid:
        return None
    started_ms = 0
    if isinstance(proc_started, str) and proc_started.strip():
        try:
            started_ms = int(time.mktime(time.strptime(proc_started, LSTART)) * 1000) - 2000
        except (ValueError, OverflowError):
            started_ms = 0
    ranked = _ranked_sessions_in(path, directory)
    if not ranked:
        return None
    excluded = set(exclude_sids or ())
    by_sid = {sid: (updated, created) for updated, created, sid in ranked}
    base_created = by_sid.get(current_sid, (0, 0))[1]
    fresh = [sid for updated, created, sid in ranked
             if sid != current_sid and sid not in excluded and created > max(base_created, started_ms)]
    return fresh[0] if len(fresh) == 1 else None


def active_session_in(path, directory, *, preferred_sid=None, proc_started=None, exclude_sids=()):
    """Resolve the active root session in directory, preferring preferred_sid or its /new successor."""
    if not directory:
        return None
    excluded = set(exclude_sids or ()) - ({preferred_sid} if preferred_sid else set())
    ranked = [item for item in _ranked_sessions_in(path, directory) if item[2] not in excluded]
    if not ranked:
        return None
    by_sid = {sid: (updated, created) for updated, created, sid in ranked}
    if isinstance(preferred_sid, str) and preferred_sid in by_sid:
        started_ms = 0
        if isinstance(proc_started, str) and proc_started.strip():
            try:
                started_ms = int(time.mktime(time.strptime(proc_started, LSTART)) * 1000) - 2000
            except (ValueError, OverflowError):
                started_ms = 0
        base_created = by_sid[preferred_sid][1]
        fresh = [sid for _updated, created, sid in ranked
                 if sid != preferred_sid and created > max(base_created, started_ms)]
        return fresh[0] if len(fresh) == 1 else preferred_sid
    if len(ranked) == 1 or ranked[0][0] > ranked[1][0]:
        return ranked[0][2]
    return None


@lru_cache(maxsize=128)
def _user_inputs_cached(sig, session):
    path = sig[0]
    dev, ino = sig[1][0], sig[1][1]
    events = []
    with connect(path) as connection:
        for row_id, kind, created, data in conversation_rows(connection, session, include_id=True):
            if _skipped_message(kind, data) or kind != "user":
                continue
            ms = millis_of(created)
            when_ns = ms * 1_000_000 if ms is not None else 0
            for sub, _role, msg_type, text, _tool in parts_of("user", data):
                if msg_type == "text" and text:
                    events.append((when_ns, text, {
                        "key": f"opencode:{dev}:{ino}:{session}:{row_id}:{sub}",
                        "dev": dev,
                        "ino": ino,
                    }))
    return tuple(events)


def user_inputs_taken(path, session):
    """User texts recorded in this OpenCode session, oldest first: [(time_ns, text, origin), ...]."""
    if not session:
        return []
    sig = _db_sig(path)
    if sig is None:
        return []
    try:
        return list(_user_inputs_cached(sig, session))
    except (OSError, sqlite3.Error):
        return []


def stream_for(path, stat, session=None):
    prefix = f"opencode:{session}" if session else "opencode"
    identity = f"{prefix}:{path}:{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime', '')}"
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


def split_after(value):
    """Separate the forward position from watched streaming/pending sub-item versions."""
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


def _item_version(item):
    tool = item.get("tool")
    if tool:
        payload = f"{item['type']}:{tool.get('status')}:{tool.get('preview') or ''}"
    else:
        payload = item.get("text") or ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


_ABSENT_VERSION = "0" * 16


def _cursor_holding_open(stream, step, sub, raw, open_steps):
    if not open_steps or not raw:
        return cursor(stream, step, sub)
    newest_open = max(open_steps)
    last = raw[-1]
    if last["step"] == newest_open and (newest_open < step or (newest_open == step and sub < 0)):
        return cursor(stream, last["step"], last["sub"])
    return cursor(stream, step, sub)


def page(path, session, stream, created, after, before, limit, *, visible_at=None):
    parsed = _inspect_session(path, session)
    raw = parsed["messages"]
    open_steps = parsed["open_steps"]
    pending_calls = parsed["pending_calls"]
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
    next_versions = {}
    if since is not None and not changed:
        rows = []
        if watched:
            by_key = {(item["step"], item["sub"]): item for item in raw}
            for key, previous in sorted(watched.items()):
                if key > since:
                    continue
                item = by_key.get(key)
                if item is None:
                    if key in pending_calls or key[0] in open_steps:
                        next_versions[key] = previous
                    continue
                if _item_version(item) != previous:
                    rows.append(item)
                    next_versions[key] = previous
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
        key = (item["step"], item["sub"])
        message = dict(id=cursor(stream, item["step"], item["sub"]), time=item["time"],
                       role=item["role"], type=item["type"], text=item["text"])
        if not changed and key in watched and watched[key] != _ABSENT_VERSION:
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
    next_after = (_cursor_holding_open(stream, proposed[0], proposed[1], raw, open_steps)
                  if proposed is not None else None)
    if next_after is not None:
        for item in picked:
            key = (item["step"], item["sub"])
            if item["step"] in open_steps and item["role"] == "assistant" and item["type"] in ("text", "thinking"):
                next_versions[key] = _item_version(item)
            else:
                next_versions.pop(key, None)
            if item["type"] == "tool_call":
                result_key = (item["step"], item["sub"] + 1)
                if result_key in pending_calls:
                    next_versions[result_key] = _ABSENT_VERSION
        if len(next_versions) > 24:
            next_versions = dict(list(sorted(next_versions.items()))[-24:])
        next_after += "".join(f"~{step}.{sub}.{version}" for (step, sub), version in sorted(next_versions.items()))
    next_before = cursor(stream, picked[0]["step"], picked[0]["sub"]) if picked and (until is None or more) else None
    result = dict(messages=messages, after=next_after, before=next_before, has_more=more,
                  switched=changed, record_created=created, vendor="opencode")
    if parsed["activity"] is not None:
        result["activity"] = parsed["activity"]
    return result


def read_stat(path, session=None):
    stat = os.stat(path)
    return stat, stream_for(path, stat, session), getattr(stat, "st_birthtime", None)
