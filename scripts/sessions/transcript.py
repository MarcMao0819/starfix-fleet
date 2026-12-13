"""Read visible conversation blocks from append-only local JSONL logs."""

import argparse
from bisect import bisect_right
import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path
from urllib.parse import unquote
from datetime import datetime, timezone
from dataclasses import dataclass
from threading import Lock

from sessions import agy_reader, dsh_reader, gemini_reader, kimi_reader, opencode_reader, zcode_reader

VENDORS = {"claude", "codex", "cursor-agent", "agy", "opencode", "kimi", "zcode", "dsh", "gemini"}
CHUNK = 64 * 1024
PREVIEW_LINES = 8
PREVIEW_CHARS = 1200

# Agent-injected blocks can sit alongside a real user message in one record.
INJECTED = (
    "system-reminder", "environment_context", "user_instructions",
    "local-command-caveat", "local-command-stdout", "local-command-stderr",
    "command-name", "command-message", "command-args", "subagent_notification",
    "task-notification", "collaboration_message", "hook_output",
)
TAGS = "|".join(INJECTED)
INJECTED_TAG = re.compile(rf"<(?:({TAGS})(?:\s[^>]*)?|/({TAGS})\s*)>", re.I)
INTERNAL_TOOLS = {"spawn_agent", "send_input", "wait_agent", "close_agent", "resume_agent",
                  "list_agents", "interrupt_agent", "followup_task", "send_message",
                  "agent", "task", "taskoutput", "taskstop", "sendmessage", "teaminvite"}
CALL_TYPES = {"function_call", "custom_tool_call", "tool_use"}
RESULT_TYPES = {"function_call_output", "custom_tool_call_output", "tool_result"}
CLAUDE_DELIVERY_REASONS = ("absorbed_mid_turn", "delivered_to_agent")
CLAUDE_PASTE_TAG = re.compile(r"</?pasted_content\b", re.I)
CLAUDE_PASTE = re.compile(r'<pasted_content id="([0-9a-f]{4})">\n(.*)\n</pasted_content id="\1">', re.S)


def obj(value):
    return value if isinstance(value, dict) else {}


def decode(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError, RecursionError):
        return None


def visible(value):
    if not isinstance(value, str):
        return ""
    if "<" not in value:
        return value if value.strip() else ""
    # 只跟踪最外层标签的同名嵌套。外层缺少结束标签时，余下的内容仍然隐藏。
    parts = []
    start = depth = 0
    for match in INJECTED_TAG.finditer(value):
        opening, closing = match.groups()
        name = (opening or closing).lower()
        if not depth:
            parts.append(value[start:match.start()])
            outer = name
        elif name != outer:
            continue
        if opening:
            depth += 1
        elif depth:
            depth -= 1
        if not depth:
            # 孤立的结束标签也不构成可见正文。
            start = match.end()
    if not depth:
        parts.append(value[start:])
    text = "".join(parts)
    return text if text.strip() else ""


def content(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part["text"] for part in value if isinstance(part, dict)
                         and part.get("type") in ("text", "input_text", "output_text")
                         and isinstance(part.get("text"), str)
                         and not (part.get("synthetic") or part.get("ignored")))
    return ""


def clip(value, length):
    return value if len(value) <= length else value[:length] + "…"


def tool_summary(name, args):
    action, detail = name, ""
    verb = name.rsplit("__", 1)[-1].lower()
    if verb in ("bash", "shell", "exec_command", "shell_command"):
        action, detail = "跑命令", args.get("command") or args.get("cmd")
    elif verb in ("read", "read_file"):
        action, detail = "读文件", args.get("file_path") or args.get("path")
    elif verb in ("edit", "write", "apply_patch", "edit_file", "write_file"):
        action, detail = "改文件", args.get("file_path") or args.get("path")
    return action + (" " + clip(" ".join(visible(detail).split()), 100) if isinstance(detail, str) and detail.strip() else "")


def tool_output(block):
    raw = block.get("output", block.get("content"))
    data = obj(decode(raw) if isinstance(raw, str) else raw)
    body = content(raw) if not data else content(data.get("output") or data.get("text") or data.get("content"))
    if block.get("is_error") or data.get("is_error") or data.get("isError"):
        status = "failed"
    else:
        match = re.search(r"(?m)^Process exited with code (-?\d+)", body)
        exit_code = obj(data.get("metadata")).get("exit_code", data.get("exit_code"))
        if match:
            exit_code = int(match[1])
        status = "failed" if exit_code not in (None, 0) else "ok"
    body = visible(body)
    lines = body.splitlines()
    preview = "\n".join(lines[:PREVIEW_LINES])
    if len(lines) > PREVIEW_LINES:
        preview += "\n…"
    return status, clip(preview, PREVIEW_CHARS)


# Consume complete URLs so their path/query cannot be mistaken for a local file.
FILE_TYPES = {"html", "htm", "pdf", "png", "jpg", "jpeg", "svg", "mp4", "mov"}
_FILE_END = r"\.(?:" + "|".join(sorted(FILE_TYPES)) + r")"
_LOCAL = r"(?:~/|/(?!/))"
_FILE_TOKEN = re.compile(
    r"(?:\b[a-z][a-z0-9+.\-]*://|//)[^\s<>`，。]+"
    r"|\[(?P<label>[^\[\]\n]*)\]\(<?(?P<link>" + _LOCAL + r"(?:[^()<>\n]|\([^()\n]*\))*?" + _FILE_END + r")>?\)"
    r"|(?:[`'\"<])(?P<quoted>" + _LOCAL + r"[^`'\"<>\n]*?" + _FILE_END + r")(?=[`'\">])"
    r"|(?:^|(?<=[\s*（(【：，、“「]))(?P<bare>" + _LOCAL + r"(?:[ ](?![ /~])|[^\s<>`'\"，。；、])*?" + _FILE_END +
    r")(?=$|[\s,;:!?)\]）】。，；、！？*”」]|\.(?:\s|$))", re.I)


def delivered_files(body):
    """Only inspect directory entries and mode bits; never read the reported file."""
    for match in _FILE_TOKEN.finditer(body):
        group = next((g for g in ("link", "quoted", "bare") if match[g]), None)
        if not group:
            continue
        raw = match[group]
        if raw.startswith("//") or any(ord(c) < 32 for c in raw):
            continue
        try:
            path = Path(raw).expanduser()
            if group == "link" and "%" in raw and not path.exists():
                path = Path(unquote(raw)).expanduser()
            real = path.resolve(strict=True)
            info = real.stat()
            if (real.suffix[1:].lower() not in FILE_TYPES or not stat.S_ISREG(info.st_mode)
                    or info.st_mode & 0o111):
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        start, end = match.span() if group == "link" else match.span(group)
        yield dict(start=start, end=end, label=match["label"] or raw, path=str(real),
                   mtime=str(info.st_mtime_ns))


def claude_queued_content(row):
    queued = obj(row.get("attachment"))
    if (row.get("type") == "attachment" and queued.get("type") == "queued_command"
            and queued.get("commandMode") == "prompt" and obj(queued.get("origin")).get("kind") == "human"):
        prompt = queued.get("prompt")
        return [{"type": "text", "text": prompt}] if isinstance(prompt, str) else (
            prompt if isinstance(prompt, list) else [])
    return None


def excluded_row(row):
    return any(row.get(flag) for flag in ("isSidechain", "isMeta", "isSynthetic", "isCompactSummary",
                                          "isVisibleInTranscriptOnly"))


def excluded_message(item):
    return item.get("isMeta") or item.get("synthetic")


def blocks(row, vendor):
    if excluded_row(row):
        return None, []
    if vendor == "codex":
        if row.get("type") != "response_item":
            return None, []
        item = obj(row.get("payload"))
        if item.get("type") in CALL_TYPES | RESULT_TYPES:
            return "tool", [item]
        if item.get("type") == "reasoning":
            # GLM stores the thought as plain text. Codex stores only ciphertext, which stays out.
            text = reasoning_text(item)
            if not text:
                return None, []
            return "assistant", [{"type": "thinking", "text": text}]
        if item.get("type") != "message":
            return None, []
        role = item.get("role")
    elif vendor == "claude":
        role = row.get("type")
        item = obj(row.get("message"))
        # What a person types while the agent is working is recorded as a queued command, not a user row.
        if (queued := claude_queued_content(row)) is not None:
            return "user", queued
        if item.get("role") != role:
            return None, []
    else:
        role = row.get("role")
        item = obj(row.get("message"))
        if item.get("role", role) != role:
            return None, []
    if role not in ("user", "assistant") or excluded_message(item):
        return None, []
    value = item.get("content")
    if isinstance(value, str):
        value = [{"type": "text", "text": value}]
    return role, value if isinstance(value, list) else []


