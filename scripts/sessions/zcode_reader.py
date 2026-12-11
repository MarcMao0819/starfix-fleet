"""Read a Z Code session database from the published table layout.

The database is ~/.zcode/cli/db/db.sqlite. A reply still being written has no
completed time. The command was not on PATH here; a local database in this
layout was read. Model ids are stored as modelID.
"""

import json
import os
import sqlite3
import threading
from pathlib import Path

from sessions.desktop_snapshot import database_copy, stamp

FINISHED = {"completed", "error", "cancelled", "canceled"}
QUESTION = {"question", "ask"}

_CACHE_LOCK = threading.Lock()
_CACHE = {}
_MAX_CACHE = 128


def database_path():
    override = os.environ.get("ZCODE_SESSION_DB_PATH") or os.environ.get("ZCODE_SESSION_DB")
    if override:
        return Path(override)
    return Path.home() / ".zcode" / "cli" / "db" / "db.sqlite"


def decode(value):
    if isinstance(value, dict):
        return value
    try:
        found = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def connect(path):
    return database_copy(Path(path).resolve())


def _db_sig(path):
    resolved = Path(path).resolve()
    db_st = stamp(resolved)
    if db_st is None:
        return None
    wal_st = stamp(Path(str(resolved) + "-wal"))
    return (str(resolved), db_st, wal_st)


def _cache_get(key):
    with _CACHE_LOCK:
        return _CACHE.get(key)


def _cache_set(key, value):
    with _CACHE_LOCK:
        if len(_CACHE) >= _MAX_CACHE:
            _CACHE.clear()
        _CACHE[key] = value


def _clone_messages(items):
    copied = []
    for item in items:
        row = dict(item)
        if isinstance(row.get("tool"), dict):
            row["tool"] = dict(row["tool"])
        copied.append(row)
    return copied


def messages_of(path, session):
    sig = _db_sig(path)
    if sig is not None:
        cached = _cache_get(("messages", sig, session))
        if cached is not None:
            return _clone_messages(cached)
    found = []
    with connect(path) as connection:
        rows = list(connection.execute(
            "SELECT id, data FROM message WHERE session_id = ? ORDER BY sequence, id", (session,)))
        parts_by_message = {}
        if rows:
            part_rows = connection.execute(
                "SELECT p.message_id, p.data FROM part p "
                "JOIN message m ON m.id = p.message_id "
                "WHERE m.session_id = ? ORDER BY p.sequence, p.id",
                (session,),
            )
            for msg_id, raw_part in part_rows:
                parts_by_message.setdefault(msg_id, []).append(raw_part)
        for index, (message_id, raw) in enumerate(rows):
            message = decode(raw)
            clock = message.get("time") if isinstance(message.get("time"), dict) else {}
            role = message.get("role")
            if role not in ("user", "assistant"):
                continue
            semantics = message.get("semantics") if isinstance(message.get("semantics"), dict) else {}
            if semantics.get("transcriptVisibility") == "hidden":
                continue
            if role == "user" and semantics.get("origin") not in (None, "real_user"):
                continue
            for part_idx, raw_part in enumerate(parts_by_message.get(message_id, ())):
                part = decode(raw_part)
                if part.get("type") == "text" and isinstance(part.get("text"), str) and part["text"].strip():
                    msg = {"step": index, "time": clock.get("created"), "role": role, "type": "text", "text": part["text"].strip()}
                    if role == "user":
                        msg["event_id"] = f"{message_id}:{part_idx}"
                    found.append(msg)
                elif part.get("type") == "reasoning" and role == "assistant" and isinstance(part.get("text"), str) and part["text"].strip():
                    found.append({"step": index, "time": clock.get("created"), "role": "assistant", "type": "thinking", "text": part["text"].strip()})
                elif part.get("type") == "tool" and role == "assistant":
                    name = part.get("tool") if isinstance(part.get("tool"), str) else ""
                    if name:
                        state = part.get("state") if isinstance(part.get("state"), dict) else {}
                        raw_status = state.get("status")
                        if raw_status in ("error", "failed", "cancelled", "canceled"):
                            status = "failed"
                        elif raw_status in ("completed", "ok", "success"):
                            status = "ok"
                        else:
                            status = "pending"
                        preview_src = state.get("error") if status == "failed" else (state.get("output") or state.get("title") or "")
                        preview = preview_src.strip()[:360] if isinstance(preview_src, str) and preview_src.strip() else ""
                        title = state.get("title") if isinstance(state.get("title"), str) and state.get("title").strip() else ""
                        summary = f"{name} {title}".strip() if title else name
                        found.append({"step": index, "time": clock.get("created"), "role": "tool", "type": "tool_call", "text": summary,
                                      "tool": {"name": name, "summary": summary, "call_id": part.get("callID"),
                                               "status": status, "preview": preview}})
    if sig is not None:
        _cache_set(("messages", sig, session), _clone_messages(found))
    return found


