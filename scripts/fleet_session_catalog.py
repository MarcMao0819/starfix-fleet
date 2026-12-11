"""Read local agent history without changing or replaying it."""

import calendar
import json
import os
import re
import sqlite3
import threading
import time
from functools import lru_cache
from contextlib import closing
from pathlib import Path

import fleet_features
import fleet_session_sources as sources

SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
UUID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
RECENT_SECONDS = 120
LSTART = "%a %b %d %H:%M:%S %Y"
SQL_ERRORS = (OSError, sqlite3.Error, ValueError, RuntimeError)


def roots():
    home = Path.home()
    return {
        "claude": Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects",
        "codex": Path(os.environ.get("CODEX_HOME") or home / ".codex") / "sessions",
    }


def message_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(part["text"] for part in value if isinstance(part, dict)
                        and part.get("type") in ("text", "input_text")
                        and isinstance(part.get("text"), str))
    return ""


def title_line(value):
    line = " ".join(message_text(value).split())
    if "<user_query>" in line and "</user_query>" in line:
        line = line.rsplit("<user_query>", 1)[-1].split("</user_query>", 1)[0].strip()
    if line.startswith(("<environment_context>", "<user_instructions>", "<local-command-",
                        "<command-name>", "<system-reminder>")):
        return ""
    return line[:60]


def origin(value):
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    value = value.strip().casefold().replace("-", "_")
    if value in ("codex_exec", "sdk_cli", "exec", "print", "sdk") or value.startswith("sdk_"):
        return "headless"
    if any(label in value for label in ("desktop", "vscode", "jetbrains", "editor", "app_server", "claude_app")):
        return "desktop"
    if value in ("cli", "codex_tui", "claude_code", "terminal"):
        return "cli"
    return "unknown"


def read_record(path, vendor, modified):
    if vendor == "codex" and not fleet_features.allows_backend("codex-desktop") and not fleet_features.allows_rollout(path):
        return None
    meta = {}
    model = None
    title = ""
    turns = 0
    fallback_title = ""
    fallback_turns = 0
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            kind = row.get("type")
            if vendor == "codex":
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    continue
                if kind == "session_meta" and not meta:
                    meta = payload
                if kind == "turn_context" and isinstance(payload.get("model"), str):
                    model = payload["model"]
                if kind == "event_msg" and payload.get("type") == "user_message":
                    message = title_line(payload.get("message"))
                elif kind == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
                    message = title_line(payload.get("content"))
                    if message and not turns:
                        fallback_title = fallback_title or message
                        fallback_turns += 1
                    continue
                else:
                    continue
            else:
                if row.get("isSidechain"):
                    continue
                for key in ("sessionId", "cwd", "entrypoint"):
                    if not meta.get(key) and isinstance(row.get(key), str):
                        meta[key] = row[key]
                if kind != "user" or row.get("isMeta"):
                    continue
                body = row.get("message")
                message = title_line(body.get("content")) if isinstance(body, dict) else ""
            if message:
                turns += 1
                if not title:
                    title = message
    if not turns:
        title, turns = fallback_title, fallback_turns
    session = meta.get("id" if vendor == "codex" else "sessionId")
    if not session:
        match = re.fullmatch(rf"rollout-.*-({UUID})" if vendor == "codex" else rf"({UUID})", path.stem)
        session = match[1] if match else None
    entry = meta.get("originator") if vendor == "codex" else meta.get("entrypoint")
    entry_type = origin(entry)
    if vendor == "codex" and entry_type == "unknown":
        entry_type = origin(meta.get("source"))
    return session_row({
        "vendor": vendor, "session": session, "cwd": meta.get("cwd"),
        **({"model": model or meta.get("model"), "model_provider": meta.get("model_provider")} if vendor == "codex" else {}),
        "entry": entry if isinstance(entry, str) else None, "entry_type": entry_type,
        "modified": modified, "title": title, "turns": turns, "record_path": path,
    })


