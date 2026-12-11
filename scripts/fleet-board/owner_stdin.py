"""Receive the board owner capability from the launching app on standard input.

The app sets FLEET_OWNER_STDIN=1 and writes one line: 64 lowercase hex digits and
a newline. The board removes the switch from its environment before anything copies
it (take_switch), so no helper or member inherits it. Without the switch standard
input is never touched. The value stays in memory; callers report only the reason
when no capability arrived.
"""
import os
import re
import select
import time

SWITCH = "FLEET_OWNER_STDIN"
LINE = 65
TIMEOUT = 5.0
TOKEN = re.compile(rb"[0-9a-f]{64}\n")


def _read_line(fd, timeout):
    if os.isatty(fd):
        return None, "tty"
    deadline = time.monotonic() + timeout
    data = b""
    while len(data) < LINE and b"\n" not in data:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            return None, "timeout"
        chunk = os.read(fd, LINE - len(data))
        if not chunk:
            return None, "eof" if not data else "format"
        data += chunk
    if not TOKEN.fullmatch(data):
        return None, "format"
    # One probe without waiting: bytes after the line mean the input is not ours.
    # EOF or nothing yet passes, so a writer that stays open never delays startup.
    if select.select([fd], [], [], 0)[0] and os.read(fd, 1):
        return None, "format"
    return data[:-1].decode("ascii"), None


def take_switch(environ=os.environ):
    """Remove the switch from the environment and return its value."""
    return environ.pop(SWITCH, None)


def receive(switch, fd=0, timeout=TIMEOUT):
    """Return (token, None), (None, reason), or (None, None) when the switch is off."""
    if switch != "1":
        return None, None
    try:
        return _read_line(fd, timeout)
    except OSError:
        return None, "eof"
    finally:
        # Children never inherit the launcher's pipe, whatever was read.
        null = os.open(os.devnull, os.O_RDONLY)
        try:
            os.dup2(null, fd)
        finally:
            os.close(null)
