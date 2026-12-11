"""Read the editable rows and queue state of agy from one styled terminal snapshot."""

import re
import sys
import unicodedata

from claude_composer import matches, tmux_rows
from iterm_draft import read

BOTTOM_RULE = re.compile(r"^─{4,}\s*$")
TOP_RULE = re.compile(r"^─{4,}(?: .+ ─+)?\s*$")
PROMPT_LINE = re.compile(r"^>(?:[ \xa0]|$)")
QUEUE_HINT = "Press up to edit queued messages"
MODE_PLACEHOLDER = re.compile(
    r"^[A-Za-z][A-Za-z -]{0,24}\s+mode:\s+[^\n]+\(shift\+tab to cycle\)$",
    re.I,
)
QUEUE_SEND_NOW = re.compile(r"\(\s*alt\+m\s+to\s+send\s+immediately\s*\)\s*$", re.I)
QUEUE_SEND_NOW_STRIP = re.compile(r"[(\（]\s*alt\+m\s+to\s+send\s+immediately\s*[)\）]\s*$", re.I)
QUEUE_ITEM = re.compile(r"^\s*▸(?:\s+|$)")
SPINNER_LINE = re.compile(r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷](?:\s+|$)")
TIP_LINE = re.compile(r"^\s*└(?:\s+|$)")
DIALOG_PROMPT = re.compile(
    r"Do you want to (?:proceed|allow|run|continue)\b|"
    r"Do you trust\b|"
    r"Allow (?:this (?:command|action|tool)|command|execution)\b|"
    r"Allow access to (?:this )?file\?|"
    r"Run (?:this )?command\?|"
    r"Yes,\s*(?:I trust|run command|allow)\b|"
    r"Permission required\b|"
    r"Select an option\b|"
    r"(?:Press )?Enter to (?:confirm|select|submit)\b|"
    r"Space to toggle\b|"
    r"↑/↓ to navigate\b|"
    r"Esc to (?:cancel\s*·|reject\b|deny\b)",
    re.I,
)
DIALOG_OPTION = re.compile(
    r"^\s*(?:[│┃]\s*)?(?:(?:[>❯▸›●○]\s+)?(?:\d+\.\s+\S|\[[ xX]\]\s+\S|\([●○xX ]\)\s+\S)|"
    r"[>❯▸›●]\s+(?:Yes|No|Allow|Deny|Approve|Reject)\b)",
    re.I,
)
MENU_SELECTED = re.compile(r"^\s*[>❯▸›]\s+/[\w.:-]+(?:\s|$)")
MENU_ENTRY = re.compile(r"^\s*(?:[>❯▸›]\s+)?/[\w.:-]+(?:\s+\S.*|\s*)$")
RATE_LIMIT = re.compile(
    r"usage limit|rate limit exceeded|quota exceeded|resource_exhausted|"
    r"API Error:.*(?:429|rate limit)|too many requests",
    re.I,
)
STATUS_MARKERS = (
    "? for shortcuts",
    "esc to cancel",
    "press up to edit queued messages",
    "shift+tab",
    "ctrl+",
    "alt+",
    "background task",
    "↓ to manage",
)
STATUS_MODE_MODEL = re.compile(
    r"^\s*(?:auto|plan|manual|review|fast|safe|accept[- ]edits|read[- ]only|bypass|yolo)(?:\s*$|\b.*·)",
    re.I,
)
STATUS_EXTRA = re.compile(r"^\s*(?:\d+\s+(?:background\s+)?task(?:\(s\)|s?\b)|context\b|tokens?\b)", re.I)
MAX_BG_TASK_LINES = 12


def _normalize_ws(text):
    return re.sub(r"\s+", " ", (text or "").replace("\r\n", "\n").replace("\r", "\n")).strip()


def paste_text(message):
    # agy normalizes line endings and drops final line breaks before folding.
    return message.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def folded_paste(body, message=None):
    marker = re.fullmatch(r"\[Pasted text #[1-9][0-9]* (?:\+([1-9][0-9]*) lines|([1-9][0-9]*) chars)\]", body)
    if not marker or message is None:
        return bool(marker)
    text = paste_text(message)
    lines, chars = marker.groups()
    if lines:
        return bool(text) and lines == str(text.count("\n") + 1)
    return chars == str(len(text))


def _wrapped_rows(text, width):
    for line in text.split("\n"):
        start = used = 0
        last_space = -1
        index = 0
        while index < len(line):
            char = line[index]
            cells = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
            if unicodedata.combining(char):
                cells = 0
            if used + cells > width:
                end = last_space + 1 if last_space >= start else index
                yield line[start:end].rstrip()
                index = start = end
                used = 0
                continue
            if char == " ":
                last_space = index
            used += cells
            index += 1
        yield line[start:].rstrip()


