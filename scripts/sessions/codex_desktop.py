"""Desktop-owned threads. Open SQLite only on a private, stable copy including its WAL."""
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from sessions import codex_cli
from sessions.desktop_snapshot import bundle_availability, database_copy, stamp
from sessions.opencode_reader import iso, parse_cursor

_CACHE_LOCK = threading.Lock()
_ROLLOUT_ROWS = {}
_TAIL_CACHE = {}
_MAX_CACHE = 128

LOCAL_SOURCE = "starfix_local_desktop"
NAME = "Codex"
BACKEND = "codex-desktop"
READ_ONLY = False
ORIGINS = ("Codex Desktop", "codex_work_desktop")
HISTORY = "thread_history_1.sqlite"
STATE = "state_5.sqlite"
READ_ERRORS = (OSError, sqlite3.Error)


def home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def valid_id(value):
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def database(name):
    return database_copy(home() / name)


def execution_location(thread, marker=None):
    # A remote environment could be another computer. Only an explicit classification is conclusive.
    selected = thread.get("environments")
    if selected:
        if all(item.get("environmentId") == "local" for item in selected):
            return "local"
        if all(item.get("environmentId") == "cloud" for item in selected):
            return "cloud"
        return "unknown"
    return "local" if marker == LOCAL_SOURCE else "unknown"


def catalog(cutoff=0):
    try:
        with database(STATE) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            marker = "thread_source" if "thread_source" in columns else "NULL"
            threads = conn.execute(f"""
                SELECT id, cwd, title, name, updated_at, {marker} AS marker FROM threads
                WHERE source='vscode' AND (originator IN (?,?) OR {marker}=?) AND archived=0 AND updated_at>=?
                ORDER BY updated_at DESC""", (*ORIGINS, LOCAL_SOURCE, cutoff)).fetchall()
    except FileNotFoundError:
        return []
    counts = {}
    try:
        with database(HISTORY) as conn:
            for row in threads:
                counts[row["id"]] = conn.execute("SELECT count(*) FROM thread_turns WHERE thread_id=?",
                                                 (row["id"],)).fetchone()[0]
    except FileNotFoundError:
        pass
    locations = {}
    if threads and (home() / "app-server-control/app-server-control.sock").is_socket():
        try:
            from websockets.sync.client import unix_connect
            sock = home() / "app-server-control/app-server-control.sock"
            with unix_connect(str(sock), open_timeout=1, close_timeout=.2, ping_interval=None) as conn:
                api = DesktopRPC(conn)
                api.call("initialize", clientInfo={"name":"starfix","version":"1"}, capabilities={"experimentalApi":True})
                conn.send('{"method":"initialized"}')
                ids = [row["id"] for row in threads]
                for offset in range(0, len(ids), 100):
                    subset = ids[offset:offset + 100]
                    page = api.call("thread/list", includedThreadIds=subset, limit=len(subset))
                    locations.update({item["id"]: item for item in page["data"] if item["id"] in subset})
        except Exception:
            # Older desktop versions still have a usable local catalog without environment metadata.
            pass
    rows = []
    for thread in threads:
        sid = thread["id"]
        if not valid_id(sid):
            continue
        title = thread["name"] or thread["title"] or "尚无对话"
        name = " ".join(title.split())[:80] or "Codex"
        rows.append(dict(source=BACKEND, vendor="codex", entry_type="desktop", location=BACKEND,
                         location_name="Codex 桌面版", session=sid, cwd=thread["cwd"], title=title,
                         name=name, execution_location=execution_location(locations.get(sid, {}), thread["marker"]),
                         modified=thread["updated_at"], turns=counts.get(sid)))
    return rows


def _state_sig():
    state_path = (home() / STATE).resolve()
    st = stamp(state_path)
    if st is None:
        return None
    return (str(state_path), st, stamp(Path(str(state_path) + "-wal")))


def rollout(sid):
    if not valid_id(sid):
        return None
    sig = _state_sig()
    found_row = False
    raw_path = None
    if sig is not None:
        cache_key = (sig, sid)
        with _CACHE_LOCK:
            cached = _ROLLOUT_ROWS.get(cache_key)
        if cached is not None:
            found_row, raw_path = cached
        else:
            try:
                with database(STATE) as conn:
                    row = conn.execute("SELECT rollout_path FROM threads WHERE id=?", (sid,)).fetchone()
                found_row = bool(row and row[0])
                raw_path = row[0] if found_row else None
                with _CACHE_LOCK:
                    if len(_ROLLOUT_ROWS) >= _MAX_CACHE:
                        _ROLLOUT_ROWS.clear()
                    _ROLLOUT_ROWS[cache_key] = (found_row, raw_path)
            except FileNotFoundError:
                pass
    if found_row:
        path = Path(raw_path).resolve()
        if (path.is_relative_to((home() / "sessions").resolve()) and path.name.startswith("rollout-")
                and path.name.endswith("-" + sid + ".jsonl") and path.is_file()):
            return path
        return None
    # Older rollout-only registrations have no state index row.
    root = (home() / "sessions").resolve()
    found = codex_cli.for_session(root, sid)
    return found if found is not None and found.is_relative_to(root) else None


