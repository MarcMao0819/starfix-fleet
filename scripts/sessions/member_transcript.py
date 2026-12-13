"""Resolve a registered member's record. Screen text and waiting questions use the resident tab process."""

import asyncio
import fcntl
import importlib.util
import json
import os
import re
import select
import signal
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path
import fleet_features
from fleet_roster import MemberError, agent_workers, member_vendor, read_table, save_table
_LIB_PARENT = str(Path(__file__).resolve().parents[1])
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.kill_audit import signal_group, summarize_command
import vendor_label
from sessions import agents, agy_reader, codex_cli, desktops, session_history
from threading import Lock, Thread
from urllib.parse import parse_qs

from sessions.transcript import (
    VENDORS, LiveLog, context, read_page, session_settings,
)
from sessions.terminal_questions import MemberQuestions, waiting_question
from sessions.iterm_process import process_codex_home, process_iterm_session

SCRIPTS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fleet_import", SCRIPTS / "fleet-import.py")
fleet_import = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fleet_import
spec.loader.exec_module(fleet_import)
catalog = fleet_import.catalog

PROBE_SECONDS = 5
UNREADABLE = "成员的会话记录暂时不可读"
READ_DIAGNOSTIC_SECONDS = 60
READ_DIAGNOSTIC_LIMIT = 32


def catalog_files(vendor, session, *, record_path=None, profile=None):
    if vendor == "cursor-agent":
        pattern = "*/agent-transcripts/" + session + "/" + session + ".jsonl"
        return catalog.sources.cursor_root().glob(pattern)
    if vendor == "agy":
        path = catalog.sources.agy_root() / "conversations" / (session + ".db")
        return [path] if path.is_file() else []
    if vendor == "opencode":
        from sessions import opencode_reader
        path = opencode_reader.database_path(profile)
        return [path] if path.is_file() and opencode_reader.has_session(path, session) else []
    if vendor == "kimi":
        from sessions import kimi_reader
        path = kimi_reader.wire_file(session)
        return [path] if path is not None else []
    if vendor == "zcode":
        from sessions import zcode_reader
        path = zcode_reader.database_path()
        return [path] if path.is_file() and zcode_reader.has_session(path, session) else []
    if vendor == "dsh":
        from sessions import dsh_reader
        path = dsh_reader.log_file(session)
        return [path] if path is not None else []
    if vendor == "gemini":
        from sessions import gemini_reader
        path = gemini_reader.log_file(session)
        return [path] if path is not None else []
    root = catalog.roots()[vendor]
    if record_path and vendor == "claude":
        root = record_path(root)
        if root is None or not root.is_dir():
            return ()
        return (path for child in root.iterdir()
                if (directory := record_path(child)) is not None and directory.is_dir()
                if (path := record_path(directory / (session + ".jsonl"))) is not None)
    pattern = "*/" + session + ".jsonl" if vendor == "claude" else "**/rollout-*-" + session + ".jsonl"
    return root.glob(pattern)


def cursor_cwd_record(row):
    """Newest Cursor transcript for a roster row that has a working directory but no chat id."""
    vendor = row.get("vendor")
    named = vendor.casefold() if isinstance(vendor, str) else ""
    cmd = row.get("cmd") if isinstance(row.get("cmd"), str) else ""
    if named not in ("cursor", "cursor-agent", "cursor-crew") and "cursor-agent" not in cmd and "cursor-crew" not in cmd:
        return None
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    path = catalog.sources.cursor_latest(cwd)
    if path is None:
        return None
    return ("cursor-agent", path)


def opencode_cwd_record(row):
    """Newest OpenCode session for a roster row that has a working directory but no session id."""
    if transcript_vendor(row) != "opencode":
        return None
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    from sessions import opencode_reader
    path = opencode_reader.database_path(row.get("profile"))
    if not path.is_file():
        return None
    sid = opencode_reader.active_session_in(path, cwd)
    return ("opencode", path.resolve(), sid) if sid else None


def agy_workspace_record(row, *, exclude_agy=None):
    """A roster row with a working directory but no conversation id. Only agy is looked up this way."""
    if transcript_vendor(row) != "agy":
        return None
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    from sessions.member_activity import agy_closed_record
    return agy_closed_record(row, None, cwd, [], exclude=exclude_agy)


def pinned_record(row, diagnosis=None, *, unique=False, exclude_agy=None, record_path=None):
    session = row.get("agent_session") or row.get("session")
    if not isinstance(session, str) or not fleet_import.SESSION_ID.fullmatch(session):
        return agy_workspace_record(row, exclude_agy=exclude_agy)
    vendor = transcript_vendor(row)
    guarded_root = None
    if record_path and vendor in ("claude", "codex"):
        guarded_root = record_path(catalog.roots()[vendor])
        if guarded_root is None:
            return None
    if vendor == "codex":
        root = guarded_root or catalog.roots()["codex"]
        path = codex_cli.for_session(root, session, diagnosis)
        return ("codex", path) if path else None
    candidates = {}
    for provider in ((vendor,) if vendor else VENDORS):
        options = {"record_path": record_path} if record_path else {}
        if provider == "opencode" and row.get("profile"):
            options["profile"] = row["profile"]
        files = catalog_files(provider, session, **options)
        for path in files:
            try:
                resolved = path.resolve(strict=True)
                matched = provider in ("opencode", "kimi", "zcode", "dsh", "gemini") or fleet_import.file_session(provider, [str(resolved)]) == session
                if matched and resolved.is_file():
                    candidates[provider, resolved] = resolved.stat().st_mtime_ns
            except (OSError, RuntimeError, ValueError):
                continue
    if unique and len(candidates) != 1:
        return None
    if len({provider for provider, _ in candidates}) == 1:
        return max(candidates, key=candidates.get)
    if not row.get("agent_session"):
        return agy_workspace_record(row)
    return None


def claude_now(proc, diagnosis=None, *, record_path=None):
    """The record a live Claude process writes now. After /clear its command line still names the old one."""
    current = (catalog.claude_current({proc.pid: proc}, record_path=record_path) if record_path else
               catalog.claude_current({proc.pid: proc})).get(proc.pid)
    if not current:
        return None
    if diagnosis is not None:
        diagnosis["live_session"] = current[0]
    if record_path and record_path(catalog.roots()["claude"]) is None:
        return None
    candidates = (catalog_files("claude", current[0], record_path=record_path) if record_path else
                  catalog_files("claude", current[0]))
    found = [path for path in candidates if path is not None and path.is_file()]
    return max(found, key=lambda path: path.stat().st_mtime_ns).resolve() if found else None


def alive(pid):
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, TypeError, ValueError):
        return False
    return True


def claude_status_rows(input_wait_only=False):
    """One pass over Claude's process records: session id -> (stamp, status)."""
    found = {}
    directory = catalog.roots()["claude"].parent / "sessions"
    try:
        with os.scandir(directory) as entries:
            candidates = [
                (Path(entry.path), entry)
                for entry in entries
                if entry.name.endswith(".json")
                and (not (stem := entry.name[:-5]).isdigit() or alive(int(stem)))
            ]
    except OSError:
        return found
    for path, entry in candidates:
        try:
            data = catalog.read_claude_session_json(path, entry.stat())
            session = data.get("sessionId")
            if not isinstance(session, str) or not alive(data["pid"]):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue
        stamp = data.get("statusUpdatedAt") if isinstance(data.get("statusUpdatedAt"), (int, float)) else 0
        status = data.get("status")
        if input_wait_only and status == "waiting" and data.get("waitingFor") not in (None, "input needed"):
            continue
        if isinstance(status, str) and (session not in found or stamp > found[session][0]):
            found[session] = (stamp, status)
    return found


def claude_status(session):
    """busy / idle / … from Claude Code's own per-process record for this conversation, or None."""
    row = claude_status_rows().get(session)
    return row[1] if row else None


def claude_status_map():
    return {session: status for session, (_, status) in claude_status_rows().items()}


TAB_SECONDS = 5
TAB_TIMEOUT = 3
PROCESS_SECONDS = 65
SCREEN_SECONDS = 5
SCREEN_LINES = 15
SCREEN_ID = re.compile(r"(?:w\d+t\d+p\d+:)?[0-9A-Za-z-]{1,80}")


def tab_request(line):
    """tabs keeps the old listing. question and screen are the added requests."""
    text = line.decode("utf-8", "replace").strip()
    if text == "identity":
        return "identity", None
    if text.startswith("question "):
        return "question", text[len("question "):].strip()
    if text.startswith("screen "):
        sid = text[len("screen "):].strip()
        if SCREEN_ID.fullmatch(sid):
            return "screen", sid
    return "tabs", None


async def _session_lines(connection, sid):
    import iterm2

    layout = await iterm2.rpc.async_list_sessions(connection)
    found = []
    for item in layout.list_sessions_response.windows:
        window = iterm2.Window.create_from_proto(connection, item)
        if window is None:
            continue
        for tab in window.tabs:
            for session in tab.sessions:
                if fleet_import.same_iterm(sid, session.session_id):
                    found.append(session)
    if len(found) != 1:
        return []
    screen = await found[0].async_get_screen_contents()
    lines = [screen.line(index).string.rstrip() for index in range(screen.number_of_lines)]
    while lines and not lines[-1]:
        lines.pop()
    return lines[-SCREEN_LINES:]


