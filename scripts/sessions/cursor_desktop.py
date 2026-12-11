"""Read Cursor's desktop headers and saved conversation history on private copies."""
import hashlib
import json
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import fleet_session_sources as sources
from uuid import UUID
from sessions.desktop_snapshot import bundle_availability, copy_file, database_copy, stamp
from sessions.transcript import Reader, complete_end, decode, obj, reverse_lines

_CACHE_LOCK = threading.Lock()
_SINGLE_CATALOG_CACHE = {}
_ACTIVITY_CACHE = {}
_MAX_CACHE = 128

NAME = "Cursor"
BACKEND = "cursor-desktop"
READ_ONLY = True
READ_ONLY_REASON = "Cursor 桌面版只能看，不能从 Starfix 开对话或发话（会抢前台）"
READ_ERRORS = (OSError, sqlite3.Error)


def valid_id(value):
    if not isinstance(value, str):
        return False
    raw = value.removeprefix("bc-")
    try:
        return str(UUID(raw)) == raw
    except ValueError:
        return False


def state_file():
    return Path.home() / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"


def availability():
    return bundle_availability("com.todesktop.230313mzl4w4u92")



def start(*args, **kwargs):
    raise ValueError(READ_ONLY_REASON)


def send(*args, **kwargs):
    raise ValueError(READ_ONLY_REASON)


def header_row(sid, header, updated, remote=False):
    agent = obj(header.get("agentLocation"))
    kind = agent.get("type")
    uri = obj(obj(header.get("workspaceIdentifier")).get("uri"))
    environment = obj(obj(agent.get("environment")).get("uri"))
    cwd = agent.get("worktreePath") or environment.get("fsPath") or uri.get("fsPath")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        cwd = None
    if not remote and (kind in ("cloud", "background") or (not kind and header.get("unifiedMode") == "background")):
        location = "cloud"
    elif not remote and kind in ("local", "worktree") and cwd and (environment or uri).get("scheme", "file") == "file":
        location = "local"
    else:
        location = "unknown"
    workspace = obj(header.get("workspace"))
    paths = workspace.get("paths")
    if not cwd and isinstance(paths, list) and paths and isinstance(paths[0], str):
        cwd = paths[0]
    title = header.get("name") or header.get("title") or "Cursor 对话"
    return dict(source=BACKEND, vendor="cursor", entry_type="desktop", location=BACKEND,
                location_name="Cursor 桌面版", name=title, title=title, session=sid, cwd=cwd,
                execution_location=location, modified=updated / 1000 if updated else None)


def _state_sig():
    path = state_file().resolve()
    st = stamp(path)
    if st is None:
        return None
    return (str(path), st, stamp(Path(str(path) + "-wal")))


def _transcript_sig(path):
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def catalog(cutoff=0, *, sid=None, known_ids=None):
    if sid is not None and not valid_id(sid):
        return []
    sig = _state_sig() if (sid is not None and known_ids is None) else None
    if sig is not None:
        with _CACHE_LOCK:
            cached = _SINGLE_CATALOG_CACHE.get((sig, cutoff, sid))
        if cached is not None:
            return [dict(item) for item in cached]
    result = {}
    try:
        with database_copy(state_file()) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table, key, timestamp in (("composerHeaders", "composerId", "lastUpdatedAt"),
                                         ("remoteAgentHeaders", "sessionId", "updatedAtMs")):
                if table not in tables:
                    continue
                if known_ids is not None:
                    known_ids.update(r[0] for r in conn.execute(f"SELECT {key} FROM {table}"))
                sql = f"SELECT {key},value,{timestamp} FROM {table} WHERE coalesce({timestamp},0)>=?"
                params = [cutoff * 1000]
                if sid is not None:
                    sql += f" AND {key}=?"
                    params.append(sid)
                if table == "composerHeaders":
                    sql += " AND NOT coalesce(isArchived,0) AND NOT coalesce(isSubagent,0)"
                for key_id, raw, updated in conn.execute(sql, params):
                    header = obj(decode(raw))
                    if not valid_id(key_id) or not header or header.get("isDraft"):
                        continue
                    result[key_id] = header_row(key_id, header, updated, remote=table == "remoteAgentHeaders")
            # Cursor keeps a cloud-only metadata key even when the VM history isn't cached.
            if "cursorDiskKV" in tables:
                suffix = ":cloudAgent:metadata"
                if sid is None:
                    keys = conn.execute("SELECT key FROM cursorDiskKV WHERE key GLOB ?", ("bc-*" + suffix,))
                else:
                    keys = conn.execute("SELECT key FROM cursorDiskKV WHERE key=?", (sid + suffix,))
                for (key,) in keys:
                    cloud_id = key[:-len(suffix)]
                    if cloud_id.startswith("bc-") and valid_id(cloud_id) and cloud_id not in result:
                        result[cloud_id] = header_row(cloud_id, {"name": "Cursor 云端对话 " + cloud_id[3:11],
                                                               "agentLocation": {"type": "cloud"}}, None)
    except FileNotFoundError:
        pass
    ordered = sorted(result.values(), key=lambda item: -(item["modified"] or 0))
    if sig is not None:
        with _CACHE_LOCK:
            if len(_SINGLE_CATALOG_CACHE) >= _MAX_CACHE:
                _SINGLE_CATALOG_CACHE.clear()
            _SINGLE_CATALOG_CACHE[(sig, cutoff, sid)] = [dict(item) for item in ordered]
    return ordered


