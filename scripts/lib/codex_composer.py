"""Read the current Codex prompt, excluding its dim example and status footer."""
import json
import os
import select
import shlex
import signal
import subprocess
import re
import sys
import time

_LIB_DIR = os.path.dirname(os.path.realpath(__file__))
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)
from claude_composer import matches, same_paste, tmux_rows
from iterm_draft import read
from kill_audit import signal_child, summarize_command


STARTUP = re.compile(r"waiting for startup|starting mcp servers|esc cancel", re.I)
WARNING = r"⚠\s*\d+ warnings? · f2 to view"
QUEUE_FOOTER = re.compile(r"tab to queue message(?:\s+(?:·\s+)?" + WARNING + r")?", re.I)


def working_hint(line):
    """A busy Codex footer is often cut off at the edge of the pane."""
    low = line.lower()
    return "esc to interrupt" in low or "esc to in" in low


def open_round_line(line):
    """Status drawn only while this turn is still open. It is not typed input."""
    low = line.strip().casefold()
    if "queued follow-up inputs" in low:
        return True
    if re.search(r"\b\d+\s+background terminals?\s+running\b", low):
        return True
    if re.match(r"^(?:[•◦]\s*)?working\s*\(", low):
        return True
    return working_hint(line)


EXAMPLES = {
    "Ask Codex to do anything", "Implement {feature}", "Find and fix a bug in @filename",
    "Write tests for @filename", "Run /review on my current changes", "Summarize recent commits",
    "Explain this codebase", "Use /skills to list available skills",
}


def bottom_rule(lines, prompt):
    """The matching lower edge of the 0.175 input box. Wrapped input is indented."""
    if prompt > 0 and re.fullmatch(r"─{4,}", lines[prompt - 1]):
        return next((i for i in range(prompt + 1, len(lines)) if lines[i] == lines[prompt - 1]), None)
    return None


def legacy_end(lines, start):
    end = len(lines)
    while end > start + 1 and not lines[end - 1]:
        end -= 1
    # The footer is separated from the editable rows by a blank row. Match
    # from the bottom, so a blank line inside a pasted message is preserved.
    for i in reversed(range(start + 2, end)):
        if lines[i - 1] or not re.match(
            r"^  (?:[\w. -]+ · (?:[/~]|[A-Za-z]:\\)|\? for shortcuts$|← for agents\b|tab to queue\b"
            r"|waiting for startup\b)",
            lines[i], re.I
        ):
            continue
        if all(line.startswith("  ") for line in lines[i:end]):
            end = i - 1
            break
    for index in range(start + 1, end):
        if open_round_line(lines[index]) or lines[index].lstrip().startswith("↳"):
            return index
    return end


def inspect(rows):
    lines = ["".join(ch.replace("\0", " ") for ch, _ in row).rstrip() for row in rows]
    start = next((i for i in reversed(range(len(rows))) if re.match(r"^›(?: |$)", lines[i])), None)
    if start is None:
        return "BUSY", ""
    border = bottom_rule(lines, start)
    end = border if border is not None else legacy_end(lines, start)
    while end > start + 1 and not lines[end - 1]:
        end -= 1
    body = [lines[start][2:]] + [line.removeprefix("  ") for line in lines[start + 1:end]]
    text = "\n".join(body).rstrip("\n")
    around = lines[max(0, start - 12):start] + lines[end:]
    working = any(open_round_line(line) for line in around)
    # Only discard a dim prompt example. An open turn's placeholder is empty too.
    untouched = all(faint or not ch.strip(" \0") for ch, faint in rows[start][2:])
    monochrome_busy = working and border is None and not any(faint for row in rows for _, faint in row)
    if text in EXAMPLES and (untouched or monochrome_busy):
        text = ""
    if text:
        return "DRAFT_PRESENT", text
    return ("WORKING" if working else "IDLE"), ""


