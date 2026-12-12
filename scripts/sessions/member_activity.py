"""Read busy/idle signals for the board's registered terminals."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

LIB = Path(__file__).resolve().parents[1] / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import agy_composer  # noqa: E402
from fleet_roster import member_vendor
from sessions.codex_cli import for_session as locate_codex_rollout
from sessions import (desktops, agy_reader, dsh_reader, gemini_reader, kimi_reader, live_vendor, opencode_reader,
                       screen_guess, zcode_reader)
from sessions.member_transcript import (BoardProcesses, _iterm_tabs, catalog, fleet_import,
                                        member_ttys, process_tabs)
from sessions.tmux_activity import TmuxActivity
from sessions.transcript import decode, obj

CODEX_TAIL_BYTES = 4 * 1024 * 1024
CODEX_FILES_TIMEOUT = 0.15
CODEX_EVENTS = {"task_started": "busy", "task_complete": "idle", "turn_aborted": "idle"}
CODEX_MARKERS = tuple(f'"{kind}"'.encode("ascii") for kind in CODEX_EVENTS)
SUPPORTED = {"claude", "codex", "cursor-agent", "agy", "opencode", "kimi", "zcode", "dsh", "gemini"}


def recorded_status(vendor, candidates):
    """Kimi and Z Code are read from the session named on the command. No file scan when it is missing."""
    found = {}
    for proc in candidates:
        _, _, args = fleet_import.agent_args(proc)
        try:
            sid = fleet_import.explicit_session(vendor, args)
        except KeyError:
            sid = None
        if sid:
            found[sid] = proc
    if len(found) != 1:
        return None
    sid = next(iter(found))
    if vendor == "kimi":
        return kimi_reader.activity_for(sid)
    if vendor == "dsh":
        return dsh_reader.activity_for(sid)
    if vendor == "gemini":
        return gemini_reader.activity_for(sid)
    return zcode_reader.activity_for(sid)


def cursor_wrapper(proc):
    words = proc.cmd.split(None, 2)
    if not words:
        return False
    executable = Path(words[0]).name.casefold()
    return (executable == "cursor-crew" or
            (executable.startswith("python") and len(words) > 1 and Path(words[1]).name == "cursor-crew"))


def _iterm_backend(row):
    backend = row.get("backend")
    return backend == "iterm" or (not backend and row.get("iterm"))


def registered_vendor(row):
    vendor = member_vendor(row)
    if isinstance(vendor, str) and vendor.strip():
        vendor = vendor.strip().casefold()
        return "cursor-agent" if vendor in ("cursor", "cursor-crew") else vendor
    cmd = row.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        return None
    proc = fleet_import.Process(0, 0, 0, "", "", "", cmd)
    return "cursor-agent" if cursor_wrapper(proc) else fleet_import.agent_args(proc)[0] or ""


def codex_event(lines, previous):
    """Find the newest turn and apply the completion for that turn, if present."""
    endings = {}
    for line in reversed(lines):
        if not any(marker in line for marker in CODEX_MARKERS):
            continue
        row = obj(decode(line))
        payload = obj(row.get("payload"))
        kind = payload.get("type")
        if row.get("type") != "event_msg" or not isinstance(kind, str) or kind not in CODEX_EVENTS:
            continue
        turn = payload.get("turn_id")
        stamp = row.get("timestamp")
        if not isinstance(turn, str) or not turn or not isinstance(stamp, str):
            continue
        try:
            since = int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
        except (ValueError, OSError, OverflowError):
            continue
        if CODEX_EVENTS[kind] == "busy":
            return endings.get(turn, (turn, "busy", since))
        endings.setdefault(turn, (turn, "idle", since))
    if previous and previous[1] == "busy":
        return endings.get(previous[0], previous)
    return next(iter(endings.values()), previous)


def pending_codex_calls(lines, turn, pending):
    """An open tool call can be executing or waiting on a TUI approval."""
    pending = set(pending)
    for line in lines:
        if not any(word in line for word in (b'"function_call', b'"custom_tool_call', b'"task_started"')):
            continue
        row = obj(decode(line))
        item = obj(row.get("payload"))
        if row.get("type") == "event_msg" and item.get("type") == "task_started" and item.get("turn_id") == turn:
            pending.clear()
        if row.get("type") != "response_item" or not isinstance(item.get("call_id"), str):
            continue
        if item.get("type") in ("function_call", "custom_tool_call"):
            pending.add(item["call_id"])
        elif item.get("type") in ("function_call_output", "custom_tool_call_output"):
            pending.discard(item["call_id"])
    return pending


def codex_tail(path, known, *, track_calls=False):
    """Only read a bounded tail and keep an observed event across consecutive appends."""
    with path.open("rb") as handle:
        stat = os.fstat(handle.fileno())
        identity = stat.st_dev, stat.st_ino
        offset, previous, pending = 0, None, ()
        if known and known[0] == identity and known[1] <= stat.st_size and (not track_calls or len(known) == 4):
            _, offset, previous = known[:3]
            pending = known[3] if len(known) > 3 else ()
        start = max(offset, stat.st_size - CODEX_TAIL_BYTES)
        handle.seek(start)
        raw = handle.read(stat.st_size - start)
    if start > offset:
        # The first line may cross the limit. A gap also invalidates the old event.
        previous, pending = None, ()
        first = raw.find(b"\n") + 1
        if not first:
            return identity, 0, None
        start += first
        raw = raw[first:]
    end = raw.rfind(b"\n") + 1
    lines = raw[:end].split(b"\n")
    event = codex_event(lines, previous)
    result = identity, start + end, event
    if track_calls:
        calls = pending_codex_calls(lines, event[0], pending) if event and event[1] == "busy" else ()
        return (*result, calls)
    return result


def codex_records(processes, pids):
    """One lsof call for the matching Codex processes, with no history search."""
    try:
        found = processes.open_files(pids=pids, timeout=CODEX_FILES_TIMEOUT)
    except (OSError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
        return {}
    records = {}
    for pid, (_, files) in found.items():
        paths = set()
        for filename in files:
            path = Path(filename)
            if not path.name.startswith("rollout-") or path.suffix != ".jsonl":
                continue
            try:
                path = path.resolve(strict=True)
                if fleet_import.file_session("codex", [str(path)]):
                    paths.add(path)
            except (OSError, RuntimeError, ValueError):
                continue
        if paths:
            records[pid] = paths
    return records


def agy_fallback_session(row, candidates):
    """Resolve an agy conversation id from the roster row or command line when lsof holds no .db."""
    sid = row.get("agent_session") if isinstance(row, dict) else None
    if isinstance(sid, str) and fleet_import.SESSION_ID.fullmatch(sid.strip()):
        return sid.strip()
    found = set()
    for proc in candidates:
        _, _, args = fleet_import.agent_args(proc)
        try:
            explicit = fleet_import.explicit_session("agy", args)
        except KeyError:
            explicit = None
        if explicit:
            found.add(explicit)
    if len(found) == 1:
        return next(iter(found))
    cmd = row.get("cmd") if isinstance(row, dict) else None
    if not found and isinstance(cmd, str) and cmd.strip():
        proc = fleet_import.Process(0, 0, 0, "", "", "", cmd)
        _, _, args = fleet_import.agent_args(proc)
        try:
            return fleet_import.explicit_session("agy", args)
        except KeyError:
            return None
    return None


def roster_codex_session(row):
    """Session id from the roster, then from the resume command the roster saved."""
    if not isinstance(row, dict):
        return None
    sid = row.get("agent_session")
    if isinstance(sid, str) and re.fullmatch(catalog.UUID, sid.strip()):
        return sid.strip()
    argv = row.get("resume_argv")
    if not isinstance(argv, list):
        return None
    try:
        found = fleet_import.explicit_session("codex", [str(part) for part in argv])
    except KeyError:
        return None
    if isinstance(found, str) and re.fullmatch(catalog.UUID, found):
        return found
    return None


def codex_profile_name(candidates):
    """The `-p` / `--profile` name on the live command, when every process agrees."""
    found = set()
    for proc in candidates:
        _, _, args = fleet_import.agent_args(proc)
        for index, arg in enumerate(args):
            flag, equals, value = arg.partition("=")
            if flag not in ("-p", "--profile"):
                continue
            if not equals:
                value = args[index + 1] if index + 1 < len(args) else ""
            if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
                found.add(value)
    if len(found) == 1:
        return next(iter(found))
    return None


def codex_sessions_root(_profile):
    """Rollouts for `codex -p <profile>` stay in `$CODEX_HOME/sessions`.

    The profile only layers `$CODEX_HOME/<profile>.config.toml` onto the base
    config. It does not open another sessions directory. Checked against the
    installed Codex: GLM, MiniMax and the default profile all keep their
    rollout paths under that one directory.
    """
    return catalog.roots()["codex"]


def earliest_codex(candidates):
    def started(proc):
        try:
            return time.mktime(time.strptime(proc.started, catalog.LSTART))
        except (TypeError, ValueError, OverflowError):
            return float("inf")

    return min(candidates, key=started)


def agy_presence_session(files):
    """Conversation id from the presence lock this process is holding open."""
    try:
        root = (catalog.sources.agy_root() / "presence").resolve()
    except OSError:
        return None
    found = set()
    for name in files:
        try:
            path = Path(name).resolve()
        except OSError:
            continue
        if path.parent == root and path.suffix == ".lock" and re.fullmatch(catalog.UUID, path.stem):
            found.add(path.stem)
    if len(found) == 1:
        return next(iter(found))
    return None


def workspace_paths(value):
    try:
        items = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    paths = []
    for item in items:
        if not isinstance(item, str) or not item.startswith("file:"):
            continue
        parsed = urlsplit(item)
        if parsed.path:
            paths.append(Path(unquote(parsed.path)))
    return paths


def agy_workspace_rows(summary_path):
    """Conversation id, workspace paths and modified time. No message text."""
    try:
        with agy_reader.snapshot(summary_path) as connection:
            try:
                fetched = connection.execute(
                    "SELECT conversation_id, workspace_uris, last_modified_time FROM conversation_summaries"
                ).fetchall()
            except sqlite3.OperationalError:
                return []
    except (OSError, sqlite3.Error):
        return []
    rows = []
    for row in fetched:
        sid = row["conversation_id"]
        if not isinstance(sid, str) or not re.fullmatch(catalog.UUID, sid):
            continue
        modified = agy_reader.parse_timestamp(row["last_modified_time"])
        rows.append((sid, workspace_paths(row["workspace_uris"]), modified))
    return rows


_agy_workspaces = {}


def directory_conversation(cwd, cache=None, *, exclude=None):
    """The conversation whose workspace is this directory, preferring the newest change."""
    store = _agy_workspaces if cache is None else cache
    summary = agy_reader.summary_file()
    signature = agy_reader.db_signature(summary)
    if signature is None:
        return None
    key = str(summary)
    cached = store.get(key)
    if cached is None or cached[0] != signature:
        rows = agy_workspace_rows(summary)
        if len(store) > 4:
            store.pop(next(iter(store)))
        store[key] = (signature, rows)
    else:
        rows = cached[1]
    try:
        wanted = Path(cwd).resolve()
    except OSError:
        return None
    excluded = set(exclude) if exclude else set()
    matched = []
    for conversation, paths, modified in rows:
        if conversation in excluded:
            continue
        for path in paths:
            try:
                same = path.resolve() == wanted
            except OSError:
                continue
            if same:
                matched.append((modified if isinstance(modified, int) else -1, conversation))
                break
    if len(matched) == 1:
        return matched[0][1]
    if len(matched) > 1:
        matched.sort(reverse=True)
        if matched[0][0] > matched[1][0]:
            return matched[0][1]
    return None


def agy_conversation_record(sid):
    """The conversation file for this id, when it is the one agy database under the conversations directory."""
    if not isinstance(sid, str) or not re.fullmatch(catalog.UUID, sid):
        return None
    path = catalog.sources.agy_root() / "conversations" / (sid + ".db")
    try:
        resolved = path.resolve(strict=True)
        matched = resolved.is_file() and fleet_import.file_session("agy", [str(resolved)]) == sid
    except (OSError, RuntimeError, ValueError):
        return None
    return ("agy", resolved) if matched else None


def agy_closed_record(row, proc, cwd, files, *, exclude=None):
    """Find the conversation after agy has closed the database handle."""
    candidates = [proc] if proc is not None else []
    sid = agy_presence_session(files or []) or agy_fallback_session(row, candidates)
    if not sid and isinstance(cwd, str) and cwd:
        sid = directory_conversation(cwd, exclude=exclude)
    return agy_conversation_record(sid)


def discover_agy_session(iterm_id, processes=None):
    """Conversation id for the agy process in this iTerm tab, when the roster has none yet."""
    if not isinstance(iterm_id, str) or not iterm_id:
        return None
    from sessions import iterm_process
    processes = processes or fleet_import.Processes()
    matched = []
    for proc in processes.list():
        if not getattr(proc, "active", True):
            continue
        try:
            vendor = fleet_import.agent_args(proc)[0]
        except (TypeError, ValueError):
            continue
        if vendor != "agy":
            continue
        live = iterm_process.process_iterm_session(proc.pid)
        if live and fleet_import.same_iterm(iterm_id, live):
            matched.append(proc)
    if len(matched) != 1:
        return None
    try:
        cwd, files = processes.files(matched[0].pid)
    except (OSError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
        return None
    sid = agy_presence_session(files or [])
    if sid:
        return sid
    if isinstance(cwd, str) and cwd:
        return directory_conversation(cwd)
    return None


def agy_screen_status(lines):
    """Map an agy terminal screen tail to waiting/busy/idle using agy_composer."""
    if not lines:
        return None
    state, _ = agy_composer.inspect(
        agy_composer.tmux_rows("\n".join(lines)), monochrome=True, report_rate_limit=False
    )
    if state == "DIALOG":
        return "waiting"
    if state == "WORKING":
        return "busy"
    if state == "DRAFT_PRESENT" and agy_composer.is_working_screen(lines):
        return "busy"
    if state in ("IDLE", "DRAFT_PRESENT", "MENU"):
        return "idle"
    return None


class MemberActivity:
    def __init__(self):
        self.processes = BoardProcesses()
        self.tmux = TmuxActivity()
        self.codex_tails = {}
        self.codex_rollouts = {}
        self.agy_steps = {}
        self.agy_summaries = {}
        self.agy_workspaces = {}
        self.known_live = {}

    def read(self, table, processes=None, tmux=None, *, roster_path=None, seat_bindings=None, live_vendors=None):
        """Return status by member key with one shared process and terminal lookup.

        live_vendors, when given, collects the agent named in each bound terminal's foreground."""
        rows, vendors, desktop_activity = {}, {}, {}
        for key, row in table.items():
            if not key or key.startswith("_") or not isinstance(row, dict) or "import_token" in row:
                continue
            if "backend" not in row and row.get("iterm"):
                row = dict(row, backend="iterm")
            desktop = desktops.for_backend(row.get("backend"))
            if desktop:
                if row.get("execution_location") != "local":
                    continue
                if desktop.BACKEND == "gemini-desktop":
                    state = desktop.activity(row.get("agent_session"), row=row)
                else:
                    state = desktop.activity(row.get("agent_session"))
                if state:
                    desktop_activity[key] = state
                continue
            vendor = registered_vendor(row)
            if row.get("backend") == "tmux" or not vendor or vendor in SUPPORTED:
                rows[key], vendors[key] = row, vendor
        if not rows:
            return desktop_activity, False

        processes = processes if processes is not None else self.processes
        targets = {key: row.get("session") or key for key, row in rows.items()
                   if row.get("backend") == "tmux" and isinstance(row.get("session") or key, str)}
        sample = (tmux or self.tmux).sample(set(targets.values())) if targets else nullcontext(({}, None))
        with sample as (panes, screens):
            member_panes = {key: panes[name] for key, name in targets.items() if name in panes}
            # A failed tmux listing is not the same as a session that has exited.
            listed = getattr(tmux or self.tmux, "inventory_ok", True) if targets else False
            activity, unavailable = self.terminal_activity(
                rows, vendors, processes, member_panes, screens, roster_path, tmux_listed=listed,
                seat_bindings=seat_bindings, live_vendors=live_vendors)
            for key, row in rows.items():
                original = table.get(key)
                if isinstance(original, dict) and original is not row and row.get("iterm"):
                    original["iterm"] = row.get("iterm")
        activity.update(desktop_activity)
        return activity, unavailable

    def terminal_activity(self, rows, vendors, processes, member_panes, screens, roster_path, tmux_listed=True,
                          seat_bindings=None, live_vendors=None):
        procs = processes.list()
        pids = {proc.pid: proc for proc in procs}
        claude_current = catalog.claude_current(pids)
        claude_activity = catalog.claude_activity(pids)
        by_tty = defaultdict(lambda: defaultdict(list))
        cursor_children = set()
        agents = []
        foreground = defaultdict(list)
        vendor_of = {}
        for proc in procs:
            if not proc.active:
                continue
            tty = fleet_import.terminal_tty(proc.tty)
            if proc.pid in claude_current:
                vendor = "claude"
            elif cursor_wrapper(proc):
                vendor = "cursor-agent"
            else:
                vendor, _, args = fleet_import.agent_args(proc)
                if vendor == "cursor-agent" and ("-p" in args or "--print" in args):
                    if fleet_import.explicit_session(vendor, args):
                        cursor_children.add((proc.ppid, tty))
                if vendor not in ("codex", "agy", "opencode", "kimi", "zcode", "dsh", "gemini"):
                    if live_vendors is not None:
                        # Keep the raw name: a Claude process may not have its session record yet.
                        foreground[tty].append(proc)
                        vendor_of[proc.pid] = vendor
                    continue
            if live_vendors is not None:
                foreground[tty].append(proc)
                vendor_of[proc.pid] = vendor
            by_tty[tty][vendor].append(proc)
            agents.append(proc)

        local_tabs = process_tabs(agents) if any(_iterm_backend(row) for row in rows.values()) else []
        ttys, unavailable, absent = member_ttys(
            rows, procs, local_tabs, pane_ttys={key: tty for key, (_, tty) in member_panes.items()},
            roster_path=roster_path, processes=processes)
        if live_vendors is not None:
            # Only the terminal bound to this member, from the same snapshot the status below uses.
            for key in rows:
                tty = ttys.get(key)
                if tty and key not in absent:
                    live_vendors[key] = live_vendor.identify(foreground.get(tty, ()),
                                                               lambda proc: vendor_of.get(proc.pid))
        activity, codex_members, agy_members, opencode_members, settled = {}, {}, {}, {}, {}
        for key, row in rows.items():
            tty = ttys.get(key)
            agents_here = by_tty.get(tty, {})
            vendor = vendors[key]
            is_tmux = row.get("backend") == "tmux"
            if is_tmux and key not in member_panes:
                # An empty list can mean the server is down. Exited only when
                # some other session is still there, so this one is the one that left.
                if tmux_listed and member_panes:
                    activity[key] = {"status": "exited"}
                continue
            if key in absent:
                activity[key] = {"status": "exited"}
                continue
            infer_vendor = vendor is None or (is_tmux and (not row.get("vendor") or vendor not in SUPPORTED))
            if infer_vendor and len(agents_here) == 1:
                vendor = next(iter(agents_here))
            settled[key] = vendor
            candidates = agents_here.get(vendor, ())
            if vendor == "claude":
                current = {claude_current[proc.pid][0] for proc in candidates}
                sid = next(iter(current)) if len(current) == 1 else None
                if roster_path and sid and sid != row.get("agent_session"):
                    from tmux import session_binding
                    try:
                        session_binding.refresh(roster_path, key, row, fleet_import, observed=sid)
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        activity[key] = {"status": "unknown", "binding_error": str(error)}
                        continue
                if seat_bindings is not None and sid and len(candidates) == 1:
                    expected = row.get("agent_session") or (row.get("session") if not is_tmux else None)
                    if expected in (None, sid):
                        seat_bindings.add(key)
                if sid is None and not is_tmux and vendors[key] == "claude":
                    sid = row.get("agent_session")
                if (isinstance(sid, str) and sid in claude_activity
                        and (not is_tmux or any(p.pid == claude_activity[sid]["pid"] for p in candidates))):
                    activity[key] = claude_activity[sid]
            elif vendor == "cursor-agent" and len(candidates) == 1:
                busy = (candidates[0].pid, tty) in cursor_children
                found = {"status": "busy" if busy else "idle"}
                try:
                    found["since"] = int(time.mktime(time.strptime(candidates[0].started, catalog.LSTART)))
                except (TypeError, ValueError, OverflowError):
                    pass
                activity[key] = found
            elif vendor == "cursor-agent" and not candidates and tty and not is_tmux:
                # cursor-crew exits between turns. The window is still there, so this is idle.
                activity[key] = {"status": "idle"}
            elif vendor == "codex" and candidates:
                codex_members[key] = candidates
            elif vendor == "agy" and candidates:
                agy_members[key] = candidates
            elif vendor == "opencode" and candidates:
                opencode_members[key] = candidates
            elif vendor in ("kimi", "zcode", "dsh", "gemini") and candidates:
                judged = recorded_status(vendor, candidates)
                if judged:
                    activity[key] = judged

        codex_activity, codex_checks = self.read_codex(processes, codex_members, member_panes, rows)
        activity.update(codex_activity)
        agy_activity, agy_checks = self.read_agy(processes, agy_members, rows, member_panes)
        activity.update(agy_activity)
        activity.update(self.read_opencode(processes, opencode_members, rows))
        for key, row in rows.items():
            if key in activity or settled.get(key) in SUPPORTED or row.get("backend") != "iterm":
                continue
            lines = _iterm_tabs.screen(row.get("iterm"))
            if not lines:
                continue
            judged = screen_guess.guess("\n".join(lines))
            if judged:
                activity[key] = {"status": judged, "basis": "screen"}
        screen_checks = codex_checks | agy_checks
        missing = {key: pane for key, (pane, _) in member_panes.items()
                   if key not in activity or key in screen_checks}
        if missing:
            guesses = screens(set(missing.values()))
            for key, pane in missing.items():
                guess = guesses.get(pane)
                if not guess:
                    continue
                current = activity.get(key)
                if (current is None or guess == "waiting"
                        or (key in agy_checks and guess == "busy" and current.get("status") == "idle")):
                    activity[key] = {"status": guess, "basis": "screen"}
        for key, row in rows.items():
            if not _iterm_backend(row):
                continue
            if key in activity:
                self.known_live[key] = dict(activity[key])
        for key, row in rows.items():
            if key in activity or key in ttys or key in absent or not _iterm_backend(row):
                continue
            remembered = self.known_live.get(key)
            if remembered is not None:
                activity[key] = dict(remembered)
        return activity, unavailable

    def read_codex(self, processes, members, member_panes, rows=None):
        check_screen = set()
        rows = rows or {}
        pids = sorted({proc.pid for candidates in members.values() for proc in candidates})
        records = codex_records(processes, pids) if pids else {}
        watch_paths = {path for key, candidates in members.items() if key in member_panes
                       for proc in candidates for path in records.get(proc.pid, ())}
        # Keep only records bound to this snapshot. Requests can share completed tail reads.
        known, tails, activity = self.codex_tails, {}, {}
        for key, candidates in members.items():
            paths = [(proc, path) for proc in candidates for path in records.get(proc.pid, ())]
            if len(paths) != 1:
                paths = self.codex_fallback(rows.get(key), candidates, paths) or paths
            if len(paths) != 1:
                continue
            proc, path = paths[0]
            try:
                tail = tails.get(path) or codex_tail(path, known.get(path), track_calls=path in watch_paths)
                tails[path] = tail
                if tail[2] is None:
                    continue
                _, status, since = tail[2]
                # A start left behind by a dead process does not make a resumed Codex busy.
                started = time.mktime(time.strptime(proc.started, catalog.LSTART))
                if status == "idle" or since >= started:
                    activity[key] = {"status": status, "since": since}
                    if key in member_panes and len(tail) > 3 and tail[3]:
                        check_screen.add(key)
            except (OSError, ValueError, OverflowError):
                continue
        self.codex_tails = tails
        return activity, check_screen

    def read_agy(self, processes, members, rows=None, member_panes=None):
        """Read agy activity from lsof's open .db, falling back to roster/CLI session id and screen state."""
        if not members:
            return {}, set()
        rows = rows or {}
        member_panes = member_panes or {}
        pids = sorted({proc.pid for candidates in members.values() for proc in candidates})
        try:
            found = processes.open_files(pids=pids, timeout=CODEX_FILES_TIMEOUT)
        except (OSError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
            found = {}
        activity = {}
        check_screen = set()
        for key, candidates in members.items():
            row = rows.get(key) or {}
            sessions = {}
            opened = []
            directories = set()
            for proc in candidates:
                cwd, files = found.get(proc.pid, (None, []))
                if isinstance(cwd, str) and cwd:
                    directories.add(str(Path(cwd)))
                opened.extend(files)
                for name in files:
                    try:
                        sid = fleet_import.file_session("agy", [name])
                    except (OSError, RuntimeError, ValueError):
                        continue
                    if sid:
                        sessions[sid] = Path(name)
            if len(sessions) > 1:
                continue
            from_lsof = len(sessions) == 1
            sid, path = next(iter(sessions.items())) if from_lsof else (None, None)
            if not from_lsof:
                sid = agy_presence_session(opened) or agy_fallback_session(row, candidates)
                if not sid and len(directories) == 1:
                    other_agy = {
                        other.get("agent_session").strip()
                        for other_key, other in rows.items()
                        if other_key != key and isinstance(other, dict)
                        and isinstance(other.get("agent_session"), str) and other.get("agent_session").strip()
                    }
                    sid = self.agy_directory_session(next(iter(directories)), exclude=other_agy)
                if sid:
                    path = catalog.sources.agy_root() / "conversations" / (sid + ".db")
            judged = None
            if sid and path is not None:
                try:
                    judged = self.agy_status(sid, path)
                except (OSError, sqlite3.Error, ValueError):
                    judged = None
            if not from_lsof:
                if row.get("backend") == "iterm":
                    screen_state = agy_screen_status(_iterm_tabs.screen(row.get("iterm")))
                    if screen_state == "waiting":
                        judged = {"status": "waiting", "basis": "screen"}
                    elif screen_state == "busy" and (judged is None or judged.get("status") == "idle"):
                        judged = {"status": "busy", "basis": "screen"}
                    elif judged is None and screen_state:
                        judged = {"status": screen_state, "basis": "screen"}
                elif key in member_panes:
                    if judged is None or judged.get("status") != "waiting":
                        check_screen.add(key)
            if judged:
                activity[key] = judged
        return activity, check_screen

    def read_opencode(self, processes, members, rows=None):
        """Session id comes from the command when present. Otherwise one file lookup for the working directory."""
        if not members:
            return {}
        activity = {}
        need_cwd = {}
        for key, candidates in members.items():
            found = {}
            for proc in candidates:
                _, _, args = fleet_import.agent_args(proc)
                try:
                    sid = fleet_import.explicit_session("opencode", args)
                except KeyError:
                    sid = None
                if sid:
                    found[sid] = proc
            if len(found) == 1:
                sid = next(iter(found))
                profile = (rows or {}).get(key, {}).get("profile")
                judged = (opencode_reader.activity_for(sid, opencode_reader.database_path(profile)) if profile
                          else opencode_reader.activity_for(sid))
                if judged:
                    activity[key] = judged
            elif not found:
                need_cwd[key] = candidates
        if not need_cwd:
            return activity
        pids = sorted({proc.pid for candidates in need_cwd.values() for proc in candidates})
        try:
            opened = processes.open_files(pids=pids, timeout=CODEX_FILES_TIMEOUT)
        except (OSError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
            return activity
        for key, candidates in need_cwd.items():
            database = opencode_reader.database_path((rows or {}).get(key, {}).get("profile"))
            directories = set()
            for proc in candidates:
                cwd = opened.get(proc.pid, (None, []))[0]
                if isinstance(cwd, str) and cwd:
                    directories.add(str(Path(cwd)))
            if len(directories) != 1:
                continue
            sessions = opencode_reader.sessions_in(database, next(iter(directories)))
            if len(sessions) != 1:
                continue
            judged = opencode_reader.activity_for(sessions[0], database)
            if judged:
                activity[key] = judged
        return activity

    def codex_fallback(self, row, candidates, paths):
        """When lsof did not pin one rollout, use the roster session id."""
        sid = roster_codex_session(row)
        if not sid or not candidates:
            return None
        matched = [(proc, path) for proc, path in paths
                   if path.name.casefold().endswith("-" + sid.casefold() + ".jsonl")]
        if len(matched) == 1:
            return matched
        if matched:
            return None
        located = self.cached_rollout(codex_sessions_root(codex_profile_name(candidates)), sid)
        if located is None:
            return None
        return [(earliest_codex(candidates), located)]

    def cached_rollout(self, root, sid):
        """Remember which file belongs to this session. The tail reader bounds the bytes read."""
        key = (str(root), sid.casefold())
        cached = self.codex_rollouts.get(key)
        if cached is not None and cached.is_file():
            return cached
        self.codex_rollouts.pop(key, None)
        found = locate_codex_rollout(root, sid)
        if found is not None:
            if len(self.codex_rollouts) > 64:
                self.codex_rollouts.pop(next(iter(self.codex_rollouts)))
            self.codex_rollouts[key] = found
        return found

    def agy_directory_session(self, cwd, *, exclude=None):
        """The conversation whose workspace is this directory, preferring the newest change."""
        return directory_conversation(cwd, self.agy_workspaces, exclude=exclude)

    def agy_status(self, sid, path):
        """Read agy activity with (mtime_ns, size) caching on both the summary and conversation WAL."""
        return agy_reader.activity_for(
            sid, path, agy_reader.summary_file(),
            step_cache=self.agy_steps, summary_cache=self.agy_summaries,
        )