def transcript_path(row):
    root = sources.cursor_root().resolve()
    sid = row["session"]
    candidates = [p for p in root.glob(f"*/agent-transcripts/{sid}/{sid}.jsonl")
                  if p.is_file() and p.resolve() == p]
    if len(candidates) == 1:
        return candidates[0]
    slug = sources.cursor_slug(row["cwd"]) if row.get("cwd") else None
    return next((p for p in candidates if p.relative_to(root).parts[0] == slug), None)


@contextmanager
def transcript_copy(path):
    with tempfile.TemporaryDirectory(prefix="fleet-transcript-") as directory:
        dest = Path(directory) / "conversation"
        for _ in range(3):
            stat = path.stat()
            copy_file(path, dest)
            after = path.stat()
            if (stat.st_ino, stat.st_size, stat.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns):
                with dest.open("rb") as handle:
                    yield handle, stat
                return
            dest.unlink()
        raise OSError("Cursor 对话正在更新，请重试")


def cached_page(sid, after, before, limit):
    # Older desktop conversations may only have saved bubbles. Never use composer draft text.
    with tempfile.TemporaryFile() as data, database_copy(state_file()) as conn:
        def value(key):
            row = conn.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()
            return decode(row[0]) if row else None
        headers = value("composerConvHeaders:" + sid)
        if not isinstance(headers, list):
            row = conn.execute("SELECT json_extract(value,'$.fullConversationHeadersOnly') FROM cursorDiskKV WHERE key=?",
                               ("composerData:" + sid,)).fetchone()
            headers = decode(row[0]) if row else []
        for header in headers or []:
            bubble = obj(value(f"bubbleId:{sid}:{obj(header).get('bubbleId')}"))
            role = {1: "user", 2: "assistant"}.get(bubble.get("type"))
            if role and isinstance(bubble.get("text"), str):
                data.write(json.dumps(dict(role=role, message=dict(content=bubble["text"]))).encode() + b"\n")
        data.flush()
        reader = Reader(data, "cursor", sid)
        reader.stream = hashlib.sha256((BACKEND + sid).encode()).hexdigest()[:24]
        reader.created = None
        return reader.page(after, before, limit)


def read(root, sid, after, before, limit):
    if not 1 <= limit <= 200 or (after is not None and before is not None):
        raise ValueError("分页参数无效")
    rows = catalog(sid=sid) if valid_id(sid) else []
    if not rows:
        raise FileNotFoundError("没有找到 Cursor 桌面版会话")
    path = transcript_path(rows[0])
    if path is None:
        page = cached_page(sid, after, before, limit)
        if not page["messages"]:
            page["reason"] = "这段对话暂无保存在本机的消息"
        return page
    with transcript_copy(path) as (handle, stat):
        return Reader(handle, "cursor", path, source_stat=stat).page(after, before, limit)


def activity(sid):
    try:
        rows = catalog(sid=sid) if valid_id(sid) else []
        if not rows or rows[0]["execution_location"] != "local":
            return None
        path = transcript_path(rows[0])
        cache_key = (_state_sig(), _transcript_sig(path), sid)
        with _CACHE_LOCK:
            if cache_key in _ACTIVITY_CACHE:
                hit = _ACTIVITY_CACHE[cache_key]
                return dict(hit) if isinstance(hit, dict) else None
        judged = None
        if path:
            with transcript_copy(path) as (handle, stat):
                for _, line in reverse_lines(handle, complete_end(handle, stat.st_size)):
                    event = obj(decode(line))
                    if event.get("type") == "turn_ended":
                        judged = {"status": "idle"}
                        break
                    if event.get("type") == "turn_started" or event.get("role") in ("user", "assistant"):
                        judged = {"status": "busy"}
                        break
        if judged is None:
            with database_copy(state_file()) as conn:
                item = conn.execute("SELECT json_extract(value,'$.status') FROM cursorDiskKV WHERE key=?",
                                    ("composerData:" + sid,)).fetchone()
            state = {"completed": "idle", "aborted": "idle", "generating": "busy"}.get(item[0]) if item else None
            judged = {"status": state} if state else None
        with _CACHE_LOCK:
            if len(_ACTIVITY_CACHE) >= _MAX_CACHE:
                _ACTIVITY_CACHE.clear()
            _ACTIVITY_CACHE[cache_key] = dict(judged) if judged is not None else None
        return judged
    except READ_ERRORS:
        return None
