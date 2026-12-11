"""User-initiated terminal question delivery. Only numbered menu keys are sent."""

import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sessions import member_transcript as members
from lib import isolation_guard
from sessions.question_panel import claude_panel, codex_panel, plan_panel, with_panel
from sessions.terminal_questions import ASYNC, PLAN, QuestionLog, waiting_question


async def select(panel, question, value, text=None):
    screen = await panel.screen()
    title, options = question["question"], question["options"]
    if question["tool"] == ASYNC:
        # Shift-left opens the pending queue and cycles among its questions.
        seen = set()
        while not codex_panel(screen, title, options):
            footer = screen.rstrip().splitlines()[-1:] or [""]
            if not ("⇧← to answer" in screen.split("Queued follow-up inputs")[-1] or "⇧← next question" in footer[0]):
                return False
            if screen in seen or len(seen) >= 16:
                return False
            seen.add(screen)
            await panel.key("S-Left")
            await asyncio.sleep(0.15)
            screen = await panel.screen()
    elif question["tool"] == PLAN:
        if value == "other" or question.get("grouped") or not plan_panel(screen, title, options):
            return False
    elif question["tool"] == "AskUserQuestion":
        if claude_panel(screen) != (title, options, False) or question.get("multi") or question.get("grouped"):
            return False
    else:
        return False
    other = value == "other"
    if other:
        if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text) > 512:
            return False
        number = len(options) + 1
    elif value.isdecimal() and 0 < int(value) <= len(options):
        number = int(value)
    else:
        return False
    if number > 9:
        return False
    await panel.key(str(number))
    if other:
        await asyncio.sleep(0.15)
        screen = await panel.screen()
        marker = "Other" if question["tool"] == ASYNC else "Type something."
        cursor = "›" if question["tool"] == ASYNC else "❯"
        def selected(text):
            return any(line.strip() == f"{cursor} {number}. {text}" for line in screen.splitlines())
        if not selected(marker):
            return False
        await panel.type_text(text)
        await asyncio.sleep(0.15)
        screen = await panel.screen()
        matches = (codex_panel(screen, title, options, text) if question["tool"] == ASYNC
                   else claude_panel(screen, text) == (title, options, False))
        if not matches or not selected(text):
            return False
        await panel.key("Enter")
    return True


def verified(replies, question, value):
    for (call, index), (asked, answer) in replies.items():
        if question.get("call_id") and (call, index) != (question["call_id"], question["index"]):
            continue
        if asked["tool"] == PLAN:
            answer = answer[0] if isinstance(answer, list) and len(answer) == 1 else None
        if asked["question"] == question["question"] and asked["options"] == question["options"] and answer == value:
            return True
    return False


def deliver(member, qid, value, text=None):
    root = Path(os.environ["FLEET_HOME"])
    table = Path(os.environ.get("FLEET_TABLE") or root / "fleet-table.json")
    if not isolation_guard.roster_allowed(table, "answer_question.deliver"):
        return False
    row = json.loads(table.read_text(encoding="utf-8-sig")).get(member)
    if not isinstance(row, dict) or "import_token" in row:
        return False
    record = members.active_record(row, member)
    if not record or record[0] not in ("codex", "claude"):
        return False
    vendor, path = record
    log = QuestionLog()
    log.read(vendor, path)
    name = row.get("name") or member
    rows = log.rows(member, name)

    async def choose(panel):
        candidates = rows
        if vendor == "claude" and not candidates:
            status = members.claude_status_rows().get(path.stem)
            if status and status[1] == "waiting":
                candidates = waiting_question(member, name, log.identity, status[0], claude_panel(await panel.screen()))
        question = next((q for q in candidates if q["qid"] == qid), None)
        if not question or sum(q["question"] == question["question"] for q in candidates) != 1:
            return None
        return question if await select(panel, question, value, text) else None

    question = with_panel(row, member, choose)
    if not question:
        return False
    expected = text if value == "other" else question["options"][int(value) - 1]
    end = time.monotonic() + 6
    identity = log.identity
    while time.monotonic() < end:
        replies = log.read(vendor, path)
        if log.identity != identity:
            return False
        if verified(replies, question, expected):
            return True
        time.sleep(0.12)
    return False


def main():
    member, qid, value = sys.argv[1:]
    if not re.fullmatch(r"terminal-[a-f0-9]{32}", qid):
        return False
    token = hashlib.sha256(json.dumps([os.environ["FLEET_HOME"], member]).encode()).hexdigest()
    lockdir = Path(tempfile.gettempdir()) / f"fleet-question-locks-{os.getuid()}"
    lockdir.mkdir(mode=0o700, exist_ok=True)
    with (lockdir / token).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return deliver(member, qid, value, sys.stdin.read(2049) if value == "other" else None)


if __name__ == "__main__":
    try:
        delivered = main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError,
            members.fleet_import.ImportErrorDetail):
        delivered = False
    print("answered" if delivered else "open-terminal")
