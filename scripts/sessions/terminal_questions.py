"""Question and answer records from a single registered terminal's append-only log."""

import hashlib
import json
import os
from datetime import datetime, timezone
from threading import Lock

from sessions.transcript import LogWindow, decode, obj, stream_id

ASYNC = "request_user_input_async"
PLAN = "request_user_input"
REPLY = "send_user_message_question_reply"
# Codex closes every turn with one of these events. A question nobody answered left the screen with it.
TURN_END = ("task_complete", "turn_aborted")
# Codex files these under the user role without anyone typing, so they are not a new turn.
CONTEXT = ("<environment_context>", "# AGENTS.md instructions")


def items(value):
    return value if isinstance(value, list) else []


def texts(value):
    for part in items(value):
        text = obj(part).get("text")
        if isinstance(text, str):
            yield text.strip()


def questions(tool, call, args, stamp):
    if not isinstance(call, str) or not call:
        return
    batch = items(obj(args).get("questions"))
    for index, question in enumerate(batch):
        question = obj(question)
        title = question.get("title") or question.get("question")
        if not isinstance(title, str) or not title.strip():
            continue
        options = []
        for option in items(question.get("options")):
            label = option if isinstance(option, str) else obj(option).get("label")
            if isinstance(label, str) and label:
                options.append(label)
        field = question.get("id")
        yield (call, index), dict(tool=tool, call_id=call, index=index, question=title,
                                  options=options, asked_at=stamp, field=field if isinstance(field, str) else None,
                                  grouped=len(batch) > 1,
                                  multi=bool(question.get("multiSelect")))


def codex(row, pending, replies):
    if row.get("type") == "event_msg":
        if obj(row.get("payload")).get("type") in TURN_END:
            pending.clear()
        return
    if row.get("type") != "response_item":
        return
    item = obj(row.get("payload"))
    kind = item.get("type")
    tool = item.get("name")
    call = item.get("call_id")
    if kind == "function_call" and tool in (ASYNC, PLAN):
        pending.update(questions(tool, call, decode(item.get("arguments")), row.get("timestamp")))
    elif kind == "function_call_output" and isinstance(call, str):
        # Async dispatch first returns {"accepted":true}. Only a user reply completes it.
        answers = obj(obj(decode(item.get("output"))).get("answers"))
        for key, q in list(pending.items()):
            if key[0] == call and q["tool"] == PLAN and q["field"] in answers:
                replies[key] = q, obj(answers[q["field"]]).get("answers")
                del pending[key]
    elif kind == "message" and item.get("role") == "user":
        parts = items(item.get("content"))
        answered = False
        for value in texts(parts):
            if not value.startswith(f"<{REPLY}>") or not value.endswith(f"</{REPLY}>"):
                continue
            answered = True
            for reply in items(decode(value[len(REPLY)+2:-(len(REPLY)+3)])):
                identity = decode(obj(reply).get("questionItemId"))
                if not isinstance(identity, list) or len(identity) != 3:
                    continue
                name, call, index = identity
                if not isinstance(call, str) or type(index) != int:
                    continue
                q = pending.get((call, index))
                if q and q["tool"] == name and "answer" in reply:
                    replies[call, index] = q, reply["answer"]
                    del pending[call, index]
        # Any other typed turn, or an interrupt notice, means the asking turn is over on screen.
        if not answered and not any(value.startswith(CONTEXT) for value in texts(parts)):
            pending.clear()


def claude(row, pending, replies):
    if row.get("isSidechain"):
        return
    if row.get("type") == "system":
        # Written once a turn ends. A question still unanswered ended with it.
        if row.get("subtype") == "turn_duration":
            pending.clear()
        return
    if row.get("type") not in ("assistant", "user"):
        return
    blocks = items(obj(row.get("message")).get("content"))
    for block in blocks:
        block = obj(block)
        if row["type"] == "assistant" and block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
            pending.update(questions("AskUserQuestion", block.get("id"), block.get("input"), row.get("timestamp")))
        elif row["type"] == "user" and block.get("type") == "tool_result":
            answers = obj(obj(row.get("toolUseResult")).get("answers"))
            for key, q in list(pending.items()):
                if key[0] == block.get("tool_use_id"):
                    replies[key] = q, None if block.get("is_error") else answers.get(q["question"])
                    del pending[key]
    # A typed prompt, an interrupt notice or a local command: the old question can no longer be answered.
    if row["type"] == "user" and not any(obj(block).get("type") == "tool_result" for block in blocks):
        pending.clear()