def reasoning_text(item):
    """Plain reasoning only. A ciphertext blob is not something to show."""
    content = item.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    if not isinstance(content, list):
        return None
    parts = []
    for part in content:
        if isinstance(part, str) and part.strip():
            parts.append(part.strip())
            continue
        if not isinstance(part, dict):
            continue
        text = part.get("text") if isinstance(part.get("text"), str) else part.get("content")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return "\n".join(parts) if parts else None


def result_id(part):
    value = part.get("call_id") or part.get("tool_use_id") or part.get("id")
    return value if isinstance(value, str) and value else None


def call_info(part):
    name = part.get("name")
    if not isinstance(name, str) or not name:
        return None
    if name.rsplit("__", 1)[-1].lower() in INTERNAL_TOOLS:
        return None
    raw_args = part.get("arguments", part.get("input"))
    args = obj(decode(raw_args) if isinstance(raw_args, str) else raw_args)
    return {"name": name, "summary": tool_summary(name, args)}


def reverse_lines(handle, end, floor=0, *, aligned=False):
    """Yield complete lines with their starting byte offsets, newest first."""
    pieces = []
    while end > floor:
        start = max(floor, end - CHUNK)
        handle.seek(start)
        parts = handle.read(end - start).split(b"\n")
        if len(parts) == 1:
            pieces.append(parts[0])
        else:
            offset = end - len(parts[-1])
            if pieces or parts[-1]:
                yield offset, b"".join([parts[-1], *reversed(pieces)])
            for part in reversed(parts[1:-1]):
                offset -= len(part) + 1
                yield offset, part
            pieces = [parts[0]]
        end = start
    if pieces and (floor == 0 or aligned):
        yield floor, b"".join(reversed(pieces))


def complete_end(handle, size, floor=0, fallback=0):
    # A writer may still be appending a JSON line. Leave it for the next read.
    while size > floor:
        start = max(floor, size - CHUNK)
        handle.seek(start)
        match = handle.read(size - start).rfind(b"\n")
        if match != -1:
            return start + match + 1
        size = start
    return fallback


def slice_lines(handle, start, end):
    """Complete lines in [start, end), oldest first. end already stops on a newline."""
    if start < 0 or start >= end:
        return []
    handle.seek(start)
    raw = handle.read(end - start)
    if not raw:
        return []
    parts = raw.split(b"\n")
    if raw.endswith(b"\n"):
        parts.pop()
    rows = []
    offset = start
    for part in parts:
        rows.append((offset, part))
        offset += len(part) + 1
    return rows


def stream_id(vendor, path, stat):
    identity = f"{vendor}:{path}:{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime', '')}"
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class LogWindow:
    """A bounded view of one open file, ending at its last complete line."""
    identity: str
    stream: str
    size: int
    mtime: int
    end: int
    edge: bytes

    @staticmethod
    def fingerprint(handle, size):
        # Detect copy-truncate followed by regrowth past the old offset between polls.
        width = min(64, size)
        handle.seek(0)
        head = handle.read(width)
        handle.seek(size - width)
        return hashlib.blake2s(head + handle.read(width)).digest()

    @classmethod
    def inspect(cls, handle, vendor, path, stat, previous):
        identity = stream_id(vendor, path, stat)
        size, mtime = stat.st_size, stat.st_mtime_ns
        if previous and previous.identity == identity:
            if (size, mtime) == (previous.size, previous.mtime):
                return previous
            # A timestamp-only update is not a new transcript. Don't walk the file again.
            if size == previous.size and cls.fingerprint(handle, size) == previous.edge:
                return cls(identity, previous.stream, size, mtime, previous.end, previous.edge)
            if size > previous.size and cls.fingerprint(handle, previous.size) == previous.edge:
                end = complete_end(handle, size, previous.size, previous.end)
                return cls(identity, previous.stream, size, mtime, end, cls.fingerprint(handle, size))
            # Keep stale cursors invalid even after the new log grows past their offsets.
            stream = hashlib.sha256(f"{previous.stream}:{size}:{mtime}".encode()).hexdigest()[:24]
        else:
            stream = identity
        return cls(identity, stream, size, mtime, complete_end(handle, size), cls.fingerprint(handle, size))


def squash(text):
    return re.sub(r"\s+", " ", text or "").strip()


def message_time(value):
    """Keep numeric record clocks, including nanoseconds that JSON numbers cannot carry exactly."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if abs(value) > 2**53 - 1 else value
    if isinstance(value, str) or isinstance(value, float) and math.isfinite(value):
        return value
    return None


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_FRACTION = re.compile(r"(?<=[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2})[.,]([0-9]+)(?=[+-]|\Z)")
_OFFSET = re.compile(r"[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9](?::?[0-5][0-9](?:[.,][0-9]+)?)?)?")


def _bounded_ns(value):
    return int(value) if -(1 << 63) <= value < (1 << 63) else 0


def iso_ns(value):
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return _bounded_ns(value)
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return 0
    if text.isascii() and text.isdecimal():
        digits = text.lstrip("0")
        return _bounded_ns(int(digits)) if 0 < len(digits) <= 19 else 0
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # fromisoformat 会把偏移中越界的分、秒进位，必须先核对原值。
    zone = re.search(r"[+-].*", text[10:])
    if zone and not _OFFSET.fullmatch(zone[0]):
        return 0
    # 旧版 Python 的 fromisoformat 只接受三位或六位小数。保留原始纳秒，不经浮点秒。
    fraction = _FRACTION.search(text)
    nanos = 0
    if fraction:
        nanos = int(fraction[1][:9].ljust(9, "0"))
        text = text[:fraction.start()] + text[fraction.end():]
    try:
        when = datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return 0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    delta = when - _EPOCH
    return _bounded_ns((delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000 + nanos)


class _AppendCache:
    """Per-file mtime/size memory so an unchanged log is not opened again.

    One project folder can hold hundreds of earlier sessions. A short first-in
    list drops them, and the next settle reads each dropped log from the start.
    """

    def __init__(self, limit=4096):
        self.rows = {}
        self.limit = limit

    def lookup(self, path, stat):
        key = str(path)
        row = self.rows.get(key)
        if not row or row["ino"] != stat.st_ino:
            return None, "reset"
        self.rows[key] = self.rows.pop(key)
        if row["size"] == stat.st_size and row["mtime"] == stat.st_mtime_ns:
            return self.rows[key], "hit"
        if stat.st_size > row["size"]:
            return self.rows[key], "grow"
        return None, "reset"

    def store(self, path, stat, **state):
        key = str(path)
        self.rows.pop(key, None)
        if len(self.rows) >= self.limit:
            self.rows.pop(next(iter(self.rows)))
        self.rows[key] = dict(state, ino=stat.st_ino, size=stat.st_size, mtime=stat.st_mtime_ns)


_queue_cache = _AppendCache()
_codex_cache = _AppendCache()


def taken_remembered(path, vendor):
    """True when this log was read successfully and still has the same size and time."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return False
    cache = _codex_cache if vendor == "codex" else _queue_cache
    _row, mode = cache.lookup(path, stat)
    return mode == "hit"


def _append_lines(path, stat, cache):
    """Complete new lines of an append-only log, plus the resume mode.

    A hit does not open the file. Growth reads only the bytes after the last
    complete line when the old prefix is still the same. Anything else rereads.
    """
    row, mode = cache.lookup(path, stat)
    if mode == "hit":
        return row, "hit", None
    try:
        handle = path.open("rb")
    except OSError:
        return None, "miss", None
    if mode == "grow" and LogWindow.fingerprint(handle, row["size"]) == row["edge"]:
        handle.seek(row["offset"])
        return row, "grow", handle
    handle.seek(0)
    return None, "reset", handle


def _consume(handle, start, apply):
    """Apply each complete line. Stop before a trailing partial line."""
    offset = start
    while True:
        line = handle.readline()
        if not line:
            break
        if not line.endswith(b"\n"):
            break
        offset += len(line)
        apply(line.decode("utf-8", "replace"))
    return offset