def visible_paste(body, message, screen):
    text = paste_text(message).replace("\t", "    ")
    if not body or not text:
        return False
    if matches(body, text):
        return True
    lines = screen.splitlines()
    _, bottom = _find_frame(lines)
    if bottom < 0:
        return False
    # The prompt and cursor reserve three cells. If agy scrolls the editor,
    # verify both the omitted row count and every visible row of the paste.
    width = len(lines[bottom].strip()) - 3
    if width < 2:
        return False
    rows = list(_wrapped_rows(text, width))
    first, _, rest = body.partition("\n")
    hidden = re.fullmatch(r"↑ ([1-9][0-9]*) more lines", first)
    if hidden:
        visible_rows = rest.split("\n")
        count = len(rows) - len(visible_rows)
        return bool(rest.strip()) and str(count) == hidden[1] and rows[count:] == visible_rows
    return body == "\n".join(rows).rstrip("\n")


def _clean_rows(rows):
    cleaned = [[(" " if ch == "\0" else ch, faint) for ch, faint in cells] for cells in rows]
    lines = ["".join(ch for ch, _ in cells) for cells in cleaned]
    return cleaned, lines


def _is_dialog(lines):
    non_empty = [line.strip() for line in lines if line.strip()]
    if not non_empty:
        return False
    has_prompt = any(DIALOG_PROMPT.search(line) for line in non_empty)
    has_option = any(DIALOG_OPTION.match(line) for line in non_empty)
    if has_prompt and has_option:
        return True
    if any("Esc to cancel" in line for line in non_empty) and any(
        re.match(r"^\s*(?:[│┃]\s*)?[>❯▸›]\s+\d+\.\s+\S", line) for line in non_empty
    ):
        return True
    return False


def _is_menu(lines):
    non_empty = [line for line in lines if line.strip()]
    if any(MENU_SELECTED.match(line) for line in non_empty):
        return True
    entries = sum(1 for line in non_empty if MENU_ENTRY.match(line))
    return entries >= 2


def _find_frame(lines):
    """Locate the bottom-most horizontal-rule pair framing an ASCII `>` prompt."""
    rules = [i for i, line in enumerate(lines) if TOP_RULE.fullmatch(line)]
    for idx in range(len(rules) - 1, 0, -1):
        bottom = rules[idx]
        top = rules[idx - 1]
        if not BOTTOM_RULE.fullmatch(lines[bottom]):
            continue
        if bottom <= top + 1:
            continue
        if PROMPT_LINE.match(lines[top + 1]):
            return top, bottom
    return -1, -1


def reset_picker(screen, message):
    """Only the native, selected reset below our exact one-line composer."""
    if message not in ("/clear", "/new"):
        return False
    lines = screen.splitlines()
    top, bottom = _find_frame(lines)
    if top < 0 or bottom != top + 2 or lines[top+1].strip() != "> " + message:
        return False
    footer = [s.strip() for s in lines[bottom+1:] if s.strip()]
    choices = [s for s in footer if MENU_ENTRY.match(s)]
    selected = r">\s+/clear" + (r" \(new\)" if message == "/new" else "")
    return (len(choices) == 1 and re.fullmatch(selected + r"\s+Clear conversation and start a new one", choices[0])
            is not None and any("enter Select · tab Complete" in s for s in footer) and not _is_dialog(footer))


def _valid_bg_box(box_rows):
    non_empty = [line for line in box_rows if line.strip()]
    if len(non_empty) > MAX_BG_TASK_LINES:
        return False
    if _is_dialog(non_empty) or _is_menu(non_empty):
        return False
    if any(PROMPT_LINE.match(line) or line.lstrip().startswith(("❯ ", "❯\xa0", "› ")) for line in non_empty):
        return False
    return True


def _strip_bg_task_box(footer_rows):
    """Strip an optional rule-bordered background task panel below the composer.

    Returns status_rows, or None when the footer contains an unrecognized frame.
    """
    rule_positions = [i for i, line in enumerate(footer_rows) if BOTTOM_RULE.fullmatch(line)]
    if not rule_positions:
        return footer_rows
    if len(rule_positions) == 1:
        r = rule_positions[0]
        if not _valid_bg_box(footer_rows[:r]):
            return None
        return footer_rows[r + 1:]
    if len(rule_positions) == 2:
        r1, r2 = rule_positions
        if not _valid_bg_box(footer_rows[r1 + 1:r2]):
            return None
        return footer_rows[:r1] + footer_rows[r2 + 1:]
    return None