class QuestionLog:
    def __init__(self):
        self.identity = None
        self.window = None
        self.pending = {}

    def read(self, vendor, path):
        old = self.window
        stat = path.stat()
        if (old and old.identity == stream_id(vendor, path, stat)
                and (old.size, old.mtime) == (stat.st_size, stat.st_mtime_ns)):
            return {}
        replies = {}
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            window = LogWindow.inspect(handle, vendor, path, stat, old)
            if old and window.stream == old.stream:
                offset = old.end
                pending = self.pending.copy()
            else:
                offset = 0
                pending = {}
            handle.seek(offset)
            if vendor == "codex":
                parse, ask = codex, b'request_user_input'
            else:
                parse, ask = claude, b'AskUserQuestion'
            while offset < window.end:
                line = handle.readline(window.end - offset)
                if not line.endswith(b"\n"):
                    raise OSError("record changed while reading")
                offset += len(line)
                # While a question waits, any later row may end its turn or start a new one.
                if ask in line or pending:
                    parse(obj(decode(line)), pending, replies)
            self.pending = pending
            self.window = window
            self.identity = window.identity
        return replies

    def rows(self, member, name):
        rows = []
        for (call, index), q in self.pending.items():
            identity = json.dumps([member, self.identity, call, index]).encode()
            rows.append(dict(q, qid="terminal-" + hashlib.sha256(identity).hexdigest()[:32],
                             source="terminal", asker_key=member, who=name, unanswered=True,
                             tasks=[], answer="", body="\n".join([q["question"], *q["options"]])))
        return rows


QUESTION_VENDORS = ("claude", "codex", "agy", "opencode", "gemini")


def _format_extra_questions(member, name, vendor, path, raw_items):
    try:
        ident = stream_id(vendor, path, path.stat())
    except OSError:
        ident = f"{vendor}:{path}"
    rows = []
    for item in raw_items:
        call = item.get("call_id") or "wait"
        index = item.get("index", 0)
        identity = json.dumps([member, ident, call, index]).encode()
        options = item.get("options") or []
        title = item.get("question") or (name + "在终端里等你定")
        rows.append(dict(
            item,
            qid="terminal-" + hashlib.sha256(identity).hexdigest()[:32],
            source="terminal",
            asker_key=member,
            who=name,
            question=title,
            options=options,
            unanswered=True,
            tasks=[],
            answer="",
            body="\n".join([title, *options]),
        ))
    return rows


class MemberQuestions:
    def __init__(self):
        self.logs = {}
        self.lock = Lock()

    def read(self, member, name, vendor, path, session=None):
        if vendor not in QUESTION_VENDORS:
            return [], {}
        if vendor in ("agy", "opencode", "gemini"):
            if vendor == "agy":
                from sessions import agy_reader
                raw = agy_reader.pending_questions_of(path)
            elif vendor == "opencode":
                from sessions import opencode_reader
                raw = opencode_reader.pending_questions_of(path, session)
            else:
                from sessions import gemini_reader
                raw = gemini_reader.pending_questions_of(path)
            return _format_extra_questions(member, name, vendor, path, raw), {}
        with self.lock:
            log = self.logs.setdefault(member, QuestionLog())
            replies = log.read(vendor, path)
            return log.rows(member, name), replies


def waiting_question(member, name, stream, status, panel):
    """Some Claude versions only persist tool_use after the user submits."""
    title, options, multi = panel or (name + "在终端里等你定", [], False)
    call = f"waiting-{status}"
    qid = hashlib.sha256(json.dumps([member, stream, call, title]).encode()).hexdigest()[:32]
    asked = datetime.fromtimestamp(status / 1000, timezone.utc).isoformat()
    return [dict(qid="terminal-" + qid, source="terminal", asker_key=member, who=name, tool="AskUserQuestion",
                 call_id=None, terminal_only=not panel, waiting_since=status, index=0, question=title, options=options, multi=multi,
                 asked_at=asked, unanswered=True, tasks=[], answer="", body="\n".join([title, *options]))]
