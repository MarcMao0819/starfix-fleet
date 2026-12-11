"""Read the editable rows of Claude Code from one styled terminal snapshot."""

import calendar
import json
import os
from pathlib import Path
import re
import sys
import time

from iterm_draft import read

BOTTOM_RULE = re.compile(r"^─{4,}\s*$")
TOP_RULE = re.compile(r"^─{4,}(?: .+ ─+)?\s*$")
QUEUE_HINT = "Press up to edit queued messages"
QUEUE_MARK = re.compile(r"^\s*(?:⎿\s+)?Queued · (.+) to send now\s*$")
CONFLICT_NOTICE = re.compile(
    (r"Not loaded: a custom /[\w.:-]+\. Rename it, then restart\. "
     r"Claude Code has a built-in command of that name\.?").replace(" ", "")
)
SHORTCUT_STATUS = {"? for shortcuts", "← for agents", "esc to interrupt"}
MODE_STATUS = re.compile(r"^(?:⏵⏵|⏸) .+ mode on(?:\s|$)")
SGR = re.compile(r"\x1b\[([0-9;]*)m")
CLEAR_PICKER_SELECTED = re.compile(r"^❯\s+/clear\s+\S")
DIALOG_OPTION = re.compile(r"^(?:❯\s+)?\d+\.\s+\S")
CLEAR_REFUSED = re.compile(r"unrecognized command\s+['\"]?/clear\b", re.I)
LSTART = "%a %b %d %H:%M:%S %Y"
SESSION_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def tmux_rows(screen):
    faint = False
    rows = []
    for line in screen.splitlines():
        cells = []
        start = 0
        for match in SGR.finditer(line):
            cells.extend((ch, faint) for ch in line[start:match.start()])
            codes = iter(int(n or 0) for n in match[1].split(";"))
            for code in codes:
                if code in (38, 48, 58):
                    count = {5: 1, 2: 3}.get(next(codes, 0), 0)
                    for _ in range(count):
                        next(codes, None)
                elif code in (0, 22):
                    faint = False
                elif code == 2:
                    faint = True
            start = match.end()
        cells.extend((ch, faint) for ch in line[start:])
        rows.append(cells)
    return rows


def without_faint(text):
    """Drop dim spans. Bright characters stay, so a grey suggestion is not typed text."""
    if not text:
        return ""
    return "\n".join("".join(ch for ch, faint in row if not faint) for row in tmux_rows(text))


def inspect(rows, monochrome=False, *, report_rate_limit=True):
    # iTerm reports untouched screen cells between words as NUL.
    rows = [[(" " if ch == "\0" else ch, faint) for ch, faint in cells] for cells in rows]
    lines = ["".join(ch for ch, _ in cells) for cells in rows]
    bottom = next((i for i in reversed(range(len(lines))) if BOTTOM_RULE.fullmatch(lines[i])), -1)
    top = next((i for i in reversed(range(bottom)) if TOP_RULE.fullmatch(lines[i])), -1)
    footer_rows = lines[bottom + 1:]
    footer = [line.strip() for line in footer_rows if line.strip()]
    if (("Do you want to proceed?" in footer or any("Esc to cancel" in line for line in footer)) and
            any(re.match(r"❯\s+\d+\. ", line) for line in footer)):
        return "DIALOG", ""
    if any(re.match(r"❯\s+/[\w:-]+(?:\s|$)", line) for line in footer):
        return "MENU", ""
    if any(line.startswith(("❯ ", "❯\xa0", "› ")) for line in footer):
        return "BUSY", ""
    if top < 0 or bottom <= top + 1:
        return "BUSY", ""
    prompt = lines[top + 1]
    if prompt != "❯" and not prompt.startswith(("❯\xa0", "❯ ")):
        return "BUSY", ""
    # A transient notification can start in column one and wrap. Consume only
    # the known notification; a following dialog still invalidates the frame.
    index = 0
    while index < len(footer_rows):
        line = footer_rows[index].rstrip()
        index += 1
        if not line or line.startswith(" ") or MODE_STATUS.match(line) or line in SHORTCUT_STATUS or QUEUE_MARK.fullmatch(line):
            continue
        if line.startswith("Not loaded:"):
            # A narrow terminal may wrap in the middle of a word.
            compact = "".join(line.split())
            while not CONFLICT_NOTICE.fullmatch(compact) and index < len(footer_rows):
                compact += "".join(footer_rows[index].split())
                index += 1
            if CONFLICT_NOTICE.fullmatch(compact):
                continue
        return "BUSY", ""
    body = []
    for index in range(top + 1, bottom):
        cells = rows[index][2:] if index == top + 1 or lines[index].startswith("  ") else rows[index]
        body.append("".join(ch for ch, faint in cells if not faint).rstrip())
    text = "\n".join(body).rstrip("\n")
    interrupt = next((line for line in reversed(footer) if "esc to interrupt" in line.lower()), "")
    working = bool(interrupt)
    # The live queue placeholder is this hint while the interrupt shortcut is
    # still drawn. Claude removes that shortcut as soon as the box is edited,
    # so the same words without the shortcut are someone typing. The placeholder
    # is not dim, so a styled capture cannot use faint cells to tell them apart.
    if text == QUEUE_HINT and "esc to interrupt" in interrupt.lower():
        if any(QUEUE_MARK.fullmatch(line) for line in lines[:top]):
            return "WORKING", ""
        return "BUSY", ""
    if report_rate_limit and not working and any(re.search(r"usage limit|rate limit exceeded|API Error: Request rejected \(429\)", line, re.I)
                           for line in [line for line in lines[:top] if line.strip()][-1:] + footer):
        return "TARGET_RATE_LIMITED", ""
    # A fresh composer shows a rotating plain-text suggestion. It is not a draft.
    if re.fullmatch(r'Try "[^"\n]+"', text.strip()):
        return ("WORKING" if working else "IDLE"), ""
    if text.strip():
        return "DRAFT_PRESENT", text
    return ("WORKING" if working else "IDLE"), ""