def _utterance_has(needle, utterance, *, whole_line=False):
    """True when a later user message still contains this pulled-back line.

    The whole message and a full line always count. A short phrase inside a
    longer message does not, same as a queued line found inside a longer take.
    """
    wanted = squash(needle)
    if not isinstance(utterance, str):
        return False
    whole = squash(utterance)
    if not wanted or not whole:
        return False
    if wanted == whole:
        return True
    lines = [squash(line) for line in utterance.splitlines() if squash(line)]
    if wanted in lines:
        return True
    return not whole_line and len(wanted) >= 8 and wanted in whole


def claude_paste_matches(needle, utterance):
    """Return None for plain text, or the result of a literal pasted-input comparison."""
    if not isinstance(utterance, str) or not CLAUDE_PASTE_TAG.search(utterance):
        return None
    if needle in (utterance, utterance + "\n"):
        return True
    wrapped = CLAUDE_PASTE.fullmatch(utterance)
    return bool(wrapped and needle in (wrapped[2], wrapped[2] + "\n")
                and not CLAUDE_PASTE_TAG.search(wrapped[2]))


def claude_delivery_matches(needle, utterance, *, whole=False):
    """Use the native paste rules for tagged input and the prior rules for plain input."""
    pasted = claude_paste_matches(needle, utterance)
    if pasted is not None:
        return pasted
    if whole:
        return bool(isinstance(utterance, str) and utterance and squash(needle) == squash(utterance))
    return _utterance_has(needle, utterance)


def claude_delivery_text(parts):
    raw = content(parts)
    shown = visible(raw)
    # An injected block can leave its separating blank lines outside the paste.
    return shown.strip() if shown != raw else shown


def _submitted_text(item):
    """Text of a user turn the model received. A prompt still waiting in the queue is not one."""
    if item.get("type") != "user" or item.get("toolUseResult") is not None:
        return ""
    role, parts = blocks(item, "claude")
    if role != "user":
        return ""
    text = claude_delivery_text(parts)
    return text if CLAUDE_PASTE_TAG.search(text) else text.strip()


def _queue_view(row):
    return {
        "taken": list(row.get("taken") or []),
        "lifted": list(row.get("lifted") or []),
        "turns": list(row.get("turns") or []),
        "removed": list(row.get("removed") or []),
    }


def _queue_state(path):
    """Taken lines, submitted user turns, removes, and lines popAll pulled back.

    enqueue pushes the text. A dequeue is taken when the next user line names
    that pending text. System, attachment and api-request lines in between are
    skipped. Another queue operation ends the wait. A later user line promotes
    a popAll the same way. A remove with reason absorbed_mid_turn or
    delivered_to_agent is a take: the line was folded into the running turn.
    The queued-command attachment after it is the usual witness, and the reason
    alone is enough when that attachment is absent. Any other remove is
    withdrawn, not taken. popAll only pulls every waiting line back into the
    box until a later user message contains it.
    Unchanged files are not opened. An append reads only the new bytes.
    """
    empty = {"taken": [], "lifted": [], "turns": [], "removed": []}
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return empty
    row, mode, handle = _append_lines(path, stat, _queue_cache)
    if mode == "hit":
        return _queue_view(row)
    if handle is None:
        return empty
    pending = list(row["pending"]) if mode == "grow" else []
    taken = list(row["taken"]) if mode == "grow" else []
    lifted = list(row.get("lifted") or []) if mode == "grow" else []
    turns = list(row.get("turns") or []) if mode == "grow" else []
    removed = list(row.get("removed") or []) if mode == "grow" else []
    awaiting = list(row.get("awaiting") or []) if mode == "grow" else []
    start = row["offset"] if mode == "grow" else 0
    # Delivery-reason removes stay here until the matching queued-command
    # attachment, the next enqueue of that text, or the end of this read.
    held = []

    def drop(content):
        wanted = squash(content)
        for index, item in enumerate(pending):
            if item == content or squash(item) == wanted:
                del pending[index]
                return

    def drop_lifted(content):
        wanted = squash(content)
        for index, (_, item) in enumerate(lifted):
            if item == content or squash(item) == wanted:
                del lifted[index]
                return

    def promote(body, when):
        if not lifted or not body or not when:
            return False
        kept = []
        promoted = False
        for lifted_at, text in lifted:
            pasted = claude_paste_matches(text, body)
            same = _utterance_has(text, body) if pasted is None else pasted
            if when + 1_000_000_000 < lifted_at or not same:
                kept.append((lifted_at, text))
            else:
                taken.append((when, text))
                promoted = True
        lifted[:] = kept
        return promoted

    def same_utterance(left, right):
        if not isinstance(left, str) or not isinstance(right, str):
            return False
        if left == right:
            return True
        pasted = claude_paste_matches(left, right)
        if pasted is not None:
            return pasted
        if squash(left) == squash(right):
            return True
        return _utterance_has(left, right) or _utterance_has(right, left)

    def apply(line):
        if ("queue-operation" not in line and '"type":"user"' not in line and '"type": "user"' not in line
                and '"type":"attachment"' not in line and '"type": "attachment"' not in line
                and "queued_command" not in line):
            return
        try:
            item = json.loads(line)
        except ValueError:
            return
        if not isinstance(item, dict):
            return
        if item.get("type") == "attachment":
            # A queued-command card between a dequeue and its user line is not
            # another queue operation, so the dequeue stays open. The card is
            # the usual witness that a delivery-reason remove was folded in.
            attachment = item.get("attachment") if isinstance(item.get("attachment"), dict) else {}
            prompt = attachment.get("prompt") if attachment.get("type") == "queued_command" else None
            if isinstance(prompt, str) and prompt:
                for index, (removed_at, text) in enumerate(held):
                    if same_utterance(text, prompt):
                        taken.append((removed_at, text))
                        del held[index]
                        break
            return
        if item.get("type") == "user":
            body = _submitted_text(item)
            when = iso_ns(item.get("timestamp")) if body else 0
            if awaiting and body and when:
                dequeued_at = awaiting.pop(0) or when
                wanted = squash(body)
                chosen = None
                loose = None
                for index, queued in enumerate(pending):
                    pasted = claude_paste_matches(queued, body)
                    if queued == body or pasted or (pasted is None and squash(queued) == wanted):
                        chosen = index
                        break
                    if loose is None and same_utterance(queued, body):
                        loose = index
                if chosen is None:
                    chosen = loose
                if chosen is None:
                    taken.append((dequeued_at, body))
                else:
                    text = pending.pop(chosen)
                    taken.append((dequeued_at, text))
                    drop_lifted(text)
            promoted = promote(body, when)
            if body and when and not promoted:
                turns.append((when, body))
            return
        if item.get("type") != "queue-operation":
            return
        operation = item.get("operation")
        content = item.get("content") if isinstance(item.get("content"), str) else ""
        when = iso_ns(item.get("timestamp"))
        if operation == "enqueue" and content:
            awaiting.clear()
            for index, (removed_at, text) in enumerate(list(held)):
                if same_utterance(text, content):
                    taken.append((removed_at, text))
                    held.remove((removed_at, text))
            pending.append(content)
        elif operation == "remove" and content:
            awaiting.clear()
            drop(content)
            drop_lifted(content)
            if item.get("reason") in CLAUDE_DELIVERY_REASONS:
                held.append((when, content))
            else:
                removed.append((when, content))
        elif operation == "dequeue":
            awaiting.clear()
            awaiting.append(when)
        elif operation == "popAll":
            awaiting.clear()
            texts = list(pending)
            parked = [text for text in pending]
            parked.extend(item_text for _, item_text in lifted)
            if content and not any(squash(text) == squash(content) for text in parked):
                texts.append(content)
            lifted.extend((when, text) for text in texts)
            pending.clear()

    try:
        offset = _consume(handle, start, apply)
        edge = LogWindow.fingerprint(handle, stat.st_size)
    except OSError:
        return empty
    finally:
        handle.close()
    for removed_at, text in held:
        taken.append((removed_at, text))
    _queue_cache.store(path, stat, offset=offset, edge=edge, pending=list(pending),
                       taken=list(taken), lifted=list(lifted), turns=list(turns),
                       removed=list(removed), awaiting=list(awaiting))
    return {"taken": list(taken), "lifted": list(lifted), "turns": list(turns), "removed": list(removed)}


def queue_taken(path):
    """Messages Claude has taken off its queue, oldest first: (time_ns, text)."""
    return _queue_state(path)["taken"]


