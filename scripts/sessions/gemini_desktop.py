"""Gemini desktop integration backed by the local Starfix MCP task queue and background AX delivery."""

import fcntl
import hashlib
import json
import os
import sys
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

MCP_LEASE_RECLAIMED_NOTE = "已送到会话（租约已回收，待重新认领）"
MCP_TASK_CLEARED_ERROR = "该排队任务已被清理"
MCP_SESSION_CLEARED_ERROR = "会话已清理，未认领的排队任务已取消"
MCP_QUEUE_UNREADABLE_NOTE = "暂不可读：本地任务队列无法读取，仅见旧排队记录"


def valid_id(value):
    return mcp.valid_session_id(value)


def valid_request_id(value):
    return mcp.valid_task_id(value)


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


def _mcp_task_claimed(task):
    if not isinstance(task, dict):
        return False
    if task.get("status") in ("inflight", "done", "failed"):
        return True
    if task.get("claimed_at") is not None:
        return True
    try:
        return int(task.get("attempts") or 0) > 0
    except (TypeError, ValueError):
        return False


def _mcp_task_state(task):
    """Single rule for MCP delivery state shared by receipts() and receipt()."""
    if _mcp_task_claimed(task):
        if task.get("status") == "inbox":
            return "delivered", MCP_LEASE_RECLAIMED_NOTE
        return "delivered", gemini_ax.DELIVERED_NOTE
    return "queued", None


def _mcp_task_hash(task):
    if not isinstance(task, dict):
        return None
    if task.get("hash"):
        return str(task["hash"])
    body = task.get("text") if task.get("text") is not None else task.get("prompt")
    if isinstance(body, str):
        return mcp.digest(body)
    return None


def _inspect_mcp_tasks(root, sid, *, env=None, now=None):
    if root is not None and not _can_read_mcp_queue(root, env=env):
        return "unreadable", []
    state, tasks = mcp.inspect_tasks(session_id=sid, now=now)
    return state, list(tasks or [])


def _eval_mcp_status(row_status, matched, mcp_state, *, has_queue=False, existing_note=None, existing_error=None):
    """Unified MCP receipt verdict shared by receipt(), receipts(), enqueue(), and send()."""
    if matched is not None:
        new_status, new_note = _mcp_task_state(matched)
        return new_status, new_note, None, False
    if row_status == "delivered":
        return "delivered", existing_note or gemini_ax.DELIVERED_NOTE, None, False
    if row_status == "failed":
        return "failed", existing_note, existing_error, False
    if row_status == "queued" and has_queue:
        if mcp_state == "readable":
            return "failed", MCP_TASK_CLEARED_ERROR, MCP_TASK_CLEARED_ERROR, False
        return "unconfirmed", MCP_QUEUE_UNREADABLE_NOTE, None, True
    return row_status, existing_note, existing_error, False


def classify_missing_queued(root, sid, *, env=None, now=None):
    """Classify a queued receipt absent from AX/ledger/MCP into cleared vs unreadable."""
    mcp_state, _ = _inspect_mcp_tasks(root, sid, env=env, now=now)
    if mcp_state == "readable" and gemini_ax.queue_file_readable(root, sid):
        return {"status": "failed", "error": MCP_TASK_CLEARED_ERROR}
    return {"status": "unconfirmed", "note": MCP_QUEUE_UNREADABLE_NOTE}