def user_text(item):
    return "\n".join(p["text"] for p in item.get("content", []) if isinstance(p, dict)
                     and p.get("type") == "text" and isinstance(p.get("text"), str))


def thread_stream(sid):
    return hashlib.sha256(("codex-desktop:" + sid).encode()).hexdigest()[:24]


def page(sid, after=None, before=None, limit=200, *, visible_at=None, historical=False):
    from sessions.transcript import read_page
    if not valid_id(sid):
        raise ValueError("会话号无效")
    path = rollout(sid)
    if path:
        return read_page("codex", path, after=after, before=before, limit=limit, session=sid, visible_at=visible_at, historical=historical)
    stream = thread_stream(sid)
    if after is True:
        after = f"{stream}:0:-1"
    pos, changed = parse_cursor(after or before, stream) if after or before else ((0, 0), False)
    if before and changed:
        raise ValueError("较早记录的游标已失效")
    forward = bool(after and not changed)
    direction = ">=" if forward and pos[1] == -1 else ">" if forward else "<"
    order = "ASC" if forward else "DESC"
    bound = pos[0] if forward or before else (1 << 63) - 1
    with database(HISTORY) as conn:
        if historical and not conn.execute("SELECT 1 FROM thread_items WHERE thread_id=? LIMIT 1", (sid,)).fetchone():
            raise FileNotFoundError("会话没有已保存的记录")
        results = conn.execute(f"""SELECT rollout_ordinal,created_at_ms,item_json FROM thread_items
            WHERE thread_id=? AND item_type IN ('userMessage','agentMessage') AND rollout_ordinal {direction} ?
            ORDER BY rollout_ordinal {order} LIMIT ?""", (sid, bound, -1 if visible_at else limit + 1))
        matching = (r for r in results if visible_at(iso(r["created_at_ms"]))) if visible_at else results
        rows = list(islice(matching, limit + 1))
    picked = rows[:limit]
    if not forward:
        picked.reverse()
    messages = []
    for r in picked:
        item = json.loads(r["item_json"])
        user = item["type"] == "userMessage"
        messages.append(dict(id=f"{stream}:{r['rollout_ordinal']}:0", time=iso(r["created_at_ms"]),
                             role="user" if user else "assistant", type="text",
                             text=user_text(item) if user else item.get("text", "")))
    # -1 is encoded as the sub-index of an empty stream; include ordinal zero on first append.
    last = messages[-1]["id"] if messages else after if forward else f"{stream}:0:-1"
    if changed:
        messages.insert(0, dict(id=f"{stream}:notice", time=None, role="assistant",
                                type="notice", text="从这里起是新的一段对话"))
    first = f"{stream}:{picked[0]['rollout_ordinal']}:0" if picked else None
    return dict(messages=messages, after=None if before else last, before=first,
                has_more=len(rows) > limit, switched=changed, vendor="codex", record_created=None)


def historical_status(sid):
    from sessions.member_activity import codex_tail
    try:
        path = rollout(sid)
        if path:
            with _CACHE_LOCK:
                known = _TAIL_CACHE.get(path)
            tail = codex_tail(path, known)
            with _CACHE_LOCK:
                if len(_TAIL_CACHE) >= _MAX_CACHE:
                    _TAIL_CACHE.clear()
                _TAIL_CACHE[path] = tail
            event = tail[2]
            if event:
                return dict(status=event[1], since=event[2])
        with database(HISTORY) as conn:
            row = conn.execute("""SELECT status,started_at,completed_at FROM thread_turns
                WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1""", (sid,)).fetchone()
        if row:
            state = {"inProgress": "busy", "interrupted": "idle", "completed": "idle", "failed": "idle"}.get(row["status"])
            if state:
                return dict(status=state, since=row["started_at"] if state == "busy" else row["completed_at"])
    except READ_ERRORS:
        pass
    return None


class LiveStatus:
    """One shared Unix WebSocket per board, used only while serving requests."""
    def __init__(self):
        self.connection = None
        self.lock = threading.Lock()
        self.retry = 0
        self.seq = 0

    def request(self, method, params):
        self.seq += 1
        self.connection.send(json.dumps(dict(id=self.seq, method=method, params=params)))
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            reply = json.loads(self.connection.recv(timeout=max(.01, deadline - time.monotonic())))
            if reply.get("id") == self.seq:
                return reply.get("result", {})
        raise TimeoutError

    def thread(self, sid):
        with self.lock:
            if time.monotonic() < self.retry or not valid_id(sid):
                return None
            try:
                if self.connection is None:
                    from websockets.sync.client import unix_connect
                    sock = home() / "app-server-control/app-server-control.sock"
                    self.connection = unix_connect(str(sock), open_timeout=1, close_timeout=.2, ping_interval=None)
                    self.request("initialize", {"clientInfo": {"name": "starfix", "version": "1"}})
                    self.connection.send('{"method":"initialized"}')
                thread = self.request("thread/read", {"threadId": sid, "includeTurns": False}).get("thread", {})
                if thread.get("id") == sid:
                    return thread
            except (ImportError, OSError, ValueError, EOFError, TypeError, RuntimeError):
                self.reset()
            except Exception as exc:
                # websockets exception classes vary across optional package versions.
                if not type(exc).__module__.startswith("websockets"):
                    raise
                self.reset()
            return None

    def read(self, sid):
        thread = self.thread(sid) or {}
        kind = thread.get("status", {}).get("type")
        if kind in ("active", "idle"):
            return {"status": "busy" if kind == "active" else "idle"}
        return None

    def reset(self):
        if self.connection:
            self.connection.close()
        self.connection = None
        self.retry = time.monotonic() + 30