def queue_entries(lines):
    """The 'Queued follow-up inputs' block: each entry as its screen rows, and the hint under it."""
    start = next((i for i in reversed(range(len(lines))) if lines[i].lstrip("• ").startswith("Queued follow-up inputs")), None)
    if start is None:
        return None, ""
    entries, hint = [], ""
    for line in lines[start + 1:]:
        if line.startswith("  ↳ "):
            entries.append([line[4:]])
        elif line.startswith("    ") and entries and line.strip():
            if "edit" in line and "queued message" in line:
                hint = line.strip()
                break
            entries[-1].append(line[4:])
        else:
            break
    return entries, hint


def queue_count(screen, text):
    """Count complete matching entries in the live block immediately above the composer."""
    lines = ["".join(ch for ch, _ in row).rstrip() for row in tmux_rows(screen)]
    prompt = next((i for i in reversed(range(len(lines))) if re.match(r"^›(?: |$)", lines[i])), None)
    if prompt is None:
        return -1
    end = prompt - 1 if bottom_rule(lines, prompt) is not None else prompt
    while end and (not lines[end - 1].strip() or open_round_line(lines[end - 1])
                   and "queued follow-up inputs" not in lines[end - 1].lower()):
        end -= 1
    start = end
    while start and lines[start - 1].startswith(("  ↳ ", "    ")):
        start -= 1
    if not start or lines[start - 1].strip("• ") != "Queued follow-up inputs":
        # Tool output and the welcome directory are indented too. Only a block
        # cut off at the top or orphaned queue rows make the baseline unknown.
        if start < end and (not start or any(line.startswith(("  ↳ ", "    ⇧←"))
                                             for line in lines[start:end])):
            return -1
        return 0
    entries, _ = queue_entries(lines[start - 1:end])
    return sum(matches("\n".join(entry), text) for entry in entries or []
               if entry and entry[-1].strip() != "…")


def submit_key(screen, *, new_member_welcome=False):
    lines = ["".join(char for char, _ in row).rstrip() for row in tmux_rows(screen)]
    prompt = next((i for i in reversed(range(len(lines))) if lines[i].startswith("› ")), None)
    if prompt is None:
        return "unknown"
    border = bottom_rule(lines, prompt)
    footer = lines[(border if border is not None else prompt) + 1:]
    hints = [line.strip() for line in footer if line.strip()]
    if hints and re.fullmatch(WARNING, hints[-1], re.I):
        hints.pop()
    if not new_member_welcome and hints and QUEUE_FOOTER.fullmatch(hints[-1]):
        return "Tab"
    if any(open_round_line(line) for line in lines[max(0, prompt - 12):prompt + 12]):
        return "unknown"
    return "Enter"


def startup_hint(lines):
    """Codex's own startup status. Enter is held until it ends, then submits once."""
    return any(STARTUP.search(line) for line in lines)


def own_draft(body, message):
    """The composer still shows this paste, at most followed by Codex's startup status."""
    if same_paste(body, message):
        return True
    return bool(message) and body.startswith(message) and startup_hint(body[len(message):].splitlines())