def claude_taken(path):
    """Messages Claude has taken (queue-operation or direct user turn), deduplicated per occurrence."""
    from itertools import zip_longest
    state = _queue_state(path)
    q_events = state["taken"]
    u_events = state["turns"]
    if not u_events:
        return list(q_events)
    if not q_events:
        return list(u_events)
    streams = {}
    for seq, (when, body) in enumerate(q_events):
        streams.setdefault(squash(body), {"q": [], "u": []})["q"].append((when, seq, body))
    for seq, (when, body) in enumerate(u_events):
        streams.setdefault(squash(body), {"q": [], "u": []})["u"].append((when, seq + len(q_events), body))
    combined = []
    for pair in streams.values():
        for q_item, u_item in zip_longest(pair["q"], pair["u"]):
            if q_item is not None and u_item is not None:
                # One turn can record both dequeue and a user row; merge into a single occurrence.
                combined.append((min(q_item[0], u_item[0]), min(q_item[1], u_item[1]),
                                 max(q_item[0], u_item[0]), q_item[2]))
            else:
                item = q_item if q_item is not None else u_item
                combined.append((item[0], item[1], item[0], item[2]))
    combined.sort(key=lambda entry: (entry[0], entry[1]))
    return [(when, body) for _, _, when, body in combined]


def queue_removed(path):
    """Lines Claude removed from its queue, oldest first: (time_ns, text)."""
    return _queue_state(path)["removed"]


def queue_lifted(path):
    """Lines popAll pulled back into the box and not sent since, oldest first."""
    return _queue_state(path)["lifted"]


def codex_hidden(item):
    return excluded_row(item) or excluded_message(obj(item.get("payload")))


def _codex_user_parts(item):
    body = obj(item.get("payload"))
    if item.get("type") == "event_msg" and body.get("type") == "user_message":
        message = body.get("message")
        if isinstance(message, str) and message.strip():
            return message
    elif (item.get("type") == "response_item" and body.get("type") == "message"
          and body.get("role") == "user" and isinstance(body.get("content"), list)):
        parts = [part for part in body["content"] if isinstance(part, dict)
                 and part.get("type") in ("text", "input_text") and isinstance(part.get("text"), str)]
        if parts:
            return parts


def codex_legacy_input(item):
    """仅供核对旧回执的原文摘要，不参与可见正文匹配。"""
    parts = _codex_user_parts(item)
    text = parts if isinstance(parts, str) else "\n".join(p["text"] for p in parts or ()).strip()
    if text and "<subagent_notification>" not in text:
        return text


def codex_user_input(item, *, strict=False):
    """只返回可见用户正文。旧队列判断输入缺席时，仍需区分隐藏行和未知用户记录。"""
    if codex_hidden(item):
        return None
    parts = _codex_user_parts(item)
    if parts:
        return visible(content(parts)).strip() or None
    body = obj(item.get("payload"))
    if strict and (body.get("type") == "user_message" or body.get("role") == "user"):
        raise ValueError("无法判断用户输入")
    return None


def codex_taken(path):
    """User text Codex has started, oldest first: (time_ns, text).

    A queued line is not in this log until the turn starts. A missing timestamp
    uses the file time, which is after the send was recorded.
    Unchanged files are not opened. An append reads only the new bytes.
    """
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return []
    row, mode, handle = _append_lines(path, stat, _codex_cache)
    if mode == "hit":
        return list(row["taken"])
    if handle is None:
        return []
    taken = list(row["taken"]) if mode == "grow" else []
    start = row["offset"] if mode == "grow" else 0
    fallback = stat.st_mtime_ns

    def apply(line):
        if "response_item" not in line and "user_message" not in line:
            return
        try:
            item = json.loads(line)
        except ValueError:
            return
        if not isinstance(item, dict):
            return
        when = iso_ns(item.get("timestamp")) or fallback
        text = codex_user_input(item)
        if text:
            taken.append((when, text))

    try:
        offset = _consume(handle, start, apply)
        edge = LogWindow.fingerprint(handle, stat.st_size)
    except OSError:
        return []
    finally:
        handle.close()
    _codex_cache.store(path, stat, offset=offset, edge=edge, taken=list(taken))
    return list(taken)


def release_taken(path, messages):
    """A queued attachment stops counting as still queued once Claude has taken that text."""
    buckets = {}
    for when, text in (*queue_taken(path), *queue_removed(path)):
        buckets.setdefault(squash(text), []).append(when)
    for times in buckets.values():
        times.sort()
    for message in messages:
        if not message.get("queued"):
            continue
        times = buckets.get(squash(message.get("text") or ""))
        if not times:
            continue
        when = iso_ns(message.get("time"))
        index = next((i for i, taken_at in enumerate(times) if taken_at >= when - 1_000_000_000), None)
        if index is None:
            continue
        times.pop(index)
        message.pop("queued", None)


class Reader:
    def __init__(self, handle, vendor, path, source_stat=None, window=None):
        self.handle = handle
        self.vendor = vendor
        self.path = path
        stat = os.fstat(handle.fileno())
        self.stream = window.stream if window else stream_id(vendor, path, source_stat or stat)
        self.created = getattr(source_stat or stat, "st_birthtime", None)
        self.end = window.end if window else complete_end(handle, stat.st_size)
        self.calls = {}

    def cursor(self, offset, index):
        return f"{self.stream}:{offset}:{index}"

    def position(self, cursor):
        if not cursor:
            return None
        match = re.fullmatch(r"([0-9a-f]{24}):(\d{1,20}):(-1|\d{1,10})", cursor)
        if not match:
            raise ValueError("游标格式无效")
        stream, offset, index = match.groups()
        return (int(offset), int(index)) if stream == self.stream else (-1, -1)

    def lookup_call(self, offset, call_id):
        if call_id not in self.calls:
            # Bound lookback to avoid sweeping a long log for an orphan result.
            for _, raw in reverse_lines(self.handle, offset, max(0, offset - 16 * CHUNK)):
                _, parts = blocks(obj(decode(raw)), self.vendor)
                for part in reversed(parts):
                    part = obj(part)
                    if part.get("type") in CALL_TYPES and (key := result_id(part)):
                        self.calls.setdefault(key, call_info(part))
                if call_id in self.calls:
                    break
        return self.calls.get(call_id)

    def messages(self, offset, raw):
        row = obj(decode(raw))
        role, parts = blocks(row, self.vendor)
        timestamp = message_time(row.get("timestamp"))
        attachment = obj(row.get("attachment")) if self.vendor == "claude" and row.get("type") == "attachment" else {}
        still_queued = attachment.get("type") == "queued_command"
        for index, part in enumerate(parts):
            part = obj(part)
            if part.get("synthetic") or part.get("ignored"):
                continue
            kind = part.get("type")
            call_id = result_id(part)
            if kind in CALL_TYPES and role in ("assistant", "tool"):
                tool = call_info(part)
                if call_id:
                    self.calls[call_id] = tool
                if not tool:
                    continue
                tool = {**tool, "call_id": call_id, "status": "pending", "preview": ""}
                who, kind, body = "tool", "tool_call", ""
            elif kind in RESULT_TYPES and role in ("user", "tool"):
                tool = self.lookup_call(offset, call_id) if call_id else None
                if not tool:
                    continue
                status, preview = tool_output(part)
                tool = {**tool, "call_id": call_id, "status": status, "preview": preview}
                who, kind, body = "tool", "tool_result", ""
            elif kind == "thinking" and role == "assistant":
                who, kind, body = "assistant", "thinking", visible(part.get("text"))
                tool = None
                if not body.strip():
                    continue
            elif (kind in ("text", "input_text", "output_text") and role in ("user", "assistant")
                  and not (role == "user" and row.get("toolUseResult") is not None)):
                who, kind, body = role, "text", visible(part.get("text"))
                tool = None
                if not body.strip():
                    continue
            else:
                continue
            message = dict(id=self.cursor(offset, index), time=timestamp, role=who, type=kind, text=body)
            if still_queued and who == "user" and kind == "text":
                message["queued"] = True
            if tool:
                message["tool"] = tool
            yield (offset, index), message

    def forward(self, start):
        offset = start
        while offset < self.end:
            self.handle.seek(offset)
            raw = self.handle.readline(self.end - offset)
            if not raw:
                break
            yield offset, raw
            offset += len(raw)

    def _cursor_explicit_results(self, row):
        _, parts = blocks(row, self.vendor)
        found = {}
        for part in parts:
            part = obj(part)
            if part.get("type") in RESULT_TYPES:
                cid = result_id(part)
                if cid:
                    status, _ = tool_output(part)
                    found[cid] = status
        return found

    def page(self, after, before, limit, *, visible_at=None, historical=False):
        if after is True:
            after = self.cursor(0, -1)
        since, until = self.position(after), self.position(before)
        changed = since is not None and (since[0] < 0 or since[0] > self.end)
        if until is not None and not 0 <= until[0] <= self.end:
            raise ValueError("较早记录的游标已失效")
        if since is not None and not changed:
            rows = ((position, message) for offset, raw in self.forward(since[0])
                    for position, message in self.messages(offset, raw) if position > since)
        else:
            end = self.end
            if until is not None:
                self.handle.seek(until[0])
                end = until[0] + len(self.handle.readline(self.end - until[0]))
            rows = ((position, message) for offset, raw in reverse_lines(self.handle, end)
                    for position, message in reversed(list(self.messages(offset, raw)))
                    if until is None or position < until)
        picked = []
        more = False
        for row in rows:
            if visible_at and not visible_at(row[1]["time"]):
                continue
            if len(picked) == limit:
                more = True
                break
            picked.append(row)
        if since is None or changed:
            picked.reverse()
        messages = [message for _, message in picked]
        if changed:
            messages.insert(0, dict(id=f"{self.stream}:notice", time=None, role="assistant",
                                    type="notice", text="从这里起是新的一段对话"))
        next_after = (self.cursor(*picked[-1][0]) if more and since is not None and not changed
                      else self.cursor(self.end, -1) if until is None else None)
        next_before = self.cursor(*picked[0][0]) if picked and (until is None or more) else None
        for message in messages:
            if message["role"] == "assistant" and message["type"] == "text":
                files = list(delivered_files(message["text"]))
                if files:
                    message["files"] = files
        if self.vendor == "claude" and not historical:
            release_taken(self.path, messages)
        if self.vendor in ("cursor", "cursor-agent"):
            self.finish_cursor_tools(messages)
        return dict(messages=messages, after=next_after, before=next_before,
                    has_more=more, switched=changed, record_created=self.created, vendor=self.vendor)

    def finish_cursor_tools(self, messages):
        """Cursor writes the call and drops the result. A later record means the call finished."""
        tool_offsets = []
        for message in messages:
            if message.get("type") != "tool_call" or not isinstance(message.get("tool"), dict):
                continue
            try:
                tool_offsets.append((message, int(message["id"].rsplit(":", 2)[1])))
            except (ValueError, IndexError):
                continue
        if not tool_offsets:
            return
        min_offset = min(offset for _, offset in tool_offsets)
        max_offset = max(offset for _, offset in tool_offsets)
        later_offsets = []
        later_kinds = []
        explicit_results = {}
        call_ids = {m["tool"].get("call_id") for m, _ in tool_offsets if m["tool"].get("call_id")}
        for offset, raw in self.forward(max(0, min_offset)):
            if offset <= min_offset:
                continue
            row = obj(decode(raw))
            for cid, status in self._cursor_explicit_results(row).items():
                if cid in call_ids:
                    explicit_results.setdefault(cid, (offset, status))
            kind = None
            if row.get("type") == "turn_ended":
                kind = "failed" if row.get("status") in ("error", "aborted") else "ok"
            else:
                role, parts = blocks(row, self.vendor)
                parts = [obj(part) for part in parts]
                has_tool = any(part.get("type") in CALL_TYPES for part in parts)
                has_text = any(part.get("type") in ("text", "input_text", "output_text")
                               and visible(part.get("text")).strip() for part in parts)
                if has_text or has_tool or role == "user":
                    kind = "ok"
            if kind is not None:
                later_offsets.append(offset)
                later_kinds.append(kind)
                if offset > max_offset and call_ids.issubset(explicit_results):
                    break
        for message, offset in tool_offsets:
            cid = message["tool"].get("call_id")
            explicit = explicit_results.get(cid) if cid else None
            if explicit is not None and explicit[0] > offset:
                message["tool"]["status"] = explicit[1]
            else:
                idx = bisect_right(later_offsets, offset)
                message["tool"]["status"] = later_kinds[idx] if idx < len(later_kinds) else "pending"



