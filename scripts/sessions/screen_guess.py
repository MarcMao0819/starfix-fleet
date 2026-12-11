"""Guess terminal activity from the visible composer and its status lines."""

import re

BUSY_MARKS = ("esc to cancel", "esc to interrupt", "ctrl+c to interrupt")
SPINNERS = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
WORKING = re.compile(r"^(?:[•◦✢✻·]\s*)?(?:working|thinking|generating)(?:\s*[·•(…]|\.{3}|\s*$)", re.I)
RUNNING = re.compile(r"^(?:[•◦✢✻·]\s*)?running$", re.I)
ROUND_OPEN = re.compile(r"queued follow-up inputs|\b\d+\s+background terminals?\s+running\b", re.I)
ACCESS_ASK = re.compile(r"allow access to (?:this )?file\?", re.I)
OPTION = re.compile(r"^[❯›>]\s*\d+[.)]\s+")
PROMPT = re.compile(r"^[┃│]?\s*[❯›»](?:\s|$)")


def _round_open(lines):
    """A turn that has not closed. These lines are status, not the input area."""
    for line in lines:
        if RUNNING.match(line) or ROUND_OPEN.search(line) or WORKING.match(line.lstrip("┃│ ")):
            return True
        if line[:1] in SPINNERS:
            return True
        if any(mark in line.casefold() for mark in BUSY_MARKS):
            return True
    return False


def guess(text):
    """Return busy, idle, or None. The result is a screen guess, not a recorded status."""
    if not isinstance(text, str) or not text.strip():
        return None
    folded = text.casefold()
    if any(mark in folded for mark in BUSY_MARKS) or ROUND_OPEN.search(folded):
        return "busy"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    tail = lines[-8:]
    if any(RUNNING.match(line) or WORKING.match(line) or line[:1] in SPINNERS for line in tail):
        return "busy"
    if "❯" in text or "›" in text or "»" in text:
        return "idle"
    return None


def tmux_status(text):
    if not isinstance(text, str) or not text.strip():
        return None
    lines = [line.strip() for line in text.rstrip().splitlines()[-15:] if line.strip()]
    footer = "\n".join(lines[-3:]).casefold()
    if any(ACCESS_ASK.search(line) for line in lines):
        return "waiting"
    if any(OPTION.match(line) for line in lines) and any(
            mark in footer for mark in ("enter to select", "enter to confirm", "enter to submit",
                                        "enter submit", "press enter", "esc to cancel", "esc to reject")):
        return "waiting"
    if _round_open(lines):
        return "busy"
    if any(PROMPT.match(line) for line in lines):
        return "idle"
    if "ctrl+p commands" in footer and any("┃" in line or "ask anything" in line.casefold() for line in lines):
        return "idle"
    return None