class ControlReader:
    """One tmux control-mode client. Every screen read reuses this connection."""

    def __init__(self, argv, target):
        self.target = target
        self.client = subprocess.Popen([*argv, "-C", "attach-session", "-t", target], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.buffer = b""
        try:
            self.reply(3.0)      # attach-session's own reply comes first
            # No pane output stream, no say in the window size, no keys from this client.
            self.command("refresh-client", "-f", "no-output,ignore-size,read-only")
        except Exception:
            self.close()
            raise

    def reply(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        block, inside = [], False
        while True:
            while b"\n" in self.buffer:
                raw, self.buffer = self.buffer.split(b"\n", 1)
                line = raw.decode("utf-8", "replace")
                if line.startswith("%begin"):
                    block, inside = [], True
                elif inside and re.fullmatch(r"%(?:end|error) \d+ \d+ \d+", line):
                    return block
                elif line.startswith("%exit"):
                    raise RuntimeError(line)
                elif inside:
                    block.append(line)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("tmux control client did not answer")
            if not select.select([self.client.stdout], [], [], remaining)[0]:
                continue
            data = os.read(self.client.stdout.fileno(), 65536)
            if not data:
                raise RuntimeError("tmux control client exited")
            self.buffer += data

    def command(self, *words, timeout=5.0):
        self.client.stdin.write((shlex.join(words) + "\n").encode())
        self.client.stdin.flush()
        return self.reply(timeout)

    def screen(self):
        return "\n".join(self.command("capture-pane", "-e", "-p", "-t", self.target)) + "\n"

    def close(self):
        try:
            self.client.stdin.close()
            self.client.wait(timeout=2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            signal_child(self.client, signal.SIGKILL, __file__, summarize_command(self.client.args, "tmux"))


def verdict(want, screen, message):
    """One look at the pane: ready, empty, ours, gone, foreign or wait."""
    rows = tmux_rows(screen)
    state, body = inspect(rows)
    lines = ["".join(char for char, _ in row) for row in rows]
    ours = own_draft(body, message) if body else False
    if not body and state in ("IDLE", "WORKING"):
        return ("empty" if want == "composer-empty" else "gone"), state
    if body and not ours:
        return "foreign", state
    if want == "composer-empty":
        return "wait", state
    if ours and state == "DRAFT_PRESENT" and submit_key(screen) != "Tab" and not startup_hint(lines):
        return "ready", state
    return "wait", state


def watch(argv, target, message, seconds, interval, want):
    """Bounded wait through one resident reader. Exit: 0 done, 2 still there, 3 gone, 4 foreign, 5 unreadable."""
    reader = None
    reads, seen = 0, {}
    started = time.monotonic()
    try:
        reader = ControlReader(argv, target)
        while True:
            reads += 1
            found, state = verdict(want, reader.screen(), message)
            if found in ("ready", "empty"):
                print(json.dumps(dict(verdict=found, state=state, reads=reads, secs=round(time.monotonic() - started, 3))))
                return 0
            if found in ("gone", "foreign"):
                seen[found] = seen.get(found, 0) + 1
                if seen[found] >= 2:      # one redraw can show a stale or clipped frame
                    print(json.dumps(dict(verdict=found, state=state, reads=reads)))
                    return 3 if found == "gone" else 4
            else:
                seen.pop("gone", None)
                seen.pop("foreign", None)
            remaining = seconds - (time.monotonic() - started)
            if remaining <= 0:
                print(json.dumps(dict(verdict="still-there", state=state, reads=reads)))
                return 2
            time.sleep(min(interval, remaining))
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        print(f"reader failed: {error}", file=sys.stderr)
        return 5
    finally:
        if reader:
            reader.close()


if __name__ == "__main__":
    if sys.argv[1] in ("wait-hint", "wait-composer-empty"):
        want = "hint" if sys.argv[1] == "wait-hint" else "composer-empty"
        raise SystemExit(watch(sys.argv[5:], sys.argv[4], sys.stdin.read(), float(sys.argv[2]), float(sys.argv[3]), want))
    if sys.argv[1] == "startup":
        rows = tmux_rows(sys.stdin.read())
        sys.exit(0 if startup_hint("".join(char for char, _ in row) for row in rows) else 1)
    if sys.argv[1] == "queue-count":
        print(queue_count(sys.stdin.read(), sys.argv[2]))
        sys.exit(0)
    if sys.argv[1] == "submit-key":
        print(submit_key(sys.stdin.read()))
        sys.exit(0)
    rows = read(sys.argv[2]) if sys.argv[1] == "iterm" else tmux_rows(sys.stdin.read())
    state, body = inspect(rows)
    print(state)
    sys.stdout.write(body)