def queue_marker(lines):
    """Locate the live marker after Enter has cleared our verified paste."""
    bottom = next((i for i in reversed(range(len(lines))) if BOTTOM_RULE.fullmatch(lines[i])), -1)
    top = next((i for i in reversed(range(bottom)) if TOP_RULE.fullmatch(lines[i])), -1)
    if top < 0 or bottom <= top + 1 or not lines[top + 1].startswith("❯"):
        return None
    for i in range(bottom + 1, len(lines)):
        if QUEUE_MARK.fullmatch(lines[i]):
            return i
    # Old markers can survive in scrollback. Require the current queue hint
    # as well as a marker after the most recent user message or response.
    if lines[top + 1][1:].strip() == QUEUE_HINT:
        for i in reversed(range(top)):
            if QUEUE_MARK.fullmatch(lines[i]):
                return i
            if lines[i].startswith(("⏺ ", "❯ ", "❯\xa0")):
                break
    return None


def can_send_now(rows, message, monochrome=False):
    if inspect(rows, monochrome) != ("WORKING", ""):
        return False
    screen = "\n".join("".join(ch.replace("\0", " ") for ch, _ in row) for row in rows)
    lines = screen.splitlines()
    mark = queue_marker(lines)
    if mark is None:
        return False
    if QUEUE_MARK.fullmatch(lines[mark])[1] not in ("ctrl+enter", "ctrl+x ctrl+s"):
        # Respect custom bindings and unknown UI variants.
        return False
    return shown_prompt(lines, mark, message)


def prompt_blocks(lines, end):
    """The prompt blocks stacked directly above row `end`, nearest first, as (row, text as shown)."""
    for i in reversed(range(end)):
        if not lines[i].startswith(("❯ ", "❯\xa0")):
            if lines[i].startswith(("⏺", "✻", "─")):
                break
            continue
        body = [lines[i][2:].rstrip()] + [line.removeprefix("  ").rstrip() for line in lines[i+1:end]]
        yield i, "\n".join(body).rstrip("\n")
        end = i


def shown_prompt(lines, end, message):
    """Whether one of the prompt blocks stacked directly above row `end` is this message."""
    return any(matches(body, message) for _, body in prompt_blocks(lines, end))


def matches(body, message):
    # Claude indents every continuation, including soft wraps. Only a displayed
    # row boundary can stand for a wrap, a space at a word wrap, or a newline.
    pattern = r"(?: |\n)?".join(re.escape(line) for line in body.split("\n"))
    message = message.replace("\r\n", "\n").replace("\r", "\n")
    return re.fullmatch(pattern, message) is not None


def same_paste(visible, saved):
    """The box is still showing the paste we just put there, wrap and fold included."""
    if not isinstance(visible, str) or not isinstance(saved, str) or not visible or not saved:
        return False
    if visible == saved or matches(visible, saved):
        return True
    message = saved.replace("\r\n", "\n").replace("\r", "\n")
    folded = re.fullmatch(r"\[Pasted text #[1-9]\d*(?: \+(\d+) lines?)?\]", visible)
    if folded and int(folded.group(1) or 0) == message.count("\n"):
        return True
    counted = re.fullmatch(r"\[Pasted Content ([1-9]\d*) chars\]", visible)
    return bool(counted and int(counted.group(1)) == len(message))


