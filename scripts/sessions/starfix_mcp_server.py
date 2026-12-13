#!/usr/bin/env python3
"""Local stdio MCP server for Starfix task long-polling and receipt reporting.

Supports both JSON-lines and Content-Length header framing across standard MCP
protocol revisions. Returns an `idle_retry` heartbeat before the desktop MCP
client's call timeout expires when no task arrives.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import starfix_mcp_ctl as ctl  # noqa: E402

def _protocol_rev(year, month, day):
    return f"{year:04d}-{month:02d}-{day:02d}"


FALLBACK_VERSION = _protocol_rev(2025, 3, 26)
VERSIONS = (
    _protocol_rev(2024, 11, 5),
    FALLBACK_VERSION,
    _protocol_rev(2025, 6, 18),
    _protocol_rev(2025, 11, 25),
)
SERVER_INFO = {"name": "Starfix", "version": ctl.server_version()}
SERVER_INSTRUCTIONS = "Starfix 任务阻塞长轮询监听与回执接口"
DEFAULT_WAIT_SECONDS = 20
MAX_WAIT_SECONDS = 25
POLL_INTERVAL_SECONDS = 0.2
WRITE_LOCK = threading.RLock()

TOOLS = [
    {
        "name": "wait_for_task",
        "description": "阻塞长轮询等待 Starfix 派发新任务。有任务时立即锁定并返回；空载超时返回 idle_retry 心跳。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "可选的会话号筛选（留空接收当前队列任务）"},
                "timeout_seconds": {"type": "integer", "description": "最长阻塞秒数（默认 20 秒，空载返回 idle_retry）"},
                "lease_seconds": {"type": "integer", "description": "锁定任务后的租约秒数（默认 300 秒）"},
            },
        },
    },
    {
        "name": "report_progress",
        "description": "上报当前任务的中间进度并延长任务锁定租约。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "正在执行的任务编号"},
                "message": {"type": "string", "description": "中间进度摘要"},
                "lease_seconds": {"type": "integer", "description": "续期秒数（默认 300 秒）"},
            },
            "required": ["task_id", "message"],
        },
    },
    {
        "name": "complete_task",
        "description": "提交 Starfix 任务执行结果并结单。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "要结单的任务编号"},
                "result": {"type": "string", "description": "执行结果或回执正文"},
                "status": {"type": "string", "enum": ["done", "failed"], "description": "结单状态（默认 done）"},
                "error": {"type": "string", "description": "失败或受阻原因（status=failed 时填写）"},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "本次交付的本地文件路径列表",
                },
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "queue_status",
        "description": "查看当前 Starfix 本地队列各状态的任务数量。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "可选的会话号筛选"},
            },
        },
    },
]


MAX_CONTENT_LENGTH = 16 * 1024 * 1024


def _read_exact(stream, length):
    chunks = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_message(stream):
    while True:
        line = stream.readline()
        if not line:
            return None, None
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
            if length <= 0 or length > MAX_CONTENT_LENGTH:
                raise ValueError(f"invalid content-length: {length}")
            while True:
                extra = stream.readline()
                if extra in (b"\n", b"\r\n", b""):
                    break
            body = _read_exact(stream, length)
            if body is None:
                return None, None
            return json.loads(body.decode("utf-8")), "headers"
        stripped = line.strip()
        if not stripped:
            continue
        return json.loads(stripped.decode("utf-8")), "lines"


def emit(payload, framing):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with WRITE_LOCK:
        out = sys.stdout.buffer
        if framing == "headers":
            out.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        else:
            out.write(raw + b"\n")
        out.flush()


def send_result(ident, body, framing):
    emit({"jsonrpc": "2.0", "id": ident, "result": body}, framing)


def send_error(ident, code, message, framing):
    emit({"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}, framing)


def send_tool_json(ident, payload, framing, *, is_error=False):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    send_result(ident, {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}, framing)


def resolve_wait_seconds(arguments):
    default_raw = os.environ.get("STARFIX_MCP_WAIT_SECONDS", str(DEFAULT_WAIT_SECONDS))
    cap_raw = os.environ.get("STARFIX_MCP_MAX_WAIT_SECONDS", str(MAX_WAIT_SECONDS))
    try:
        cap = max(1.0, float(cap_raw))
    except ValueError:
        cap = float(MAX_WAIT_SECONDS)
    raw = arguments.get("timeout_seconds", default_raw)
    try:
        requested = float(raw)
    except (TypeError, ValueError):
        requested = float(DEFAULT_WAIT_SECONDS)
    return max(0.0, min(requested, cap))


class StarfixMCPServer:
    def __init__(self, root=None):
        self.root = root
        self.framing = "lines"
        self.default_session = os.environ.get("STARFIX_MCP_SESSION") or None
        self.worker_id = f"mcp-{os.getpid()}"

    def choose_version(self, offered):
        if offered in VERSIONS:
            return offered
        return FALLBACK_VERSION

    def _effective_session(self, arguments):
        sid = arguments.get("session_id")
        if isinstance(sid, str) and sid.strip():
            return sid.strip()
        return self.default_session

    def handle_call(self, ident, params):
        name = (params or {}).get("name")
        arguments = (params or {}).get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        try:
            if name == "queue_status":
                counts = ctl.queue_counts(session_id=self._effective_session(arguments), root=self.root)
                send_tool_json(ident, counts, self.framing)
                return
            if name == "wait_for_task":
                sid = self._effective_session(arguments)
                lease = arguments.get("lease_seconds", ctl.DEFAULT_LEASE_SECONDS)
                wait_secs = resolve_wait_seconds(arguments)
                deadline = time.monotonic() + wait_secs
                last_hb = 0.0
                while True:
                    now_mono = time.monotonic()
                    if now_mono - last_hb >= 5.0:
                        ctl.record_heartbeat(
                            session_id=sid, worker_id=self.worker_id, waiting=True, root=self.root,
                        )
                        last_hb = now_mono
                    claimed = ctl.claim_next(
                        session_id=sid, worker_id=self.worker_id, lease_seconds=lease, root=self.root,
                    )
                    if claimed is not None:
                        send_tool_json(ident, {
                            "status": "task",
                            "task_id": claimed["id"],
                            "session_id": claimed.get("session_id"),
                            "cwd": claimed.get("cwd"),
                            "prompt": claimed.get("prompt"),
                            "task": claimed,
                        }, self.framing)
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        counts = ctl.queue_counts(session_id=sid, root=self.root)
                        ctl.record_heartbeat(
                            session_id=sid, worker_id=self.worker_id, waiting=False, root=self.root,
                        )
                        send_tool_json(ident, {
                            "status": "idle_retry",
                            "heartbeat_at": ctl.utc_iso(),
                            "queue": counts,
                        }, self.framing)
                        return
                    time.sleep(min(POLL_INTERVAL_SECONDS, remaining))
            if name == "report_progress":
                task_id = arguments.get("task_id")
                msg = arguments.get("message") or arguments.get("progress") or ""
                lease = arguments.get("lease_seconds", ctl.DEFAULT_LEASE_SECONDS)
                updated = ctl.report_progress(task_id, msg, lease_seconds=lease, root=self.root)
                send_tool_json(ident, {
                    "status": "ok",
                    "task_id": updated["id"],
                    "lease_until": updated.get("lease_until"),
                    "progress_count": len(updated.get("progress") or []),
                }, self.framing)
                return
            if name == "complete_task":
                task_id = arguments.get("task_id")
                summary = arguments.get("result") or arguments.get("summary") or ""
                status = arguments.get("status") or "done"
                err = arguments.get("error") or (summary if status == "failed" and summary else None)
                raw_files = arguments.get("files") if isinstance(arguments.get("files"), list) else arguments.get("artifacts")
                files = raw_files if isinstance(raw_files, list) else None
                settled = ctl.complete_task(
                    task_id, summary, status=status, error=err, files=files, root=self.root,
                )
                send_tool_json(ident, {
                    "status": settled["status"],
                    "task_id": settled["id"],
                    "completed_at": settled.get("completed_at_iso"),
                }, self.framing)
                return
            send_tool_json(ident, f"未知的工具：{name}", self.framing, is_error=True)
        except Exception as exc:
            send_tool_json(ident, f"ERR {exc}", self.framing, is_error=True)

    def dispatch(self, message, framing):
        self.framing = framing or self.framing
        if not isinstance(message, dict):
            return
        method = message.get("method")
        if not isinstance(method, str):
            return
        ident = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if method == "initialize":
            version = self.choose_version(params.get("protocolVersion"))
            ctl.ensure_layout(self.root)
            send_result(ident, {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
                "instructions": SERVER_INSTRUCTIONS,
            }, self.framing)
            return
        if method.startswith("notifications/"):
            return
        if ident is None:
            return
        if method == "ping":
            send_result(ident, {}, self.framing)
        elif method == "tools/list":
            send_result(ident, {"tools": TOOLS}, self.framing)
        elif method == "resources/list":
            send_result(ident, {"resources": []}, self.framing)
        elif method == "prompts/list":
            send_result(ident, {"prompts": []}, self.framing)
        elif method == "tools/call":
            threading.Thread(target=self.handle_call, args=(ident, params), daemon=True).start()
        else:
            send_error(ident, -32601, f"不支持的方法：{method}", self.framing)


def main():
    server = StarfixMCPServer()
    stream = sys.stdin.buffer
    while True:
        try:
            msg, framing = read_message(stream)
        except ValueError:
            continue
        if msg is None:
            break
        server.dispatch(msg, framing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
