#!/usr/bin/env python3
"""Local file-backed task queue and CLI controller for the Starfix MCP bridge.

Queue directories under $STARFIX_MCP_DIR (default ~/.local/share/starfix-mcp):
  inbox/     tasks queued by Starfix waiting for `wait_for_task`
  inflight/  tasks locked by an active worker with a renewable lease
  done/      completed tasks settled via `complete_task`
  failed/    failed tasks settled via `complete_task(status="failed")`
  sessions/  registered Gemini desktop session metadata and worker heartbeats
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from xml.parsers.expat import ExpatError

STATES = ("inbox", "inflight", "done", "failed")
DEFAULT_SESSION_ID = "default"
DEFAULT_LEASE_SECONDS = 300
HEARTBEAT_TTL_SECONDS = 90
VALID_SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")


def utc_iso(ts=None):
    when = datetime.fromtimestamp(time.time() if ts is None else float(ts), tz=timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def valid_session_id(value):
    return isinstance(value, str) and bool(VALID_SESSION_RE.fullmatch(value))


def valid_task_id(value):
    return isinstance(value, str) and bool(SAFE_ID_RE.fullmatch(value))


def queue_root(explicit=None):
    raw = explicit or os.environ.get("STARFIX_MCP_DIR") or os.environ.get("STARFIX_MCP_HOME")
    if raw:
        return Path(raw).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / "starfix-mcp"


def ensure_layout(root=None):
    base = queue_root(root)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in (*STATES, "sessions"):
        (base / name).mkdir(mode=0o700, exist_ok=True)
    return base


def _atomic_write_json(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        tmp = Path(handle.name)
        try:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@contextlib.contextmanager
def queue_lock(root=None):
    base = ensure_layout(root)
    lock_file = base / ".queue.lock"
    with os.fdopen(os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600), "r+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield base
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _next_seq(base):
    seq_file = base / ".seq"
    current = 0
    if seq_file.is_file():
        with contextlib.suppress(OSError, ValueError):
            current = int(seq_file.read_text(encoding="utf-8").strip())
    nxt = max(1, current + 1)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=base, prefix=".seq.", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(f"{nxt}\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp_path, seq_file)
        finally:
            tmp_path.unlink(missing_ok=True)
    return nxt


def _iter_state_files(base, states=STATES):
    for state in states:
        folder = base / state
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            row = _read_json(path)
            if row is not None:
                row.setdefault("status", state)
                yield state, path, row


def _reclaim_expired_unlocked(base, now=None):
    now = time.time() if now is None else float(now)
    reclaimed = []
    for _, path, row in list(_iter_state_files(base, ("inflight",))):
        lease = row.get("lease_until")
        if isinstance(lease, (int, float)) and lease < now:
            row["status"] = "inbox"
            row["lease_until"] = None
            row["attempts"] = int(row.get("attempts") or 1)
            row["updated_at"] = now
            dest = base / "inbox" / path.name
            _atomic_write_json(dest, row)
            path.unlink(missing_ok=True)
            reclaimed.append(row.get("id") or path.stem)
    return reclaimed


def _session_matches(row, session_id, *, allow_unscoped_default=False):
    if session_id is None:
        return True
    row_sid = row.get("session_id") or DEFAULT_SESSION_ID
    if row_sid == session_id:
        return True
    if allow_unscoped_default and session_id == DEFAULT_SESSION_ID and not row.get("session_id"):
        return True
    return False


def _touch_session_unlocked(base, session_id, *, name=None, cwd=None, title=None, now=None, heartbeat=False):
    if not valid_session_id(session_id):
        return None
    now = time.time() if now is None else float(now)
    path = base / "sessions" / f"{session_id}.json"
    existing = _read_json(path) or {"session_id": session_id, "created_at": now}
    if name:
        existing["name"] = str(name).strip()
    if cwd:
        existing["cwd"] = str(Path(cwd).expanduser())
    if title and not existing.get("title"):
        existing["title"] = " ".join(str(title).split())[:80]
    existing["updated_at"] = max(float(existing.get("updated_at") or 0), now)
    if heartbeat:
        existing["last_heartbeat"] = now
    _atomic_write_json(path, existing)
    return existing


def record_heartbeat(*, session_id=None, worker_id=None, waiting=False, root=None, now=None):
    now = time.time() if now is None else float(now)
    with queue_lock(root) as base:
        payload = {
            "at": now,
            "at_iso": utc_iso(now),
            "waiting": bool(waiting),
            "session_id": session_id if valid_session_id(session_id or "") else None,
            "worker_id": worker_id if isinstance(worker_id, str) and worker_id else None,
        }
        _atomic_write_json(base / ".heartbeat.json", payload)
        if session_id and valid_session_id(session_id):
            _touch_session_unlocked(base, session_id, now=now, heartbeat=True)
        return payload


def register_session(session_id, *, name=None, cwd=None, title=None, root=None):
    if not valid_session_id(session_id):
        raise ValueError("无效的 Gemini 桌面会话号")
    with queue_lock(root) as base:
        return _touch_session_unlocked(base, session_id, name=name, cwd=cwd, title=title)


def _task_claimed(row):
    if not isinstance(row, dict):
        return False
    if row.get("status") in ("inflight", "done", "failed"):
        return True
    if row.get("claimed_at") is not None:
        return True
    try:
        return int(row.get("attempts") or 0) > 0
    except (TypeError, ValueError):
        return False


def _same_queue_root(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False


def _settle_fleet_home_for_removed_session(base, session_id, removed_unclaimed, preserved_claimed):
    if not removed_unclaimed and not preserved_claimed:
        return
    if not _same_queue_root(base, queue_root()):
        return
    fleet_home = os.environ.get("FLEET_HOME")
    if not fleet_home:
        return
    home_path = Path(fleet_home).expanduser()
    if not home_path.is_dir():
        return
    try:
        scripts_dir = Path(__file__).resolve().parents[1]
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        from lib import isolation_guard as lib_guard
        env = dict(os.environ, FLEET_HOME=str(home_path))
        if lib_guard.is_test_instance(env) and lib_guard.record_path(base, env=env) is None:
            return
        from sessions import gemini_desktop
        gemini_desktop.settle_removed_mcp_tasks(
            home_path,
            session_id,
            removed_unclaimed=removed_unclaimed,
            preserved_claimed=preserved_claimed,
        )
    except Exception:
        return


def remove_session(session_id, *, root=None, now=None, _sync_fleet=True):
    if not valid_session_id(session_id):
        raise ValueError("无效的 Gemini 桌面会话号")
    now = time.time() if now is None else float(now)
    removed_inbox = 0
    unreadable_inbox = 0
    removed_unclaimed = []
    preserved_claimed = []
    with queue_lock(root) as base:
        inbox_dir = base / "inbox"
        try:
            json_paths = sorted(
                (Path(entry.path) for entry in os.scandir(inbox_dir) if entry.name.endswith(".json")),
                key=lambda p: p.name,
            ) if inbox_dir.is_dir() else []
        except OSError:
            unreadable_inbox += 1
            json_paths = []
        for path in json_paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                unreadable_inbox += 1
                continue
            if not isinstance(data, dict):
                unreadable_inbox += 1
                continue
            row = dict(data)
            row.setdefault("status", "inbox")
            if not _session_matches(row, session_id):
                continue
            item_ref = {
                "request_id": str(row["request_id"]) if row.get("request_id") else None,
                "id": str(row["id"]) if row.get("id") else None,
            }
            if _task_claimed(row):
                # Preserve delivery evidence when a previously claimed task was reclaimed back to inbox.
                row["status"] = "failed"
                row["lease_until"] = None
                row["completed_at"] = now
                row["completed_at_iso"] = utc_iso(now)
                row["updated_at"] = now
                if not row.get("error"):
                    row["error"] = "会话已清理（任务曾被认领，租约回收后未完成）"
                dest = base / "failed" / path.name
                _atomic_write_json(dest, row)
                path.unlink(missing_ok=True)
                preserved_claimed.append(item_ref)
            else:
                path.unlink(missing_ok=True)
                removed_inbox += 1
                removed_unclaimed.append(item_ref)
        session_file = base / "sessions" / f"{session_id}.json"
        existed = session_file.is_file()
        session_file.unlink(missing_ok=True)
        base_dir = base
    removed_request_ids = [item["request_id"] for item in removed_unclaimed if item.get("request_id")]
    removed_task_ids = [item["id"] for item in removed_unclaimed if item.get("id")]
    claimed_request_ids = [item["request_id"] for item in preserved_claimed if item.get("request_id")]
    claimed_task_ids = [item["id"] for item in preserved_claimed if item.get("id")]
    if _sync_fleet:
        _settle_fleet_home_for_removed_session(base_dir, session_id, removed_unclaimed, preserved_claimed)
    return {
        "session_id": session_id,
        "removed_session": existed,
        "removed_inbox": removed_inbox,
        "unreadable_inbox": unreadable_inbox,
        "removed_request_ids": removed_request_ids,
        "removed_task_ids": removed_task_ids,
        "removed_unclaimed": removed_unclaimed,
        "preserved_claimed": preserved_claimed,
        "claimed_request_ids": claimed_request_ids,
        "claimed_task_ids": claimed_task_ids,
    }


@contextlib.contextmanager
def _shared_read_lock(base):
    lock_file = Path(base) / ".queue.lock"
    if not lock_file.is_file():
        yield Path(base)
        return
    try:
        fd = os.open(lock_file, os.O_RDONLY)
    except OSError:
        yield Path(base)
        return
    with os.fdopen(fd, "r") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        try:
            yield Path(base)
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _effective_state(state, row, now):
    if state == "inflight":
        lease = row.get("lease_until")
        if isinstance(lease, (int, float)) and lease < now:
            return "inbox"
    return state


def queue_counts(*, session_id=None, root=None, now=None):
    base = queue_root(root)
    if not base.is_dir():
        return {state: 0 for state in STATES}
    now = time.time() if now is None else float(now)
    with _shared_read_lock(base) as locked:
        counts = {state: 0 for state in STATES}
        for state, _, row in _iter_state_files(locked, STATES):
            if _session_matches(row, session_id):
                eff = _effective_state(state, row, now)
                counts[eff] += 1
        return counts


def enqueue(text, *, session_id=DEFAULT_SESSION_ID, request_id=None, cwd=None, name=None, root=None, now=None):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("待发送文本不能为空")
    if not valid_session_id(session_id):
        raise ValueError("无效的 Gemini 桌面会话号")
    if request_id is not None and not valid_task_id(str(request_id)):
        raise ValueError("投递编号格式无效")
    now = time.time() if now is None else float(now)
    text_hash = digest(text)
    with queue_lock(root) as base:
        _reclaim_expired_unlocked(base, now=now)
        if request_id:
            for state, _, existing in _iter_state_files(base, STATES):
                if existing.get("request_id") == request_id and _session_matches(existing, session_id):
                    if existing.get("hash") and existing["hash"] != text_hash:
                        raise ValueError("这次投递的编号已用于其他内容")
                    claimed = (
                        state != "inbox"
                        or existing.get("claimed_at") is not None
                        or int(existing.get("attempts") or 0) > 0
                    )
                    receipt = "delivered" if claimed else "queued"
                    return existing, receipt
        seq = _next_seq(base)
        task_id = f"sf-{int(now * 1000):x}-{seq:04d}"
        resolved_cwd = str(Path(cwd).expanduser().resolve()) if cwd else None
        if not resolved_cwd:
            meta = _read_json(base / "sessions" / f"{session_id}.json")
            if meta and isinstance(meta.get("cwd"), str):
                resolved_cwd = meta["cwd"]
        task = {
            "id": task_id,
            "seq": seq,
            "request_id": request_id or task_id,
            "session_id": session_id,
            "prompt": text,
            "text": text,
            "hash": text_hash,
            "cwd": resolved_cwd,
            "status": "inbox",
            "attempts": 0,
            "created_at": now,
            "created_at_iso": utc_iso(now),
            "claimed_at": None,
            "claimed_at_iso": None,
            "lease_until": None,
            "updated_at": now,
            "progress": [],
            "completed_at": None,
            "completed_at_iso": None,
            "result": None,
            "error": None,
            "files": [],
        }
        _atomic_write_json(base / "inbox" / f"{seq:08d}-{task_id}.json", task)
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "Gemini 对话")
        _touch_session_unlocked(base, session_id, name=name, cwd=resolved_cwd, title=first_line, now=now)
        return task, "queued"


def claim_next(*, session_id=None, worker_id=None, lease_seconds=DEFAULT_LEASE_SECONDS, root=None, now=None):
    now = time.time() if now is None else float(now)
    lease = max(15, min(int(lease_seconds or DEFAULT_LEASE_SECONDS), 3600))
    with queue_lock(root) as base:
        _reclaim_expired_unlocked(base, now=now)
        candidates = []
        for _, path, row in _iter_state_files(base, ("inbox",)):
            if session_id is not None and not _session_matches(row, session_id, allow_unscoped_default=True):
                continue
            candidates.append((int(row.get("seq") or 0), float(row.get("created_at") or 0), path.name, path, row))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        _, _, filename, src_path, row = candidates[0]
        row["status"] = "inflight"
        row["attempts"] = int(row.get("attempts") or 0) + 1
        if row.get("claimed_at") is None:
            row["claimed_at"] = now
            row["claimed_at_iso"] = utc_iso(now)
        row["lease_until"] = now + lease
        row["updated_at"] = now
        if worker_id:
            row["worker_id"] = str(worker_id)
        dest_path = base / "inflight" / filename
        _atomic_write_json(dest_path, row)
        src_path.unlink(missing_ok=True)
        sid = row.get("session_id") or session_id
        if sid and valid_session_id(sid):
            _touch_session_unlocked(base, sid, now=now, heartbeat=True)
        return row


def _find_task_unlocked(base, task_id, states=STATES):
    for state, path, row in _iter_state_files(base, states):
        if row.get("id") == task_id or row.get("request_id") == task_id or path.stem == task_id:
            return state, path, row
    return None, None, None


def report_progress(task_id, message, *, lease_seconds=DEFAULT_LEASE_SECONDS, root=None, now=None):
    if not valid_task_id(str(task_id or "")):
        raise ValueError("任务编号格式无效")
    text = str(message or "").strip()
    if not text:
        raise ValueError("进度说明不能为空")
    now = time.time() if now is None else float(now)
    lease = max(15, min(int(lease_seconds or DEFAULT_LEASE_SECONDS), 3600))
    with queue_lock(root) as base:
        _reclaim_expired_unlocked(base, now=now)
        state, path, row = _find_task_unlocked(base, task_id, ("inflight",))
        if row is None:
            other_state, _, _ = _find_task_unlocked(base, task_id, ("done", "failed", "inbox"))
            if other_state in ("done", "failed"):
                raise ValueError(f"任务 {task_id} 已结单（{other_state}）")
            raise ValueError(f"找不到执行中的任务：{task_id}")
        progress = list(row.get("progress") or [])
        progress.append({"at": now, "at_iso": utc_iso(now), "message": text})
        row["progress"] = progress[-64:]
        row["lease_until"] = now + lease
        row["updated_at"] = now
        _atomic_write_json(path, row)
        sid = row.get("session_id")
        if sid and valid_session_id(sid):
            _touch_session_unlocked(base, sid, now=now, heartbeat=True)
        return row


def _normalize_files(files):
    if not files:
        return []
    normalized = []
    for item in files:
        raw = item.get("path") if isinstance(item, dict) else item
        if not isinstance(raw, str) or not raw.strip():
            continue
        candidate = Path(raw).expanduser()
        mtime = None
        if isinstance(item, dict) and isinstance(item.get("mtime"), (int, float)):
            mtime = item["mtime"]
        else:
            with contextlib.suppress(OSError):
                if candidate.exists():
                    mtime = candidate.stat().st_mtime
        normalized.append({"path": str(candidate), "mtime": mtime if mtime is not None else int(time.time())})
    return normalized


def complete_task(task_id, result="", *, status="done", error=None, files=None, root=None, now=None):
    if not valid_task_id(str(task_id or "")):
        raise ValueError("任务编号格式无效")
    if status not in ("done", "failed"):
        raise ValueError("结单状态只能是 done 或 failed")
    now = time.time() if now is None else float(now)
    with queue_lock(root) as base:
        state, path, row = _find_task_unlocked(base, task_id, ("inflight", "inbox"))
        if row is None:
            settled_state, _, settled = _find_task_unlocked(base, task_id, ("done", "failed"))
            if settled is not None:
                return settled
            raise ValueError(f"找不到待结单的任务：{task_id}")
        if row.get("claimed_at") is None:
            row["claimed_at"] = now
            row["claimed_at_iso"] = utc_iso(now)
        row["status"] = status
        row["lease_until"] = None
        row["completed_at"] = now
        row["completed_at_iso"] = utc_iso(now)
        row["updated_at"] = now
        summary = str(result or "").strip()
        err_text = str(error or "").strip()
        if status == "failed":
            row["error"] = err_text or summary or "任务执行失败"
            row["result"] = summary or None
        else:
            row["result"] = summary or "已完成"
            row["error"] = err_text or None
        row["files"] = _normalize_files(files)
        dest = base / status / path.name
        _atomic_write_json(dest, row)
        path.unlink(missing_ok=True)
        sid = row.get("session_id")
        if sid and valid_session_id(sid):
            _touch_session_unlocked(base, sid, now=now, heartbeat=True)
        return row


def recall_task(request_id, *, session_id=None, root=None, now=None):
    if not valid_task_id(str(request_id or "")):
        return "FAILED", "没有这个投递号的排队记录"
    base = queue_root(root)
    if not base.is_dir():
        return "FAILED", "没有这个投递号的排队记录"
    with queue_lock(base) as locked:
        _reclaim_expired_unlocked(locked, now=now)
        for state, path, row in list(_iter_state_files(locked, STATES)):
            if row.get("request_id") != request_id and row.get("id") != request_id:
                continue
            if session_id is not None and not _session_matches(row, session_id):
                continue
            if state == "inbox":
                text = str(row.get("text") or row.get("prompt") or "")
                path.unlink(missing_ok=True)
                return "RECALLED", text
            return "DELIVERED", "已经送到，撤不回了"
    return "FAILED", "没有这个投递号的排队记录"


def inspect_tasks(*, states=STATES, session_id=None, root=None, now=None):
    """Strictly read-only task inspection preserving readable evidence even when unrelated files are unreadable."""
    base = queue_root(root)
    try:
        if not base.is_dir():
            return "unreadable", []
    except OSError:
        return "unreadable", []
    now = time.time() if now is None else float(now)
    wanted = set(states)
    scan_states = tuple(dict.fromkeys((*states, *(("inflight",) if "inbox" in wanted else ()))))
    lock_file = base / ".queue.lock"
    lock_handle = None
    incomplete = False
    items = []
    try:
        try:
            if lock_file.exists():
                fd = os.open(lock_file, os.O_RDONLY)
                lock_handle = os.fdopen(fd, "r")
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_SH)
        except OSError:
            incomplete = True
        for state in scan_states:
            folder = base / state
            try:
                if not folder.is_dir():
                    incomplete = True
                    continue
                with os.scandir(folder) as entries:
                    json_paths = sorted(
                        (Path(entry.path) for entry in entries if entry.name.endswith(".json")),
                        key=lambda p: p.name,
                    )
            except OSError:
                incomplete = True
                continue
            for path in json_paths:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    incomplete = True
                    continue
                if not isinstance(data, dict):
                    incomplete = True
                    continue
                row = dict(data)
                row.setdefault("status", state)
                if not _session_matches(row, session_id):
                    continue
                eff = _effective_state(state, row, now)
                if eff in wanted:
                    items.append(dict(row, status=eff))
        items.sort(key=lambda r: (int(r.get("seq") or 0), float(r.get("created_at") or 0), str(r.get("id") or "")))
        return ("unreadable" if incomplete else "readable"), items
    finally:
        if lock_handle is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                lock_handle.close()


def list_tasks(*, states=STATES, session_id=None, root=None, now=None):
    base = queue_root(root)
    if not base.is_dir():
        return []
    now = time.time() if now is None else float(now)
    wanted = set(states)
    scan_states = tuple(dict.fromkeys((*states, *(("inflight",) if "inbox" in wanted else ()))))
    with _shared_read_lock(base) as locked:
        items = []
        for state, _, row in _iter_state_files(locked, scan_states):
            if not _session_matches(row, session_id):
                continue
            eff = _effective_state(state, row, now)
            if eff in wanted:
                copied = dict(row, status=eff)
                items.append(copied)
        items.sort(key=lambda r: (int(r.get("seq") or 0), float(r.get("created_at") or 0), str(r.get("id") or "")))
        return items


def list_sessions(*, cutoff=0, root=None, now=None):
    base = queue_root(root)
    if not base.is_dir():
        return []
    now = time.time() if now is None else float(now)
    with _shared_read_lock(base) as locked:
        sessions = {}
        sessions_dir = locked / "sessions"
        if sessions_dir.is_dir():
            for path in sorted(sessions_dir.glob("*.json")):
                meta = _read_json(path)
                sid = (meta or {}).get("session_id") or path.stem
                if meta and valid_session_id(sid):
                    sessions[sid] = {
                        "session_id": sid,
                        "name": meta.get("name"),
                        "title": meta.get("title"),
                        "cwd": meta.get("cwd"),
                        "updated_at": float(meta.get("updated_at") or meta.get("created_at") or 0),
                        "turns": 0,
                    }
        for state, _, row in _iter_state_files(locked, STATES):
            sid = row.get("session_id") or DEFAULT_SESSION_ID
            if not valid_session_id(sid):
                continue
            eff = _effective_state(state, row, now)
            entry = sessions.setdefault(sid, {
                "session_id": sid,
                "name": None,
                "title": None,
                "cwd": row.get("cwd"),
                "updated_at": 0.0,
                "turns": 0,
            })
            if not entry.get("cwd") and row.get("cwd"):
                entry["cwd"] = row["cwd"]
            if not entry.get("title"):
                first = next((line.strip() for line in str(row.get("prompt") or "").splitlines() if line.strip()), "")
                if first:
                    entry["title"] = first[:80]
            stamp = max(float(row.get("updated_at") or 0), float(row.get("created_at") or 0))
            if stamp > entry["updated_at"]:
                entry["updated_at"] = stamp
            if eff in ("inflight", "done", "failed"):
                entry["turns"] += 1
        result = [item for item in sessions.values() if item["updated_at"] >= float(cutoff or 0)]
        result.sort(key=lambda item: -item["updated_at"])
        return result


def session_activity(session_id, *, root=None, now=None):
    if not valid_session_id(session_id):
        return None
    base = queue_root(root)
    if not base.is_dir():
        return None
    now = time.time() if now is None else float(now)
    with _shared_read_lock(base) as locked:
        inflight = []
        latest_settled = None
        for state, _, row in _iter_state_files(locked, ("inflight", "done", "failed")):
            if not _session_matches(row, session_id):
                continue
            eff = _effective_state(state, row, now)
            if eff == "inflight":
                inflight.append(row)
            elif eff in ("done", "failed"):
                stamp = float(row.get("completed_at") or row.get("updated_at") or row.get("created_at") or 0)
                if latest_settled is None or stamp > latest_settled:
                    latest_settled = stamp
        if inflight:
            since = min(float(r.get("claimed_at") or r.get("created_at") or now) for r in inflight)
            return {"status": "busy", "since": int(since)}
        meta = _read_json(locked / "sessions" / f"{session_id}.json") or {}
        hb = _read_json(locked / ".heartbeat.json") or {}
        hb_at = float(hb.get("at") or 0)
        hb_sid = hb.get("session_id")
        session_hb = float(meta.get("last_heartbeat") or 0)
        fresh_hb = (now - session_hb <= HEARTBEAT_TTL_SECONDS) or (
            (hb_sid in (None, session_id)) and (now - hb_at <= HEARTBEAT_TTL_SECONDS)
        )
        if latest_settled is not None:
            return {"status": "idle", "since": int(latest_settled)}
        if fresh_hb:
            ref = session_hb or hb_at or float(meta.get("updated_at") or now)
            return {"status": "idle", "since": int(ref)}
        return None


def server_version():
    """安装副本沿用安装时的版本，程序包读清单，源码读仓根。"""
    here = Path(__file__).resolve().parent
    saved = _read_json(here / "server-info.json")
    if saved and isinstance(saved.get("version"), str):
        return saved["version"]
    root = here.parents[1]
    build = ""
    try:
        if root.name == "Resources" and root.parent.name == "Contents":
            info = plistlib.loads((root.parent / "Info.plist").read_bytes())
            if not isinstance(info, dict):
                return "unknown"
            version = info.get("CFBundleShortVersionString")
            build = info.get("CFBundleVersion")
        else:
            version = (root / "VERSION").read_text(encoding="utf-8").strip()
            if (root / ".git").exists():
                build = subprocess.run(["git", "-C", str(root), "rev-list", "--count", "HEAD"],
                                       capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, ValueError, ExpatError, subprocess.TimeoutExpired):
        return "unknown"
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        return "unknown"
    return f"{version}+{build}" if isinstance(build, str) and re.fullmatch(r"[0-9]+", build) else version


def install_local(target_dir=None):
    dest = ensure_layout(target_dir)
    here = Path(__file__).resolve().parent
    server_src = here / "starfix_mcp_server.py"
    ctl_src = here / "starfix_mcp_ctl.py"
    if not server_src.is_file() or not ctl_src.is_file():
        raise FileNotFoundError("找不到 Starfix MCP 服务端或控制脚本源文件")
    server_dst = dest / "starfix_mcp_server.py"
    ctl_dst = dest / "starfix_mcp_ctl.py"
    for src, dst in ((server_src, server_dst), (ctl_src, ctl_dst)):
        if src.resolve() != dst.resolve():
            shutil.copyfile(src, dst)
        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if dest.resolve() != here:
        _atomic_write_json(dest / "server-info.json", {"version": server_version()})
    server_bin = dest / "starfix-mcp"
    ctl_bin = dest / "starfix-mcp-ctl"
    for wrapper, script_name in ((server_bin, "starfix_mcp_server.py"), (ctl_bin, "starfix_mcp_ctl.py")):
        body = f'#!/bin/sh\nexec /usr/bin/python3 "$(dirname "$0")/{script_name}" "$@"\n'
        wrapper.write_text(body, encoding="utf-8")
        wrapper.chmod(0o755)
    return {
        "directory": str(dest),
        "server": str(server_bin),
        "server_py": str(server_dst),
        "controller": str(ctl_bin),
        "controller_py": str(ctl_dst),
    }


def _build_parser():
    cli = argparse.ArgumentParser(description="Starfix 本地 MCP 任务队列控制脚本")
    cli.add_argument("--dir", help="指定队列根目录（默认 ~/.local/share/starfix-mcp）")
    sub = cli.add_subparsers(dest="command", required=True)

    st = sub.add_parser("status", help="查看本地队列各状态数量")
    st.add_argument("--session", help="按会话号过滤")
    st.add_argument("--json", action="store_true")

    enq = sub.add_parser("enqueue", help="向收件队列投递新任务")
    enq.add_argument("--text", required=True, help="任务正文")
    enq.add_argument("--session", default=DEFAULT_SESSION_ID, help="目标会话号")
    enq.add_argument("--request-id", help="幂等投递号")
    enq.add_argument("--cwd", help="工作目录")
    enq.add_argument("--name", help="会话显示名称")
    enq.add_argument("--json", action="store_true")

    rec = sub.add_parser("recall", help="撤回尚未被认领的排队任务")
    rec.add_argument("request_id", help="投递号或任务号")
    rec.add_argument("--session", help="会话号")

    ls = sub.add_parser("list", help="列出队列中的任务")
    ls.add_argument("--state", choices=(*STATES, "all"), default="all")
    ls.add_argument("--session", help="按会话号过滤")
    ls.add_argument("--json", action="store_true")

    prog = sub.add_parser("progress", help="上报执行中任务的进度并续期租约")
    prog.add_argument("task_id")
    prog.add_argument("message")
    prog.add_argument("--lease", type=int, default=DEFAULT_LEASE_SECONDS)

    comp = sub.add_parser("complete", help="提交任务结单回执")
    comp.add_argument("task_id")
    comp.add_argument("--status", choices=("done", "failed"), default="done")
    comp.add_argument("--result", default="")
    comp.add_argument("--error", default=None)
    comp.add_argument("--file", action="append", default=[], dest="files")

    reg = sub.add_parser("register-session", help="登记本地 MCP 会话元数据")
    reg.add_argument("session_id")
    reg.add_argument("--name")
    reg.add_argument("--cwd")

    rem = sub.add_parser("remove-session", help="清理指定会话及未认领排队消息")
    rem.add_argument("session_id")

    inst = sub.add_parser("install", help="部署服务端与控制脚本到目标目录并赋予执行权限")
    inst.add_argument("--target-dir", help="安装目录（默认 ~/.local/share/starfix-mcp）")
    inst.add_argument("--json", action="store_true")
    return cli


def main(argv=None):
    args = _build_parser().parse_args(argv)
    root = args.dir
    try:
        if args.command == "status":
            counts = queue_counts(session_id=args.session, root=root)
            if args.json:
                print(json.dumps(counts, ensure_ascii=False))
            else:
                print(" ".join(f"{k}={v}" for k, v in counts.items()))
            return 0
        if args.command == "enqueue":
            task, receipt = enqueue(
                args.text, session_id=args.session, request_id=args.request_id,
                cwd=args.cwd, name=args.name, root=root,
            )
            if args.json:
                print(json.dumps({"receipt": receipt, "task": task}, ensure_ascii=False))
            else:
                print(f"{receipt.upper()} {task['id']}")
            return 0
        if args.command == "recall":
            verdict, detail = recall_task(args.request_id, session_id=args.session, root=root)
            if verdict == "RECALLED":
                print(f"RECALLED {args.request_id}")
                print(detail)
                return 0
            print(f"{verdict} {args.request_id} {detail}")
            return 2 if verdict == "DELIVERED" else 1
        if args.command == "list":
            states = STATES if args.state == "all" else (args.state,)
            rows = list_tasks(states=states, session_id=args.session, root=root)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    print(f"{row['id']}\t{row['status']}\t{row.get('session_id') or '-'}\t{(row.get('prompt') or '').splitlines()[0][:60]}")
            return 0
        if args.command == "progress":
            updated = report_progress(args.task_id, args.message, lease_seconds=args.lease, root=root)
            print(f"OK progress {updated['id']}")
            return 0
        if args.command == "complete":
            settled = complete_task(
                args.task_id, args.result, status=args.status, error=args.error, files=args.files, root=root,
            )
            print(f"OK {settled['status']} {settled['id']}")
            return 0
        if args.command == "register-session":
            register_session(args.session_id, name=args.name, cwd=args.cwd, root=root)
            print(f"OK session {args.session_id}")
            return 0
        if args.command == "remove-session":
            info = remove_session(args.session_id, root=root)
            print(f"OK remove-session {info['session_id']} inbox_cleared={info['removed_inbox']}")
            return 0
        if args.command == "install":
            installed = install_local(args.target_dir or root)
            if args.json:
                print(json.dumps(installed, ensure_ascii=False))
            else:
                print(f"INSTALLED {installed['server']}")
            return 0
    except Exception as exc:
        print(f"ERR {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