def clear_picker(rows, message):
    """Only the exact native /clear autocomplete picker below our single-line /clear box."""
    if message != "/clear":
        return False
    rows = [[(" " if ch == "\0" else ch, faint) for ch, faint in cells] for cells in rows]
    lines = ["".join(ch for ch, _ in cells) for cells in rows]
    bottom = next((i for i in reversed(range(len(lines))) if BOTTOM_RULE.fullmatch(lines[i])), -1)
    top = next((i for i in reversed(range(bottom)) if TOP_RULE.fullmatch(lines[i])), -1)
    if top < 0 or bottom != top + 2:
        return False
    prompt = lines[top + 1]
    if not prompt.startswith(("❯ ", "❯\xa0")):
        return False
    body = "".join(ch for ch, faint in rows[top + 1][2:] if not faint).rstrip()
    if body != "/clear":
        return False
    if CLEAR_REFUSED.search("\n".join(lines)):
        return False
    footer_rows = lines[bottom + 1:]
    footer = [line.strip() for line in footer_rows if line.strip()]
    if not footer:
        return False
    if ("Do you want to proceed?" in footer
            or any("esc to cancel" in line.lower() for line in footer)
            or any(DIALOG_OPTION.match(line) for line in footer)):
        return False
    selected = [line for line in footer if line.startswith(("❯", "›"))]
    if len(selected) != 1 or not CLEAR_PICKER_SELECTED.match(selected[0]):
        return False
    for raw in footer_rows:
        stripped = raw.strip()
        if not stripped or stripped == selected[0]:
            continue
        if raw.startswith(" ") or MODE_STATUS.match(raw.rstrip()) or stripped in SHORTCUT_STATUS:
            continue
        return False
    return True


def session_unchanged(pid_str, started, old_sid, *, require_record=False, config_dir=None):
    """Verify Claude's per-process session record has not rotated away from old_sid."""
    if not old_sid or not pid_str:
        return not require_record
    if require_record and (not isinstance(old_sid, str) or not SESSION_ID.fullmatch(old_sid)):
        return False
    if not re.fullmatch(r"[0-9]+", str(pid_str)):
        return False
    if require_record and not (isinstance(started, str) and started.strip()):
        return False
    pid = int(pid_str)
    base = Path(config_dir) if config_dir else Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    record = base / "sessions" / f"{pid}.json"
    if not record.is_file():
        return not require_record
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        if data.get("pid") != pid:
            return False
        sid = data.get("sessionId")
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            return False
        if require_record or started:
            recorded = calendar.timegm(time.strptime(data["procStart"], LSTART))
            actual = time.mktime(time.strptime(re.sub(r"\s+", " ", started.strip()), LSTART))
            if abs(recorded - actual) > 2:
                return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return sid.lower() == old_sid.lower()


if __name__ == "__main__":
    if sys.argv[1] == "without-faint":
        sys.stdout.write(without_faint(sys.stdin.read()))
        sys.exit(0)
    if sys.argv[1] == "queued":
        sys.exit(0 if queue_marker(sys.stdin.read().replace("\0", " ").splitlines()) is not None else 1)
    if sys.argv[1] == "clear-picker":
        sys.exit(0 if clear_picker(tmux_rows(sys.stdin.read()), sys.argv[2]) else 1)
    if sys.argv[1] == "session-unchanged":
        require = "--require" in sys.argv[5:]
        sys.exit(0 if session_unchanged(sys.argv[2], sys.argv[3], sys.argv[4], require_record=require) else 1)
    if sys.argv[1] == "matches":
        sys.exit(0 if matches(sys.argv[2], sys.argv[3]) else 1)
    if sys.argv[1] == "shown":
        # Exit 0 only when this message is the one sitting under the live queue badge.
        lines = sys.stdin.read().replace("\0", " ").splitlines()
        mark = queue_marker(lines)
        sys.exit(0 if mark is not None and shown_prompt(lines, mark, sys.argv[2]) else 1)
    try:
        if sys.argv[1] == "iterm":
            rows = read(sys.argv[2])
            if not rows:
                sys.exit(2)
            monochrome = not any(faint for row in rows for _, faint in row)
        else:
            screen = sys.stdin.read()
            # In a NO_COLOR pane only cursor reverse-video may remain.
            monochrome = not re.search(r"\x1b\[(?:[0-9;]*;)?(?:2|3[0-9]|9[0-7])(?:;|m)", screen)
            rows = tmux_rows(screen)
        if sys.argv[1] == "can-send-now":
            print("READY" if can_send_now(rows, sys.argv[2], monochrome) else "QUEUE_CHANGED")
        else:
            state, body = inspect(rows, monochrome)
            print(state)
            sys.stdout.write(body)
    except Exception:
        sys.exit(2)
