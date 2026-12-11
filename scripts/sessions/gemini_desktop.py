"""Gemini desktop integration backed by the local Starfix MCP task queue and background AX delivery."""

import fcntl
import hashlib
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sessions import gemini_ax, isolation_guard, starfix_mcp_ctl as mcp
from sessions.desktop_snapshot import bundle_availability
from sessions.opencode_reader import parse_cursor

NAME = "Gemini"
BACKEND = "gemini-desktop"
BUNDLE_ID = "com.google.GeminiMacOS"
READ_ONLY = False
READ_ERRORS = (OSError, ValueError)


def valid_id(value):
    return mcp.valid_session_id(value)


def availability():
    override = os.environ.get("STARFIX_GEMINI_AVAILABILITY")
    if override in ("running", "installed", "missing"):
        return override
    return bundle_availability(BUNDLE_ID)


def catalog(cutoff=0):
    rows = []
    for item in mcp.list_sessions(cutoff=cutoff):
        sid = item["session_id"]
        if not valid_id(sid):
            continue
        title = item.get("title") or item.get("name") or "Gemini 对话"
        name = " ".join(str(item.get("name") or title).split())[:80] or "Gemini"
        rows.append(dict(
            source=BACKEND,
            vendor="gemini",
            entry_type="desktop",
            location=BACKEND,
            location_name="Gemini 桌面版",
            session=sid,
            cwd=item.get("cwd"),
            title=title,
            name=name,
            execution_location="local",
            modified=item.get("updated_at"),
            turns=item.get("turns"),
        ))
    return rows