def activity_for(session, path=None):
    path = Path(path) if path is not None else database_path()
    sig = _db_sig(path)
    if sig is None:
        return None
    cached = _cache_get(("activity", sig, session))
    if cached is not None:
        return dict(cached) if isinstance(cached, dict) else None
    try:
        with connect(path) as connection:
            rows = list(connection.execute(
                "SELECT data FROM message WHERE session_id = ? ORDER BY sequence DESC, id DESC LIMIT 8",
                (session,)))
            if not rows:
                _cache_set(("activity", sig, session), False)
                return None
            result = {"status": "idle"}
            for raw, in rows:
                message = decode(raw)
                if message.get("role") != "assistant":
                    continue
                when = message.get("time") if isinstance(message.get("time"), dict) else {}
                if when.get("completed") in (None, ""):
                    waiting = _waiting(connection, session)
                    result = {"status": "waiting" if waiting else "busy"}
                else:
                    result = {"status": "idle"}
                break
            _cache_set(("activity", sig, session), dict(result))
            return result
    except (OSError, sqlite3.Error):
        return None


def _waiting(connection, session):
    rows = connection.execute(
        "SELECT data FROM part WHERE session_id = ? ORDER BY sequence DESC, id DESC LIMIT 20", (session,))
    for raw, in rows:
        part = decode(raw)
        if part.get("type") != "tool":
            continue
        name = part.get("tool") if isinstance(part.get("tool"), str) else ""
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        if name.casefold() in QUESTION and state.get("status") not in FINISHED:
            return True
        return False
    return False


def settings_of(path, session):
    values = {"model": None, "effort": None}
    sig = _db_sig(path)
    if sig is None:
        return values
    cached = _cache_get(("settings", sig, session))
    if cached is not None:
        return dict(cached)
    try:
        with connect(path) as connection:
            row = connection.execute(
                "SELECT data FROM message WHERE session_id = ? AND json_extract(data, '$.role') = 'assistant' "
                "ORDER BY sequence DESC, id DESC LIMIT 1", (session,)).fetchone()
    except (OSError, sqlite3.Error):
        return values
    if row is not None:
        message = decode(row[0])
        model = message.get("modelId") or message.get("modelID")
        if isinstance(model, str) and model.strip():
            values["model"] = model.strip()
    _cache_set(("settings", sig, session), dict(values))
    return values


def has_session(path, session):
    sig = _db_sig(path)
    if sig is None:
        return False
    cached = _cache_get(("has_session", sig, session))
    if cached is not None:
        return bool(cached)
    try:
        with connect(path) as connection:
            row = connection.execute("SELECT 1 FROM session WHERE id = ? LIMIT 1", (session,)).fetchone()
    except (OSError, sqlite3.Error):
        return False
    exists = row is not None
    _cache_set(("has_session", sig, session), exists)
    return exists
