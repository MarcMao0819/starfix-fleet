"""Queue against the local socket and verify a fresh user item in the target thread."""
import fcntl
import hashlib
import json
import os
import uuid
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import fleet_features
from sessions import codex_desktop as desk


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def position(sid):
    path = desk.rollout(sid)
    if path:
        return "rollout", path.stat().st_size
    try:
        with desk.database(desk.HISTORY) as conn:
            last = conn.execute("SELECT max(rollout_ordinal) FROM thread_items WHERE thread_id=?",
                                (sid,)).fetchone()[0]
        return "history", last if last is not None else -1
    except desk.READ_ERRORS:
        return None, None


def observed(sid, source, start):
    if source == "history":
        with desk.database(desk.HISTORY) as conn:
            rows = conn.execute("""SELECT rollout_ordinal,item_json FROM thread_items
                WHERE thread_id=? AND item_type='userMessage' AND rollout_ordinal>?
                ORDER BY rollout_ordinal""", (sid, start))
            return [(n, digest(desk.user_text(json.loads(raw)))) for n, raw in rows]
    path = desk.rollout(sid)
    found = []
    if path and source == "rollout":
        with path.open("rb") as handle:
            handle.seek(start)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break
                start += len(raw)
                row = json.loads(raw)
                item = row.get("payload") or {}
                if row.get("type") == "response_item" and item.get("role") == "user":
                    text = "\n".join(p["text"] for p in item.get("content", []) if p.get("type") == "input_text")
                    found.append((start, digest(text)))
    return found


@contextmanager
def ledger(root, sid):
    directory = Path(root) / ".codex-desktop-receipts"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / (sid + ".json")
    with (directory / (sid + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = json.loads(path.read_text()) if path.exists() else []
        previous = list(map(dict, rows))
        yield rows
        if previous != rows:
            with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as tmp:
                json.dump(rows, tmp)
            os.replace(tmp.name, path)


def reconcile(rows, sid):
    for source in ("history", "rollout"):
        waiting = [r for r in rows if r["status"] == "queued" and r["source"] == source]
        if not waiting:
            continue
        try:
            fresh = observed(sid, source, min(r["mark"] for r in waiting))
        except (*desk.READ_ERRORS, ValueError):
            continue
        for ordinal, fingerprint in fresh:
            for row in waiting:
                if ordinal > row["mark"] and row["hash"] == fingerprint:
                    row["status"] = "delivered"
                    waiting.remove(row)
                    break
        if fresh:
            for row in waiting:
                row["mark"] = max(row["mark"], fresh[-1][0])


def receipts(root, sid):
    if not desk.valid_id(sid) or not (Path(root) / ".codex-desktop-receipts" / (sid + ".json")).exists():
        return []
    with ledger(root, sid) as rows:
        reconcile(rows, sid)
        result = [{"id": r["id"], "status": r["status"]} for r in rows[-64:]]
    from fleet_recall import desktop_status
    for row in result:
        if row["status"] == "delivered":
            desktop_status(root, desk.BACKEND, sid, row["id"], row["status"])
    return result


def enqueue(root, sid, text, request_id):
    if not desk.valid_id(sid):
        raise ValueError("无效会话号")
    with ledger(root, sid) as rows:
        reconcile(rows, sid)
        for row in rows:
            if row["id"] == request_id:
                if row["hash"] != digest(text):
                    raise ValueError("这次投递的编号已用于其他内容")
                return row["status"]
        source, mark = position(sid)
        client_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"starfix:{sid}:{request_id}"))
        with desk.control() as api:
            reply = api.call("thread/queue/add", threadId=sid, clientUserMessageId=client_id,
                             input=[{"type": "text", "text": text}]).get("queuedSubmission") or {}
        if not desk.valid_id(reply.get("id")) or reply.get("clientUserMessageId") != client_id:
            raise ValueError("未取得目标会话的排队号")
        rows.append(dict(id=request_id, queue=reply["id"], status="queued", source=source, mark=mark, hash=digest(text)))
        reconcile(rows, sid)
        result = rows[-1]["status"]
        rows[:] = [r for r in rows[:-64] if r["status"] == "queued"] + rows[-64:]
    return result


import subprocess
import sys
import threading

_ORIG_CONTROL = desk.control


def resume_local_queue(sid):
    # The durable queue is already acknowledged. A different desktop writer may own this thread.
    try:
        with desk.control() as api:
            thread = api.call("thread/read", threadId=sid, includeTurns=False)["thread"]
            if (thread.get("id") == sid and thread.get("threadSource") == desk.LOCAL_SOURCE
                    and thread.get("status", {}).get("type") == "notLoaded"):
                api.call("thread/resume", threadId=sid)
    except Exception:
        # Preserve the queue receipt if the server is busy or the current writer already resumed it.
        return


def _start_local_resume(sid):
    if desk.control is _ORIG_CONTROL:
        try:
            subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).resolve()), "--resume-local", sid],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
            )
            return
        except OSError:
            pass
    worker = threading.Thread(target=resume_local_queue, args=(sid,), daemon=True)
    worker.start()
    worker.join(timeout=0.05)


def send(root, sid, text, request_id, location="unknown"):
    result = "failed"
    should_resume = False
    try:
        result = enqueue(root, sid, text, request_id)
        should_resume = (
            result == "queued"
            and location == "local"
            and fleet_features.choice("resumeQueue") is not False
        )
    finally:
        log = Path(os.environ.get("DISPATCH_LOG") or Path(root) / "dispatch.log")
        log.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with log.open("a") as f:
            f.write(f"{now}\t{sid if desk.valid_id(sid) else '-'}\tclient\t{result} via=codex-desktop\n")
    if should_resume:
        _start_local_resume(sid)
    return result


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--resume-local":
        resume_local_queue(sys.argv[2])