def availability():
    return bundle_availability("com.openai.codex")


class DesktopRPC:
    def __init__(self, connection):
        self.connection = connection
        self.seq = 0

    def call(self, method, **params):
        self.seq += 1
        self.connection.send(json.dumps(dict(id=self.seq, method=method, params=params)))
        deadline = time.monotonic() + 15
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            packet = json.loads(self.connection.recv(timeout=remaining))
            if packet.get("id") != self.seq or "method" in packet:
                continue
            if "error" in packet:
                raise ValueError({"account/read": "无法核实桌面版的登录状态",
                                  "thread/queue/add": "桌面版没有接受这条排队消息",
                                  "thread/start": "桌面版未能创建对话，请检查所选型号和目录",
                                  "thread/name/set": "桌面版未能保存对话名字",
                                  "turn/start": "桌面版未能接收第一句话"}.get(method, "桌面版没有接受连接"))
            return packet["result"]


@contextmanager
def control():
    from websockets.sync.client import unix_connect
    sock = home() / "app-server-control/app-server-control.sock"
    with unix_connect(str(sock), open_timeout=3, close_timeout=1, ping_interval=None) as conn:
        api = DesktopRPC(conn)
        api.call("initialize", clientInfo={"name": "codex_work_desktop", "title": "Starfix", "version": "1"},
                 capabilities={"experimentalApi": True})
        conn.send('{"method":"initialized"}')
        yield api


def verify_local(result, cwd, model, effort):
    thread = result["thread"]
    selected = thread.get("environments") or []
    target = Path(cwd).resolve()
    def same_path(value):
        return isinstance(value, str) and Path(value).is_absolute() and Path(value).resolve() == target
    if (len(selected) != 1 or selected[0].get("environmentId") != "local"
            or not same_path(selected[0].get("cwd")) or not same_path(thread.get("cwd"))
            or not any(same_path(path) for path in selected[0].get("runtimeWorkspaceRoots", []))):
        raise ValueError("桌面版未能确认在本机的指定目录中运行")
    if result.get("model") != model or result.get("reasoningEffort") != effort:
        raise ValueError("桌面版返回的型号或推理档与舰队要求不一致")


def start(root, name, cwd, brief, model=None, effort=None):
    if not cwd or not Path(cwd).is_dir():
        raise ValueError("工作目录不存在，请重新选择文件夹")
    if availability() != "running":
        raise ValueError("Codex 桌面版没有打开，请先打开它")
    if model is None:
        prefs = Path(root) / "codex-desktop-defaults.json"
        model = json.loads(prefs.read_text()).get("model") if prefs.is_file() else None
    if not isinstance(model, str) or not model.strip():
        raise ValueError("请先设置舰队的桌面版默认型号，或在创建时指定型号")
    effort = effort or "high"
    sid = None
    try:
        with control() as api:
            account = api.call("account/read")
            if not account.get("account"):
                raise ValueError("Codex 桌面版尚未登录，请先登录")
            local = [dict(environmentId="local", cwd=cwd, runtimeWorkspaceRoots=[cwd])]
            result = api.call("thread/start", cwd=cwd, model=model, config={"model_reasoning_effort": effort},
                              threadSource=LOCAL_SOURCE, environments=local,
                              ephemeral=False, allowProviderModelFallback=False)
            sid = result["thread"]["id"]
            if not valid_id(sid):
                raise ValueError("桌面版没有返回完整会话号")
            verify_local(result, cwd, model, effort)
            if brief:
                api.call("turn/start", threadId=sid, model=model, effort=effort, environments=local, input=[{"type": "text", "text": brief}])
            api.call("thread/name/set", threadId=sid, name=name)
        return sid
    except Exception as exc:
        if isinstance(exc, ValueError):
            message = str(exc)
        else:
            message = "连不上 Codex 桌面版的对话服务，请检查桌面版"
        if valid_id(sid):
            message += f"。已创建会话 {sid}，请按此会话号登记，避免重复创建"
        raise ValueError(message) from None


def read(root, sid, after, before, limit, *, visible_at=None):
    from sessions.codex_receipts import receipts
    result = page(sid, after, before, limit, visible_at=visible_at)
    result["desktop_receipts"] = receipts(root, sid)
    return result


def send(root, sid, text, request_id, location="unknown"):
    from sessions.codex_receipts import send as deliver
    return deliver(root, sid, text, request_id, location=location)


_status = LiveStatus()


def activity(sid):
    if valid_id(sid):
        return _status.read(sid) or historical_status(sid)
