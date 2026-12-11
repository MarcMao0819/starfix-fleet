"""Read a DeepSeek Harness session log from the published layout.

The default directory is $DSH_SESSIONS, otherwise $DSH_HOME/sessions, otherwise
~/.dsh/sessions. The shipped files are usually compressed. This reader uses the
plain session.vN.jsonl beside them. Compressed-only logs are left unread until
a real install is checked.

dsh cli, and the dsh-cc, dshline, and codsh launchers, share this directory
when they use the harness store. This was not checked on an installed copy.
"""

import json
import os
import threading
from pathlib import Path

HUMAN = {"user"}

_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE = {}
_MAX_CACHE = 128


def sessions_root():
    override = os.environ.get("DSH_SESSIONS")
    if override:
        return Path(override)
    home = os.environ.get("DSH_HOME")
    return Path(home) / "sessions" if home else Path.home() / ".dsh" / "sessions"


def _version(name):
    if name == "session.jsonl":
        return 0
    if name.startswith("session.v") and name.endswith(".jsonl") and ".jsonl." not in name:
        number = name[len("session.v"):-len(".jsonl")]
        if number.isdigit():
            return int(number)
    return None


def _file_sig(path):
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
    except OSError:
        return None
    return (str(resolved), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def log_file(session, root=None):
    """The newest plain log for one session id, or None when the layout does not match."""
    if not isinstance(session, str) or not session or any(mark in session for mark in "/\\"):
        return None
    base = Path(root) if root is not None else sessions_root()
    if not base.is_dir():
        return None
    folders = []
    direct = base / session
    if direct.is_dir():
        folders.append(direct)
    try:
        children = list(os.scandir(base))
    except OSError:
        children = []
    for child in children:
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        nested = Path(child.path) / session
        if nested.is_dir():
            folders.append(nested)
    if not folders:
        return None
    seen_folders = set()
    unique_folders = []
    for folder in folders:
        try:
            resolved = folder.resolve()
        except OSError:
            resolved = folder
        if resolved not in seen_folders:
            seen_folders.add(resolved)
            unique_folders.append(folder)
    found = []
    for folder in unique_folders:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            version = _version(entry.name)
            if version is None:
                continue
            try:
                if entry.is_file():
                    st = entry.stat()
                    found.append((st.st_mtime_ns, version, Path(entry.path)))
            except OSError:
                continue
    if not found:
        return None
    found.sort()
    return found[-1][2]


def _message(data):
    if isinstance(data.get("message"), dict):
        return data["message"]
    return data


def _text(message):
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            if item["text"].strip():
                parts.append(item["text"].strip())
    return "\n".join(parts)


def _build_snapshot(path):
    rows = []
    with Path(path).open("rb") as handle:
        while True:
            offset = handle.tell()
            raw_line = handle.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("type"), str):
                rows.append((offset, row))

    messages = []
    tool_rows = {}
    open_turn = False
    pending = set()
    unnamed_pending = 0
    for index, (row_offset, row) in enumerate(rows):
        kind = row.get("type")
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if kind == "turn/start":
            open_turn = True
        elif kind == "turn/end":
            open_turn = False
            pending.clear()
            unnamed_pending = 0
        elif kind == "approval/asked":
            ident = data.get("id") or data.get("callId")
            if ident is not None and str(ident).strip():
                pending.add(str(ident).strip())
            else:
                unnamed_pending += 1
        elif kind == "approval/decided":
            ident = data.get("id") or data.get("callId")
            if ident is not None and str(ident).strip():
                pending.discard(str(ident).strip())
            elif unnamed_pending > 0:
                unnamed_pending -= 1

        message = _message(data)
        source = message.get("source") if isinstance(message.get("source"), dict) else {}
        if kind == "user/message":
            if source.get("kind") not in (None, *HUMAN):
                continue
            text = _text(message)
            if text:
                messages.append({"step": index, "time": row.get("time"), "role": "user", "type": "text",
                                 "text": text, "event_id": str(row.get("id") or index), "offset": row_offset})
        elif kind == "assistant/message":
            text = _text(message)
            if text:
                messages.append({"step": index, "time": row.get("time"), "role": "assistant", "type": "text", "text": text})
            content = message.get("content") if isinstance(message.get("content"), list) else []
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype in ("thinking", "reasoning") and isinstance(block.get("text"), str) and block["text"].strip():
                    messages.append({"step": index, "time": row.get("time"), "role": "assistant", "type": "thinking", "text": block["text"].strip()})
                elif btype in ("tool_use", "tool_call"):
                    tname = block.get("name") if isinstance(block.get("name"), str) and block["name"].strip() else "tool"
                    item = {
                        "step": index,
                        "time": row.get("time"),
                        "role": "tool",
                        "type": "tool",
                        "text": tname,
                        "tool": {"name": tname, "action": "tool", "status": "pending", "preview": ""},
                    }
                    messages.append(item)
                    cid = block.get("id") or block.get("callId")
                    if isinstance(cid, str) and cid:
                        tool_rows[cid] = item
        elif kind in ("tool/call", "tool/started"):
            tname = data.get("name") or data.get("tool") or "tool"
            tname = tname.strip() if isinstance(tname, str) and tname.strip() else "tool"
            item = {
                "step": index,
                "time": row.get("time"),
                "role": "tool",
                "type": "tool",
                "text": tname,
                "tool": {"name": tname, "action": "tool", "status": "pending", "preview": ""},
            }
            messages.append(item)
            cid = data.get("id") or data.get("callId")
            if isinstance(cid, str) and cid:
                tool_rows[cid] = item
        elif kind in ("tool/result", "tool/ended", "tool/finished"):
            cid = data.get("id") or data.get("callId")
            target = tool_rows.get(cid) if isinstance(cid, str) else None
            if target is not None:
                is_err = bool(data.get("isError") or data.get("error") or data.get("status") in ("error", "failed"))
                target["tool"]["status"] = "failed" if is_err else "ok"
                out = data.get("output") or data.get("result") or data.get("error") or ""
                if isinstance(out, str) and out.strip():
                    target["tool"]["preview"] = out.strip()[:360]

    plain_rows = [row for _, row in rows]
    activity = None
    if plain_rows:
        if pending or unnamed_pending > 0:
            activity = {"status": "waiting"}
        else:
            activity = {"status": "busy" if open_turn else "idle"}

    settings = {"model": None, "effort": None}
    for row in reversed(plain_rows):
        if row.get("type") != "assistant/message":
            continue
        message = _message(row.get("data") if isinstance(row.get("data"), dict) else {})
        source = message.get("source") if isinstance(message.get("source"), dict) else {}
        model = source.get("model")
        if isinstance(model, str) and model.strip():
            settings["model"] = model.strip()
            break

    return {
        "rows": plain_rows,
        "messages": messages,
        "activity": activity,
        "settings": settings,
    }


def _snapshot(path):
    sig = _file_sig(path)
    if sig is not None:
        with _CACHE_LOCK:
            cached = _SNAPSHOT_CACHE.get(sig)
        if cached is not None:
            return cached
    snap = _build_snapshot(path)
    if sig is not None:
        with _CACHE_LOCK:
            if len(_SNAPSHOT_CACHE) >= _MAX_CACHE:
                _SNAPSHOT_CACHE.clear()
            _SNAPSHOT_CACHE[sig] = snap
    return snap


def load(path):
    return [dict(row) for row in _snapshot(path)["rows"]]


def messages_of(path):
    return [{**item, "tool": dict(item["tool"])} if "tool" in item else dict(item) for item in _snapshot(path)["messages"]]


def activity_for(session, path=None, root=None):
    """Busy while a turn is open. An approval that has not been decided is waiting."""
    if path is None:
        path = log_file(session, root)
    if path is None or not Path(path).is_file():
        return None
    act = _snapshot(path)["activity"]
    return dict(act) if act is not None else None


def settings_of(path):
    return dict(_snapshot(path)["settings"])