def _simple_version(item):
    tool = item.get("tool")
    if isinstance(tool, dict):
        payload = f"{item.get('type')}:{tool.get('status')}:{tool.get('preview') or ''}:{item.get('text') or ''}"
    else:
        payload = item.get("text") or ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _simple_page(vendor, reader, path, session, after, before, limit, visible_at=None):
    stat = os.stat(path)
    created = getattr(stat, "st_birthtime", None)
    stream = stream_id(f"zcode:{session}" if vendor == "zcode" else vendor, path, stat)
    raw_rows = reader.messages_of(path, session) if vendor == "zcode" else reader.messages_of(path)
    numbered = []
    last_step, sub = None, 0
    for item in raw_rows:
        row = {**item, "tool": dict(item["tool"])} if "tool" in item else dict(item)
        step = row["step"]
        if isinstance(row.get("sub"), int):
            sub = row["sub"]
        else:
            sub = sub + 1 if step == last_step else 0
        row["sub"] = sub
        row["time"] = message_time(row.get("time"))
        numbered.append(row)
        last_step = step
    total_count = len(numbered)
    end = max((item["step"] for item in numbered), default=-1) + 1
    newest_step = numbered[-1]["step"] if numbered else None
    open_steps = {newest_step} if newest_step is not None and any(
        item["step"] == newest_step and item.get("role") in ("assistant", "tool") for item in numbered
    ) else set()
    if visible_at:
        numbered = [item for item in numbered if visible_at(item["time"])]
    if after is True:
        after = opencode_reader.cursor(stream, 0, -1)
    since = until = None
    changed = False
    watched = {}
    if after is not None:
        position, watched = opencode_reader.split_after(after)
        since, foreign = opencode_reader.parse_cursor(position, stream)
        changed = foreign or since[0] < 0 or since[0] > end
    if before is not None:
        until, foreign = opencode_reader.parse_cursor(before, stream)
        if foreign or not 0 <= until[0] <= end:
            raise ValueError("较早记录的游标已失效")
    next_versions = {}
    if since is not None and not changed:
        rows = []
        emitted_keys = set()
        if watched:
            by_key = {(item["step"], item["sub"]): item for item in numbered}
            watched_steps = {wk[0] for wk in watched}
            # Deliver newly-appeared earlier sub-slots (a reply that shows up before an already-numbered tool).
            for item in numbered:
                key = (item["step"], item["sub"])
                if key <= since and key not in watched and item["step"] in watched_steps and item.get("role") in ("assistant", "tool"):
                    rows.append(item)
                    emitted_keys.add(key)
            for key, previous in sorted(watched.items()):
                if key > since:
                    continue
                item = by_key.get(key)
                if item is None:
                    if key[0] in open_steps:
                        next_versions[key] = previous
                    continue
                current_ver = _simple_version(item)
                if current_ver != previous:
                    rows.append(item)
                    emitted_keys.add(key)
                    next_versions[key] = current_ver
                elif key[0] in open_steps:
                    next_versions[key] = previous
        rows.extend(item for item in numbered if (item["step"], item["sub"]) > since and (item["step"], item["sub"]) not in emitted_keys)
        more = len(rows) > limit
        picked = rows[:limit]
    else:
        bound = until if until is not None else (end, -1)
        rows = [item for item in numbered if (item["step"], item["sub"]) < bound]
        more = len(rows) > limit
        picked = rows[-limit:]
    messages = []
    for item in picked:
        key = (item["step"], item["sub"])
        msg = {
            "id": opencode_reader.cursor(stream, item["step"], item["sub"]),
            "time": item["time"],
            "role": item["role"],
            "type": item["type"],
            "text": item["text"],
        }
        if not changed and key in watched:
            msg["revised"] = True
        if "tool" in item:
            msg["tool"] = item["tool"]
        if msg["role"] == "assistant" and msg["type"] == "text":
            files = list(delivered_files(msg["text"]))
            if files:
                msg["files"] = files
        messages.append(msg)
    if changed:
        messages.insert(0, {
            "id": f"{stream}:notice",
            "time": None,
            "role": "assistant",
            "type": "notice",
            "text": "从这里起是新的一段对话",
        })
    if more and since is not None and not changed and picked:
        proposed = max(since, (picked[-1]["step"], picked[-1]["sub"]))
    elif until is None:
        proposed = (end, -1)
    else:
        proposed = None
    next_after = (
        opencode_reader._cursor_holding_open(stream, proposed[0], proposed[1], numbered, open_steps)
        if proposed is not None else None
    )
    if next_after is not None:
        for item in picked:
            key = (item["step"], item["sub"])
            if item["step"] in open_steps and item["role"] in ("assistant", "tool"):
                next_versions[key] = _simple_version(item)
            else:
                next_versions.pop(key, None)
        if len(next_versions) > 24:
            next_versions = dict(list(sorted(next_versions.items()))[-24:])
        next_after += "".join(f"~{step}.{sub}.{ver}" for (step, sub), ver in sorted(next_versions.items()))
    next_before = (
        opencode_reader.cursor(stream, picked[0]["step"], picked[0]["sub"])
        if picked and (until is None or more) else None
    )
    return {
        "messages": messages,
        "after": next_after,
        "before": next_before,
        "has_more": more,
        "switched": changed,
        "record_created": created,
        "end": total_count,
        "notice": None,
    }


