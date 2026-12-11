#!/usr/bin/env python3
"""Deliver a task file or text to Gemini Desktop in the background via System Events AX.

Never launches/activates Gemini.app (`open -a` removed) and never synthesizes
keyboard/mouse events. Delegates all Accessibility operations to `sessions.gemini_ax`
and enforces `lib.isolation_guard.check_desktop` on the real osascript channel.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import isolation_guard  # noqa: E402

from sessions import gemini_ax

OSASCRIPT = "/usr/bin/osascript"
GEMINI_APP_NAME = gemini_ax.GEMINI_APP_NAME
GEMINI_BUNDLE_ID = gemini_ax.GEMINI_BUNDLE_ID
SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")


def default_cache_dir():
    raw = os.environ.get("STARFIX_GEMINI_CACHE")
    return Path(raw) if raw else Path.home() / ".cache" / "starfix-gemini"


def validate_task_file(path):
    if path is None or str(path).strip() == "":
        raise ValueError("必须提供任务文件路径")
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_file():
        raise ValueError("任务文件不存在")
    if target.stat().st_size == 0:
        raise ValueError("任务文件为空，Gemini 桌面版会拒收空文件")
    return target


def send_file(
    path,
    *,
    expected_title=None,
    runner=None,
    env=None,
):
    if runner is None:
        blocked = isolation_guard.check_desktop(
            "gemini_send.send_file", str(path), env=env, channel=OSASCRIPT
        )
        if blocked:
            raise RuntimeError(blocked)
    target = validate_task_file(path)
    text = target.read_text(encoding="utf-8").rstrip()
    if not text:
        raise ValueError("任务文件为空，Gemini 桌面版会拒收空文件")
    result = gemini_ax.deliver_text(
        text,
        expected_title=expected_title,
        runner=runner,
        env=env,
    )
    if result.get("ok") and result.get("code") == "delivered":
        return {
            "status": "sent",
            "code": "delivered",
            "file": str(target),
            "reason": result.get("reason") or gemini_ax.DELIVERED_NOTE,
            "front_before": result.get("front_before", ""),
            "front_after": result.get("front_after", ""),
            "front_changed": bool(result.get("front_changed", False)),
        }
    raise RuntimeError(str(result.get("reason") or "后台投递失败"))


def _resolve_task_stem(request_id):
    raw = "" if request_id is None else str(request_id).strip()
    if not raw or raw == "task":
        return f"task-{time.time_ns()}-{uuid.uuid4().hex[:8]}"
    cleaned = SAFE_ID_RE.sub("-", raw).strip("-")
    if cleaned == raw:
        return cleaned
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"{cleaned[:48]}-{digest}" if cleaned else f"task-{digest}"


def stage_task_file(text, *, request_id=None, staging_dir=None):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("待发送文本不能为空")
    outbox = Path(staging_dir) if staging_dir else default_cache_dir() / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    stem = _resolve_task_stem(request_id)
    target = outbox / f"{stem}.txt"
    payload = text if text.endswith("\n") else text + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{stem}.", suffix=".tmp", dir=str(outbox))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def stage_and_send(
    text,
    *,
    request_id=None,
    staging_dir=None,
    expected_title=None,
    runner=None,
    env=None,
):
    target = stage_task_file(text, request_id=request_id, staging_dir=staging_dir)
    return send_file(
        target,
        expected_title=expected_title,
        runner=runner,
        env=env,
    )


def build_parser():
    parser = argparse.ArgumentParser(description="通过辅助功能在后台把任务投递给 Gemini 桌面版（不抢前台）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("file", nargs="?", help="要投递的非空任务文件路径")
    group.add_argument("--text", help="先把文本写入缓存目录任务文件再投递")
    parser.add_argument("--request-id", default="task", help="配合 --text 使用的任务文件名标识")
    parser.add_argument("--chat-title", default="", help="要求 Gemini 主窗当前显示的对话标题")
    return parser


def main(argv=None, *, runner=None, env=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.text is not None:
            receipt = stage_and_send(
                args.text,
                request_id=args.request_id,
                expected_title=args.chat_title or None,
                runner=runner,
                env=env,
            )
        else:
            receipt = send_file(
                args.file,
                expected_title=args.chat_title or None,
                runner=runner,
                env=env,
            )
        print(f"SENT {receipt['file']}")
        return 0
    except Exception as error:
        if str(error).startswith(isolation_guard.BLOCKED):
            return 4
        print(f"FAILED {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())