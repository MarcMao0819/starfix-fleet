"""Resolve an individual registered terminal before reading or closing its pane."""
import asyncio
import json
import re
import subprocess
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sessions.member_activity import registered_vendor
_LIB_PARENT = str(Path(__file__).resolve().parents[1])
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.kill_audit import record_tmux_stop
from member_create import Problem, SCRIPTS
from sessions.member_activity import fleet_import as fleet
from sessions.screen_guess import tmux_status
from tmux.session_binding import pane_session


TMUX_INVENTORY_ROW = re.compile(
    r"[1-9][0-9]*\|\$[0-9]+\|[1-9][0-9]*\|%[0-9]+\|[1-9][0-9]*\|"
    r"[^|\x00-\x1f\x7f]+\|[01]\|[^|\x00-\x1f\x7f]*"
)
TMUX_NO_SERVER = re.compile(r"no server running on [^\n]+|error connecting to [^\n]+ \(No such file or directory\)")


def tmux_no_server(result):
    return result.returncode == 1 and not result.stdout and TMUX_NO_SERVER.fullmatch(result.stderr.strip())


def live_state(vendor, screen):
    activity = tmux_status(screen)
    if activity in ("busy", "waiting"):
        return "busy"
    try:
        result = subprocess.run(["/bin/bash", "-c", 'source "$1"; classify_composer "$2" "$(cat)"',
                                 "composer", SCRIPTS / "lib/composer.sh",
                                 "cursor" if vendor == "cursor-agent" else vendor or "unknown"],
                                input=screen, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return {"IDLE": "idle", "WORKING": "busy", "DRAFT_PRESENT": "draft"}.get(result.stdout.strip(), "unknown")


def same_tab(first, second):
    a, b = first.get("iterm"), second.get("iterm")
    return fleet.same_iterm(a, b) or fleet.same_iterm(b, a)


def tmux_target(key, row, path, expected=None):
    name = row.get("session") or key
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise Problem(409, "binding_unknown")
    tmux = fleet.Tmux()
    fmt = "#{pid}|#{session_id}|#{session_created}|#{pane_id}|#{pane_pid}|#{session_name}|#{window_linked}|#{FLEET_MEMBER_KEY}"
    result = tmux.call("list-panes", "-a", "-F", fmt)
    if tmux_no_server(result):
        return None, "closed"
    inventory = result.stdout.splitlines()
    if result.returncode or not inventory or any(not TMUX_INVENTORY_ROW.fullmatch(line) for line in inventory):
        raise Problem(409, "binding_unknown")
    lines = [line.split("|") for line in inventory]
    matches = [p for p in lines if p[5] == name]
    if not matches:
        if any(p[-1] == key or (expected and p[:2] == list(expected[:2])) for p in lines):
            raise Problem(409, "binding_unknown")
        missing = tmux.call("has-session", "-t", f"={name}")
        if tmux_no_server(missing) or (missing.returncode == 1 and not missing.stdout
                                       and missing.stderr.strip() == f"can't find session: {name}"):
            return None, "closed"
        raise Problem(409, "binding_unknown")
    if len(matches) != 1 or matches[0][6] == "1":
        raise Problem(409, "ambiguous_terminal")
    server, sid, created, pane, pid, _, _, _ = matches[0]
    binding = (server, sid, created, pane, pid, name)
    if expected is not None and binding != expected:
        raise Problem(409, "stale_preview")
    env = {"FLEET_MEMBER_KEY": key, "FLEET_HOME": str(path.parent)}
    if row.get("creation_id"):
        env["FLEET_IMPORT_TOKEN"] = row["creation_id"]
    elif row.get("direct_id"):
        env["FLEET_DIRECT_ID"] = row["direct_id"]
    vendor = registered_vendor(row)
    if any(tmux.call("show-environment", "-t", sid, var).stdout.rstrip("\n") != f"{var}={value}"
           for var, value in env.items()):
        # Older registrations can lack launch markers. They still need an
        # independent match to the agent session running in this exact pane.
        if vendor not in ("claude", "codex") or not row.get("agent_session"):
            raise Problem(409, "binding_unknown")
        try:
            current = pane_session(fleet, name, pane, vendor=vendor)
        except ValueError:
            raise Problem(409, "binding_unknown") from None
        if current != row["agent_session"]:
            raise Problem(409, "binding_unknown")
    try:
        result = tmux.call("capture-pane", "-p", "-J", "-t", pane)
    except (OSError, subprocess.SubprocessError):
        return binding, "unknown"
    return binding, live_state(vendor, result.stdout) if not result.returncode else "unknown"


def tmux_stop(binding, *, member=None, root=None):
    server, sid, created, pane, pid, name = binding
    # Re-evaluate topology and identity on the server that receives the kill.
    fields = {"session_name": name, "pid": server, "session_id": sid, "session_created": created, "pane_id": pane,
              "pane_pid": pid, "session_windows": "1", "window_panes": "1", "window_linked": "0"}
    if not re.fullmatch(r"\d+\|\$\d+\|\d+\|%\d+\|[1-9]\d*", "|".join(binding[:5])):
        raise Problem(409, "binding_unknown")
    predicate = "1"
    for k, v in fields.items():
        predicate = "#{&&:" + predicate + ",#{==:#{" + k + "}," + v + "}}"
    tmux = fleet.Tmux()
    verified = tmux.call("if-shell", "-F", "-t", pane, predicate, "display-message -p '#{pane_dead}'")
    dead = verified.stdout.strip()
    if verified.returncode or dead not in ("0", "1"):
        raise Problem(409, "stale_preview")
    predicate = "#{&&:" + predicate + ",#{==:#{pane_dead}," + dead + "}}"
    if dead == "0":
        record_tmux_stop([int(pid)], __file__, "kill-session", member=member, root=root)
    result = tmux.call("if-shell", "-F", "-t", pane, predicate, f"kill-session -t '{sid}'",
                       "display-message -p changed")
    if result.returncode or result.stdout.strip():
        raise Problem(409, "stale_preview")


def iterm_session(row, expected=None, stop=False, *, member=None, root=None):
    """Prove the registered iTerm session by its id, tab, tty and foreground process before touching it."""
    saved = row.get("iterm")
    if not isinstance(saved, str) or not re.fullmatch(fleet.UUID, saved):
        raise Problem(409, "binding_unknown")
    vendor = registered_vendor(row)
    conversation = row.get("agent_session") or row.get("session")

    async def inspect(control):
        app = control.app

        def open_sessions():
            return [s for w in app.terminal_windows for t in w.tabs for s in t.all_sessions]

        matches = [s for s in open_sessions() if fleet.same_iterm(saved, s.session_id)]
        if any(fleet.same_iterm(saved, s.session_id) for s in app.buried_sessions):
            return Problem(409, "binding_unknown")
        if not matches:
            return None, "closed"
        if len(matches) != 1 or len(matches[0].tab.all_sessions) != 1:
            return Problem(409, "ambiguous_terminal")
        session = matches[0]
        sid = session.session_id
        tty = fleet.terminal_tty(await session.async_get_variable("tty"))
        processes = fleet.Processes()
        procs = processes.list()
        active = [proc for proc in procs if proc.tty == tty and proc.active]
        if len(active) != 1:
            return Problem(409, "binding_unknown")
        proc = active[0]
        shell = fleet.session_shell(procs, tty)
        if vendor:
            found = await fleet.scan(control, processes, only=sid)
            if (len(found) != 1 or not found[0]["foreground"]
                    or (found[0]["pid"], found[0]["started"], found[0]["tty"]) != (proc.pid, proc.started, tty)
                    or found[0]["vendor"] != vendor or (conversation and conversation != found[0]["session"])):
                return Problem(409, "binding_unknown")
            binding, live = (sid, found[0]["tty"], found[0]["pid"], found[0]["started"]), None
        # A plain shell has no conversation: the tty iTerm names for this session and the shell
        # iTerm started on it are its identity.
        elif shell is None or shell.pid != proc.pid:
            return Problem(409, "binding_unknown")
        else:
            binding, live = (sid, tty, proc.pid, proc.started), "idle"
        if expected is not None and expected != binding:
            return Problem(409, "stale_preview")
        if stop:
            if (fleet.terminal_tty(await session.async_get_variable("tty")) != tty
                    or session not in open_sessions() or session.tab is None or len(session.tab.all_sessions) != 1
                    or any(fleet.same_iterm(sid, s.session_id) for s in app.buried_sessions)):
                return Problem(409, "stale_preview")
            snapshot = processes.list()
            foreground = [(p.pid, p.started) for p in snapshot if p.tty == tty and p.active]
            if foreground != [(proc.pid, proc.started)]:
                return Problem(409, "stale_preview")
            try:
                await fleet.close_iterm_session(session, snapshot, tty, __file__, member=member, root=root)
            except fleet.ImportErrorDetail:
                return Problem(409, "operation_failed")
            # Same connection: wait for iTerm's own layout notification, not a timer outside it.
            end = time.monotonic() + 5
            while True:
                if not any(fleet.same_iterm(sid, s.session_id)
                           for s in open_sessions() + list(app.buried_sessions)):
                    return binding, "closed"
                if time.monotonic() >= end:
                    return Problem(409, "terminal_still_open")
                await asyncio.sleep(0.25)
        if live is None:
            try:
                live = live_state(vendor, await control.screen(sid))
            except Exception:
                live = "unknown"
        return binding, live

    result = fleet.with_iterm(inspect, fleet.ITermControl)
    if isinstance(result, Problem):
        raise result
    return result


def iterm_target(row, expected=None, stop=False, *, member=None, root=None):
    # The SDK keeps its event loop, app singleton and authentication process-wide.
    # Give each observation its own bounded connection on the script's main thread.
    request = dict(row={k: row.get(k) for k in ("iterm", "vendor", "agent_session", "session")},
                   expected=expected, stop=stop)
    request["row"]["vendor"] = registered_vendor(row)
    if stop:
        request.update(member=member, root=str(root) if root is not None else None)
    try:
        reply = subprocess.run([sys.executable, __file__], input=json.dumps(request), capture_output=True,
                               text=True, timeout=15, check=True)
        result = json.loads(reply.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Problem(409, "binding_unknown") from None
    if "error" in result:
        raise Problem(409, result["error"])
    return tuple(result["binding"]) if result["binding"] else None, result["live"]


def inspect(key, row, path, expected=None):
    try:
        if row.get("backend") == "tmux":
            return tmux_target(key, row, path, expected)
        if row.get("backend") == "iterm" or row.get("iterm") and not row.get("backend"):
            return iterm_target(row, expected)
    except (fleet.ImportErrorDetail, OSError, subprocess.SubprocessError):
        raise Problem(409, "binding_unknown") from None
    raise Problem(422, "unsupported_backend")

if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        previous = request["expected"]
        binding, live = iterm_session(request["row"], tuple(previous) if previous else None, request["stop"],
                                      member=request.get("member"), root=request.get("root"))
        print(json.dumps(dict(binding=binding, live=live)))
    except Problem as error:
        print(json.dumps(error.body))
    except Exception:
        print(json.dumps(dict(error="binding_unknown")))
