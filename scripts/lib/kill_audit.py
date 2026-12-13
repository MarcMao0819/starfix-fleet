"""Record script signals and delegated terminal stops before dispatch."""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Singapore")
TMUX_HANGUP_COMMANDS = {
    "kill-session": "tmux kill-session",
    "kill-server": "tmux kill-server",
    "respawn-pane": "tmux respawn-pane -k",
    "startup-no-process": "tmux kill-session",  # startup removes a session its failed respawn left empty
}
TMUX_PANE = re.compile(r"([1-9][0-9]*)\|([01])\|([01])")
# A stop also accepts pane_pid -1 or 0: a live pane whose respawn could not start a process.
TMUX_STOP_PANE = re.compile(r"(0|-?[1-9][0-9]*)\|([01])\|([01])")

COMMAND_WORDS = {
    "tmux": ({"-C", "-CC", "attach", "attach-session", "list-panes", "-a", ";",
              "display-message", "source-file", "-"}, {"-S", "-L", "-t", "-F", "-p"}),
    "ssh": ({"-N", "-T"}, {"-F", "-i", "-L", "-o"}),
    "log": ({"show", "stream", "--info"}, {"--style", "--last", "--predicate", "--level"}),
    "server.py": ({"--transcript-worker", "--iterm-tabs-worker", "--demo"}, {"--parent-pid", "--port"}),
}


def summarize_command(argv, program):
    """Keep allowlisted command words and option names. Never copy parameter values."""
    flags, options = COMMAND_WORDS[program]
    words = [program]
    arguments = iter(argv[1:])
    for argument in arguments:
        option, equals, _value = str(argument).partition("=")
        if option in options:
            words.extend((option, "[redacted]"))
            if not equals:
                next(arguments, None)
        elif argument in flags:
            words.append(argument)
        else:
            break  # Unknown syntax can introduce positional values or another command.
    return " ".join(words)[:300]


def _open_event(root, name):
    directory = Path(root) / ".audit"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return os.open(directory / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)


def append_event(root, name, record):
    line = (json.dumps(record, separators=(",", ":")) + "\n").encode("ascii")
    fd = _open_event(root, name)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = memoryview(line)
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)


def _audit_root(root=None):
    return Path(root or os.environ.get("FLEET_HOME") or Path.home() / "fleet-data")


def check_kill_audit_writable(roster_root):
    """Open the files used for tmux rollback and iTerm close before moving a member."""
    for root in dict.fromkeys((_audit_root(), Path(roster_root))):
        os.close(_open_event(root, "kill.log"))


def record_signal(pids, sig, script, command, *, member=None):
    """Record a direct signal using only a safe command summary."""
    return _record(pids, sig, script, command, member=member)


def record_tmux_stop(pids, script, action, *, member=None, root=None):
    # This is the SIGHUP delegated to tmux, before any delivery is observed.
    return _record(pids, signal.SIGHUP, script, TMUX_HANGUP_COMMANDS[action],
                   member=member, root=root, action=action, signal_source="tmux")


def record_tmux_no_process(panes, script, action, *, member=None, root=None):
    # Live panes with pane_pid <= 0 hold no process, so the stop signals nothing.
    _append_row("none", [], script, TMUX_HANGUP_COMMANDS[action], member=member, root=root,
                action=action, signal_source="tmux", no_process_panes=panes)


def record_iterm_close(pids, script, *, member=None, root=None):
    # The SDK requests closure without naming the signal or confirming delivery.
    return _record(pids, None, script, "iTerm async_close(force=True)", member=member, root=root,
                   action="close-session", signal_source="iterm")


def _record(pids, sig, script, command, *, member=None, root=None, action=None, signal_source=None):
    if not pids:
        return False
    if any(type(pid) is not int or pid <= 0 for pid in pids):
        raise ValueError("signal audit requires positive target PIDs")
    if sig == 0:
        return True
    _append_row("unknown" if sig is None else signal.Signals(sig).name, list(pids), script, command,
                member=member, root=root, action=action, signal_source=signal_source)
    return True