def session_row(row):
    sid, vendor, cwd = row["session"], row["vendor"], row["cwd"]
    if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        return None
    cwd = str(cwd) if isinstance(cwd, Path) else cwd
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or any(ord(ch) < 32 for ch in cwd):
        cwd = None
    return {**row, "source": "session", "cwd": cwd, "record_path": str(row["record_path"]),
            "title": row["title"] or "尚无对话", "name": (Path(cwd).name or cwd) if cwd else vendor,
            "launch": [vendor], "args": [], "env_known": True}


def read_at(vendor, path, base=None, sid=None):
    path = Path(path).resolve()
    if vendor == "cursor-agent":
        raw = sources.cursor_rows([path], None, {sid}, title_line)
        return next((session_row(row) for row in raw), None)
    if vendor in ("agy", "opencode"):
        if vendor == "agy" and path.parent == sources.agy_root().resolve() and path.suffix == ".db":
            read = sources.agy_rows
        elif vendor == "opencode" and path == sources.opencode_database().resolve():
            read = sources.opencode_rows
        else:
            return None
        with closing(read(path, None, {sid}, title_line)) as raw:
            return next((session_row(row) for row in raw), None)
    root = (base if base is not None else roots()[vendor]).resolve()
    relative = path.relative_to(root)
    if path.suffix != ".jsonl" or (vendor == "claude" and len(relative.parts) != 2) or not path.is_file():
        return None
    return read_record(path, vendor, path.stat().st_mtime)


def records(days=7, include_all=False, directories=None, now=None, identifiers=None, warn=lambda _: None, desktop_cursor_ids=(), cursor_terminal_ids=()):
    cutoff = (time.time() if now is None else now) - days * 86400 if days is not None else None  # 非端口
    result = []
    seen = set()
    for vendor, root in (roots() if directories is None else directories).items():
        for path in root.glob("*/*.jsonl" if vendor == "claude" else "**/*.jsonl"):
            try:
                if identifiers is not None and not any(path.stem.endswith(sid) for sid in identifiers):
                    continue
                if cutoff is not None and path.stat().st_mtime < cutoff:
                    continue
                row = read_at(vendor, path, root)
            except (OSError, ValueError, RuntimeError):
                continue
            if row is None or (not include_all and row["entry_type"] == "headless"):
                continue
            result.append(row)
    if directories is None:
        extras = [("opencode", sources.opencode_rows, sources.opencode_database())] + [
            ("agy", sources.agy_rows, path) for path in sources.agy_root().glob("*.db")]
        paths = (p for p in sources.cursor_root().glob("*/agent-transcripts/*/*.jsonl") if p.stem not in desktop_cursor_ids)
        # Cursor CLI and desktop share a transcript directory. Without the desktop
        # index, only read files selected by a known terminal session ID.
        if not fleet_features.allows_backend("cursor-desktop"):
            permitted = set(identifiers or ()) | set(cursor_terminal_ids)
            paths = (path for path in paths if path.stem in permitted)
        rows = sources.cursor_rows(paths,
                                   cutoff, identifiers, title_line)
        result.extend(session_row(row) for row in rows)
        if (sources.cursor_root().parent / "chats").is_dir():
            warn("Cursor 命令行的私有记录仅在有对应流水时可导入。")
        for vendor, read, path in extras:
            if not path.is_file():
                continue
            try:
                result.extend(session_row(row) for row in read(path, cutoff, identifiers, title_line))
            except SQL_ERRORS:
                warn(f"{vendor} 的这份会话库暂不支持按会话导入。")
    result = [row for row in result if row is not None and (include_all or row["entry_type"] != "headless")]
    # In case a provider has more than one history file for the same ID, use the latest.
    for row in sorted(result, key=lambda item: (-item["modified"], item["vendor"], item["session"])):
        key = row["vendor"], row["session"].casefold()
        if key not in seen:
            seen.add(key)
            yield row


_claude_session_lock = threading.Lock()
_claude_session_cache = {}