@contextmanager
def _ledger(root, sid):
    directory = Path(root) / ".gemini-desktop-receipts"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{sid}.json"
    with (directory / f"{sid}.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        previous = [dict(r) for r in rows if isinstance(r, dict)]
        rows = [dict(r) for r in previous]
        yield rows
        if rows != previous:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as tmp:
                json.dump(rows, tmp, ensure_ascii=False)
            os.replace(tmp.name, path)


def _reconcile_rows(rows, sid, root=None):
    waiting = [r for r in rows if r.get("status") == "queued"]
    if not waiting:
        return
    ax_by_id = {}
    if root is not None:
        for item in gemini_ax.queue_receipts(root, sid):
            ax_by_id[item["id"]] = item
    tasks = mcp.list_tasks(session_id=sid)
    by_req = {t.get("request_id"): t for t in tasks if t.get("request_id")}
    by_id = {t.get("id"): t for t in tasks if t.get("id")}
    for row in list(waiting):
        ax_item = ax_by_id.get(row.get("id"))
        if ax_item is not None:
            if ax_item.get("status") != "queued":
                row["status"] = ax_item["status"]
                if ax_item.get("note"):
                    row["note"] = ax_item["note"]
                if ax_item.get("error"):
                    row["error"] = ax_item["error"]
            continue
        matched = by_req.get(row.get("id")) or by_id.get(row.get("queue"))
        if matched and matched.get("status") in ("inflight", "done", "failed"):
            row["status"] = "delivered"


def _sync_ax_ledger(root, sid):
    ax_rows = gemini_ax.queue_receipts(root, sid)
    if not ax_rows:
        return
    by_id = {r["id"]: r for r in ax_rows}
    with _ledger(root, sid) as rows:
        existing = {r.get("id"): r for r in rows}
        for rid, item in by_id.items():
            row = existing.get(rid)
            if row is None:
                entry = {"id": rid, "status": item["status"], "via": "ax"}
                if item.get("note"):
                    entry["note"] = item["note"]
                if item.get("error"):
                    entry["error"] = item["error"]
                rows.append(entry)
            else:
                row["status"] = item["status"]
                if item.get("note"):
                    row["note"] = item["note"]
                if item.get("error"):
                    row["error"] = item["error"]
        rows[:] = [r for r in rows[:-64] if r.get("status") == "queued"] + rows[-64:]


def drain_ax_queue(root, sid, *, now=None, runner=None, state_dir=None, env=None):
    """Drain at most one pending background AX message for this session if idle."""
    if not valid_id(sid):
        return {"probed": False, "sent": 0, "expired": 0, "remaining": 0}
    outcome = gemini_ax.drain_queue(root, sid, now=now, runner=runner, state_dir=state_dir, env=env)
    _sync_ax_ledger(root, sid)
    return outcome


def receipts(root, sid, *, now=None, runner=None, state_dir=None, env=None):
    if not valid_id(sid):
        return []
    if gemini_ax.has_pending(root, sid) and not isolation_guard.is_test_isolated(env=env):
        if runner is not None or not os.environ.get("STARFIX_GEMINI_NO_AUTO_DRAIN"):
            try:
                drain_ax_queue(root, sid, now=now, runner=runner, state_dir=state_dir, env=env)
            except isolation_guard.DesktopIsolationError:
                pass
    receipt_file = Path(root) / ".gemini-desktop-receipts" / f"{sid}.json"
    if not receipt_file.exists():
        ax_only = gemini_ax.queue_receipts(root, sid)
        return ax_only[-64:]
    with _ledger(root, sid) as rows:
        _reconcile_rows(rows, sid, root=root)
        result = []
        for r in rows[-64:]:
            entry = {"id": r["id"], "status": r["status"]}
            if r.get("note"):
                entry["note"] = r["note"]
            if r.get("error"):
                entry["error"] = r["error"]
            result.append(entry)
    from fleet_recall import desktop_status
    for row in result:
        if row["status"] == "delivered":
            desktop_status(root, BACKEND, sid, row["id"], row["status"])
    return result


def _member_row(root, sid):
    table = Path(os.environ.get("FLEET_TABLE") or (Path(root) / "fleet-table.json"))
    if not table.is_file():
        return None
    try:
        loaded = json.loads(table.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict):
        return None
    for row in loaded.values():
        if isinstance(row, dict) and row.get("backend") == BACKEND and row.get("agent_session") == sid:
            return row
    return None


def _member_cwd(root, sid):
    row = _member_row(root, sid)
    if not row:
        return None
    cwd = row.get("cwd")
    return cwd if isinstance(cwd, str) and cwd.strip() else None


def _member_chat_title(root, sid):
    row = _member_row(root, sid)
    if not row:
        return None
    title = row.get("gemini_chat_title")
    return title.strip() if isinstance(title, str) and title.strip() else None


def worker_alive(sid, *, now=None):
    """Return True iff an MCP worker for this session sent a heartbeat within 60 seconds."""
    if not valid_id(sid):
        return False
    base = mcp.queue_root()
    if not base.is_dir():
        return False
    now = time.time() if now is None else float(now)
    meta = mcp._read_json(base / "sessions" / f"{sid}.json") or {}
    session_hb = float(meta.get("last_heartbeat") or 0.0)
    if session_hb > 0 and (now - session_hb) <= gemini_ax.WORKER_LIVE_TTL_SECONDS:
        return True
    hb = mcp._read_json(base / ".heartbeat.json") or {}
    hb_at = float(hb.get("at") or 0.0)
    hb_sid = hb.get("session_id")
    if hb_at > 0 and hb_sid in (None, sid) and (now - hb_at) <= gemini_ax.WORKER_LIVE_TTL_SECONDS:
        return True
    return False


def _log_dispatch(root, sid, result):
    log = Path(os.environ.get("DISPATCH_LOG") or (Path(root) / "dispatch.log"))
    log.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    target = sid if valid_id(sid) else "-"
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"{now}\t{target}\tclient\t{result} via={BACKEND}\n")


def enqueue(root, sid, text, request_id, *, cwd=None, name=None):
    if not valid_id(sid):
        raise ValueError("无效会话号")
    text_hash = mcp.digest(text)
    with _ledger(root, sid) as rows:
        _reconcile_rows(rows, sid, root=root)
        for row in rows:
            if row.get("id") == request_id:
                if row.get("hash") != text_hash:
                    raise ValueError("这次投递的编号已用于其他内容")
                return row["status"]
        resolved_cwd = cwd or _member_cwd(root, sid)
        task, status = mcp.enqueue(text, session_id=sid, request_id=request_id, cwd=resolved_cwd, name=name)
        rows.append({
            "id": request_id,
            "queue": task["id"],
            "status": status,
            "hash": text_hash,
        })
        _reconcile_rows(rows, sid, root=root)
        final_status = rows[-1]["status"]
        rows[:] = [r for r in rows[:-64] if r.get("status") == "queued"] + rows[-64:]
        return final_status