def _event_time_ns(value, fallback_ns):
    if value is None or isinstance(value, bool):
        return fallback_ns
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value <= 0:
            return fallback_ns
        num = float(value)
        if num < 100_000_000_000:
            return int(num * 1_000_000_000)
        if num < 100_000_000_000_000:
            return int(num * 1_000_000)
        if num < 100_000_000_000_000_000:
            return int(num * 1_000)
        return int(value)
    text = str(value).strip()
    if not text:
        return fallback_ns
    if text.isdigit():
        return _event_time_ns(int(text), fallback_ns)
    parsed = iso_ns(text)
    return parsed if parsed > 0 else fallback_ns


def user_inputs_taken(vendor, path, session=None):
    """Human user inputs recorded in cursor-agent, gemini, kimi, zcode, or dsh logs: [(time_ns, text, origin)]."""
    path = Path(path)
    try:
        real = path.resolve()
        st = real.stat()
    except OSError:
        return []
    if vendor == "cursor-agent":
        events = []
        try:
            with real.open("rb") as handle:
                end = complete_end(handle, os.fstat(handle.fileno()).st_size)
                for offset, raw in slice_lines(handle, 0, end):
                    row = obj(decode(raw))
                    role, parts = blocks(row, "cursor-agent")
                    if role != "user":
                        continue
                    body = visible(content(parts)).strip()
                    if body:
                        when = _event_time_ns(row.get("timestamp") or row.get("createdAt") or row.get("time"), 0)
                        origin = {
                            "key": f"cursor-agent:{st.st_dev}:{st.st_ino}::{offset}",
                            "dev": st.st_dev,
                            "ino": st.st_ino,
                            "offset": offset,
                        }
                        events.append((when, body, origin))
        except OSError:
            return []
        return events
    readers = {"gemini": gemini_reader, "kimi": kimi_reader, "zcode": zcode_reader, "dsh": dsh_reader}
    reader = readers.get(vendor)
    if reader is None:
        return []
    try:
        rows = reader.messages_of(real, session) if vendor == "zcode" else reader.messages_of(real)
    except Exception:
        return []
    events = []
    for item in rows:
        if item.get("role") == "user" and item.get("type") == "text":
            body = (item.get("text") or "").strip()
            if body:
                ident = item.get("event_id") if item.get("event_id") is not None else item.get("step")
                origin = {
                    "key": f"{vendor}:{st.st_dev}:{st.st_ino}:{session or ''}:{ident}",
                    "dev": st.st_dev,
                    "ino": st.st_ino,
                }
                if isinstance(item.get("offset"), int):
                    origin["offset"] = item["offset"]
                events.append((_event_time_ns(item.get("time"), 0), body, origin))
    return events


def read_page(vendor, path, *, after=None, before=None, limit=200, session=None, visible_at=None, historical=False):
    if vendor not in VENDORS:
        raise ValueError("暂不支持这种会话记录格式")
    if after is not None and before is not None:
        raise ValueError("after 和 before 只能选一个")
    if not 1 <= limit <= 200:
        raise ValueError("limit 必须在 1 到 200 之间")
    if vendor == "opencode":
        stat, stream, created = opencode_reader.read_stat(path, session)
        page = opencode_reader.page(path, session, stream, created, after, before, limit, visible_at=visible_at)
        for message in page["messages"]:
            if message["role"] == "assistant" and message["type"] == "text":
                files = list(delivered_files(message["text"]))
                if files:
                    message["files"] = files
        return page
    simple_readers = {"kimi": kimi_reader, "zcode": zcode_reader, "dsh": dsh_reader, "gemini": gemini_reader}
    if vendor in simple_readers:
        return _simple_page(vendor, simple_readers[vendor], path, session, after, before, limit, visible_at)

    with open(path, "rb") as handle:
        if vendor == "agy":
            stat = os.fstat(handle.fileno())
            page = agy_reader.page(path, agy_reader.stream_for(vendor, path, stat),
                                   getattr(stat, "st_birthtime", None), after, before, limit, visible_at=visible_at, historical=historical)
        else:
            page = Reader(handle, vendor, path).page(after, before, limit, visible_at=visible_at, historical=historical)
    if vendor == "agy":
        for message in page["messages"]:
            if message["role"] == "assistant" and message["type"] == "text":
                files = list(delivered_files(message["text"]))
                if files:
                    message["files"] = files
    return page


def _turn_scan(rows, lines):
    written = {}
    for count, raw in enumerate(rows):
        row = obj(decode(raw))
        role, parts = blocks(row, "claude")
        message = obj(row.get("message"))
        if role == "assistant":
            tokens = obj(message.get("usage")).get("output_tokens")
            if isinstance(tokens, int):
                # A reply is recorded block by block; reading newest first, keep its latest count.
                written.setdefault(message.get("id"), tokens)
        elif role == "user" and row.get("type") == "user" and visible(content(parts)).strip():
            # A message typed mid-turn joins the turn in progress; it does not start one.
            try:
                since = datetime.fromisoformat(row.get("timestamp").replace("Z", "+00:00")).timestamp()
            except (AttributeError, ValueError):
                since = None
            return {"since": since, "tokens": sum(written.values()), "written": dict(written), "partial": False}
        if lines is not None and count >= lines:
            break
    return {"since": None, "tokens": sum(written.values()), "written": written, "partial": True}


def turn_window(vendor, path, start=None, lines=4000):
    """The turn in the newest lines, or only in bytes at and after start when that offset is already known."""
    if vendor != "claude":
        return None
    with open(path, "rb") as handle:
        end = complete_end(handle, os.fstat(handle.fileno()).st_size)
        if start is not None and start > end:
            return {"since": None, "tokens": None, "written": {}, "partial": True, "end": end, "beyond": True}
        if start is None:
            rows = []
            for count, (_, raw) in enumerate(reverse_lines(handle, end)):
                rows.append(raw)
                if count >= lines:
                    break
        else:
            rows = [raw for _, raw in reversed(slice_lines(handle, start, end))]
    found = _turn_scan(rows, lines)
    found["end"] = end
    found["beyond"] = False
    return found


def turn(vendor, path, lines=4000):
    """When the turn in progress began and how many tokens the agent has written in it. Claude records only."""
    found = turn_window(vendor, path, lines=lines)
    if not found or found.get("partial") or found.get("beyond"):
        return None
    return {"since": found["since"], "tokens": found["tokens"]}


def count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def rollout_usage(row):
    payload = obj(row.get("payload"))
    if row.get("type") == "token_usage_record":
        return {"used": count(obj(payload.get("usage")).get("input_tokens")), "window": None}
    if row.get("type") == "event_msg" and payload.get("type") == "token_count":
        info = obj(payload.get("info"))
        return {"used": count(obj(info.get("last_token_usage")).get("input_tokens")),
                "window": count(info.get("model_context_window")) or None}
    return None