@lru_cache(maxsize=512)
def _utc_lstart(value):
    return calendar.timegm(time.strptime(value, LSTART))


@lru_cache(maxsize=512)
def _local_lstart(value):
    return time.mktime(time.strptime(value, LSTART))


def read_claude_session_json(path, stat=None):
    """Read and cache a Claude session JSON file by (st_dev, st_ino, st_size, st_mtime_ns)."""
    path = Path(path)
    stat = path.stat() if stat is None else stat
    sig = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    key = str(path)
    with _claude_session_lock:
        cached = _claude_session_cache.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid claude session record")
    with _claude_session_lock:
        if len(_claude_session_cache) >= 256:
            _claude_session_cache.pop(next(iter(_claude_session_cache)))
        _claude_session_cache[key] = (sig, data)
    return data


def claude_current(by_pid, *, record_path=None):
    """The conversation each live Claude Code process is on now, as {pid: (session, name)}.

    /clear starts a new conversation in the same process, so the command line can name one it has left.
    Claude Code keeps its own record per process. Trust one only when pid and start time both match.
    """
    found = {}
    if not by_pid:
        return found
    directory = roots()["claude"].parent / "sessions"
    if len(by_pid) == 1:
        only_pid = next(iter(by_pid))
        candidates = [(directory / f"{only_pid}.json", None)]
    else:
        try:
            with os.scandir(directory) as entries:
                candidates = [
                    (Path(entry.path), entry)
                    for entry in entries
                    if entry.name.endswith(".json")
                    and (stem := entry.name[:-5]).isdigit()
                    and int(stem) in by_pid
                ]
        except OSError:
            return found
    for path, entry in candidates:
        if record_path is not None:
            path = record_path(path)
            if path is None:
                continue
        try:
            stat = entry.stat() if entry is not None else None
            data = read_claude_session_json(path, stat)
            proc, sid, name = by_pid[data["pid"]], data["sessionId"], data.get("name")
            if path.stem != str(proc.pid):
                continue
            recorded = _utc_lstart(data["procStart"])  # written in UTC
            if abs(recorded - _local_lstart(proc.started)) > 2 or not SESSION_ID.fullmatch(sid):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue
        found[proc.pid] = sid, name.strip() if isinstance(name, str) and name.strip() else None
    return found


def claude_activity(by_pid):
    """Status each live Claude Code process last recorded, keyed by session id.

    Same trust rule as claude_current: the pid must still be alive and the recorded
    start time must match. Does not change what claude_current returns.
    """
    found = {}
    if not by_pid:
        return found
    directory = roots()["claude"].parent / "sessions"
    try:
        with os.scandir(directory) as entries:
            candidates = [
                (Path(entry.path), entry)
                for entry in entries
                if entry.name.endswith(".json")
                and (not (stem := entry.name[:-5]).isdigit() or int(stem) in by_pid)
            ]
    except OSError:
        return found
    for path, entry in candidates:
        try:
            data = read_claude_session_json(path, entry.stat())
            proc, sid = by_pid[data["pid"]], data["sessionId"]
            recorded = _utc_lstart(data["procStart"])  # written in UTC
            if abs(recorded - _local_lstart(proc.started)) > 2 or not SESSION_ID.fullmatch(sid):
                continue
            status = data.get("status")
            status = status.strip() if isinstance(status, str) and status.strip() else "idle"
            updated = data.get("statusUpdatedAt")
            since = None
            if isinstance(updated, (int, float)) and not isinstance(updated, bool):
                since = int(updated) // 1000
            previous = found.get(sid)
            if previous is None or (since or -1) >= (previous.get("since") or -1):
                found[sid] = {"status": status, "since": since, "pid": proc.pid}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def app_location(proc, by_pid):
    seen = set()
    while proc is not None and proc.pid not in seen:
        seen.add(proc.pid)
        executable = proc.executable.casefold()
        program = Path(executable).name
        if "/iterm.app/" in executable or "/iterm2.app/" in executable or program in ("iterm2", "iterm2server", "itermserver"):
            return "iterm", "iTerm2"
        if "/terminal.app/" in executable or program == "terminal":
            return "terminal", "终端"
        for app, name in (("codex", "Codex 桌面程序"), ("claude", "Claude 桌面程序"),
                          ("cursor", "Cursor"), ("visual studio code", "Visual Studio Code"),
                          ("opencode", "OpenCode 桌面程序"), ("antigravity", "Antigravity 桌面程序"),
                          ("ghostty", "Ghostty"), ("warp", "Warp"), ("wezterm", "WezTerm"),
                          ("alacritty", "Alacritty"), ("kitty", "kitty")):
            if f"/{app}.app/" in executable or (program == app and app in
                    ("ghostty", "warp", "wezterm", "alacritty", "kitty")):
                kind = "terminal" if name in ("Ghostty", "Warp", "WezTerm", "Alacritty", "kitty") else "desktop"
                return kind, name
        if program in ("tmux", "tmux: server"):
            return "terminal", "tmux"
        proc = by_pid.get(proc.ppid)
    return None