def _reconcile_rows(rows, sid, root=None, *, env=None, now=None):
    unconfirmed_ids = set()
    candidates = [r for r in rows if r.get("status") in ("queued", "delivered")]
    if not candidates:
        return unconfirmed_ids
    ax_by_id = {}
    ax_readable = True
    if root is not None:
        ax_readable = gemini_ax.queue_file_readable(root, sid)
        for item in gemini_ax.all_queue_receipts(root, sid):
            ax_by_id[item["id"]] = item
    mcp_candidates = [
        r for r in candidates
        if r.get("via") != "ax" and r.get("id") not in ax_by_id
    ]
    mcp_state, tasks = _inspect_mcp_tasks(root, sid, env=env, now=now) if mcp_candidates else ("skipped", [])
    by_req = {t.get("request_id"): t for t in tasks if t.get("request_id")}
    by_id = {t.get("id"): t for t in tasks if t.get("id")}
    for row in candidates:
        rid = row.get("id")
        ax_item = ax_by_id.get(rid)
        if ax_item is not None:
            if row.get("status") == "queued" and ax_item.get("status") != "queued":
                row["status"] = ax_item["status"]
                if ax_item.get("note"):
                    row["note"] = ax_item["note"]
                if ax_item.get("error"):
                    row["error"] = ax_item["error"]
            elif row.get("status") == "queued" and ax_item.get("note"):
                row["note"] = ax_item["note"]
            continue
        if row.get("via") == "ax":
            if row.get("status") == "queued" and not ax_readable and rid:
                unconfirmed_ids.add(rid)
            continue
        matched = by_req.get(rid) or (by_id.get(row.get("queue")) if row.get("queue") else None)
        new_status, new_note, new_error, is_unconfirmed = _eval_mcp_status(
            row.get("status"),
            matched,
            mcp_state,
            has_queue=bool(row.get("queue")),
            existing_note=row.get("note"),
            existing_error=row.get("error"),
        )
        if is_unconfirmed:
            if rid:
                unconfirmed_ids.add(rid)
            continue
        row["status"] = new_status
        if new_note:
            row["note"] = new_note
        else:
            row.pop("note", None)
        if new_error:
            row["error"] = new_error
        elif new_status == "delivered":
            row.pop("error", None)
    return unconfirmed_ids


def _sync_ax_ledger(root, sid, extra_items=None):
    by_id = {}
    for item in (extra_items or ()):
        if isinstance(item, dict) and item.get("id"):
            by_id[item["id"]] = item
    for item in gemini_ax.all_queue_receipts(root, sid):
        by_id[item["id"]] = item
    if not by_id:
        return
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
                if row.get("status") in ("delivered", "failed") and item.get("status") == "queued":
                    continue
                row["status"] = item["status"]
                if item.get("note"):
                    row["note"] = item["note"]
                if item.get("error"):
                    row["error"] = item["error"]
        rows[:] = [r for r in rows[:-64] if r.get("status") == "queued"] + rows[-64:]
    from fleet_recall import desktop_status
    for rid, item in by_id.items():
        st = item.get("status")
        if st == "delivered":
            desktop_status(root, BACKEND, sid, rid, "delivered")
        elif st == "failed":
            desktop_status(root, BACKEND, sid, rid, "failed", reason=item.get("error") or item.get("note"))


def drain_ax_queue(root, sid, *, now=None, runner=None, state_dir=None, env=None):
    """Drain at most one pending background AX message for this session if idle."""
    if not valid_id(sid):
        return {"probed": False, "sent": 0, "expired": 0, "remaining": 0}
    settled = []
    outcome = gemini_ax.drain_queue(
        root, sid, now=now, runner=runner, state_dir=state_dir, env=env, settled_out=settled,
    )
    _sync_ax_ledger(root, sid, extra_items=settled)
    return outcome


def drain_pending_queues(root, *, now=None, runner=None, state_dir=None, env=None, log=None):
    """One pass of the board's background drain: only sessions with a queued message are touched.

    Each session's drain keeps its own next_poll_at and backoff; one session's error is logged and
    the pass goes on. An empty queue directory starts no osascript.
    """
    directory = Path(root) / ".gemini-ax-queue"
    if not directory.is_dir():
        return {}
    outcomes = {}
    for path in sorted(directory.glob("*.json")):
        sid = path.stem
        if not valid_id(sid) or not gemini_ax.has_pending(root, sid):
            continue
        try:
            outcomes[sid] = drain_ax_queue(root, sid, now=now, runner=runner, state_dir=state_dir, env=env)
        except Exception as error:  # one member must not stop the pass
            line = f"gemini-ax-drain {sid}: {type(error).__name__}: {error}"
            if log is not None:
                log(line)
            else:
                print(line, file=sys.stderr, flush=True)
    return outcomes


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
        unconfirmed_ids = _reconcile_rows(rows, sid, root=root, env=env, now=now)
        result = []
        for r in rows[-64:]:
            if r.get("id") in unconfirmed_ids and r.get("status") == "queued":
                result.append({"id": r["id"], "status": "unconfirmed", "note": MCP_QUEUE_UNREADABLE_NOTE})
                continue
            entry = {"id": r["id"], "status": r["status"]}
            if r.get("note"):
                entry["note"] = r["note"]
            if r.get("error"):
                entry["error"] = r["error"]
            result.append(entry)
    from fleet_recall import desktop_status
    for row in result:
        st = row["status"]
        if st == "delivered":
            desktop_status(root, BACKEND, sid, row["id"], "delivered")
        elif st == "failed":
            desktop_status(root, BACKEND, sid, row["id"], "failed", reason=row.get("error") or row.get("note"))
    return result