def _append_row(signal_name, pids, script, command, *, member=None, root=None, action=None,
                signal_source=None, no_process_panes=None):
    row = {
        "time": datetime.now(ZONE).isoformat(timespec="milliseconds"),
        "timezone": ZONE.key,
        "signal": signal_name,
        "pids": pids,
        "script": Path(script).name,
        "command": command[:300],
    }
    if action:
        row["action"] = action
    if signal_source:
        row["signal_source"] = signal_source
    if no_process_panes:
        row["no_process_panes"] = no_process_panes
    member = member or os.environ.get("FLEET_MEMBER_KEY")
    if member:
        row["member"] = member
    append_event(_audit_root(root), "kill.log", row)


def signal_pid(pid, sig, script, command):
    if record_signal((pid,), sig, script, command):
        os.kill(pid, sig)


def group_pids(pgid):
    # Read only PID and PGID. A negative PID or a pattern never enters the lookup.
    if type(pgid) is not int or pgid <= 0:
        raise ValueError("signal audit requires a positive PGID")
    rows = subprocess.check_output(
        ["/bin/ps", "-ax", "-o", "pid=,pgid="], text=True, timeout=3).splitlines()
    return sorted(int(pid) for pid, group in map(str.split, rows) if int(group) == pgid)


def signal_group(pgid, sig, script, command):
    if not record_signal(group_pids(pgid), sig, script, command):
        return False
    os.killpg(pgid, sig)
    return True


def signal_child(proc, sig, script, command, *, member=None):
    # Retain the underlying child API and its handling of children already reaped.
    if record_signal((proc.pid,), sig, script, command, member=member):
        if sig == signal.SIGTERM:
            return proc.terminate()
        if sig == signal.SIGKILL:
            return proc.kill()
        return proc.send_signal(sig)


def tmux_stop_panes(listing, *, include_linked=False):
    """Require a complete snapshot; return the affected PIDs and the affected live panes with no process."""
    rows = listing.splitlines()
    if not rows:
        raise ValueError("empty tmux pane snapshot")
    pids, no_process = set(), 0
    for row in rows:
        match = TMUX_STOP_PANE.fullmatch(row)
        if not match:
            raise ValueError("invalid tmux pane snapshot")
        pid, linked, dead = match.groups()
        if dead == "0" and (include_linked or linked == "0"):
            if int(pid) > 0:
                pids.add(int(pid))
            else:
                no_process += 1
    return sorted(pids), no_process


def tmux_stop_targets(listing, *, include_linked=False):
    """Select panes affected by the stop; every pane in the snapshot must name a positive PID."""
    if not all(map(TMUX_PANE.fullmatch, listing.splitlines())):
        raise ValueError("invalid tmux pane snapshot")
    pids, _ = tmux_stop_panes(listing, include_linked=include_linked)
    return pids


if __name__ == "__main__":
    caller, action, *members = sys.argv[1:]
    try:
        listing, member = sys.stdin.read(), members[0] if members else None
        if action == "respawn-pane":
            targets = tmux_stop_targets(listing)
            if len(targets) != 1:
                raise ValueError("expected one live placeholder")
            record_tmux_stop(targets, caller, action, member=member)
        elif action == "startup-no-process":
            targets, no_process = tmux_stop_panes(listing)
            if targets or no_process != 1:
                raise ValueError("expected one live pane without a process")
            record_tmux_no_process(no_process, caller, action, member=member)
        else:
            targets, no_process = tmux_stop_panes(listing, include_linked=action == "kill-server")
            record_tmux_stop(targets, caller, action, member=member)
            if no_process:
                record_tmux_no_process(no_process, caller, action, member=member)
    except (ValueError, OSError):
        sys.exit("无法核实或记录 tmux 目标窗格")