def _is_known_status_line(line):
    stripped = line.strip()
    if not stripped:
        return True
    if PROMPT_LINE.match(line) or stripped.startswith(("❯ ", "❯\xa0", "› ")):
        return False
    lower = stripped.lower()
    if any(marker in lower for marker in STATUS_MARKERS):
        return True
    if STATUS_MODE_MODEL.match(stripped) or STATUS_EXTRA.match(stripped):
        return True
    if RATE_LIMIT.search(stripped):
        return True
    return False


def _queue_block(lines, top):
    """Return queued entry strings stacked directly above `top`, oldest first."""
    if top <= 0:
        return []
    end = top
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    if end <= 0:
        return []
    entries = []
    continuation = []
    index = end - 1
    while index >= 0:
        line = lines[index]
        if not line.strip():
            break
        if QUEUE_ITEM.match(line):
            text = re.sub(r"^\s*▸\s*", "", line).rstrip()
            if continuation:
                text = text + "\n" + "\n".join(reversed(continuation))
                continuation = []
            entries.append(text)
            index -= 1
            continue
        # Only treat an indented line as continuation if a `▸` line sits directly above it.
        if line.startswith("  ") and not SPINNER_LINE.match(line) and not TIP_LINE.match(line):
            continuation.append(line.strip())
            index -= 1
            continue
        break
    entries.reverse()
    return entries


def _has_top_spinner(lines, top):
    """Whether a Braille spinner status line sits directly above the composer/queue/tip block."""
    index = top - 1
    skipped = 0
    while index >= 0 and skipped < 12:
        line = lines[index]
        index -= 1
        if not line.strip():
            continue
        if SPINNER_LINE.match(line):
            return True
        if QUEUE_ITEM.match(line) or TIP_LINE.match(line):
            skipped += 1
            continue
        if line.startswith("  ") and skipped > 0:
            skipped += 1
            continue
        break
    return False


def queue_entries(lines):
    """Live queued entries above agy's composer, or empty list when no active queue is drawn."""
    top, bottom = _find_frame(lines)
    if top < 0 or bottom <= top + 1:
        return []
    status_rows = _strip_bg_task_box(lines[bottom + 1:])
    if status_rows is None:
        return []
    entries = _queue_block(lines, top)
    if not entries:
        return []
    has_send_now = any(QUEUE_SEND_NOW_STRIP.search(item) for item in entries)
    has_hint = any(QUEUE_HINT.lower() in line.lower() for line in status_rows)
    if not (has_send_now or has_hint):
        return []
    return entries


def queue_entry_matches(entry, message):
    """Whether a queued `▸ ... (alt+m to send immediately)` line belongs to `message`."""
    shown = QUEUE_SEND_NOW_STRIP.sub("", entry or "").strip()
    want = _normalize_ws(message)
    if not shown or not want:
        return False
    flat = _normalize_ws(shown)
    if flat == want or matches(shown, message):
        return True
    for ellipsis in ("...", "…"):
        if flat.endswith(ellipsis):
            head = flat[:-len(ellipsis)].rstrip()
            if len(head) >= 4 and want.startswith(head):
                return True
    return False


def shown_queue(lines, message):
    """Whether one of the live queued entries above agy's composer matches `message`."""
    return any(queue_entry_matches(entry, message) for entry in queue_entries(lines))