def _read_ledger_rows(root, sid):
    path = Path(root) / ".gemini-desktop-receipts" / f"{sid}.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [dict(r) for r in loaded if isinstance(r, dict)] if isinstance(loaded, list) else []


def _can_read_mcp_queue(root, env=None):
    source = dict(os.environ if env is None else env, FLEET_HOME=str(root))
    from lib import isolation_guard as lib_guard
    if not lib_guard.is_test_instance(source):
        return True
    return lib_guard.record_path(mcp.queue_root(), env=source) is not None


def receipt(root, sid, request_id, *, env=None, now=None):
    """Read-only lookup of a single delivery receipt from existing queues and ledgers."""
    if not valid_id(sid):
        raise ValueError("无效会话号")
    if not valid_request_id(request_id):
        raise ValueError("投递编号格式无效")

    ax_item = gemini_ax.queue_receipt(root, sid, request_id)
    if ax_item is not None:
        return ax_item

    ledger_row = next((row for row in reversed(_read_ledger_rows(root, sid)) if row.get("id") == request_id), None)
    if ledger_row is not None:
        status = ledger_row.get("status", "queued")
        entry = {"id": request_id, "status": status}
        if ledger_row.get("note"):
            entry["note"] = ledger_row["note"]
        if ledger_row.get("error"):
            entry["error"] = ledger_row["error"]
        if ledger_row.get("via") == "ax":
            if status == "queued" and not gemini_ax.queue_file_readable(root, sid):
                return {"id": request_id, "status": "unconfirmed", "note": MCP_QUEUE_UNREADABLE_NOTE}
            return entry
        if status in ("queued", "delivered"):
            mcp_state, tasks = _inspect_mcp_tasks(root, sid, env=env, now=now)
            matched = next(
                (t for t in tasks if t.get("request_id") == request_id
                 or (ledger_row.get("queue") and t.get("id") == ledger_row.get("queue"))),
                None,
            )
            new_status, new_note, new_error, _ = _eval_mcp_status(
                status,
                matched,
                mcp_state,
                has_queue=True,
                existing_note=ledger_row.get("note"),
                existing_error=ledger_row.get("error"),
            )
            out = {"id": request_id, "status": new_status}
            if new_note:
                out["note"] = new_note
            if new_error:
                out["error"] = new_error
            return out
        return entry

    _, tasks = _inspect_mcp_tasks(root, sid, env=env, now=now)
    matched = next((t for t in tasks if t.get("request_id") == request_id), None)
    if matched is not None:
        new_status, new_note = _mcp_task_state(matched)
        entry = {"id": request_id, "status": new_status}
        if new_note:
            entry["note"] = new_note
        return entry

    return None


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
    normalized = gemini_ax.normalize_chat_title(title) if isinstance(title, str) else ""
    return normalized or None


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
    if not valid_request_id(request_id):
        raise ValueError("投递编号格式无效")
    text_hash = mcp.digest(text)
    with _ledger(root, sid) as rows:
        unconfirmed_ids = _reconcile_rows(rows, sid, root=root)
        for row in rows:
            if row.get("id") == request_id:
                if row.get("hash") != text_hash:
                    raise ValueError("这次投递的编号已用于其他内容")
                if row.get("status") == "failed":
                    raise RuntimeError(str(row.get("error") or row.get("note") or "该投递号已失败，请换新编号重发"))
                if row.get("status") == "delivered":
                    return "already_delivered"
                if request_id in unconfirmed_ids and row.get("status") == "queued":
                    return "unconfirmed"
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


