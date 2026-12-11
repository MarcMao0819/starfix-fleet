"""A short journal of messages sent to members by the send scripts, for Starfix to draw as paper planes.

One JSON object per line in $FLEET_HOME/.send-feed.jsonl:
  id      delivery id (the one `fleet-member.py recall` takes)
  at      nanoseconds since the epoch; also the reader's cursor
  status  delivered | queued | recalled | untracked
  to      roster key of the receiving member ("" when it is not on the roster)
  from    roster key of the member whose terminal ran the command ("" when unknown)
  source  what the send script was told about its caller ("client" is Starfix itself)
  text    only for queued messages: Starfix needs it to see the member take the message
  stage   current delivery stage for new receipts
  evidence  transcript, screen or desktop when available
  queue   deferred or cli while the message is queued
A later line with the same id and status delivered means that queued message was taken.
Starfix sends are also journalled so the board can restore their delivery status by id.
Writing is best effort and never fails a delivery. The file keeps itself short.
"""
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from lib import isolation_guard

NAME = ".send-feed.jsonl"
MOST_BYTES = 256 * 1024
MOST_EVENTS = 50
_seen = {}


def roster(home, path=None):
    path = path or os.environ.get("FLEET_TABLE") or Path(home) / "fleet-table.json"
    path = isolation_guard.roster_path(path, "send_feed.roster", dict(os.environ, FLEET_HOME=str(home)))
    if path is None:
        return {}
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return {key: row for key, row in table.items() if isinstance(row, dict)} if isinstance(table, dict) else {}


def member_for(table, backend, target):
    """The roster key of the member a send script addresses as `target`."""
    if not target:
        return ""
    for key, row in table.items():
        if row.get("backend") == backend and (row.get("iterm") if backend == "iterm" else row.get("session") or key) == target:
            return key
    return ""


def caller(table, environ=None):
    """The member whose terminal this command runs in: its tmux session, else its iTerm tab."""
    environ = os.environ if environ is None else environ
    pane, server = environ.get("TMUX_PANE", ""), environ.get("TMUX", "").split(",")[0]
    if pane and server:
        if isolation_guard.check_tmux("send_feed.caller", pane, ["-S", server], environ):
            return ""
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            name = subprocess.run([shutil.which("tmux") or "tmux", "-S", server, "display-message", "-p", "-t", pane, "#{session_name}"],
                                  capture_output=True, text=True, timeout=5).stdout.strip()
            if member_for(table, "tmux", name):
                return member_for(table, "tmux", name)
    return member_for(table, "iterm", environ.get("ITERM_SESSION_ID", "").split(":")[-1])


def stage_fields(row):
    """Public portion of the receipt, omitted for older rows."""
    if not row.get("stage"):
        return {}
    fields = {key: row[key] for key in ("stage", "evidence") if key in row}
    if row.get("stage") == "queued" and "queue" in row:
        fields["queue"] = row["queue"]
    return fields


def note(home, **event):
    """Append one event. Past the size limit the older half is dropped first."""
    event.setdefault("at", time.time_ns())
    line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    with contextlib.suppress(OSError):
        fd = os.open(Path(home) / NAME, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            if os.fstat(fd).st_size > MOST_BYTES:
                handle.seek(-MOST_BYTES // 2, os.SEEK_END)
                kept = handle.read().split(b"\n", 1)[-1]     # from the first whole line
                handle.truncate(0)
                handle.write(kept)
            handle.write(line)


def feed(home, after):
    """Events newer than the cursor `after`. Without a usable cursor: no events, only where to start from."""
    path = Path(home) / NAME
    try:
        stamp = os.stat(path)
        stamp = (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)
    except OSError:
        return {"after": "0", "events": []}
    events = _seen.get(str(path), (None, []))
    if events[0] != stamp:       # read again only when the file changed
        rows = []
        with contextlib.suppress(OSError):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                with contextlib.suppress(ValueError):
                    row = json.loads(line)
                    if isinstance(row, dict) and isinstance(row.get("at"), int) and isinstance(row.get("id"), str):
                        rows.append(row)
        events = _seen[str(path)] = (stamp, rows)
    rows = events[1]
    latest = str(max((row["at"] for row in rows), default=0))
    if not (isinstance(after, str) and after.isascii() and after.isdigit() and len(after) <= 20):
        return {"after": latest, "events": []}
    fresh = [{key: value for key, value in row.items() if key != "at"} for row in rows if row["at"] > int(after)]
    return {"after": latest, "events": fresh[-MOST_EVENTS:]}