def context_from_row(vendor, row):
    if vendor == "codex":
        sample = rollout_usage(row)
        return sample if sample and sample["used"] is not None else None
    if vendor == "claude" and row.get("type") == "assistant" and not row.get("isSidechain"):
        message = obj(row.get("message"))
        if row.get("isApiErrorMessage") or message.get("model") == "<synthetic>":
            return None
        usage = obj(message.get("usage"))
        parts = [count(usage.get(name)) for name in
                 ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
        # A zero-output placeholder can precede the final Claude usage record.
        empty_placeholder = (not any(parts) and usage.get("output_tokens") == 0
                             and not message.get("stop_reason") and not message.get("content"))
        if not empty_placeholder and any(part is not None for part in parts):
            # Only request usage carries a limit here. The status line's context_window
            # can be a display budget, unrelated to the actual model limit.
            window = count(usage.get("context_window_size")) or count(usage.get("model_context_window"))
            return {"used": sum(part or 0 for part in parts), "window": window or None}
    return None


def settings_from_row(vendor, row):
    record_type = {"claude": "api-request", "codex": "turn_context"}.get(vendor)
    if record_type is None or row.get("type") != record_type or row.get("isSidechain"):
        return None
    if vendor == "claude":
        params = obj(row.get("params"))
        model, effort = params.get("model"), obj(params.get("output_config")).get("effort")
    else:
        payload = obj(row.get("payload"))
        model, effort = payload.get("model"), payload.get("effort")
    return {key: value if isinstance(value, str) and value.strip() else None
            for key, value in (("model", model), ("effort", effort))}


def estimate_tokens(text):
    """Estimate token count from plain text, accounting for CJK vs ASCII density."""
    if not isinstance(text, str) or not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af")
    other = len(text) - cjk
    return int(cjk * 0.75 + other / 4.0)


def estimate_context_from_messages(messages, vendor=None, model=None, base_overhead=4000):
    """Fallback context token estimate when a CLI log does not record exact usage."""
    if not messages:
        return None
    from sessions.agents import model_context_window
    total = int(base_overhead)
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        total += estimate_tokens(msg.get("text"))
        tool = msg.get("tool")
        if isinstance(tool, dict):
            total += estimate_tokens(tool.get("summary")) + estimate_tokens(tool.get("preview"))
    return {"used": total, "window": model_context_window(vendor, model), "estimated": True}


def rollout_meter(path, lines=4000):
    """Read the latest request within the current turn, stopping at its start or compaction."""
    used = window = model = provider = None
    with open(path, "rb") as handle:
        end = complete_end(handle, os.fstat(handle.fileno()).st_size)
        for index, (_, raw) in enumerate(reverse_lines(handle, end)):
            if index >= lines:
                break
            row = obj(decode(raw))
            kind, payload = row.get("type"), obj(row.get("payload"))
            if kind == "event_msg" and payload.get("type") == "task_started":
                window = count(payload.get("model_context_window")) or window
                break
            if kind == "compacted" or (kind == "event_msg" and payload.get("type") == "context_compacted"):
                break
            if kind == "turn_context" and model is None:
                model = obj(settings_from_row("codex", row)).get("model")
            usage = rollout_usage(row)
            if usage is not None:
                window = window or usage["window"]
                if used is None:
                    used = usage["used"]
        if not model and end:
            handle.seek(0)
            meta = obj(decode(handle.readline(end)))
            if meta.get("type") == "session_meta":
                provider = obj(meta.get("payload")).get("model_provider")
    return {"used": used, "window": window, "model": model, "provider": provider}


def cursor_meter(member, session):
    """A crew log is shared across restarts. Both the member and chat must match.

    A result's usage totals every request of its turn, so it is the latest request's input only when the turn ran
    no tool and logged one start row. One turn can log several start rows; only the previous result bounds it.
    """
    if not isinstance(member, str) or not member or member != Path(member).name or not session:
        return None
    path = cursor_log_dir() / (member + ".jsonl")
    if path.is_symlink() or not path.is_file():
        return None
    sample = None
    starts = 0
    with path.open("rb") as handle:
        end = complete_end(handle, os.fstat(handle.fileno()).st_size)
        for _, raw in reverse_lines(handle, end):
            row = obj(decode(raw))
            if row.get("chat") != session or row.get("name") != member:
                continue
            kind = row.get("type")
            if sample is not None:
                if kind == "result":
                    break
                if kind == "start":
                    starts += 1
                if kind == "tool" or starts > 1:
                    # A multi-step result may total several provider requests.
                    sample["used"] = None
                    break
            elif kind == "result" and row.get("ok") is True:
                usage = obj(row.get("usage"))
                used = count(usage.get("inputTokens"))
                cached = count(usage.get("cacheReadTokens", 0))
                sample = {"used": used + cached if used is not None and cached is not None else None,
                          "window": count(usage.get("contextWindow")) or None,
                          "model": row.get("model") if isinstance(row.get("model"), str) else None}
    if sample and sample["used"] is not None:
        from sessions.agents import model_context_window
        # More than the window the steward divides by cannot be the current context.
        if sample["used"] > (sample["window"] or model_context_window("cursor-agent", sample["model"])):
            sample["used"] = None
    return sample


def context(vendor, path, lines=4000, *, session=None, member=None):
    """How full the context is after the latest request: {"used": tokens, "window": size or None}.

    Claude records what each request read (fresh, cached, and newly cached input) and may omit the limit.
    Codex records both. agy and gemini record input tokens in their session metadata.
    """
    if vendor == "opencode":
        return opencode_reader.context_of(path, session)
    if vendor in ("codex", "glm", "minimax", "cursor-agent"):
        sample = cursor_meter(member, session) if vendor == "cursor-agent" else rollout_meter(path, lines)
        if sample and sample["used"] is not None:
            return {"used": sample["used"], "window": sample["window"]}
        return None
    if vendor == "agy":
        return agy_reader.context_of(path)
    if vendor == "gemini":
        return gemini_reader.context_of(path)
    if vendor != "claude":
        return None
    with open(path, "rb") as handle:
        end = complete_end(handle, os.fstat(handle.fileno()).st_size)
        for number, (_, raw) in enumerate(reverse_lines(handle, end)):
            found = context_from_row(vendor, obj(decode(raw)))
            if found:
                return found
            if number >= lines:
                break
    return None


def session_settings(vendor, path, lines=4000, session=None):
    """Read both values from the newest complete request/turn record."""
    values = {"model": None, "effort": None}
    if vendor == "agy":
        return agy_reader.settings_of(path)
    if vendor == "opencode":
        return opencode_reader.settings_of(path, session)
    if vendor == "zcode":
        return zcode_reader.settings_of(path, session)
    if vendor == "dsh":
        return dsh_reader.settings_of(path)
    if vendor == "gemini":
        return gemini_reader.settings_of(path)
    if vendor not in ("claude", "codex"):
        return values
    with open(path, "rb") as handle:
        end = complete_end(handle, os.fstat(handle.fileno()).st_size)
        for number, (_, raw) in enumerate(reverse_lines(handle, end)):
            if number >= lines:
                break
            row = obj(decode(raw))
            if vendor == "claude" and not row.get("isSidechain") and row.get("type") == "assistant" and not values["model"]:
                model = obj(row.get("message")).get("model")
                if isinstance(model, str) and model.strip() and model != "<synthetic>":
                    values["model"] = model
            found = settings_from_row(vendor, row)
            if found:
                return {"model": found["model"] or values["model"], "effort": found["effort"]}
    return values


ACTIVITY_VERBS = {
    "thinking": "思考中…", "replying": "写回复…", "shell": "跑命令…",
    "reading": "读文件…", "editing": "改文件…", "searching": "搜代码…",
    "web": "查网页…", "delegating": "派子代理…", "waiting": "等待中…",
    "planning": "列清单…", "tool": "用工具…",
}
CODEX_TOOL_ACTIONS = {
    "bash": "shell", "shell": "shell", "exec": "shell", "exec_command": "shell", "shell_command": "shell",
    "read": "reading", "read_file": "reading",
    "write": "editing", "edit": "editing", "apply_patch": "editing",
    "grep": "searching", "glob": "searching",
    "websearch": "web", "webfetch": "web",
    "update_plan": "planning", "todowrite": "planning",
}
CURSOR_TOOL_ACTIONS = {
    "shelltoolcall": "shell", "shell": "shell",
    "readtoolcall": "reading", "read": "reading", "lstoolcall": "reading",
    "greptoolcall": "searching", "globtoolcall": "searching", "grep": "searching", "glob": "searching",
    "edittoolcall": "editing", "writetoolcall": "editing", "deletetoolcall": "editing",
    "write": "editing", "edit": "editing",
    "tasktoolcall": "delegating", "task": "delegating",
}
_cursor_logs = {}


def epoch_seconds(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def positive_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def activity_view(state):
    if not state or not state.get("working"):
        return {"working": False, "since": None, "tokens": None}
    action = state.get("action") or "thinking"
    tokens = state.get("tokens") if state.get("counted") else None
    return {"working": True, "since": state.get("since"), "tokens": tokens,
            "action": action, "verb": ACTIVITY_VERBS.get(action, "用工具…")}


def codex_action(payload):
    event = payload.get("type")
    mapped = {"reasoning": "thinking", "message": "replying", "web_search_call": "web",
              "local_shell_call": "shell"}.get(event)
    if mapped:
        return mapped
    if event not in ("function_call", "custom_tool_call"):
        return None
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "tool"
    verb = name.strip().rsplit("__", 1)[-1].rsplit(".", 1)[-1].lower()
    return CODEX_TOOL_ACTIONS.get(verb, "tool")


def apply_codex_event(state, row):
    kind = row.get("type")
    payload = obj(row.get("payload"))
    event = payload.get("type")
    if kind == "event_msg" and event == "task_started":
        state.update(working=True, since=epoch_seconds(row.get("timestamp")), tokens=None,
                     action="thinking", out_base=state["out_now"], counted=False)
    elif kind == "event_msg" and event in ("task_complete", "turn_aborted"):
        state["working"] = False
    elif kind == "event_msg" and event == "token_count":
        out = obj(obj(payload.get("info")).get("total_token_usage")).get("output_tokens")
        if isinstance(out, int):
            state["out_now"] = out
            if state["working"]:
                state["tokens"] = max(0, out - state["out_base"])
                state["counted"] = True
    elif kind == "response_item" and state["working"] and payload.get("role") != "user":
        action = codex_action(payload)
        if action:
            state["action"] = action


def fresh_codex():
    return {"working": False, "since": None, "tokens": None, "action": None,
            "out_base": 0, "out_now": 0, "counted": False}


def cursor_log_dir():
    raw = os.environ.get("FLEET_CURSOR_LOG_DIR")
    if isinstance(raw, str) and raw.strip():
        return Path(raw).expanduser()
    return Path.home() / "fleet-data" / "crew" / "cursor-logs"


def cursor_tool_action(name):
    if not isinstance(name, str) or not name.strip():
        return "tool"
    return CURSOR_TOOL_ACTIONS.get(name.strip().lower(), "tool")


def cursor_log_for(chat_id, root):
    if not isinstance(chat_id, str) or not chat_id or not root.is_dir():
        return None
    try:
        signature = tuple(sorted((path.name, path.stat().st_mtime_ns, path.stat().st_size)
                                 for path in root.glob("*.jsonl")))
    except OSError:
        return None
    key = (str(root), chat_id)
    cached = _cursor_logs.get(key)
    if cached and cached[0] == signature:
        return cached[1]
    best = None
    for path in root.glob("*.jsonl"):
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 8192))
                tail = handle.read().splitlines()
            stamp = path.stat().st_mtime_ns
        except OSError:
            continue
        row = {}
        for raw in reversed(tail):
            row = obj(decode(raw))
            if row:
                break
        if row.get("chat") != chat_id:
            continue
        if best is None or stamp > best[0]:
            best = (stamp, path)
    found = best[1] if best else None
    _cursor_logs[key] = (signature, found)
    return found