def _existing_mcp_before_ax(root, sid, request_id, text_hash, *, env=None, now=None):
    """Check native MCP tasks (and non-AX ledger rows) before switching from MCP to AX."""
    ledger_row = next(
        (r for r in reversed(_read_ledger_rows(root, sid)) if r.get("id") == request_id and r.get("via") != "ax"),
        None,
    )
    mcp_state, tasks = _inspect_mcp_tasks(root, sid, env=env, now=now)
    matched = next(
        (t for t in tasks if t.get("request_id") == request_id
         or (ledger_row and ledger_row.get("queue") and t.get("id") == ledger_row.get("queue"))),
        None,
    )
    if matched is not None:
        task_hash = _mcp_task_hash(matched)
        if task_hash and task_hash != text_hash:
            raise ValueError("这次投递的编号已用于其他内容")
        new_status, new_note = _mcp_task_state(matched)
        if new_status == "delivered":
            if ledger_row is not None and ledger_row.get("status") == "queued":
                with _ledger(root, sid) as rows:
                    for row in rows:
                        if row.get("id") == request_id and row.get("via") != "ax":
                            row["status"] = "delivered"
                            if new_note:
                                row["note"] = new_note
                            row.pop("error", None)
                            break
            return "already_delivered"
        return "queued"
    if ledger_row is not None:
        if ledger_row.get("hash") and ledger_row.get("hash") != text_hash:
            raise ValueError("这次投递的编号已用于其他内容")
        new_status, new_note, new_error, _ = _eval_mcp_status(
            ledger_row.get("status"),
            None,
            mcp_state,
            has_queue=bool(ledger_row.get("queue")),
            existing_note=ledger_row.get("note"),
            existing_error=ledger_row.get("error"),
        )
        if new_status == "delivered":
            return "already_delivered"
        if new_status == "failed":
            raise RuntimeError(str(new_error or new_note or "该投递号已失败，请换新编号重发"))
        if new_status == "unconfirmed":
            return "unconfirmed"
        return new_status
    return None


def _existing_ax_record(root, sid, request_id):
    ax_item = gemini_ax.find_queue_item(root, sid, request_id)
    if ax_item is not None:
        return ax_item
    for row in reversed(_read_ledger_rows(root, sid)):
        if row.get("id") == request_id:
            return row
    return None


def _resolve_existing_record(existing, text_hash):
    if existing is None:
        return None
    if existing.get("hash") and existing.get("hash") != text_hash:
        raise ValueError("这次投递的编号已用于其他内容")
    status = existing.get("status")
    if status == "delivered":
        return "already_delivered"
    if status == "queued":
        return "queued"
    if status == "failed":
        reason = str(existing.get("error") or existing.get("note") or "").strip()
        raise RuntimeError(reason or "该投递号已失败，请换新编号重发")
    return None


def _record_ledger_row(root, sid, request_id, text_hash, status, *, note=None, error=None):
    with _ledger(root, sid) as rows:
        for row in rows:
            if row.get("id") == request_id:
                if row.get("hash") and row.get("hash") != text_hash:
                    raise ValueError("这次投递的编号已用于其他内容")
                if row.get("status") in ("delivered", "failed") and status == "queued":
                    return row["status"]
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


def _settle_enqueued_entry(root, sid, request_id, text_hash, entry, fallback_note):
    status = entry.get("status")
    if status == "delivered":
        _record_ledger_row(root, sid, request_id, text_hash, "delivered", note=entry.get("note") or gemini_ax.DELIVERED_NOTE)
        return "already_delivered"
    if status == "failed":
        reason = str(entry.get("error") or entry.get("note") or "").strip() or "该投递号已失败，请换新编号重发"
        _record_ledger_row(root, sid, request_id, text_hash, "failed", note=reason, error=reason)
        raise RuntimeError(reason)
    return _record_ledger_row(
        root, sid, request_id, text_hash, "queued",
        note=entry.get("note") or fallback_note,
    )


def _is_starfix_self(env=None, request_id=None):
    """True when the send was launched by Starfix's own app delivery path for this request."""
    source = os.environ if env is None else env
    env_id = source.get("FLEET_DELIVERY_ID")
    return (
        source.get("FLEET_DISPATCH_SOURCE") == "client"
        and valid_request_id(env_id)
        and env_id == request_id
    )