def _record_ledger_row(root, sid, request_id, text_hash, status, *, note=None, error=None):
    with _ledger(root, sid) as rows:
        for row in rows:
            if row.get("id") == request_id:
                if row.get("hash") and row.get("hash") != text_hash:
                    raise ValueError("这次投递的编号已用于其他内容")
                row["status"] = status
                if note:
                    row["note"] = note
                if error:
                    row["error"] = error
                return row["status"]
        entry = {
            "id": request_id,
            "status": status,
            "hash": text_hash,
            "via": "ax",
        }
        if note:
            entry["note"] = note
        if error:
            entry["error"] = error
        rows.append(entry)
        rows[:] = [r for r in rows[:-64] if r.get("status") == "queued"] + rows[-64:]
        return status


def send(root, sid, text, request_id, location="unknown", *, now=None, runner=None, state_dir=None, env=None):
    result = "failed"
    try:
        if not valid_id(sid):
            raise ValueError("无效会话号")
        if worker_alive(sid, now=now):
            result = enqueue(root, sid, text, request_id)
            return result

        chat_title = _member_chat_title(root, sid)
        if not chat_title:
            result = enqueue(root, sid, text, request_id)
            return result

        isolation_guard.check_desktop(NAME, env=env)
        text_hash = mcp.digest(text)
        now_ts = time.time() if now is None else float(now)

        if gemini_ax.has_pending(root, sid):
            gemini_ax.enqueue_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts)
            result = _record_ledger_row(root, sid, request_id, text_hash, "queued", note=gemini_ax.BUSY_QUEUED_NOTE)
            return result

        outcome = gemini_ax.deliver_text(text, expected_title=chat_title, runner=runner, env=env)
        code = outcome.get("code")
        if outcome.get("ok") and code == "delivered":
            gemini_ax.record_delivered_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts)
            result = _record_ledger_row(root, sid, request_id, text_hash, "delivered", note=gemini_ax.DELIVERED_NOTE)
            return result
        if code == "busy":
            gemini_ax.enqueue_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts)
            result = _record_ledger_row(root, sid, request_id, text_hash, "queued", note=gemini_ax.BUSY_QUEUED_NOTE)
            return result
        raise RuntimeError(str(outcome.get("reason") or "后台投递失败"))
    finally:
        _log_dispatch(root, sid, result)


def recall(root, sid, request_id):
    if not valid_id(sid):
        return "FAILED", "无效会话号"
    ax_verdict, ax_detail = gemini_ax.recall_ax(root, sid, request_id)
    if ax_verdict is not None:
        with _ledger(root, sid) as rows:
            row = next((r for r in rows if r.get("id") == request_id), None)
            if ax_verdict == "RECALLED" and row is not None:
                rows.remove(row)
            elif ax_verdict == "DELIVERED" and row is not None:
                row["status"] = "delivered"
        return ax_verdict, ax_detail
    with _ledger(root, sid) as rows:
        _reconcile_rows(rows, sid, root=root)
        row = next((r for r in rows if r.get("id") == request_id), None)
        if row is not None and row.get("status") != "queued":
            return "DELIVERED", "已经送到，撤不回了"
        verdict, detail = mcp.recall_task(request_id, session_id=sid)
        if verdict == "RECALLED" and row is not None:
            rows.remove(row)
        elif verdict == "DELIVERED" and row is not None:
            row["status"] = "delivered"
        return verdict, detail


def start(root, name, cwd, brief, model=None, effort=None):
    if not cwd or not Path(cwd).is_dir():
        raise ValueError("工作目录不存在，请重新选择文件夹")
    if availability() == "missing":
        raise ValueError("Gemini 桌面版没有安装，请先安装它")
    resolved = str(Path(cwd).resolve())
    mcp.install_local()
    sid = f"gm-{uuid.uuid4().hex[:12]}"
    mcp.register_session(sid, name=name, cwd=resolved, title=brief or name)
    if isinstance(brief, str) and brief.strip():
        send(root, sid, brief.strip(), f"init-{sid}", location="local")
    return sid


def stop(root, sid):
    if not valid_id(sid):
        return
    mcp.remove_session(sid)


def set_cwd(sid, cwd):
    """Point the session metadata at a new work folder. Tasks queued afterwards carry it."""
    if valid_id(sid):
        mcp.register_session(sid, cwd=str(Path(cwd).resolve()))


