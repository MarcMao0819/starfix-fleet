"""Read Kimi Code session files described by its own docs.

Sessions live under $KIMI_CODE_HOME/sessions/<工作目录>/<会话号>/agents/main/wire.jsonl.
A lock file is held while a turn is being written, and released shortly after the turn ends.
This was not checked on a machine that has Kimi Code installed.
"""

import json
import os
import threading
from pathlib import Path

SKIP_ORIGIN = {"injection", "system_trigger", "background_task", "task", "skill_activation", "hook_result"}
WAITING_REQUESTS = {"ApprovalRequest", "QuestionRequest"}
FINISHED_TURN = {"TurnEnd", "turn.end"}

_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE = {}
_MAX_CACHE = 128


def home():
    return Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code")


def wire_file(session, root=None):
    base = Path(root) if root is not None else home() / "sessions"
    if not base.is_dir():
        return None
    found = [path for path in base.glob("*/" + session + "/agents/main/wire.jsonl") if path.is_file()]
    return found[0] if len(found) == 1 else None


def lock_file(session, root=None):
    base = Path(root) if root is not None else home()
    return base / "locks" / "sessions" / (session + ".lock")


def _file_sig(path):
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
    except OSError:
        return None
    return (str(resolved), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def text_of(value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                if item["text"].strip():
                    parts.append(item["text"].strip())
        return "\n".join(parts)
    return ""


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
            if isinstance(row, dict):
                rows.append((offset, row))

    messages = []
    tool_rows = {}
    can_merge_assistant = False
    pending = None
    open_turn = False
    for index, (row_offset, row) in enumerate(rows):
        kind = row.get("type")
        if kind in ("TurnBegin", "turn.begin", "turn.prompt"):
            open_turn = True
            can_merge_assistant = False
        elif kind in FINISHED_TURN:
            open_turn = False
            pending = None
            can_merge_assistant = False
        elif kind in WAITING_REQUESTS or (
            isinstance(row.get("request"), dict) and row["request"].get("type") in WAITING_REQUESTS
        ):
            pending = "waiting"
        elif kind in ("ApprovalResponse", "QuestionResponse"):
            pending = None

        origin = row.get("origin") if isinstance(row.get("origin"), dict) else {}
        if origin.get("kind") in SKIP_ORIGIN:
            continue
        when = row.get("timestamp", row.get("time"))
        if kind == "turn.prompt" and origin.get("kind", "user") == "user":
            text = text_of(row.get("input"))
            if text:
                messages.append({"step": index, "time": when, "role": "user", "type": "text",
                                 "text": text, "event_id": str(row.get("id") or index), "offset": row_offset})
                can_merge_assistant = False
        elif kind == "context.append_message" and row.get("role") == "user" and origin.get("kind") == "user":
            text = text_of(row.get("content") or row.get("text"))
            if text:
                messages.append({"step": index, "time": when, "role": "user", "type": "text",
                                 "text": text, "event_id": str(row.get("id") or index), "offset": row_offset})
                can_merge_assistant = False
        elif kind in ("ToolCall", "tool_call") or (
            kind == "context.append_loop_event"
            and isinstance(row.get("event"), dict)
            and row["event"].get("type") in ("tool_call", "ToolCall")
        ):
            src = row["event"] if kind == "context.append_loop_event" else row
            payload = src.get("payload") if isinstance(src.get("payload"), dict) else src
            fn = payload.get("function") if isinstance(payload.get("function"), dict) else {}
            name = fn.get("name") or payload.get("name") or "tool"
            name = name.strip() if isinstance(name, str) and name.strip() else "tool"
            call_id = payload.get("id") or payload.get("tool_call_id")
            item = {
                "step": index,
                "time": when,
                "role": "tool",
                "type": "tool",
                "text": name,
                "tool": {"name": name, "action": "tool", "status": "pending", "preview": ""},
            }
            messages.append(item)
            if isinstance(call_id, str) and call_id:
                tool_rows[call_id] = item
            can_merge_assistant = False
        elif kind in ("ToolResult", "tool_result") or (
            kind == "context.append_loop_event"
            and isinstance(row.get("event"), dict)
            and row["event"].get("type") in ("tool_result", "ToolResult")
        ):
            src = row["event"] if kind == "context.append_loop_event" else row
            payload = src.get("payload") if isinstance(src.get("payload"), dict) else src
            call_id = payload.get("tool_call_id") or payload.get("id")
            target = tool_rows.get(call_id) if isinstance(call_id, str) else None
            if target is not None:
                ret = payload.get("return_value") if isinstance(payload.get("return_value"), dict) else payload
                is_err = bool(ret.get("is_error") or payload.get("is_error") or payload.get("error"))
                target["tool"]["status"] = "failed" if is_err else "ok"
                out = ret.get("output") or ret.get("message") or payload.get("output") or payload.get("content") or ""
                if isinstance(out, str) and out.strip():
                    target["tool"]["preview"] = out.strip()[:360]
            can_merge_assistant = False
        elif kind == "context.append_loop_event":
            event = row.get("event") if isinstance(row.get("event"), dict) else {}
            if event.get("type") != "content.part":
                continue
            part = event.get("part") if isinstance(event.get("part"), dict) else {}
            if part.get("type") != "text":
                continue
            raw_chunk = part.get("text")
            if isinstance(raw_chunk, str) and raw_chunk:
                if can_merge_assistant and messages and messages[-1].get("role") == "assistant" and messages[-1].get("type") == "text":
                    combined = messages[-1].get("_raw", messages[-1]["text"]) + raw_chunk
                    messages[-1]["_raw"] = combined
                    if combined.strip():
                        messages[-1]["text"] = combined.strip()
                elif raw_chunk.strip():
                    messages.append({
                        "step": index,
                        "time": when,
                        "role": "assistant",
                        "type": "text",
                        "text": raw_chunk.strip(),
                        "_raw": raw_chunk,
                    })
                    can_merge_assistant = True
            else:
                text = text_of(raw_chunk)
                if text:
                    messages.append({"step": index, "time": when, "role": "assistant", "type": "text", "text": text})
                    can_merge_assistant = True

    for item in messages:
        item.pop("_raw", None)

    return {
        "rows": [row for _, row in rows],
        "messages": messages,
        "pending": pending,
        "open_turn": open_turn,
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


def activity_for(session, wire=None, root=None):
    """Busy while the lock is held or a turn has started and not ended. A pending question waits."""
    if lock_file(session, root).is_file() and wire is None:
        return {"status": "busy"}
    path = Path(wire) if wire is not None else wire_file(session, None if root is None else Path(root) / "sessions")
    if path is None or not Path(path).is_file():
        return {"status": "busy"} if lock_file(session, root).is_file() else None
    snap = _snapshot(path)
    if snap["pending"] == "waiting":
        return {"status": "waiting"}
    if lock_file(session, root).is_file() or snap["open_turn"]:
        return {"status": "busy"}
    if snap["rows"]:
        return {"status": "idle"}
    return None