def take_cursor_usage(state, row):
    out = obj(row.get("usage")).get("outputTokens")
    if isinstance(out, int) and out >= 0:
        state["tokens"] = out
        state["counted"] = True


def cursor_member_state(chat_id, root=None):
    root = Path(root) if root is not None else cursor_log_dir()
    path = cursor_log_for(chat_id, root)
    if path is None:
        return None
    state = {"working": False, "since": None, "tokens": None, "action": "thinking",
             "model": None, "counted": False}
    try:
        with path.open("rb") as handle:
            for raw in handle:
                if not raw.endswith(b"\n"):
                    continue
                row = obj(decode(raw))
                if row.get("chat") not in (None, chat_id):
                    continue
                kind = row.get("type")
                if kind == "start":
                    state.update(working=True, since=positive_number(row.get("ts")), tokens=None,
                                 action="thinking", counted=False)
                    model = row.get("model")
                    if isinstance(model, str) and model.strip():
                        state["model"] = model.strip()
                elif kind == "tool" and state["working"]:
                    state["action"] = cursor_tool_action(row.get("tool"))
                    take_cursor_usage(state, row)
                elif kind == "result":
                    take_cursor_usage(state, row)
                    state["working"] = False
    except OSError:
        return None
    return state


class LiveLog:
    """Keep per-member JSONL progress independent of any client's page cursor."""
    def __init__(self):
        self.lock = Lock()
        self.window = None
        self.after = None
        self.calls = {}
        self.context = None
        self.settings = None
        self.turn = None
        self.codex = None

    def read(self, vendor, path, after, before, limit, status, *, visible_at=None, member_cursors=False):
        with self.lock, open(path, "rb") as handle:
            stat = os.fstat(handle.fileno())
            old = self.window
            window = LogWindow.inspect(handle, vendor, path, stat, old)
            reader = Reader(handle, vendor, path, source_stat=stat, window=window)
            continuing = old is not None and old.stream == window.stream
            if continuing and after and after == self.after:
                reader.calls = self.calls
            page = reader.page(after, before, limit, visible_at=visible_at)
            if member_cursors and window.stream != window.identity:
                # Archive readers reopen the file without the live copy-truncate generation.
                page["_file_identity"] = window.identity
            if before is None:
                # The result of a tool call often lands in the poll after the call itself.
                # Keep only recent summaries. Independent history reads have their own lookup.
                self.calls = reader.calls
                if len(self.calls) > 512:
                    self.calls = dict(list(self.calls.items())[-512:])
                self.after = page["after"]
            floor = old.end if continuing else 0
            if not continuing:
                self.context = self.settings = self.turn = self.codex = None
            if vendor == "claude" and (not continuing or floor != window.end):
                self.update_metadata(handle, vendor, window.end, floor, continuing)
            if vendor == "claude" and (status == "busy" or self.turn is not None) and (
                    self.turn is None or floor != window.end):
                self.update_turn(handle, window.end, floor)
            if vendor == "claude" and status == "busy":
                page["activity"] = dict(working=True, since=self.turn["since"],
                                        tokens=self.turn["tokens"] if not self.turn["partial"] else None)
            elif vendor == "claude" and status:
                page["activity"] = dict(working=False, since=None, tokens=None)
            elif vendor == "codex":
                if self.codex is None or not continuing:
                    self.update_codex(handle, window.end, 0, reset=True)
                elif floor != window.end:
                    self.update_codex(handle, window.end, floor, reset=False)
                page["activity"] = activity_view(self.codex)
            elif vendor in ("cursor", "cursor-agent"):
                self.apply_cursor(path, page)
            self.window = window
            return page, self.context, self.settings

    def update_codex(self, handle, end, floor, reset):
        if reset or self.codex is None:
            self.codex = fresh_codex()
            floor = 0
        handle.seek(floor)
        while handle.tell() < end:
            raw = handle.readline(end - handle.tell())
            if not raw:
                break
            if raw.endswith(b"\n"):
                row = obj(decode(raw))
                apply_codex_event(self.codex, row)
                kind, payload = row.get("type"), obj(row.get("payload"))
                event = payload.get("type") if kind == "event_msg" else None
                if event == "task_started" or kind == "compacted" or event == "context_compacted":
                    self.codex["window"] = count(payload.get("model_context_window")) or None
                    self.context = None
                usage = rollout_usage(row)
                if usage is not None and usage["used"] is not None:
                    self.context = {"used": usage["used"], "window": self.codex.get("window") or usage["window"]}
                if row.get("type") == "turn_context":
                    self.settings = settings_from_row("codex", row) or self.settings

    def apply_cursor(self, path, page):
        state = cursor_member_state(Path(path).parent.name)
        if not state:
            return
        page["activity"] = activity_view(state)
        if state.get("model"):
            self.settings = {"model": state["model"], "effort": None}

    def update_metadata(self, handle, vendor, end, floor, continuing):
        context_value = settings = None
        for index, (_, raw) in enumerate(reverse_lines(handle, end, floor, aligned=True)):
            if not continuing and index > 4000:
                break
            row = obj(decode(raw))
            context_value = context_value or context_from_row(vendor, row)
            if continuing or index < 4000:
                settings = settings or settings_from_row(vendor, row)
            if context_value and settings:
                break
        self.context = context_value or self.context
        self.settings = settings or self.settings

    def update_turn(self, handle, end, floor):
        old = self.turn
        rows = reverse_lines(handle, end, floor if old else 0, aligned=True)
        turn = _turn_scan((raw for _, raw in rows), None if old else 4000)
        if old and turn["partial"]:
            written = {**old["written"], **turn["written"]}
            turn = {**old, "written": written, "tokens": sum(written.values())}
        self.turn = turn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vendor", choices=sorted(VENDORS))
    parser.add_argument("path")
    page = parser.add_mutually_exclusive_group()
    page.add_argument("--after")
    page.add_argument("--before")
    parser.add_argument("--limit", type=int, default=200)
    args = parser.parse_args()
    try:
        print(json.dumps(read_page(args.vendor, args.path, after=args.after, before=args.before,
                                   limit=args.limit), ensure_ascii=False))
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