def inspect(rows, monochrome=False, *, report_rate_limit=True):
    rows, lines = _clean_rows(rows)
    top, bottom = _find_frame(lines)
    tail_window = [line for line in lines if line.strip()][-25:]

    if top >= 0 and bottom > top + 1:
        footer_rows = lines[bottom + 1:]
        if _is_dialog(footer_rows):
            return "DIALOG", ""
        if DIALOG_OPTION.match(lines[top + 1]) and _is_dialog(lines[max(0, top - 4):]):
            has_composer_status = any(
                "? for shortcuts" in line.lower() or STATUS_MODE_MODEL.match(line.strip())
                for line in footer_rows
            )
            if not has_composer_status:
                return "DIALOG", ""
        if _is_menu(footer_rows):
            return "MENU", ""
        status_rows = _strip_bg_task_box(footer_rows)
        if status_rows is None:
            return "BUSY", ""
        if any(not _is_known_status_line(line) for line in status_rows):
            return "BUSY", ""
    else:
        if _is_dialog(tail_window):
            return "DIALOG", ""
        if _is_menu(tail_window):
            return "MENU", ""
        return "BUSY", ""

    body = []
    for index in range(top + 1, bottom):
        if index == top + 1:
            line = lines[index]
            prefix = 2 if len(line) >= 2 and line[1] in (" ", "\xa0") else 1
            cells = rows[index][prefix:]
        elif lines[index].startswith("  "):
            cells = rows[index][2:]
        else:
            cells = rows[index]
        body.append("".join(ch for ch, faint in cells if not faint).rstrip())
    text = "\n".join(body).rstrip("\n")

    status_non_empty = [line.strip() for line in status_rows if line.strip()]
    has_cancel = any("esc to cancel" in line.lower() for line in status_non_empty)
    has_queue_hint = any(QUEUE_HINT.lower() in line.lower() for line in status_non_empty)
    entries = _queue_block(lines, top)
    has_live_queue = any(QUEUE_SEND_NOW_STRIP.search(item) for item in entries)
    has_spinner = _has_top_spinner(lines, top)
    has_running = any(re.fullmatch(r"(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏•◦]\s*)?running", line.strip(), re.I) for line in lines)
    working = has_cancel or has_spinner or has_live_queue or has_running or (has_queue_hint and bool(entries))

    if text.strip() == QUEUE_HINT and working and (has_live_queue or has_queue_hint):
        return "WORKING", ""
    if re.search(r"allow access to (?:this )?file\?", text, re.I):
        return "DIALOG", ""
    bare_running = re.fullmatch(r"running", text.strip(), re.I) is not None
    if MODE_PLACEHOLDER.fullmatch(text.strip()) or bare_running:
        text = ""
    if bare_running:
        working = True
    if report_rate_limit and not working:
        above = [line for line in lines[:top] if line.strip()][-1:]
        if any(RATE_LIMIT.search(line) for line in above + status_non_empty):
            return "TARGET_RATE_LIMITED", ""
    if text.strip():
        return "DRAFT_PRESENT", text
    return ("WORKING" if working else "IDLE"), ""


def is_working_screen(lines):
    """Whether an agy screen tail shows explicit in-progress signals even with text in the box."""
    top, bottom = _find_frame(lines)
    if top < 0 or bottom <= top + 1:
        return False
    status_rows = _strip_bg_task_box(lines[bottom + 1:])
    if status_rows is None:
        return False
    status_non_empty = [line.strip() for line in status_rows if line.strip()]
    has_cancel = any("esc to cancel" in line.lower() for line in status_non_empty)
    has_queue_hint = any(QUEUE_HINT.lower() in line.lower() for line in status_non_empty)
    entries = _queue_block(lines, top)
    has_live_queue = any(QUEUE_SEND_NOW_STRIP.search(item) for item in entries)
    has_spinner = _has_top_spinner(lines, top)
    has_running = any(re.fullmatch(r"(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏•◦]\s*)?running", line.strip(), re.I) for line in lines)
    return bool(has_cancel or has_spinner or has_live_queue or has_running or (has_queue_hint and bool(entries)))


def can_send_now(rows, message, monochrome=False):
    if inspect(rows, monochrome, report_rate_limit=False) != ("WORKING", ""):
        return False
    _, lines = _clean_rows(rows)
    entries = queue_entries(lines)
    if not entries or not any(QUEUE_SEND_NOW.search(entry) for entry in entries):
        return False
    return any(queue_entry_matches(entry, message) for entry in entries)


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "queued":
        lines = sys.stdin.read().replace("\0", " ").splitlines()
        sys.exit(0 if queue_entries(lines) else 1)
    if cmd == "reset-picker":
        sys.exit(0 if reset_picker(sys.stdin.read(), sys.argv[2]) else 1)
    if cmd == "visible-paste":
        sys.exit(0 if visible_paste(sys.argv[2], sys.argv[3], sys.stdin.read()) else 1)
    if cmd == "matches":
        sys.exit(0 if matches(sys.argv[2], sys.argv[3]) else 1)
    if cmd == "shown":
        lines = sys.stdin.read().replace("\0", " ").splitlines()
        sys.exit(0 if shown_queue(lines, sys.argv[2]) else 1)
    if cmd == "draft":
        rows = tmux_rows(sys.stdin.read())
        _, body = inspect(rows, monochrome=True, report_rate_limit=False)
        sys.stdout.write(body)
        sys.exit(0)
    try:
        if cmd == "iterm":
            rows = read(sys.argv[2])
            if not rows:
                sys.exit(2)
            monochrome = not any(faint for row in rows for _, faint in row)
        else:
            screen = sys.stdin.read()
            monochrome = cmd == "plain" or not re.search(r"\x1b\[(?:[0-9;]*;)?(?:2|3[0-9]|9[0-7])(?:;|m)", screen)
            rows = tmux_rows(screen)
        if cmd == "can-send-now":
            print("READY" if can_send_now(rows, sys.argv[2], monochrome) else "QUEUE_CHANGED")
        else:
            state, body = inspect(rows, monochrome)
            print(state)
            sys.stdout.write(body)
    except Exception:
        sys.exit(2)