def _task_messages(stream, task):
    seq = int(task.get("seq") or 0)
    if seq <= 0 or task.get("status") == "inbox":
        return []
    entries = []
    prompt = str(task.get("prompt") or task.get("text") or "").strip()
    user_time = task.get("claimed_at_iso") or task.get("created_at_iso")
    if prompt:
        entries.append((
            seq, 0,
            dict(id=f"{stream}:{seq}:0", time=user_time, role="user", type="text", text=prompt),
        ))
    sub = 1
    for prog in task.get("progress") or []:
        if not isinstance(prog, dict):
            continue
        msg = str(prog.get("message") or "").strip()
        if not msg:
            continue
        entries.append((
            seq, sub,
            dict(id=f"{stream}:{seq}:{sub}", time=prog.get("at_iso"), role="assistant", type="text", text=f"▸ {msg}"),
        ))
        sub += 1
    status = task.get("status")
    if status in ("done", "failed"):
        body = str(task.get("result") or "").strip() if status == "done" else (
            f"执行失败：{task.get('error') or task.get('result') or '未知错误'}"
        )
        if body:
            item = dict(
                id=f"{stream}:{seq}:{sub}",
                time=task.get("completed_at_iso"),
                role="assistant",
                type="text",
                text=body,
            )
            if task.get("files"):
                item["files"] = task["files"]
            entries.append((seq, sub, item))
    return entries


def page(sid, after=None, before=None, limit=200):
    if not 1 <= limit <= 200 or (after is not None and before is not None):
        raise ValueError("分页参数无效")
    if not valid_id(sid):
        raise ValueError("会话号无效")
    stream = hashlib.sha256((f"{BACKEND}:{sid}").encode("utf-8")).hexdigest()[:24]
    pos, changed = parse_cursor(after or before, stream) if (after or before) else ((0, -1), False)
    if before and changed:
        raise ValueError("较早记录的游标已失效")
    tasks = mcp.list_tasks(states=("inflight", "done", "failed"), session_id=sid)
    all_items = []
    for task in tasks:
        all_items.extend(_task_messages(stream, task))
    all_items.sort(key=lambda entry: (entry[0], entry[1]))

    forward = bool(after and not changed)
    if forward:
        inclusive = pos[1] == -1
        filtered = [entry for entry in all_items if (entry[0], entry[1]) >= pos] if inclusive else [
            entry for entry in all_items if (entry[0], entry[1]) > pos
        ]
        picked = filtered[:limit]
        has_more = len(filtered) > limit
    elif before:
        filtered = [entry for entry in all_items if (entry[0], entry[1]) < pos]
        has_more = len(filtered) > limit
        picked = filtered[-limit:]
    else:
        has_more = len(all_items) > limit
        picked = all_items[-limit:]

    messages = [entry[2] for entry in picked]
    last = messages[-1]["id"] if messages else (after if forward else f"{stream}:0:-1")
    if changed:
        messages.insert(0, dict(
            id=f"{stream}:notice", time=None, role="assistant", type="notice", text="从这里起是新的一段对话",
        ))
    first = picked[0][2]["id"] if picked else None
    created = min((float(t.get("created_at") or 0) for t in tasks), default=None)
    return dict(
        messages=messages,
        after=None if before else last,
        before=first,
        has_more=has_more,
        switched=changed,
        vendor="gemini",
        record_created=created,
    )


def read(root, sid, after, before, limit):
    result = page(sid, after=after, before=before, limit=limit)
    result["desktop_receipts"] = receipts(root, sid)
    return result


def activity(sid, *, row=None, now=None, runner=None, state_dir=None, env=None):
    if not valid_id(sid):
        return None
    mcp_state = mcp.session_activity(sid, now=now)
    if mcp_state and mcp_state.get("status") == "busy":
        return mcp_state

    has_bound_title = bool(isinstance(row, dict) and str(row.get("gemini_chat_title") or "").strip())
    if has_bound_title or runner is not None:
        if availability() != "running":
            return {"status": "offline", "basis": "ax"}
        if not isolation_guard.is_test_isolated(env=env):
            probe = gemini_ax.probe_status(
                max_age=gemini_ax.ACTIVITY_CACHE_TTL_SECONDS,
                now=now,
                runner=runner,
                state_dir=state_dir,
                env=env,
            )
            status = probe.get("status")
            now_ts = int(probe.get("at") or (time.time() if now is None else float(now)))
            if status == "busy":
                return {"status": "busy", "since": now_ts, "basis": "ax"}
            if status == "offline":
                return {"status": "offline", "basis": "ax"}
            if status == "idle":
                since = int((mcp_state or {}).get("since") or now_ts)
                return {"status": "idle", "since": since, "basis": "ax"}
    return mcp_state
