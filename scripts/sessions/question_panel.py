"""Read the currently visible question panel, never the agent's chat history."""

import asyncio
import re

from sessions import member_transcript as members

fleet = members.fleet_import


def claude_panel(screen, other="Type something."):
    # The picker is separated from scrollback by horizontal rules. Ignore old
    # prompts and ordinary numbered text even when they quote an earlier picker.
    sections = re.split(r"(?m)^\s*─{5,}\s*$", screen.replace("\0", " ").strip())
    if len(sections) < 3 or "Enter to select" not in sections[-1] or "Esc to cancel" not in sections[-1]:
        return None
    lines = [line.strip() for line in sections[-2].splitlines() if line.strip()]
    if len(lines) < 3 or "☐" not in lines[0]:
        return None
    options = []
    title = []
    for line in lines[1:]:
        match = re.fullmatch(r"[❯›]?\s*(\d+)\. (.+)", line)
        if match:
            if int(match[1]) != len(options) + 1:
                return None
            options.append(match[2])
        elif not options:
            title.append(line)
    if not title or not options or options[-1] != other:
        return None
    return " ".join(title), options[:-1], "Submit" in lines[0]


def codex_panel(screen, title, options, other="Other"):
    tail = screen.replace("\0", " ").strip().splitlines()
    if not tail or "enter submit" not in tail[-1] or "main prompt" not in tail[-1]:
        return False
    menu = "\n".join(tail[:-1]).strip()
    lines = menu.splitlines()
    labels = []
    while lines:
        match = re.fullmatch(r"[›]?\s*(\d+)\. (.+)", lines[-1].strip())
        if not match:
            break
        labels.insert(0, (int(match[1]), match[2]))
        lines.pop()
    heading = re.split(r"\n\s*\n", "\n".join(lines).strip())[-1]
    return (labels == list(enumerate([*options, other], 1))
            and " ".join(heading.split()) == " ".join(title.split()))


def plan_panel(screen, title, options):
    screen = screen.replace("\0", " ").strip()
    if not screen.endswith("tab to add notes | enter to submit answer | esc to interrupt"):
        return False
    header = re.split(r"(?m)^\s*Question 1/1 \(1 unanswered\)\s*$", screen)
    if len(header) != 2:
        return False
    parts = re.split(r"(?m)^[ \t]*›?[ \t]*(\d+)\. ", header[1])
    if " ".join(parts[0].split()) != " ".join(title.split()):
        return False
    expected = [*options, "None of the above"]
    if len(parts) != 1 + 2 * len(expected):
        return False
    for number, label in enumerate(expected, 1):
        line = parts[number * 2].splitlines()[0].rstrip()
        if parts[number * 2 - 1] != str(number) or not (line == label or line.startswith(label + "  ")):
            return False
    return True


class TmuxPanel:
    def __init__(self, session):
        self.tmux = fleet.Tmux()
        result = self.tmux.call("list-panes", "-t", f"={session}:", "-F", "#{pane_active} #{pane_id} #{pane_tty}")
        active = [line.split() for line in result.stdout.splitlines() if line.startswith("1 ")]
        if result.returncode or len(active) != 1 or len(active[0]) != 3:
            raise ValueError("找不到提问的窗格")
        _, self.pane, self.tty = active[0]

    async def screen(self):
        result = self.tmux.call("capture-pane", "-J", "-p", "-t", self.pane)
        if result.returncode:
            raise ValueError("题框已关闭")
        return result.stdout

    def _guard(self):
        blocked = self.tmux.typing_blocked("question_panel.TmuxPanel", self.pane)
        if blocked:
            raise ValueError(blocked)

    async def type_text(self, text):
        self._guard()
        result = self.tmux.call("send-keys", "-l", "-t", self.pane, "--", text)
        if result.returncode:
            raise ValueError("自填答案未送达")

    async def key(self, value):
        self._guard()
        result = self.tmux.call("send-keys", "-t", self.pane, value)
        if result.returncode:
            raise ValueError("按键未送达")


class ITermPanel:
    def __init__(self, control, sid):
        self.control = control
        self.sid = sid

    async def screen(self):
        return (await self.control.screen(self.sid)).replace("\0", " ")

    async def type_text(self, text):
        await self.control.send(self.sid, "\x1b[200~" + text + "\x1b[201~")

    async def key(self, value):
        await self.control.send(self.sid, {"S-Left": "\x1b[1;2D", "Enter": "\r"}.get(value, value))


def with_panel(row, member, action):
    if row.get("backend") == "tmux":
        return asyncio.run(action(TmuxPanel(row.get("session") or member)))
    if row.get("backend") == "iterm" and row.get("iterm"):
        async def run(control):
            sid = control.registered_session_id(row["iterm"])
            return await action(ITermPanel(control, sid))
        return fleet.with_iterm(run, fleet.ITermControl)
    raise ValueError("找不到提问的终端")