def send(
    root, sid, text, request_id, location="unknown", *,
    now=None, runner=None, state_dir=None, env=None, allow_board_relay=None,
):
    result = "failed"
    try:
        if not valid_id(sid):
            raise ValueError("无效会话号")
        if not valid_request_id(request_id):
            raise ValueError("投递编号格式无效")
        if worker_alive(sid, now=now):
            result = enqueue(root, sid, text, request_id)
            return result

        chat_title = _member_chat_title(root, sid)
        if not chat_title:
            result = enqueue(root, sid, text, request_id)
            return result

        text_hash = mcp.digest(text)
        mcp_existing = _existing_mcp_before_ax(root, sid, request_id, text_hash, env=env, now=now)
        if mcp_existing is not None:
            result = mcp_existing
            return result

        isolation_guard.check_desktop(NAME, env=env)
        existing_status = _resolve_existing_record(_existing_ax_record(root, sid, request_id), text_hash)
        if existing_status is not None:
            result = existing_status
            return result
        now_ts = time.time() if now is None else float(now)

        if gemini_ax.has_pending(root, sid):
            entry = gemini_ax.enqueue_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts)
            result = _settle_enqueued_entry(root, sid, request_id, text_hash, entry, gemini_ax.BUSY_QUEUED_NOTE)
            return result

        outcome = gemini_ax.deliver_text(
            text, expected_title=chat_title, runner=runner,
            staging_dir=gemini_ax.default_state_dir(state_dir) / "tmp", env=env,
        )
        code = outcome.get("code")
        if outcome.get("ok") and code == "delivered":
            gemini_ax.record_delivered_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts)
            result = _record_ledger_row(root, sid, request_id, text_hash, "delivered", note=gemini_ax.DELIVERED_NOTE)
            return result
        if code == "busy":
            entry = gemini_ax.enqueue_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts)
            result = _settle_enqueued_entry(root, sid, request_id, text_hash, entry, gemini_ax.BUSY_QUEUED_NOTE)
            return result
        if code == "hidden":
            entry = gemini_ax.enqueue_ax(root, sid, text, request_id, expected_title=chat_title, now=now_ts, hidden=True)
            result = _settle_enqueued_entry(root, sid, request_id, text_hash, entry, gemini_ax.HIDDEN_QUEUED_NOTE)
            return result
        if code == "permission_denied":
            relay = (not _is_starfix_self(env, request_id)) if allow_board_relay is None else bool(allow_board_relay)
            if relay:
                entry = gemini_ax.enqueue_ax(
                    root, sid, text, request_id, expected_title=chat_title, now=now_ts, wait="board",
                )
                result = _settle_enqueued_entry(root, sid, request_id, text_hash, entry, gemini_ax.BOARD_QUEUED_NOTE)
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
            if row.get("status") == "failed":
                return "FAILED", str(row.get("error") or row.get("note") or "该消息已结束，无法撤回")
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


def _normalize_task_refs(items):
    """Normalize list of request_ids or {'request_id': ..., 'id': ...} dicts."""
    by_req = {}
    task_ids = set()
    req_ids = set()
    for item in (items or ()):
        if isinstance(item, dict):
            rid = str(item["request_id"]) if item.get("request_id") else None
            tid = str(item["id"]) if item.get("id") else None
        elif isinstance(item, str) and item:
            rid, tid = item, None
        else:
            continue
        if rid:
            req_ids.add(rid)
            bucket = by_req.setdefault(rid, set())
            if tid:
                bucket.add(tid)
        if tid:
            task_ids.add(tid)
    return req_ids, task_ids, by_req


def _mcp_ref_matches_row(row, req_ids, task_ids, by_req):
    rid = row.get("id")
    queue_id = row.get("queue")
    if queue_id:
        if task_ids:
            return queue_id in task_ids
        return rid in req_ids
    if rid not in req_ids:
        return False
    expected_tids = by_req.get(rid) or set()
    return not expected_tids