class Activity:
    def __init__(self, processes, now=None):
        self.processes = processes
        self.now = time.time() if now is None else now
        self.by_pid = {proc.pid: proc for proc in processes.list()}
        self.commands = {}
        self.paths = {}
        self.files = processes.open_files()
        self.current = claude_current(self.by_pid)
        for proc in self.by_pid.values():
            words = set(SESSION_ID.findall(proc.cmd.casefold()))
            if proc.pid in self.current:
                # It has left whatever its command line names.
                words = {self.current[proc.pid][0].casefold()}
            for word in words:
                self.commands.setdefault(word, set()).add(proc.pid)
        for pid, (_, files) in self.files.items():
            for path in files:
                if path.endswith((".jsonl", ".db")):
                    self.paths.setdefault(path, set()).add(pid)
                    if path.startswith("/private/"):
                        self.paths.setdefault(path.removeprefix("/private"), set()).add(pid)

    def started_by(self, pid, parents):
        seen = set()
        while pid in self.by_pid and pid not in seen:
            seen.add(pid)
            pid = self.by_pid[pid].ppid
            if pid in parents:
                return True
        return False

    def holders(self, row):
        session = row["session"].casefold()
        path = row["record_path"]
        if row["vendor"] == "agy":
            conversation = Path(path).parent / "conversations" / (row["session"] + ".db")
            files = self.paths.get(str(conversation), set())
        else:
            files = self.paths.get(path, set()) if row["vendor"] != "opencode" else set()
        args = self.commands.get(session, set())
        on = {pid for pid in args if self.current.get(pid, ("",))[0].casefold() == session}
        # What that process started itself only mentions the conversation; it isn't a second place it is open.
        args = {pid for pid in args if pid in on or not self.started_by(pid, on)}
        order = sorted(files | args, key=lambda pid: (pid not in on, pid))
        return [(self.by_pid[pid], self.files.get(pid, (None, ()))[0])
                for pid in order if pid in self.by_pid and pid != os.getpid()]

    def status(self, row, holders):
        if holders:
            proc, _ = holders[0]
            location = app_location(proc, self.by_pid)
            if location is None:
                desktop = row["entry_type"] == "desktop" and proc.tty == "??"
                location = ("desktop", f"{row['vendor'].title()} 桌面程序") if desktop else (
                    "terminal", "其他终端") if proc.tty != "??" else ("other", "其他程序")
            found = {"live": True, "location": location[0], "location_name": location[1], "pid": proc.pid}
            name = self.current.get(proc.pid, (None, None))[1]
            return {**found, "name": name} if name else found
        if self.now - row["modified"] <= RECENT_SECONDS:
            return {"live": True, "location": "recent", "location_name": "刚刚有活动，位置未确认"}
        return {"live": False, "location": "closed", "location_name": "没开着"}
