"""A fake osascript for send-to-session.sh: one iTerm session running Claude Code, drawn as plain text.

State lives in $FLEET_HOME/terminal.json. The box is drawn the way Claude Code 2.1.336 draws it:
between two rules, "❯ " before the first row and two spaces before every continuation, each line soft
wrapped at the window width (a wide character counts two columns), trailing blank lines not drawn.
A paste with more than two newlines or more than 800 characters into an empty box is folded into
"[Pasted text #N +M lines]", M being its newline count. Enter submits the box unless "enter_mode" is
"lost"; DEL removes one character (the whole fold); Ctrl-C clears the box.
With "enter_mode" "late" the Enter is not drawn yet: it waits in the terminal's input queue, followed by
"late_typed" (what the owner typed behind it). The next keystroke is drawn only after that queue, and
settled() shows the window once everything queued has been drawn.
"""
import json
import os
from pathlib import Path
import sys
import unicodedata


def state_path():
    return Path(os.environ["FLEET_HOME"]) / "terminal.json"


def columns(ch):
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def wrap(line, width):
    rows, row, used = [], "", 0
    for ch in line:
        if used + columns(ch) > width:
            rows.append(row)
            row, used = "", 0
        row += ch
        used += columns(ch)
    return rows + [row]


def box(state):
    buffer = state["buffer"]
    if not buffer:
        return ["❯\xa0"]
    if state["folded"]:
        return [f"❯ [Pasted text #{state['paste_id']} +{state['fold_lines']} lines]"]
    rows = []
    for line in buffer.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").split("\n"):
        rows.extend(wrap(line, state["width"] - 2))
    return ["❯ " + rows[0]] + ["  " + row for row in rows[1:]]


def screen(state):
    rule = "─" * state["width"]
    history = ["❯ " + item.split("\n", 1)[0][:40] for item in state["history"]]
    return "\n".join([*history, rule, *box(state), rule, "  ? for shortcuts"])


def submit(state):
    if state["buffer"]:
        state["history"].append(state["buffer"])
        state.update(buffer="", folded=False)


def settled(state):
    """The window once its input queue is drawn: the late Enter first, then what was typed behind it."""
    for op, text in state.get("queue", []):
        if op == "enter":
            submit(state)
        else:
            state["buffer"] += text
    state["queue"] = []
    return state


KEYSTROKES = ("character id submitCode", "write text msg newline NO", "character id 127", "character id 3")


def main(args):
    path = state_path()
    state = json.loads(path.read_text(encoding="utf-8"))
    script = sys.stdin.read()
    if any(key in script for key in KEYSTROKES):
        settled(state)
    if "contents of s" in script:
        print(screen(state))
    elif "character id submitCode" in script:
        state["enter_calls"] += 1
        if state["enter_mode"] == "late":
            state["queue"] = [["enter", ""], ["type", state["late_typed"]]]
        elif state["enter_mode"] != "lost":
            submit(state)
        print("STEP2_OK")
    elif "write text msg newline NO" in script:
        state["paste_calls"] += 1
        message = args[2]
        if not state["buffer"] and (message.count("\n") > 2 or len(message) > 800):
            state["paste_id"] += 1
            state.update(folded=True, fold_lines=message.count("\n"))
        state["buffer"] += message
        print("STEP1_OK")
    elif "character id 127" in script:
        state["erase_calls"] += 1
        count = int(args[2])
        if state["folded"]:
            state.update(buffer="", folded=False)
        else:
            state["buffer"] = state["buffer"][:-count] if count < len(state["buffer"]) else ""
    elif "character id 3" in script:
        state.update(buffer="", folded=False)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def fresh(width=160, **changes):
    """The starting state: an idle, empty box."""
    state = dict(width=width, history=[], buffer="", folded=False, paste_id=0, fold_lines=0, paste_calls=0,
                 enter_calls=0, erase_calls=0, enter_mode="ok", late_typed="", queue=[])
    state.update(changes)
    return state


if __name__ == "__main__":
    main(sys.argv[1:])