def settle_removed_mcp_tasks(
    root,
    sid,
    *,
    removed_unclaimed=None,
    preserved_claimed=None,
    ax_failed_ids=None,
    reason=MCP_SESSION_CLEARED_ERROR,
):
    """Settle only explicitly removed unclaimed tasks as failed and reclaimed claimed tasks as delivered."""
    if not valid_id(sid):
        return []
    unclaimed_reqs, unclaimed_tids, unclaimed_by_req = _normalize_task_refs(removed_unclaimed)
    claimed_reqs, claimed_tids, claimed_by_req = _normalize_task_refs(preserved_claimed)
    ax_reqs = {str(rid) for rid in (ax_failed_ids or ()) if rid}
    if not unclaimed_reqs and not unclaimed_tids and not claimed_reqs and not claimed_tids and not ax_reqs:
        return []

    failed_for_shared = set()
    delivered_for_shared = set()
    ledger_seen_reqs = set()

    receipt_file = Path(root) / ".gemini-desktop-receipts" / f"{sid}.json"
    if receipt_file.exists():
        with _ledger(root, sid) as rows:
            for row in rows:
                rid = row.get("id")
                if rid:
                    ledger_seen_reqs.add(str(rid))
                if row.get("via") == "ax":
                    if rid and str(rid) in ax_reqs:
                        if row.get("status") == "queued":
                            row["status"] = "failed"
                            row["error"] = reason
                            row["note"] = reason
                            failed_for_shared.add(str(rid))
                        elif row.get("status") == "failed":
                            if not row.get("error"):
                                row["error"] = reason
                                row["note"] = reason
                            failed_for_shared.add(str(rid))
                    continue
                if _mcp_ref_matches_row(row, claimed_reqs, claimed_tids, claimed_by_req):
                    row["status"] = "delivered"
                    row["note"] = gemini_ax.DELIVERED_NOTE
                    row.pop("error", None)
                    if rid:
                        delivered_for_shared.add(str(rid))
                    continue
                if _mcp_ref_matches_row(row, unclaimed_reqs, unclaimed_tids, unclaimed_by_req):
                    if row.get("status") == "queued":
                        row["status"] = "failed"
                        row["error"] = reason
                        row["note"] = reason
                        if rid:
                            failed_for_shared.add(str(rid))
                    elif row.get("status") == "failed":
                        if not row.get("error"):
                            row["error"] = reason
                            row["note"] = reason
                        if rid:
                            failed_for_shared.add(str(rid))
            rows[:] = [r for r in rows[:-64] if r.get("status") == "queued"] + rows[-64:]

    for rid in ax_reqs:
        if rid not in ledger_seen_reqs:
            failed_for_shared.add(rid)
    for rid in claimed_reqs:
        if rid not in ledger_seen_reqs:
            delivered_for_shared.add(rid)
    for rid in unclaimed_reqs:
        if rid not in ledger_seen_reqs:
            failed_for_shared.add(rid)
    failed_for_shared -= delivered_for_shared

    from fleet_recall import desktop_status
    for rid in sorted(delivered_for_shared):
        desktop_status(root, BACKEND, sid, rid, "delivered")
    for rid in sorted(failed_for_shared):
        desktop_status(root, BACKEND, sid, rid, "failed", reason=reason)
    return sorted(failed_for_shared | delivered_for_shared)


def settle_cleared_mcp_tasks(root, sid, request_ids=None, *, reason=MCP_SESSION_CLEARED_ERROR):
    """Compatibility wrapper settling only explicitly named cleared unclaimed tasks (never bulk-failing empty sets)."""
    if not request_ids:
        return []
    return settle_removed_mcp_tasks(root, sid, removed_unclaimed=request_ids, reason=reason)


def stop(root, sid):
    if not valid_id(sid):
        return
    ax_failed = gemini_ax.fail_pending_ax(root, sid, MCP_SESSION_CLEARED_ERROR)
    info = mcp.remove_session(sid, _sync_fleet=False)
    settle_removed_mcp_tasks(
        root,
        sid,
        removed_unclaimed=info.get("removed_unclaimed") or (),
        preserved_claimed=info.get("preserved_claimed") or (),
        ax_failed_ids=ax_failed,
        reason=MCP_SESSION_CLEARED_ERROR,
    )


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

    has_bound_title = bool(isinstance(row, dict) and gemini_ax.normalize_chat_title(row.get("gemini_chat_title")))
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
            if status in ("permission_denied", "hidden"):
                # The window cannot be read: keep the queue's own state (none when there is none) and say why.
                hint = gemini_ax.PERMISSION_HINT if status == "permission_denied" else gemini_ax.HIDDEN_ERROR
                return dict(mcp_state or {"status": None}, basis="ax", ax_error=status, hint=hint)
    return mcp_state