def _login_pid(value):
    """The session's own login pid. Zero, one, and anything non-numeric are not evidence."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        pid = value
    elif isinstance(value, str) and value.strip().isdigit():
        pid = int(value.strip())
    else:
        return None
    return pid if pid > 1 else None


def _one_controlling_tty(pairs):
    """Keep a session only when its tty and its id are each claimed once."""
    by_tty = defaultdict(list)
    by_sid = defaultdict(list)
    for sid, tty in pairs:
        by_tty[tty].append(sid)
        by_sid[sid].append(tty)
    return [(sid, tty) for sid, tty in pairs
            if len(by_tty[tty]) == 1 and len(set(by_sid[sid])) == 1]


def tabs_from_session_facts(facts, processes):
    """Pair sessions with controlling ttys from one process table.

    A session that already reports tty keeps that value. A restored session
    whose tty variable is empty uses its login pid. Dead, invalid, shared, or
    conflicting evidence is omitted, so it cannot rebind a member.
    """
    direct = []
    pending = defaultdict(list)
    for sid, tty, pid in facts:
        if not sid:
            continue
        if tty:
            name = fleet_import.terminal_tty(str(tty))
            if name and name != "??":
                direct.append((sid, name))
            continue
        login = _login_pid(pid)
        if login is not None:
            pending[login].append(sid)
    resolved = []
    by_pid = defaultdict(list)
    for proc in processes or ():
        by_pid[proc.pid].append(proc)
    for login, sids in pending.items():
        if len(sids) != 1 or len(by_pid.get(login, ())) != 1:
            continue
        name = fleet_import.terminal_tty(by_pid[login][0].tty or "")
        if name and name != "??":
            resolved.append((sids[0], name))
    return _one_controlling_tty(direct + resolved)


async def serve_tab_requests(connection):
    import iterm2

    # A direct list request avoids subscribing to layout events while no one is viewing.
    loop = asyncio.get_running_loop()
    while True:
        raw = await loop.run_in_executor(None, sys.stdin.buffer.readline)
        if not raw:
            break
        kind, sid = tab_request(raw)
        if kind == "screen":
            lines = await _session_lines(connection, sid)
            print(json.dumps({"lines": lines}, ensure_ascii=False), file=sys.__stdout__, flush=True)
            continue
        if kind == "question":
            from sessions.question_panel import claude_panel
            panel = None
            resolved = full_iterm_id(sid)
            if resolved:
                try:
                    response = await iterm2.rpc.async_get_screen_contents(connection, resolved, None, True)
                    buffer = response.get_buffer_response
                    if buffer.status == iterm2.api_pb2.GetBufferResponse.Status.Value("OK"):
                        screen = iterm2.screen.ScreenContents(buffer)
                        panel = claude_panel("\n".join(screen.line(i).string for i in range(screen.number_of_lines)))
                except (iterm2.rpc.RPCException, OSError, ValueError):
                    pass
            print(json.dumps(panel), file=sys.__stdout__, flush=True)
            continue
        layout = await iterm2.rpc.async_list_sessions(connection)
        facts = []
        for item in layout.list_sessions_response.windows:
            window = iterm2.Window.create_from_proto(connection, item)
            if window is None:
                continue
            for tab in window.tabs:
                for session in tab.sessions:
                    tty = await session.async_get_variable("tty")
                    pid = None if tty else await session.async_get_variable("pid")
                    facts.append((session.session_id, tty, pid))
        processes = ()
        if any(not tty for _sid, tty, _pid in facts):
            try:
                processes = fleet_import.Processes().list()
            except (OSError, subprocess.SubprocessError):
                processes = ()
        tabs = tabs_from_session_facts(facts, processes)
        if kind == "identity":
            # Identity checks must distinguish an absent window from a
            # listed window whose controlling tty could not be resolved.
            resolved = dict(tabs)
            tabs = [(sid, resolved.get(sid)) for sid, _tty, _pid in facts]
        print(json.dumps(tabs), file=sys.__stdout__, flush=True)


def start_tab_reader():
    # stderr 不丢，跟启动它的看板进程走，错误才能落进同一份日志。
    return subprocess.Popen(
        [sys.executable, str(SCRIPTS / "fleet-board/server.py"), "--iterm-tabs-worker"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        start_new_session=True)


def kill_tab_reader(proc):
    # Include an osascript authentication helper if iTerm started one.
    sent = False
    try:
        sent = signal_group(proc.pid, signal.SIGKILL, __file__, summarize_command(proc.args[1:], "server.py"))
    except ProcessLookupError:
        pass
    proc.wait(timeout=None if sent else TAB_TIMEOUT)


def read_iterm_tabs_once():
    """Read a fresh snapshot with unresolved windows. EOF closes the connection."""
    with start_tab_reader() as proc:
        try:
            output, _ = proc.communicate(b"identity\n", timeout=TAB_TIMEOUT)
        except BaseException:
            kill_tab_reader(proc)
            raise
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, proc.args)
        return json.loads(output)


class ITermTabs:
    """One board-owned connection for tabs, waiting questions, and a screen tail."""

    def __init__(self):
        self.lock = Lock()
        self.io = Lock()
        self.until = float("-inf")
        self.refreshing = False
        self.closed = False
        self.proc = None
        self.result = (), False
        self.valid_until = float("-inf")
        self.screens = {}
        self.screen_calls = 0

    def _published(self):
        # A stale cache is unknown. An empty list is only real after a fresh read.
        if time.monotonic() <= self.valid_until:
            return self.result
        return (None, True)

    def peek(self):
        with self.lock:
            return self._published()

    def get(self):
        with self.lock:
            if not self.closed and not self.refreshing and time.monotonic() >= self.until:
                self.refreshing = True
                Thread(target=self.refresh, daemon=True).start()
            return self._published()

    def ensure(self):
        """One refresh when the listing is stale. Do not start a second reader."""
        with self.lock:
            if time.monotonic() <= self.valid_until:
                return self.result
            if self.closed or self.refreshing:
                return (None, True)
            self.refreshing = True
        self.refresh()
        with self.lock:
            return self._published()

    def refresh(self):
        result = (), True
        try:
            result = self.request(b"tabs\n"), False
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            with self.lock:
                self.refreshing = False
                if not self.closed:
                    self.result = result
                    now = time.monotonic()
                    self.valid_until = now + PROCESS_SECONDS
                    self.until = now + (PROCESS_SECONDS if result[1] else TAB_SECONDS)

    def request(self, command):
        with self.io:
            with self.lock:
                if self.closed:
                    raise OSError("iTerm reader closed")
                if self.proc is None:
                    self.proc = start_tab_reader()
                proc = self.proc
            try:
                proc.stdin.write(command)
                proc.stdin.flush()
                if not select.select([proc.stdout], [], [], TAB_TIMEOUT)[0]:
                    raise TimeoutError("iTerm reader timed out")
                return json.loads(proc.stdout.readline())
            except (OSError, ValueError, subprocess.SubprocessError):
                with self.lock:
                    self._stop()
                raise

    def question(self, sid):
        sid = full_iterm_id(sid)
        return self.request(f"question {sid}\n".encode()) if sid else None

    def screen(self, session_id):
        """Last lines for one session. None when the id is unusable or the reader is down."""
        if not isinstance(session_id, str) or not SCREEN_ID.fullmatch(session_id):
            return None
        now = time.monotonic()
        with self.lock:
            cached = self.screens.get(session_id)
            if cached and now - cached[0] < SCREEN_SECONDS:
                return cached[1]
            if self.closed or (self.proc is None and now < self.until):
                return None
        try:
            self.screen_calls += 1
            count_path = os.environ.get("FLEET_SCREEN_COUNT")
            if count_path:
                try:
                    with open(count_path, "a", encoding="utf-8") as handle:
                        handle.write("1\n")
                except OSError:
                    pass
            captured_at = time.time_ns()
            payload = self.request(f"screen {session_id}\n".encode())
        except (OSError, ValueError, subprocess.SubprocessError):
            with self.lock:
                failed = time.monotonic()
                self.until = failed + PROCESS_SECONDS
                self.valid_until = failed + PROCESS_SECONDS
                self.result = (), True
            return None
        found = payload.get("lines") if isinstance(payload, dict) else None
        lines = [line for line in found if isinstance(line, str)][-SCREEN_LINES:] if isinstance(found, list) else []
        with self.lock:
            if len(self.screens) > 32:
                self.screens.pop(next(iter(self.screens)))
            self.screens[session_id] = (time.monotonic(), lines, captured_at)
        return lines

    def peek_screen_at(self, session_id):
        """Cached lines and wall-clock capture time (ns). Does not start a reader."""
        if not isinstance(session_id, str) or not SCREEN_ID.fullmatch(session_id):
            return None, None
        now = time.monotonic()
        with self.lock:
            cached = self.screens.get(session_id)
            if cached and now - cached[0] < SCREEN_SECONDS:
                return cached[1], (cached[2] if len(cached) > 2 else None)
        return None, None

    def peek_screen(self, session_id):
        """Cached lines only. Does not start a reader."""
        return self.peek_screen_at(session_id)[0]

    def _stop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            kill_tab_reader(proc)
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            proc.stdout.close()

    def close(self):
        with self.lock:
            self.closed = True
            self._stop()


_iterm_tabs = ITermTabs()


class PeriodicProbe:
    """Share one OS lookup, including a failed lookup, across clients for one interval."""

    def __init__(self):
        self.lock = Lock()
        self.until = float("-inf")
        self.value = None
        self.ok = None

    def read(self, load, fallback):
        with self.lock:
            if time.monotonic() >= self.until:
                try:
                    self.value = load()
                    self.ok = True
                except (OSError, ValueError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
                    self.value = fallback
                    self.ok = False
                self.until = time.monotonic() + PROCESS_SECONDS
            return self.value


class BoardProcesses:
    def __init__(self):
        self.source = fleet_import.Processes()
        self.process_list = PeriodicProbe()
        self.file_list = PeriodicProbe()

        self.snapshot_lock = Lock()
        self.snapshot_source = None
        self.snapshot_vendors = {}
        self.snapshot_tabs = None

    def agents(self, *, need_tabs=True):
        # ps already has a refresh interval. Classify its foreground processes once per snapshot.
        with self.snapshot_lock:
            procs = self.list()
            if procs is not self.snapshot_source:
                vendors = agent_workers((p for p in procs if p.active), fleet_import.agent_args)
                from sessions.member_activity import cursor_wrapper
                vendors.update({p.pid: "cursor-agent" for p in procs if p.active and cursor_wrapper(p)})
                self.snapshot_vendors = vendors
                self.snapshot_tabs = None
                self.snapshot_source = procs
            if need_tabs and self.snapshot_tabs is None:
                self.snapshot_tabs = process_tabs(p for p in procs if p.pid in self.snapshot_vendors)
            return self.snapshot_vendors, self.snapshot_tabs or []

    def list(self):
        return self.process_list.read(self.source.list, [])

    def _agent_files(self, timeout):
        pids = list(self.agents(need_tabs=False)[0])
        return self.source.open_files(pids=pids, timeout=timeout)

    def open_files(self, *, pids=None, timeout=10):
        records = self.file_list.read(lambda: self._agent_files(timeout), {})
        return records if pids is None else {pid: records[pid] for pid in pids if pid in records}

    def files(self, pid):
        return self.open_files().get(pid, (None, []))


class BoardTmux:
    def __init__(self):
        self.panes = PeriodicProbe()

    def active_ttys(self, session):
        def load():
            args = ["list-panes", "-a", "-F", "#{session_name}|#{window_active}|#{pane_active}|#{pane_tty}"]
            binary = os.environ.get("FLEET_TMUX")
            if binary:
                # FleetEnv already resolved the executable; a read-only pane probe needs no shell.
                socket = os.environ.get("FLEET_TMUX_SOCKET")
                target = ["-S", socket] if socket else ["-L", "fleet"]
                result = fleet_import.command([binary, *target, "-u", *args], env={**os.environ, "LC_ALL": "C"})
            else:
                result = fleet_import.Tmux().call(*args)
            rows = {}
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    name, window, pane, tty = line.rsplit("|", 3)
                    if window == pane == "1" and tty:
                        rows.setdefault(name, set()).add(fleet_import.terminal_tty(tty))
            return rows
        return self.panes.read(load, {}).get(session, set())


def active_tmux_ttys(tmux, session):
    if isinstance(tmux, dict):
        return {tmux[session]} if session in tmux else set()
    if isinstance(tmux, BoardTmux):
        return tmux.active_ttys(session)
    result = tmux.call("list-panes", "-t", f"={session}:", "-F", "#{pane_active}|#{pane_tty}")
    return {fleet_import.terminal_tty(line[2:]) for line in result.stdout.splitlines()
            if result.returncode == 0 and line.startswith("1|") and line[2:]}


def process_tabs(procs):
    return [(session, fleet_import.terminal_tty(proc.tty)) for proc in procs
            if proc.active and (session := process_iterm_session(proc.pid))]


def tab_ttys(session, tabs):
    return {tty for live, tty in tabs or () if fleet_import.same_iterm(session, live)}


def windows_match(saved, live):
    """Roster and live ids name one window in either direction, including an 8-character prefix."""
    if isinstance(saved, str):
        saved = saved.rsplit(":", 1)[-1]
    if isinstance(live, str):
        live = live.rsplit(":", 1)[-1]
    return fleet_import.same_iterm(saved, live) or fleet_import.same_iterm(live, saved)


def _iterm_app_running(procs):
    return any(Path(proc.executable).name.casefold() == "iterm2" for proc in procs)


def _env_ttys(session, local_tabs):
    return {tty for live, tty in local_tabs if tty and windows_match(session, live)}


def _env_bound(saved, local_tabs):
    ttys = {}
    for key, session in saved.items():
        found = _env_ttys(session, local_tabs)
        if len(found) == 1:
            ttys[key] = next(iter(found))
    return ttys


def _snapshot_listing(tab_snapshot):
    """Return the session list and whether it cannot be trusted.

    A fresh empty list is trusted. Expired, unread, and failed reads are unknown.
    """
    if tab_snapshot is None:
        tabs, unavailable = _iterm_tabs.peek()
        if tabs is None:
            tabs, unavailable = _iterm_tabs.ensure()
    elif (isinstance(tab_snapshot, (list, tuple)) and len(tab_snapshot) == 2
          and isinstance(tab_snapshot[1], bool)):
        # The transcript worker receives this pair through JSON, so a tuple arrives as a list.
        tabs, unavailable = tab_snapshot
    else:
        return [], True
    if unavailable or tabs is None or not isinstance(tabs, (list, tuple)):
        return [], True
    listing = []
    for item in tabs:
        if isinstance(item, (list, tuple)) and len(item) == 2 and item[0] and item[1]:
            listing.append((item[0], item[1]))
    return listing, False


def rebind_iterm_window(path, key, judged, live):
    """Point one member at the live iTerm window. Only the iterm field is written.

    The roster is reread under its lock. The same window does not write and does not log.
    """
    if not isinstance(live, str) or not _ITERM_TARGET.fullmatch(live.strip()):
        return "invalid"
    live = live.strip()
    if not isinstance(judged, str) or windows_match(judged, live):
        return "unchanged"
    path = Path(path)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table, previous = read_table(path)
        except (MemberError, ValueError, OSError):
            return "invalid"
        result = stage_iterm_window(table, key, judged, live)
        if result != "moved":
            return result
        save_table(path, table, previous)
    log_iterm_rebind(judged, live)
    return "moved"


def stage_iterm_window(table, key, judged, live):
    """Stage a verified window change while holding the roster writer lock."""
    if not isinstance(live, str) or not _ITERM_TARGET.fullmatch(live.strip()):
        return "invalid"
    live = live.strip()
    if not isinstance(judged, str) or windows_match(judged, live):
        return "unchanged"
    row = table.get(key)
    if not isinstance(row, dict) or "import_token" in row or key.startswith("_"):
        return "stale"
    if not windows_match(row.get("iterm"), judged):
        return "stale"
    for other_key, other in table.items():
        if other_key != key and not other_key.startswith("_") and isinstance(other, dict):
            if windows_match(other.get("iterm"), live):
                return "owned"
    row["iterm"] = live
    return "moved"


def log_iterm_rebind(old, live):
    sys.stderr.write(f"窗号改绑 {old}→{live}\n")


def _claim_iterm_windows(saved, listing):
    """Unique roster id, then unique process tty. A shared tty or session is not claimed."""
    by_tty = defaultdict(set)
    for sid, tty in listing:
        by_tty[tty].add(sid)
    identity = {}
    owners = defaultdict(list)
    for key, session in saved.items():
        found = {sid for sid, _tty in listing if windows_match(session, sid)}
        identity[key] = found
        for sid in found:
            owners[sid].append(key)
    claimed, used = {}, set()
    for key, found in identity.items():
        if len(found) != 1:
            continue
        sid = next(iter(found))
        if len(owners[sid]) != 1:
            continue
        ttys = {tty for live, tty in listing if live == sid}
        if len(ttys) != 1 or len(by_tty[next(iter(ttys))]) != 1:
            continue
        claimed[key] = (next(iter(ttys)), sid)
        used.add(sid)
    return claimed, used, by_tty


def _claim_by_tty(saved, local_tabs, claimed, used, by_tty):
    wanted = {}
    for key, session in saved.items():
        if key in claimed:
            continue
        env = _env_ttys(session, local_tabs)
        if len(env) != 1:
            continue
        tty = next(iter(env))
        sessions = by_tty.get(tty, set())
        if len(sessions) != 1 or sessions & used:
            continue
        wanted[key] = (tty, next(iter(sessions)))
    holders = defaultdict(list)
    for key, (_tty, sid) in wanted.items():
        holders[sid].append(key)
    for sid, keys in holders.items():
        if len(keys) != 1:
            continue
        key = keys[0]
        claimed[key] = wanted[key]
        used.add(sid)
    return claimed


def _orphan_ttys(saved, local_tabs, by_tty):
    """Live ttys nobody accounts for. One of them might still be an unmatched member."""
    owners = defaultdict(set)
    for key, session in saved.items():
        for tty in _env_ttys(session, local_tabs):
            owners[tty].add(key)
    accounted = {tty for tty, keys in owners.items() if len(keys) == 1}
    accounted.update(tty for tty, sessions in by_tty.items() if len(sessions) == 1)
    return {tty for _session, tty in local_tabs if tty and tty not in accounted}


def iterm_member_ttys(saved, procs, local_tabs, tab_snapshot=None, *, roster_path=None, rows=None, list_ok=True):
    """Open ttys, whether the iTerm list failed, and members whose window is confirmed gone.

    An expired, failed, or missing listing is unknown and never marks a member exited.
    A member is exited only when that member's own window and process are both gone.
    Another tab missing its tty does not keep a confirmed-dead member unknown.
    A live process that no member accounts for leaves this member unknown.
    """
    if not saved:
        return {}, False, set()
    local_tabs = list(local_tabs or ())
    if not list_ok:
        return _env_bound(saved, local_tabs), True, set()
    ttys = _env_bound(saved, local_tabs)
    unresolved = [key for key in saved if key not in ttys]
    if not unresolved and roster_path is None:
        return ttys, False, set()
    if not _iterm_app_running(procs):
        return ttys, True, set()
    listing, unknown = _snapshot_listing(tab_snapshot)
    if unknown:
        return ttys, True, set()
    claimed, used, by_tty = _claim_iterm_windows(saved, listing)
    claimed = _claim_by_tty(saved, local_tabs, claimed, used, by_tty)
    if roster_path is not None and rows is not None:
        for key, (_tty, sid) in claimed.items():
            if rebind_iterm_window(roster_path, key, saved[key], sid) != "moved":
                continue
            row = rows.get(key)
            if isinstance(row, dict):
                row["iterm"] = sid
    for key, (tty, _sid) in claimed.items():
        ttys[key] = tty
    # A process still answering on its own tty is alive even when the window id moved.
    alive = set()
    for key, session in saved.items():
        env = _env_ttys(session, local_tabs)
        if len(env) != 1:
            continue
        alive.add(key)
        ttys.setdefault(key, next(iter(env)))
    absent = set()
    if not _orphan_ttys(saved, local_tabs, by_tty):
        absent = {key for key in saved if key not in claimed and key not in alive}
    return ttys, False, absent


def member_ttys(rows, procs, local_tabs, tmux=None, *, pane_ttys=None, roster_path=None, processes=None):
    """Resolve the open terminals and whether the iTerm fallback failed."""
    ttys = pane_ttys
    if ttys is None:
        ttys = {}
        for key, row in rows.items():
            if row.get("backend") != "tmux":
                continue
            tmux = tmux if tmux is not None else fleet_import.Tmux()
            found = active_tmux_ttys(tmux, row.get("session") or key)
            if len(found) == 1:
                ttys[key] = next(iter(found))
    # tmux panes can inherit the iTerm environment of the terminal that started tmux.
    tmux_ttys = set(ttys.values())
    saved = {key: row["iterm"] for key, row in rows.items()
             if row.get("backend") == "iterm" and isinstance(row.get("iterm"), str) and row["iterm"]}
    probe = getattr(processes, "process_list", None)
    list_ok = getattr(probe, "ok", None) is not False
    iterm_ttys, unavailable, absent = iterm_member_ttys(
        saved, procs, [(session, tty) for session, tty in local_tabs if tty not in tmux_ttys],
        roster_path=roster_path, rows=rows, list_ok=list_ok)
    return {**ttys, **iterm_ttys}, unavailable, absent


def active_record(row, key, processes=None, tmux=None, *, vendors=None, local_tabs=None, tab_snapshot=None,
                  diagnosis=None, exclude_agy=None, record_path=None, opened_record=None):
    diagnosis = {} if diagnosis is None else diagnosis
    expected = transcript_vendor(row)
    if expected == "codex":
        diagnosis["reason"] = codex_cli.NO_PROCESS
    processes = processes if processes is not None else fleet_import.Processes()
    if vendors is None and local_tabs is None and isinstance(processes, BoardProcesses):
        vendors, local_tabs = processes.agents(need_tabs=bool(row.get("iterm")) and row.get("backend") != "tmux")
    procs = processes.list()
    if vendors is None:
        vendors = agent_workers(procs, fleet_import.agent_args)
    if row.get("backend") == "tmux":
        tmux = tmux if tmux is not None else fleet_import.Tmux()
        target = row.get("session") or key
        ttys = active_tmux_ttys(tmux, target)
    elif row.get("iterm"):
        tabs = local_tabs
        if tabs is None:
            tabs = process_tabs(proc for proc in procs if proc.pid in vendors)
        found, _, _ = iterm_member_ttys({key: row["iterm"]}, procs, tabs, tab_snapshot)
        ttys = set(found.values())
    else:
        if expected == "codex":
            diagnosis["reason"] = codex_cli.NO_TERMINAL
        return None
    if len(ttys) != 1:
        if expected == "codex":
            diagnosis["reason"] = "无法唯一核对这位成员登记的终端窗口"
        return None
    records = set()
    from sessions.handoff_target import interactive_worker
    by_pid = {proc.pid: proc for proc in procs}
    workers = {p.pid: vendors[p.pid] for p in procs if p.pid in vendors and fleet_import.terminal_tty(p.tty) in ttys
               and interactive_worker(p, vendors[p.pid], by_pid)}
    if len(workers) > 1:
        diagnosis.update(reason=codex_cli.COMPETING if set(workers.values()) == {'codex'}
                         else '登记的终端有多个前台会话', ambiguous=True)
        return None
    if workers:
        diagnosis['live_vendor'] = next(iter(workers.values()))
    agy_closed = []
    for proc in procs:
        if fleet_import.terminal_tty(proc.tty) not in ttys or not proc.active:
            continue
        vendor = workers.get(proc.pid)
        if vendor not in VENDORS:
            continue
        if record_path and vendor != expected:
            continue
        if opened_record and (opened := opened_record(proc, vendor)):
            diagnosis["opened_record"] = opened
            return vendor, opened[0]
        if vendor == "claude" and (path := (claude_now(proc, diagnosis, record_path=record_path)
                                            if record_path else claude_now(proc, diagnosis))):
            records.add((vendor, path))
            continue
        if vendor == "opencode":
            from sessions import opencode_reader
            _, _, args = fleet_import.agent_args(proc)
            sid = fleet_import.explicit_session("opencode", args)
            row_cwd = row.get("cwd") if isinstance(row.get("cwd"), str) and row.get("cwd") else None
            proc_cwd, open_files = None, []
            if hasattr(processes, "files"):
                try:
                    inspected = processes.files(proc.pid)
                    if isinstance(inspected, (tuple, list)) and len(inspected) >= 2:
                        found_cwd, found_files = inspected[0], inspected[1]
                        if isinstance(found_cwd, str) and found_cwd:
                            proc_cwd = found_cwd
                        if isinstance(found_files, (list, tuple, set)):
                            open_files = list(found_files)
                except (OSError, ValueError, TypeError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
                    pass
            work_dir = proc_cwd or row_cwd
            peer_procs = [p for p in procs if p.pid != proc.pid and p.active and vendors.get(p.pid) == "opencode"
                          and interactive_worker(p, "opencode", by_pid)]
            peer_explicit_sids = {
                psid for p in peer_procs
                if (psid := fleet_import.explicit_session("opencode", fleet_import.agent_args(p)[2]))
            }
            competing = False
            if peer_procs:
                if not work_dir or not hasattr(processes, "files"):
                    competing = True
                else:
                    work_candidates = set(opencode_reader._directory_candidates(work_dir))
                    for peer in peer_procs:
                        try:
                            peer_info = processes.files(peer.pid)
                            peer_cwd = peer_info[0] if isinstance(peer_info, (tuple, list)) and peer_info else None
                        except (OSError, ValueError, TypeError, subprocess.SubprocessError,
                                fleet_import.ImportErrorDetail):
                            peer_cwd = None
                        if not isinstance(peer_cwd, str) or not peer_cwd:
                            competing = True
                            break
                        if work_candidates & set(opencode_reader._directory_candidates(peer_cwd)):
                            competing = True
                            break
            if sid:
                path = opencode_reader.database_path(row.get("profile"))
                if path.is_file():
                    resolved_db = path.resolve()
                    if work_dir and not competing:
                        sid = opencode_reader.newer_session_in(
                            resolved_db, work_dir, sid, proc.started, exclude_sids=peer_explicit_sids
                        ) or sid
                    records.add((vendor, resolved_db, sid))
                continue
            opened_dbs = {Path(f).resolve() for f in open_files
                          if isinstance(f, (str, Path)) and Path(f).name == "opencode.db" and Path(f).is_file()}
            path = opencode_reader.database_path(row.get("profile"))
            if row.get("profile") and opened_dbs and opened_dbs != {path.resolve()}:
                continue
            if len(opened_dbs) == 1:
                path = next(iter(opened_dbs))
            if not work_dir or not path.is_file() or competing:
                continue
            resolved_db = path.resolve()
            preferred = row.get("agent_session") if isinstance(row.get("agent_session"), str) else None
            sid = opencode_reader.active_session_in(
                resolved_db, work_dir, preferred_sid=preferred, proc_started=proc.started,
                exclude_sids=peer_explicit_sids)
            if sid:
                records.add((vendor, resolved_db, sid))
            continue
        if vendor == "codex":
            root = catalog.roots()["codex"]
            home = process_codex_home(proc.pid)
            if home:
                root = home / "sessions"
            if record_path:
                root = record_path(root)
                if root is None:
                    continue
            diagnosis.update(home=root.parent, reason=codex_cli.NO_MATCH)
            live_row = row if expected in (None, vendor) else {'cwd': row.get('cwd')}
            match = codex_cli.live_record(fleet_import, proc, processes, procs, live_row, root, diagnosis)
            if diagnosis.get("ambiguous"):
                return None
            if match:
                records.add(("codex", match))
            continue
        cwd, files = processes.files(proc.pid)
        if vendor == "agy":
            paths = set()
            for name in files:
                if not str(name).endswith(".db"):
                    continue
                try:
                    path = Path(name).resolve(strict=True)
                    if path.is_file() and fleet_import.file_session("agy", [str(path)]):
                        paths.add(path)
                except (OSError, RuntimeError, ValueError):
                    continue
            if paths:
                records.update(("agy", path) for path in paths)
            else:
                agy_closed.append((proc, cwd, files))
            continue
        paths = set()
        for name in files:
            if not str(name).endswith(".jsonl"):
                continue
            try:
                path = Path(name).resolve(strict=True)
                if path.is_file() and fleet_import.file_session(vendor, [str(path)]):
                    paths.add(path)
            except (OSError, RuntimeError, ValueError):
                continue
        records.update((vendor, path) for path in paths)
    if len(records) == 1:
        return next(iter(records))
    if records or len(agy_closed) != 1:
        return None
    proc, cwd, files = agy_closed[0]
    from sessions.member_activity import agy_closed_record
    if expected and expected != 'agy':
        from sessions.member_activity import agy_conversation_record, agy_presence_session
        return agy_conversation_record(agy_presence_session(files))
    return agy_closed_record(row, proc, cwd, files, exclude=exclude_agy)


def parse_query(query):
    params = parse_qs(query, keep_blank_values=True, max_num_fields=8)
    if any(len(values) != 1 for values in params.values()):
        raise ValueError("参数不能重复")
    member = params.get("member", [""])[0]
    if not member or member.startswith("_"):
        raise ValueError("需要登记的成员键")
    after = params.get("after", [None])[0]
    before = params.get("before", [None])[0]
    if after == "" or before == "" or (after is not None and before is not None):
        raise ValueError("请提供一个有效游标")
    raw_limit = params.get("limit", ["200"])[0]
    if not raw_limit.isascii() or not raw_limit.isdecimal() or len(raw_limit) > 3 or not 1 <= int(raw_limit) <= 200:
        raise ValueError("limit 必须在 1 到 200 之间")
    return member, after, before, int(raw_limit)


BATCH_LIMIT = 32
_board_pace_lock = Lock()
_board_pace_depth = 0
_board_pace_saved = None


def board_pace(active):
    """Let the board thread run while a batch is parsing. Nested batches share one setting."""
    global _board_pace_depth, _board_pace_saved
    with _board_pace_lock:
        if active:
            if _board_pace_depth == 0:
                _board_pace_saved = sys.getswitchinterval()
                sys.setswitchinterval(0.001)
            _board_pace_depth += 1
            return
        _board_pace_depth = max(0, _board_pace_depth - 1)
        if _board_pace_depth == 0 and _board_pace_saved is not None:
            sys.setswitchinterval(_board_pace_saved)
            _board_pace_saved = None


def parse_batch(query):
    params = parse_qs(query, keep_blank_values=True, max_num_fields=8)
    if any(len(values) != 1 for values in params.values()):
        raise ValueError("参数不能重复")
    raw = params.get("batch", [""])[0]
    if not raw or len(raw) > 20000:  # 非端口：批量参数最长字符数
        raise ValueError("批量参数无效")
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError("批量参数无效") from None
    if not isinstance(data, list) or not data:
        raise ValueError("批量参数无效")
    if len(data) > BATCH_LIMIT:
        raise ValueError("一次最多带 %d 位成员" % BATCH_LIMIT)
    items = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("批量参数无效")
        member = item.get("member")
        if not isinstance(member, str) or not member or member.startswith("_") or member in seen:
            raise ValueError("需要登记的成员键")
        seen.add(member)
        if "after" in item and item.get("after") is not None:
            after = item.get("after")
            if not isinstance(after, str) or not after:
                raise ValueError("请提供一个有效游标")
        else:
            after = None
        if "before" in item:
            raise ValueError("请提供一个有效游标")
        if "limit" in item and item.get("limit") is not None:
            limit = item.get("limit")
            if type(limit) is not int or not 1 <= limit <= 200:
                raise ValueError("limit 必须在 1 到 200 之间")
        else:
            limit = 80
        items.append((member, after, limit))
    return items


HANDOFF_WHY = "这类会话交接管家管不了"
DELIVERABLE_BACKENDS = {"tmux", "iterm", "wezterm"}
_ITERM_TARGET = re.compile(r"^(?:w\d+t\d+p\d+:)?(?:[0-9A-Fa-f]{8}|" + catalog.UUID + r")$")


def full_iterm_id(value):
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"^w\d+t\d+p\d+:", "", value.strip())
    return cleaned.upper() if re.fullmatch(catalog.UUID, cleaned) else None


def supports_handoff(row, agent=None):
    """Any supported CLI on a deliverable terminal backend (tmux / iterm / wezterm) can auto-handoff."""
    if not isinstance(row, dict) or (agent not in VENDORS and agents.transport_vendor(agent) not in VENDORS):
        return False
    backend = row.get("backend") or ("iterm" if row.get("iterm") else None)
    if backend not in DELIVERABLE_BACKENDS:
        return False
    if backend == "iterm":
        iterm = row.get("iterm")
        if not isinstance(iterm, str) or not _ITERM_TARGET.fullmatch(iterm.strip()):
            return False
    return True


def transcript_vendor(row):
    vendor = member_vendor(row)
    if isinstance(vendor, str):
        vendor = vendor.casefold()
        if vendor in ("glm", "minimax"):
            return agents.transport_vendor(vendor)
        if vendor in ("cursor", "cursor-crew"):
            return "cursor-agent"
    if not vendor and isinstance(row.get("cmd"), str):
        proc = fleet_import.Process(0, 0, 0, "", "", "", row["cmd"])
        from sessions.member_activity import cursor_wrapper
        return "cursor-agent" if cursor_wrapper(proc) else fleet_import.agent_args(proc)[0]
    return vendor


def member_timeline(entries, key, row):
    vendor = transcript_vendor(row)
    if not vendor and row.get("backend") == "codex-desktop":
        vendor = "codex"
    sid = row.get("agent_session")
    if (isinstance(vendor, str) and vendor in session_history.VENDORS
            and isinstance(sid, str) and fleet_import.SESSION_ID.fullmatch(sid)):
        return session_history.Timeline(key, row, vendor, pinned_record, entries)
    return None


def archived_request(entries, key, after, before):
    row = entries.get(key)
    if not isinstance(row, dict) or not row.get("session_history") or not (after or before):
        return False
    timeline = member_timeline(entries, key, row)
    if not timeline:
        return False
    # Avoid file lookups in the HTTP thread. The worker resolves legacy cursors.
    if not (after or before).startswith("h1."):
        return True
    try:
        return timeline.route(after, before)[0] != timeline.current
    except ValueError:
        return True  # Validation errors belong to the member response in a batch.


def record_stamp(path):
    stat = path.stat()
    stamp = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    if path.suffix == ".db":
        try:
            extra = Path(str(path) + "-wal").stat()
            stamp.extend((extra.st_size, extra.st_mtime_ns))
        except OSError:
            stamp.extend((0, 0))
    return tuple(stamp)


def settings_payload(vendor=None, *, handoff=False, values=None, why=None, codex_home=None, cli=True):
    if why is None and vendor == "claude":
        why = ("Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开。"
               "Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开")
    elif why is None and vendor == "agy":
        why = "型号和推理档跟着这次启动，这里改不了"
    elif why is None and vendor in ("codex", "cursor-agent", "opencode"):
        why = "要在它自己的窗口里用 /model 选"
    payload = {
        **(values or {"model": None, "effort": None}),
        "can": {"model": False, "effort": False, "handoff": handoff},
        "why": why or "这个成员暂不支持在这里切换会话设置",
    }
    if cli and vendor == "codex" and not (payload.get("model") and payload.get("effort")):
        config = codex_home / "config.toml" if codex_home else vendor_label.config_path()
        defaults = vendor_label.read_profiles(config, defaults=True).get("", {})
        for key, field in (("model", "model"), ("effort", "model_reasoning_effort")):
            if not payload.get(key) and defaults.get(field):
                payload[key] = defaults[field]
                payload.setdefault("default_fields", []).append(key)
    if not handoff:
        payload["why_handoff"] = HANDOFF_WHY
    return payload


def empty(reason, after=None, settings=None):
    return dict(messages=[], after=after, before=None, has_more=False, switched=False, reason=reason,
                settings=settings if settings is not None else settings_payload(why=reason))


def _other_member_sessions(entries, key, home, cwd=None):
    """Session IDs owned by other roster members, and whether another unbound agy shares cwd."""
    other_sessions = set()
    shared_unbound_agy = False
    if not isinstance(entries, dict):
        return other_sessions, shared_unbound_agy
    import fleet_recall
    for other_key, other_row in entries.items():
        if other_key == key or not isinstance(other_row, dict) or str(other_key).startswith("_"):
            continue
        if "import_token" in other_row:
            continue
        sid = other_row.get("agent_session")
        has_sid = isinstance(sid, str) and bool(sid.strip())
        if has_sid:
            other_sessions.add(sid.strip())
        history = other_row.get("session_history")
        if isinstance(history, list):
            for item in history:
                if isinstance(item, str) and item.strip():
                    other_sessions.add(item.strip())
                elif isinstance(item, dict):
                    for field in ("agent_session", "session", "id"):
                        val = item.get(field)
                        if isinstance(val, str) and val.strip():
                            other_sessions.add(val.strip())
        for hist_sid in fleet_recall.history_ids(home, other_key):
            other_sessions.add(hist_sid)
        if (cwd and not has_sid and transcript_vendor(other_row) == "agy"
                and fleet_recall._same_cwd(other_row.get("cwd"), cwd)):
            shared_unbound_agy = True
    return other_sessions, shared_unbound_agy


def _read_screen(hook, backend, target, iterm):
    raw = hook(backend, target, iterm)
    if isinstance(raw, dict):
        lines = raw.get("lines")
        captured_at = raw.get("at")
        return (lines if isinstance(lines, list) else None), (captured_at if isinstance(captured_at, int) else None)
    return raw, None


class MemberTranscript:
    def __init__(self, paths, probe=active_record):
        self.paths = paths
        self.probe = probe
        self.tab_snapshot = None
        self.processes = BoardProcesses()
        self.tmux = BoardTmux()
        self.lock = Lock()
        self.cache = {}
        self._read_error_until = {}
        self.logs = {}
        self.metadata = {}
        self.questions = MemberQuestions()
        self.waiting_panels = {}
        self.iterm_question = _iterm_tabs.question
        self._earlier = {}
        self._codex_tails = {}
        self.screen_lines = None
        self._handoff_view = None

    def handoff_snapshot(self, rows):
        from sessions.handoff_target import TerminalSnapshot, binding
        # All terminal and process/file identities age together. Board requests have a separate cadence.
        with self.lock:
            previous = self._handoff_view
            if (previous is None or time.monotonic() - previous.taken >= PROCESS_SECONDS
                    or previous.bindings != {key: binding(row, key) for key, row in rows.items()}):
                self._handoff_view = TerminalSnapshot(rows, self.processes, self.tmux)
            return self._handoff_view

    def record(self, key, row, processes=None, tmux=None, vendors=None, local_tabs=None, diagnosis=None, *, ttl=None,
               exclude_agy=None):
        diagnosis = {} if diagnosis is None else diagnosis
        # Store only local file identities, never messages or record bodies.
        excluded = tuple(sorted(exclude_agy)) if exclude_agy else ()
        binding = tuple(row.get(field) for field in ("backend", "iterm", "session", "agent_session", "vendor", "profile", "cwd", "cmd")) + (excluded,)
        now = time.monotonic()
        probe_ttl = PROBE_SECONDS if ttl is None else ttl
        with self.lock:
            previous = self.cache.get(key)
            if previous and previous[0] == binding and now - previous[1] < probe_ttl:
                diagnosis.update(previous[3])
                return previous[2]
            try:
                if self.probe is active_record:
                    live = self.probe(row, key, processes or self.processes, self.tmux if tmux is None else tmux,
                                      vendors=vendors, local_tabs=local_tabs, tab_snapshot=self.tab_snapshot,
                                      diagnosis=diagnosis, exclude_agy=exclude_agy)
                elif processes is None and tmux is None:
                    live = self.probe(row, key)
                else:
                    live = self.probe(row, key, processes, tmux)
            except (OSError, ValueError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
                live = None
            # If the process closes, retain its last verified record for this binding.
            last = previous[2] if previous and previous[0] == binding else None
            kept = last if last and last[1].is_file() else None
            chat = row.get("agent_session")
            by_cwd = (None if isinstance(chat, str) and fleet_import.SESSION_ID.fullmatch(chat)
                      else (cursor_cwd_record(row) or opencode_cwd_record(row)))
            # A current Codex process takes precedence over the last process in this window.
            record = live
            swapped = diagnosis.get("live_vendor") and diagnosis["live_vendor"] != transcript_vendor(row)
            if not live and not swapped and "home" not in diagnosis and not diagnosis.get("ambiguous"):
                unique = bool(row.get("session_history")) and transcript_vendor(row) in session_history.VENDORS
                pinned = pinned_record(row, diagnosis, unique=unique, exclude_agy=exclude_agy)
                if not diagnosis.get("ambiguous"):
                    record = (pinned or kept) if transcript_vendor(row) == "codex" else (kept or pinned or by_cwd)
                    if kept and record == kept and previous[3].get("home"):
                        diagnosis["home"] = previous[3]["home"]
            self.cache[key] = (binding, time.monotonic(), record, dict(diagnosis))
            return record

    def entries(self):
        table = self.paths.get("fleet_table") or Path(self.paths["root"]) / "fleet-table.json"
        try:
            with open(table, encoding="utf-8-sig") as handle:
                loaded = json.load(handle)
        except (OSError, ValueError):
            return None, "成员清单不可读"
        return fleet_features.visible_rows(loaded) if isinstance(loaded, dict) else {}, None

    def page(self, query):
        key, after, before, limit = parse_query(query)
        if self.paths.get("demo"):
            return empty("演示模式没有本地会话记录", after)
        loaded, problem = self.entries()
        if problem:
            return empty(problem, after)
        return self._read_member(loaded, key, after, before, limit)

    def _read_member(self, entries, key, after, before, limit, *shared):
        try:
            return self.one(entries, key, after, before, limit, *shared)
        except ValueError:
            raise  # 游标错误在单查时返回 400，批量时只提示该成员。
        except (OSError, sqlite3.Error, subprocess.SubprocessError, MemberError, fleet_import.ImportErrorDetail):
            pass
        except Exception as error:
            self._report_read_error(error)
        return empty(UNREADABLE, after)

    def _report_read_error(self, error):
        # 只取抛错位置，不格式化异常、源码或局部变量。
        trace = error.__traceback__
        while trace.tb_next is not None:
            trace = trace.tb_next
        code = trace.tb_frame.f_code
        filename = os.path.basename(code.co_filename.replace("\\", "/"))
        site = f"{type(error).__name__} {filename}:{trace.tb_lineno} {code.co_name}"
        with self.lock:
            now = time.monotonic()
            if self._read_error_until.get(site, 0) > now:
                return
            self._read_error_until = {key: until for key, until in self._read_error_until.items() if until > now}
            if len(self._read_error_until) >= READ_DIAGNOSTIC_LIMIT:
                return
            self._read_error_until[site] = now + READ_DIAGNOSTIC_SECONDS
        try:
            if sys.stderr is not None:
                print(f"成员会话读取异常 {site}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # 日志不可写也不能中断同批其他成员。

    def batch_query(self, query):
        items = parse_batch(query)
        return {"members": self.batch(items)}

    def batch(self, items):
        if self.paths.get("demo"):
            return {member: empty("演示模式没有本地会话记录", after) for member, after, _limit in items}
        loaded, problem = self.entries()
        if problem:
            return {member: empty(problem, after) for member, after, _limit in items}
        processes, tmux = (None, None)
        vendors, local_tabs = None, None
        found = {}
        # Share the interpreter before the process scan, or that scan keeps the board waiting.
        board_pace(True)
        try:
            # Archive reads resolve their own pinned files without any live process scan.
            live_keys = [key for key, after, _ in items if isinstance(loaded.get(key), dict)
                         and not desktops.for_backend(loaded[key].get("backend"))
                         and not (after and loaded[key].get("session_history"))]
            terminal_queries = bool(live_keys)
            if terminal_queries and self.probe is active_record:
                processes, tmux = self.processes, self.tmux
                needs_tabs = any(loaded[key].get("iterm") and loaded[key].get("backend") != "tmux" for key in live_keys)
                vendors, local_tabs = processes.agents(need_tabs=needs_tabs)
            statuses = claude_status_map() if terminal_queries else None
            import fleet_recall
            with fleet_recall.batch_pin(self.paths.get("root")):
                for member, after, limit in items:
                    try:
                        found[member] = self._read_member(
                            loaded, member, after, None, limit, processes, tmux, statuses, vendors, local_tabs)
                    except ValueError as error:
                        found[member] = empty(str(error), after)
        finally:
            board_pace(False)
        return found

    def one(self, entries, key, after, before, limit, processes=None, tmux=None, statuses=None,
            vendors=None, local_tabs=None):
        row = entries.get(key) if isinstance(entries, dict) else None
        if not isinstance(row, dict) or "import_token" in row:
            return empty("成员未登记", after)
        from tmux import session_binding
        migrated = session_binding.follows(key, row)
        timeline = member_timeline(entries, key, row)
        route = timeline.route(after, before) if timeline else None
        vendor = transcript_vendor(row)
        other_sessions, _ = _other_member_sessions(entries, key, self.paths["root"])
        # Only the current page may advance the binding, and only to the verified live Claude record.
        diagnosis = {}
        record = (self.record(key, {**row, "vendor": vendor}, processes, tmux, vendors, local_tabs, diagnosis,
                              exclude_agy=other_sessions)
                  if migrated and not before and (not timeline or route[0] == timeline.current) else None)
        if record and record[0] == 'claude' and not diagnosis.get('ambiguous'):
            path = Path(self.paths.get("fleet_table") or Path(self.paths["root"]) / "fleet-table.json")
            try:
                ttys = active_tmux_ttys(tmux or self.tmux, key)
                active = [p for p in (processes or self.processes).list() if p.active]
                sid = session_binding.live_id(fleet_import, next(iter(ttys)), active) if len(ttys) == 1 else None
                if sid and sid == record[1].stem and sid != row.get("agent_session"):
                    row = session_binding.refresh(path, key, row, fleet_import, observed=sid)
                    timeline = member_timeline(entries, key, row)
                    route = timeline.route(after, before) if timeline else None
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                return empty(str(error), after)

        def current(after, before, visible_at=None):
            return self.current_page(key, row, vendor, after, before, limit, processes, tmux, statuses,
                                     vendors, local_tabs, migrated, visible_at, bool(timeline), entries=entries)

        if timeline:
            return timeline.page(route, current, after, before, limit)
        return current(after, before)

    def current_page(self, key, row, vendor, after, before, limit, processes, tmux, statuses,
                     vendors, local_tabs, migrated, visible_at, scoped, *, entries=None):
        desktop = desktops.for_backend(row.get("backend"))
        if desktop:
            try:
                position = after if after is True else agy_reader.split_after(after)[0]
                options = {"visible_at": visible_at} if visible_at else {}
                page = desktop.read(self.paths["root"], row.get("agent_session"), position, before, limit, **options)
                page["settings"] = settings_payload(page["vendor"], cli=False)
                if not page["messages"] and not after and not before:
                    page.setdefault("reason", "会话尚无可显示的消息")
                return page
            except desktop.READ_ERRORS:
                return empty(UNREADABLE, after)
        if vendor and (not isinstance(vendor, str) or vendor not in VENDORS):
            return empty("暂不支持这种会话记录格式", after, settings_payload())
        other_sessions, _ = _other_member_sessions(entries, key, self.paths["root"])
        diagnosis = {}
        record = self.record(key, {**row, "vendor": vendor}, processes, tmux, vendors, local_tabs, diagnosis,
                             exclude_agy=other_sessions)
        # A live substitute of another vendor stays in front. When the same vendor in front is on another
        # conversation, a live read shows neither that conversation nor the registered seat. Only an older
        # page of the registered segment may still read the seat it uniquely owns. For any other member the
        # same holds while the live Claude conversation differs from the seat and has no record yet.
        seat = row.get("agent_session")
        live = diagnosis.get("live_session", seat)
        unrecorded = record and record[0] == "claude" and live != seat and record[1].stem != live
        if record and record[0] == vendor and (migrated or scoped and row.get("session_history") or unrecorded):
            if vendor == "opencode":
                actual = record[2] if len(record) > 2 else row.get("agent_session")
            else:
                root = diagnosis.get("home")
                actual = fleet_import.file_session(record[0], [str(record[1])],
                                                   codex_root=root / "sessions" if root else None)
            if actual != seat or live != seat:
                record = pinned_record(row, diagnosis, unique=True, exclude_agy=other_sessions) if before else None
                if not record:
                    diagnosis["reason"] = "登记窗口里正在运行的会话与名册登记不符"
        agent = record[0] if record else diagnosis.get("live_vendor") or vendor
        handoff = supports_handoff(row, agent)
        if not record:
            page = empty(diagnosis.get("reason", "没有找到成员的会话记录"), after,
                         settings_payload(agent, handoff=handoff, codex_home=diagnosis.get("home")))
            page["pending"] = self.pending_lines(key, row)
            if after and diagnosis.get("ambiguous"):
                page.update(after=None, switched=True)
            return page
        vendor, path, *extra = record
        if vendor not in ("agy", "opencode", "gemini", "kimi", "zcode", "dsh") and after and after is not True:
            after, _ = agy_reader.split_after(after)
        session = extra[0] if extra else (row.get("agent_session") or row.get("session"))
        try:
            if vendor in ("claude", "codex", "cursor-agent"):
                with self.lock:
                    if key not in self.logs:
                        self.logs[key] = LiveLog()
                    log = self.logs[key]
                status = None
                if vendor == "claude":
                    status = statuses.get(path.stem) if statuses is not None else claude_status(path.stem)
                page, filled, values = log.read(vendor, path, after, before, limit, status,
                                                    visible_at=visible_at, member_cursors=scoped)
            else:
                page = read_page(vendor, path, after=after, before=before, limit=limit, session=session, visible_at=visible_at)
                filled, values = self.record_metadata(vendor, path, session)
        except (OSError, sqlite3.Error):
            page = empty(UNREADABLE, after, settings_payload(vendor, handoff=handoff, codex_home=diagnosis.get("home")))
            page["pending"] = self.pending_lines(key, row)
            return page
        if not page["messages"] and after is None and before is None:
            page["reason"] = "会话尚无可显示的消息"
        if filled:
            page["context"] = filled
            if row.get("backend") == "tmux" and row.get("resume_argv") and vendor in ("codex", "claude"):
                from fleet_move import save_snapshot
                try:
                    sid = fleet_import.file_session(vendor, [str(record[1])])
                    save_snapshot(self.paths["root"], key, vendor, sid, record[1], filled)
                except (OSError, ValueError):
                    pass  # A snapshot write must not interrupt reading the conversation.
        page["settings"] = settings_payload(vendor, handoff=handoff, values=values, codex_home=diagnosis.get("home"))
        if vendor in ("claude", "codex", "agy"):
            self.settle_taken(key, row, path, vendor, statuses, entries=entries)
            if after is None and not page.get("has_more") and not row.get("session_history"):
                try:
                    import fleet_recall
                    page["messages"] = fleet_recall.place_delivered_messages(
                        self.paths["root"], self._queue_target(key, row), page.get("messages") or [],
                        fleet_recall.file_born_ns(path), recipient=key, backend=row.get("backend"), roster=entries)
                except Exception:
                    pass
        elif vendor == "opencode" and session:
            if row.get("profile") == "google-ultra":
                from usage.api_seats import monthly_stop
                try:
                    monthly_stop(Path.home(), Path(self.paths["root"]) / "api-ledger", record=True)
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                    pass
            self.settle_opencode_taken(key, row, path, session)
        elif vendor in ("cursor-agent", "gemini", "kimi", "zcode", "dsh"):
            self.settle_other_taken(key, row, path, vendor, session, statuses)
        page["pending"] = self.pending_lines(key, row)
        return page

    def pending_lines(self, key, row):
        try:
            import fleet_recall
            if row.get("backend") == "iterm":
                target = row.get("iterm") or ""
            elif row.get("backend") == "tmux":
                target = row.get("session") or key
            else:
                return []
            return fleet_recall.pending_for(self.paths["root"], target, recipient=key, backend=row.get("backend"))
        except Exception:
            return []

    def _queue_target(self, key, row):
        if row.get("backend") == "iterm":
            return row.get("iterm") or ""
        if row.get("backend") == "tmux":
            return row.get("session") or key
        return ""

    @staticmethod
    def _row_history_ids(row, vendor=None):
        history = row.get("session_history") if isinstance(row, dict) else None
        if not isinstance(history, list):
            return []
        ids = []
        for item in history:
            if isinstance(item, str) and item.strip():
                ids.append(item.strip())
            elif isinstance(item, dict):
                item_vendor = item.get("vendor")
                if vendor and isinstance(item_vendor, str) and item_vendor and item_vendor != vendor:
                    continue
                for field in ("agent_session", "session", "id"):
                    val = item.get(field)
                    if isinstance(val, str) and val.strip():
                        ids.append(val.strip())
                        break
        return ids

    def earlier_logs(self, key, row, vendor, current, born_ns, oldest_ns, entries=None, *, receipts=None):
        """Session files from before this one, when a queued line is older than the current session."""
        import fleet_recall
        current = Path(current)
        if entries is None:
            loaded, _ = self.entries()
            entries = loaded if isinstance(loaded, dict) else {}
        cwd = row.get("cwd") if isinstance(row.get("cwd"), str) else None
        other_sessions, shared_unbound_agy = _other_member_sessions(entries, key, self.paths["root"], cwd=cwd)
        row_history = tuple(self._row_history_ids(row, vendor))
        bound_paths = []
        for item in receipts or ():
            saved = item.get("sessionBinding") if isinstance(item, dict) else None
            if (isinstance(saved, dict) and saved.get("member") == key
                    and isinstance(saved.get("path"), str) and saved["path"]):
                bound_paths.append(saved["path"])
        bound_token = tuple(sorted(set(bound_paths)))
        token = (str(current), int(oldest_ns), tuple(sorted(other_sessions)), shared_unbound_agy,
                 row_history, bound_token)
        now = time.monotonic()
        cached = self._earlier.get(key)
        if cached and cached[0] == token and now - cached[1] < 30:
            return list(cached[2])
        found, seen = [], set()
        try:
            current_resolved = current.resolve()
        except OSError:
            current_resolved = current

        def add(path):
            try:
                resolved = Path(path).resolve()
            except OSError:
                return
            if resolved in seen or resolved == current_resolved or not resolved.is_file():
                return
            if resolved.stem in other_sessions:
                return
            seen.add(resolved)
            found.append(resolved)

        for sid in (*fleet_recall.history_ids(self.paths["root"], key), *row_history):
            if sid == row.get("agent_session") or sid in other_sessions:
                continue
            try:
                for path in catalog_files(vendor, sid):
                    add(path)
            except (OSError, RuntimeError, ValueError, KeyError):
                continue
        for bound_path in bound_token:
            add(bound_path)
        if not row.get("session_history"):
            try:
                if vendor == "claude":
                    extra = fleet_recall.earlier_claude_files(current, born_ns, oldest_ns)
                elif vendor == "codex":
                    extra = fleet_recall.earlier_codex_files(catalog.roots()["codex"], current, cwd, born_ns, oldest_ns)
                elif vendor == "agy":
                    if shared_unbound_agy:
                        extra = []
                    else:
                        root = catalog.sources.agy_root()
                        extra = fleet_recall.earlier_agy_files(
                            root / "conversations", root / "conversation_summaries.db", current, cwd, born_ns, oldest_ns,
                            exclude_ids=other_sessions)
                else:
                    extra = []
            except (OSError, RuntimeError, ValueError, KeyError):
                extra = []
            for path in extra:
                add(path)
        self._earlier[key] = (token, now, found)
        return list(found)

    def _queue_idle(self, vendor, path, row, statuses):
        path = Path(path)
        if vendor == "claude":
            session = path.stem
            if isinstance(statuses, dict):
                status = statuses.get(session)
            else:
                status = claude_status(session)
            if status == "idle":
                return True
            return False if isinstance(status, str) else None
        if vendor == "codex":
            try:
                from sessions.member_activity import codex_tail
                with self.lock:
                    known = self._codex_tails.get(path)
                tail = codex_tail(path, known)
                with self.lock:
                    if len(self._codex_tails) >= 128:
                        self._codex_tails.clear()
                    self._codex_tails[path] = tail
                event = tail[2]
            except (OSError, ValueError):
                return None
            if not event:
                return None
            return event[1] == "idle"
        if vendor == "agy":
            session = path.stem
            try:
                import sqlite3
                from sessions.agy_reader import activity_for
                found = activity_for(session, path)
            except (OSError, ValueError, sqlite3.Error):
                return None
            if not isinstance(found, dict):
                return None
            status = found.get("status")
            if status == "idle":
                return True
            return False if isinstance(status, str) else None
        if vendor in ("gemini", "kimi", "zcode", "dsh"):
            sid = row.get("agent_session") if isinstance(row.get("agent_session"), str) else path.stem
            try:
                if vendor == "gemini":
                    from sessions.gemini_reader import activity_for
                elif vendor == "kimi":
                    from sessions.kimi_reader import activity_for
                elif vendor == "zcode":
                    from sessions.zcode_reader import activity_for
                else:
                    from sessions.dsh_reader import activity_for
                found = activity_for(sid, path)
            except Exception:
                return None
            if not isinstance(found, dict):
                return None
            status = found.get("status")
            if status == "idle":
                return True
            return False if isinstance(status, str) else None
        return None

    def settle_confirmations(self, ids):
        import fleet_recall
        import send_feed
        home = self.paths["root"]
        table = send_feed.roster(home, self.paths.get("fleet_table"))
        for ident in ids:
            fleet_recall.confirm(ident, home=home, table=table, processes=self.processes, tmux=self.tmux)

    def settle_taken(self, key, row, path, vendor, statuses=None, entries=None):
        # A queued send stays queued until a session log shows it was taken,
        # or the member is idle and the screen no longer shows it (or its session was superseded).
        # Failure here must not hide the conversation page.
        try:
            import fleet_recall
            target = self._queue_target(key, row)
            if not target:
                return
            home = self.paths["root"]
            backend = row.get("backend")
            waiting = fleet_recall.queued_rows(home, target, recipient=key, backend=backend, roster=entries)
            parked = fleet_recall.recalled_rows(home, target, recipient=key, backend=backend, roster=entries)
            if not waiting and not parked:
                return
            born = fleet_recall.file_born_ns(path)
            all_pending = (*waiting, *parked)
            oldest = min(int(item.get("at") or 0) for item in all_pending)
            try:
                cur_stat = Path(path).stat()
                cur_ident = (str(Path(path).resolve()), cur_stat.st_dev, cur_stat.st_ino)
            except OSError:
                cur_ident = None
            has_other_binding = any(
                isinstance(item.get("sessionBinding"), dict)
                and isinstance(item["sessionBinding"].get("path"), str)
                and cur_ident is not None
                and (
                    item["sessionBinding"].get("path"),
                    item["sessionBinding"].get("dev"),
                    item["sessionBinding"].get("ino"),
                ) != cur_ident
                for item in all_pending
            )
            earlier = []
            if (born and oldest < born) or has_other_binding:
                try:
                    earlier = self.earlier_logs(
                        key, row, vendor, path, born or 0, oldest, entries=entries, receipts=all_pending
                    )
                except Exception:
                    earlier = []
            def screen():
                if callable(self.screen_lines):
                    return _read_screen(self.screen_lines, backend, target, row.get("iterm"))[0]
                return None

            if vendor in ("codex", "claude"):
                from sessions.terminal_receipts import settle_member
                terminal = dict(backend=backend, target=target, cli=vendor,
                                socket=os.environ.get("FLEET_TMUX_SOCKET", "") if backend == "tmux" else "")
                settle_member(home, terminal, key, [*earlier, path], screen,
                              history_sids=self._row_history_ids(row, vendor))
            else:
                fleet_recall.deliver_paths(home, target, vendor, [*earlier, path], screen=screen,
                                           recipient=key, backend=backend, roster=entries)
            remaining = fleet_recall.queued_rows(home, target, recipient=key, backend=backend, roster=entries)
            if not remaining:
                return
            superseded_ids = set()
            has_history = bool(row.get("session_history"))
            for item in remaining:
                if item.get("local") or item.get("codexMark") or item.get("cli") != vendor:
                    continue
                at = int(item.get("at") or 0)
                saved = item.get("sessionBinding")
                bound_other = (
                    isinstance(saved, dict)
                    and isinstance(saved.get("path"), str)
                    and cur_ident is not None
                    and (saved.get("path"), saved.get("dev"), saved.get("ino")) != cur_ident
                )
                if (bound_other and (not born or at < born)) or (has_history and born and 0 < at < born - 2_000_000_000):
                    superseded_ids.add(item["id"])
            idle = self._queue_idle(vendor, path, row, statuses)
            lines = None
            screen_at = None
            if idle is True or superseded_ids:
                hook = self.screen_lines
                if callable(hook):
                    try:
                        lines, screen_at = _read_screen(hook, backend, target, row.get("iterm"))
                    except Exception:
                        lines, screen_at = None, None
            if idle is True and vendor == "agy" and lines:
                from sessions.member_activity import agy_screen_status
                if agy_screen_status(lines) in ("busy", "waiting"):
                    idle = False
            if idle is True:
                fleet_recall.mark_untracked(
                    home, target, shown=fleet_recall.visible_queued_texts(vendor, lines), cli=vendor,
                    recipient=key, backend=backend, roster=entries, screen_at=screen_at)
            elif superseded_ids:
                fleet_recall.mark_untracked(
                    home, target, shown=fleet_recall.visible_queued_texts(vendor, lines), cli=vendor,
                    recipient=key, backend=backend, roster=entries, screen_at=screen_at,
                    only_ids=superseded_ids)
        except Exception:
            return

    def pending_questions(self, pane_ttys=None, processes=None):
        entries, _ = self.entries()
        if self.paths.get("demo") or not any(isinstance(r, dict) and r.get("backend") in ("tmux", "iterm")
                                             for r in (entries or {}).values()):
            return []
        processes = self.processes if processes is None else processes
        needs_tabs = any(isinstance(row, dict) and row.get("backend") == "iterm" for row in entries.values())
        vendors, tabs = processes.agents(need_tabs=needs_tabs) if self.probe is active_record else (None, None)
        statuses = claude_status_rows(input_wait_only=True)
        found = []
        from sessions.terminal_questions import QUESTION_VENDORS
        for key, row in entries.items():
            if (not isinstance(row, dict) or key.startswith("_") or "import_token" in row
                    or row.get("backend") not in ("tmux", "iterm")):
                continue
            vendor = transcript_vendor(row)
            if vendor and vendor not in QUESTION_VENDORS:
                continue
            other_sessions, _ = _other_member_sessions(entries, key, self.paths["root"])
            record = self.record(key, {**row, "vendor": vendor}, processes if self.probe is active_record else None,
                                 pane_ttys, vendors=vendors, local_tabs=tabs, ttl=PROBE_SECONDS * 3,
                                 exclude_agy=other_sessions)
            if not record or record[0] not in QUESTION_VENDORS:
                continue
            try:
                rec_vendor, rec_path, *rec_extra = record
                session = rec_extra[0] if rec_extra else (row.get("agent_session") or row.get("session"))
                visible, replies = self.questions.read(key, row.get("name") or key, rec_vendor, rec_path, session=session)
                if rec_vendor == "claude":
                    target = row
                    short = row.get("iterm")
                    if short and not full_iterm_id(short):
                        shot = self.tab_snapshot
                        layout = shot[0] if (isinstance(shot, (list, tuple)) and len(shot) == 2
                                             and isinstance(shot[1], bool)) else ()
                        if not isinstance(layout, (list, tuple)):
                            layout = ()
                        matches = {sid for sid, _ in [*(tabs or ()), *layout] if fleet_import.same_iterm(short, sid)}
                        if len(matches) == 1:
                            target = dict(row, iterm=matches.pop())
                    waiting = self.waiting_question(key, target, record, statuses, visible, replies.values())
                    if not visible:
                        visible = waiting
                found.extend(visible)
            except OSError:
                continue
        return found

    def waiting_question(self, key, row, record, statuses, recorded=(), replies=()):
        state = statuses.get(record[1].stem)
        from sessions.question_panel import claude_panel, with_panel
        window = self.questions.logs[key].window
        binding = (record, window.stream if window else None, row.get("iterm"), row.get("session"))
        stamp = (binding, state)
        known = self.waiting_panels.get(key)
        if known and known[0][0] == binding:
            rows = known[1]
            if any(q["question"] == asked["question"] for q in rows for asked, _ in replies):
                rows = []
                self.waiting_panels[key] = known[0], rows
            if known[0] == stamp:
                return rows
            if rows and not rows[0].get("terminal_only") and not recorded and (not state or state[1] != "waiting"):
                # A busy/idle transition isn't a delivery receipt.
                return rows
        if recorded or not isinstance(state, tuple) or state[1] != "waiting":
            self.waiting_panels.pop(key, None)
            return []

        async def read(panel):
            return claude_panel(await panel.screen())

        try:
            visible = (self.iterm_question(row.get("iterm")) if row.get("backend") == "iterm"
                       else with_panel(row, key, read))
        except (ValueError, OSError, subprocess.SubprocessError, fleet_import.ImportErrorDetail):
            visible = None
        rows = waiting_question(key, row.get("name") or key, self.questions.logs[key].identity, state[0], visible)
        self.waiting_panels[key] = stamp, rows
        return rows

    def settle_opencode_taken(self, key, row, path, session):
        try:
            import fleet_recall
            from sessions import opencode_reader
            target = self._queue_target(key, row)
            if not target:
                return
            home = self.paths["root"]
            if not fleet_recall.queued_rows(home, target) and not fleet_recall.recalled_rows(home, target):
                return
            events = []
            seen = set()
            for sid in (*fleet_recall.history_ids(home, key), *self._row_history_ids(row, "opencode"), session):
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                events.extend(opencode_reader.user_inputs_taken(path, sid))
            if events:
                fleet_recall.deliver_taken(home, events, target=target)
        except Exception:
            return


    def settle_other_taken(self, key, row, path, vendor, session=None, statuses=None):
        try:
            import fleet_recall
            from sessions.transcript import user_inputs_taken
            target = self._queue_target(key, row)
            if not target:
                return
            home = self.paths["root"]
            if not fleet_recall.queued_rows(home, target) and not fleet_recall.recalled_rows(home, target):
                return
            events = []
            multi_session_db = vendor in ("zcode", "opencode")
            seen_sources = set()
            for sid in (*fleet_recall.history_ids(home, key), *self._row_history_ids(row, vendor)):
                if not sid or sid == session:
                    continue
                try:
                    for hist_path in catalog_files(vendor, sid):
                        resolved = Path(hist_path).resolve()
                        source_key = (resolved, sid) if multi_session_db else (resolved, None)
                        if source_key not in seen_sources and resolved.is_file():
                            seen_sources.add(source_key)
                            events.extend(user_inputs_taken(vendor, resolved, sid))
                except Exception:
                    continue
            current_resolved = Path(path).resolve()
            current_key = (current_resolved, session) if multi_session_db else (current_resolved, None)
            if current_key not in seen_sources:
                events.extend(user_inputs_taken(vendor, current_resolved, session))
            if events:
                fleet_recall.deliver_taken(home, events, target=target)
            if not fleet_recall.queued_rows(home, target):
                return
            idle = self._queue_idle(vendor, path, row, statuses)
            if idle is True:
                lines = None
                hook = self.screen_lines
                if callable(hook):
                    try:
                        lines, _ = _read_screen(hook, row.get("backend"), target, row.get("iterm"))
                    except Exception:
                        lines = None
                fleet_recall.mark_untracked(
                    home, target, shown=fleet_recall.visible_queued_texts(vendor, lines), cli=vendor,
                    recipient=key, backend=row.get("backend"))
        except Exception:
            return

    def record_metadata(self, vendor, path, session=None):
        """Reuse the metadata while the member's record is unchanged."""
        try:
            stamp = record_stamp(path)
            key = (vendor, path, session) if vendor == "opencode" else (vendor, path)
            with self.lock:
                known = self.metadata.get(key)
            if known and known[0] == stamp:
                return known[1]
            current = context(vendor, path, session=session), session_settings(vendor, path, session=session)
            with self.lock:
                self.metadata[key] = (stamp, current)
            return current
        except OSError:
            return None, None
