"""Read a Gemini CLI chat log.

Chats live under $GEMINI_CLI_HOME/tmp/<项目>/chats/session-*.jsonl
(the home defaults to ~/.gemini). Each line is either the session header
or one message. A model line without token counts is still being written.
A tool call marked awaiting approval is waiting for the person.
"""

import json
import os
import threading
from pathlib import Path

WAITING_TOOL = "awaiting_approval"

_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE = {}
_HEADER_CACHE = {}
_MAX_CACHE = 128


def home():
    return Path(os.environ.get("GEMINI_CLI_HOME") or Path.home() / ".gemini")


def _short(session):
    return session[:8] if isinstance(session, str) else ""


def _file_sig(path):
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
    except OSError:
        return None
    return (str(resolved), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def log_file(session, root=None):
    if not isinstance(session, str) or not session or any(mark in session for mark in "/\\"):
        return None
    base = Path(root) if root is not None else home() / "tmp"
    if not base.is_dir():
        return None
    short = _short(session)
    found = []
    try:
        projects = [base] if (base / "chats").is_dir() else [child for child in base.iterdir() if child.is_dir()]
    except OSError:
        return None
    for project in projects:
        chats = project / "chats" if project.name != "chats" else project
        if not chats.is_dir():
            continue
        try:
            entries = list(os.scandir(chats))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if not name.startswith("session-") or not name.endswith((".json", ".jsonl")) or short not in name:
                continue
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            path = Path(entry.path)
            if _header_id(path) == session:
                found.append(path)
    if len(found) != 1:
        return None
    return found[0]


def _loads(line):
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _header_id(path):
    sig = _file_sig(path)
    if sig is not None:
        with _CACHE_LOCK:
            if sig in _HEADER_CACHE:
                return _HEADER_CACHE[sig]
    found = None
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                row = _loads(line)
                if row and isinstance(row.get("sessionId"), str):
                    found = row["sessionId"]
                    break
    except OSError:
        return None
    if sig is not None and found is not None:
        with _CACHE_LOCK:
            if len(_HEADER_CACHE) >= _MAX_CACHE:
                _HEADER_CACHE.clear()
            _HEADER_CACHE[sig] = found
    return found


def _text(message):
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("thought") is True:
            continue
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
            parts.append(item["text"].strip())
    return "\n".join(parts)



def _tool_action(name):
    verb = name.rsplit("__", 1)[-1].rsplit(".", 1)[-1].lower()
    if verb in ("bash", "shell", "run_shell_command", "run_command"):
        return "bash"
    if verb in ("read", "read_file", "read_many_files"):
        return "read"
    if verb in ("edit", "write", "write_file", "replace", "patch"):
        return "edit"
    if verb in ("grep", "glob", "search_file_content", "find_by_name", "list_directory"):
        return "search"
    if verb in ("web_fetch", "google_web_search", "webfetch", "websearch"):
        return "web"
    return "tool"


def _tool_summary(name, args):
    detail = ""
    if isinstance(args, dict):
        for key in ("file_path", "path", "dir_path", "command", "pattern", "query", "url"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                detail = " ".join(val.strip().split())
                break
    if len(detail) > 100:
        detail = detail[:100] + "…"
    return f"{name} {detail}".strip()


def _tool_preview(call):
    for key in ("resultDisplay", "error", "result"):
        val = call.get(key)
        if isinstance(val, str) and val.strip():
            text = val.strip()
            lines = text.splitlines()
            out = "\n".join(lines[:6]) + ("\n…" if len(lines) > 6 else "")
            return out[:360] + ("…" if len(out) > 360 else "")
        if isinstance(val, dict):
            msg = val.get("message") or val.get("output") or val.get("content")
            if isinstance(msg, str) and msg.strip():
                text = msg.strip()
                lines = text.splitlines()
                out = "\n".join(lines[:6]) + ("\n…" if len(lines) > 6 else "")
                return out[:360] + ("…" if len(out) > 360 else "")
    return ""


def _waiting(row):
    calls = row.get("toolCalls")
    if not isinstance(calls, list):
        return False
    return any(isinstance(call, dict) and call.get("status") == WAITING_TOOL for call in calls)


def _build_snapshot(path):
    rows = []
    with Path(path).open("rb") as handle:
        while True:
            offset = handle.tell()
            raw = handle.readline()
            if not raw:
                break
            row = _loads(raw.decode("utf-8", errors="replace"))
            if row and isinstance(row.get("type"), str) and isinstance(row.get("id"), str):
                rows.append((offset, row))

    messages = []
    pending_questions = {}
    for index, (row_offset, row) in enumerate(rows):
        kind = row.get("type")
        role = "user" if kind == "user" else "assistant" if kind == "gemini" else None
        if role is not None:
            text = _text(row)
            if text:
                # sub 0 stays the reply slot, so a tool numbered before the reply keeps its id.
                msg = {"step": index, "sub": 0, "time": row.get("timestamp"), "role": role, "type": "text", "text": text}
                if role == "user":
                    msg["event_id"] = str(row.get("id") or index)
                    msg["offset"] = row_offset
                messages.append(msg)
        calls = row.get("toolCalls") if isinstance(row.get("toolCalls"), list) else []
        stamp = row.get("timestamp")
        for call_idx, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            raw_name = call.get("name")
            tool_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else "tool"
            call_status = call.get("status")
            if call_status in (None, WAITING_TOOL, "executing", "running", "pending", "scheduled", "validating"):
                mapped_status = "pending"
            elif call_status in ("error", "cancelled", "failed"):
                mapped_status = "failed"
            else:
                mapped_status = "ok"
            preview = _tool_preview(call)
            summary = _tool_summary(tool_name, call.get("args"))
            messages.append({
                "step": index,
                "sub": 1 + call_idx,
                "time": stamp,
                "role": "tool",
                "type": "tool",
                "text": summary,
                "tool": {
                    "name": tool_name,
                    "action": _tool_action(tool_name),
                    "status": mapped_status,
                    "preview": preview,
                },
            })
            ident = call.get("id") or call.get("name")
            if not ident:
                continue
            if call_status == WAITING_TOOL:
                name = call.get("name") or "tool"
                pending_questions[str(ident)] = {
                    "call_id": str(ident),
                    "index": 0,
                    "tool": "gemini_approval",
                    "question": f"等待批准操作：{name}",
                    "options": [],
                    "asked_at": stamp,
                    "terminal_only": True,
                    "grouped": False,
                    "multi": False,
                }
            elif call.get("status") not in (None, WAITING_TOOL):
                pending_questions.pop(str(ident), None)

    plain_rows = [row for _, row in rows]
    activity = None
    if plain_rows:
        if pending_questions:
            activity = {"status": "waiting"}
        else:
            last = plain_rows[-1]
            if last.get("type") == "user" or (last.get("type") == "gemini" and not last.get("tokens")):
                activity = {"status": "busy"}
            else:
                activity = {"status": "idle"}

    context = None
    for row in reversed(plain_rows):
        if row.get("type") != "gemini":
            continue
        toks = row.get("tokens")
        if not isinstance(toks, dict):
            continue
        inp = toks.get("input") if isinstance(toks.get("input"), int) else 0
        cached = toks.get("cached") if isinstance(toks.get("cached"), int) else 0
        used = inp + cached
        if used <= 0 and isinstance(toks.get("total"), int) and toks["total"] > 0:
            used = toks["total"]
        if used > 0:
            context = {"used": used, "window": None}
            break

    settings = {"model": None, "effort": None}
    for row in reversed(plain_rows):
        if row.get("type") != "gemini":
            continue
        model = row.get("model")
        if isinstance(model, str) and model.strip():
            settings["model"] = model.strip()
            break

    return {
        "rows": plain_rows,
        "messages": messages,
        "activity": activity,
        "context": context,
        "pending_questions": list(pending_questions.values()),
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
    return [
        {**item, "tool": dict(item["tool"])} if "tool" in item else dict(item)
        for item in _snapshot(path)["messages"]
    ]


def activity_for(session, path=None, root=None):
    if path is None:
        path = log_file(session, root)
    if path is None or not Path(path).is_file():
        return None
    act = _snapshot(path)["activity"]
    return dict(act) if act is not None else None


def context_of(path):
    """Read input token usage from the latest Gemini turn that recorded token counts."""
    try:
        ctx = _snapshot(path)["context"]
    except OSError:
        return None
    return dict(ctx) if ctx is not None else None


def pending_questions_of(path):
    """Return unresolved tool calls marked awaiting_approval as unified waiting cards."""
    try:
        items = _snapshot(path)["pending_questions"]
    except OSError:
        return []
    return [dict(item, options=list(item["options"])) for item in items]


def settings_of(path):
    return dict(_snapshot(path)["settings"])
