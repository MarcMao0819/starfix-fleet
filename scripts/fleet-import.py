#!/usr/bin/env python3
"""Discover local agent sessions and prepare a local fleet import."""

import argparse
import contextlib
import asyncio
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import fleet_session_catalog as catalog
from lib import isolation_guard
import fleet_features
import vendor_label
from fleet_roster import ROLES, agent_workers, command_vendor
from lib.codex_config import desktop_override
from lib.kill_audit import check_kill_audit_writable, record_iterm_close, record_tmux_stop, tmux_stop_targets
from sessions import codex_desktop as desktop, desktops

VENDORS = {"claude", "codex", "cursor-agent", "agy", "opencode", "kimi", "zcode", "dsh", "gemini"}
DSH_COMMANDS = {"dsh", "dsh-cc", "dshline", "codsh"}
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
UUID = catalog.UUID


class ImportErrorDetail(Exception):
    pass


class KillAuditUnavailable(ImportErrorDetail):
    """The audit failed before requesting a terminal stop."""


def command(args, *, timeout=10, **options):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, errors="replace", timeout=timeout, **options)


@dataclass(frozen=True)
class Process:
    pid: int
    pgid: int
    foreground: int
    tty: str
    started: str
    executable: str
    cmd: str
    ppid: int = 0

    @property
    def active(self):
        return self.tty != "??" and self.pgid == self.foreground


class Processes:
    def list(self):
        # BSD ps truncates a non-final comm to the column width. A PATH_MAX
        # header gives comm a fixed byte width and leaves command untruncated.
        # Read both from one snapshot so a reused PID cannot join two processes.
        width = os.pathconf("/", "PC_PATH_MAX")
        result = subprocess.run(
            ["/bin/ps", "-axww", "-o", "pid=,ppid=,pgid=,tpgid=,tty=,lstart=",
             "-o", "comm=" + "x" * width, "-o", "command="],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=10,
            env={**os.environ, "LC_ALL": "C"})
        prefix = re.compile(rb"\s*(\d+)\s+(\d+)\s+(\d+)\s+(-?\d+)\s+(\S+)\s+"
                            rb"(\S+\s+\S+\s+\d+\s+\S+\s+\d+)\s+")
        rows = []
        for line in result.stdout.splitlines()[1:]:
            match = prefix.match(line)
            if not match:
                continue
            offset = match.end()
            if line[offset + width:offset + width + 1] != b" ":
                continue
            executable = line[offset:offset + width].rstrip().decode(errors="replace")
            cmd = line[offset + width + 1:].lstrip().decode(errors="replace")
            if executable and cmd:
                pid, ppid, pgid, foreground = map(int, match.groups()[:4])
                tty = match[5].decode(errors="replace")
                started = " ".join(match[6].decode().split())
                rows.append(Process(pid, pgid, foreground, tty, started, executable, cmd, ppid))
        return rows

    def files(self, pid):
        return self.open_files(pid).get(pid, (None, []))

    def open_files(self, pid=None, *, pids=None, timeout=10):
        if pids is not None:
            if not pids:
                return {}
            pid = ",".join(map(str, pids))
        selector = ["-p", str(pid)] if pid else ["-u", str(os.getuid())]
        result = command(["lsof", "-nP", *selector, "-F0pfn"], timeout=timeout)
        if not pid and result.returncode and not result.stdout:
            raise ImportErrorDetail("无法核实哪些程序还开着会话，请稍后重查")
        rows = {}
        current, kind = None, None
        for field in result.stdout.split("\0"):
            field = field.lstrip("\n")
            if field.startswith("p") and field[1:].isdigit():
                current = int(field[1:])
                rows[current] = (None, [])
            elif field.startswith("f"):
                kind = field[1:]
            elif field.startswith("n") and current is not None:
                if kind == "cwd":
                    rows[current] = (field[1:], rows[current][1])
                else:
                    rows[current][1].append(field[1:])
        return rows


@dataclass(frozen=True)
class Terminal:
    iterm: str
    tty: str
    name: str
    env_names: object = None


NO_TTY = "原标签没有 tty，也没有能认出唯一终端的登录进程号"


class ITermRead:
    def __init__(self, app):
        self.app = app

    async def ttys(self):
        """{session id: tty name}. Import, takeover and the rollback check all read the original tab here.

        A tab iTerm restored can report an empty tty; tabs_from_session_facts then uses its
        login pid in one process table and drops dead, invalid, shared or conflicting evidence.
        """
        # member_transcript loads this module when it is imported, so import it only when called.
        from sessions.member_transcript import tabs_from_session_facts
        facts = []
        for window in self.app.terminal_windows:
            for tab in window.tabs:
                for session in tab.sessions:
                    tty = await session.async_get_variable("tty")
                    pid = None if tty else await session.async_get_variable("pid")
                    facts.append((session.session_id, tty, pid))
        processes = ()
        if any(not tty for _sid, tty, _pid in facts):
            try:
                processes = Processes().list()
            except (OSError, subprocess.SubprocessError):
                processes = ()
        return dict(tabs_from_session_facts(facts, processes))

    async def terminals(self, only=None):
        ttys = await self.ttys()
        for window in self.app.terminal_windows:
            for tab in window.tabs:
                for session in tab.sessions:
                    if only and session.session_id.casefold() != only.casefold():
                        continue
                    names = await session.async_get_variable("user.fleetImportEnvNames")
                    title = await tab.async_get_variable("title")
                    yield Terminal(session.session_id, ttys.get(session.session_id, ""), title or session.name, names)


def with_iterm(operation, adapter=ITermRead):
    try:
        import iterm2
    except ImportError as error:
        raise ImportErrorDetail("请先运行 python3 -m pip install iterm2") from error

    result = []
    errors = []

    async def run(conn):
        try:
            result.append(await operation(adapter(await iterm2.async_get_app(conn))))
        except Exception as error:
            errors.append(error)

    try:
        with contextlib.redirect_stdout(sys.stderr):
            iterm2.run_until_complete(run)
        if errors:
            raise errors[0]
    except (Exception, SystemExit) as error:
        if isinstance(error, ImportErrorDetail):
            raise
        raise ImportErrorDetail(f"无法完成 iTerm2 操作，请确认 iTerm2 已运行并开启 Python API（{type(error).__name__}）") from error
    if not result:
        raise ImportErrorDetail("iTerm2 Python API 未返回结果")
    return result[0]


def launch_vendor(token):
    name = Path(token).name
    if name in DSH_COMMANDS:
        return "dsh"
    if name in VENDORS:
        return name
    # The agy wrapper execs this binary. The desktop app is not under antigravity-cli.
    if name == "antigravity" and "antigravity-cli" in token:
        return "agy"
    return None


CODEX_NATIVE = re.compile(r"codex-(?:aarch64|x86_64)-(?:apple-darwin|unknown-linux-(?:musl|gnu))$")


def claude_background(args):
    """Claude's own background helper, only when it is the leading subcommand.

    `daemon`, `bg-spare`, and `bg-pty-host` are internal helpers. `mcp serve`
    is the MCP server from `claude mcp --help`. A prompt or flag value that
    contains the same word is still a session.
    """
    return (
        args[:1] in (["daemon"], ["bg-spare"], ["bg-pty-host"])
        or args[:2] == ["mcp", "serve"]
    )


def agent_args(proc):
    try:
        args = shlex.split(proc.cmd)
    except ValueError:
        args = proc.cmd.split()
    if not args:
        return None, [], []
    first = Path(args[0]).name
    comm = Path(proc.executable).name
    if first == "codex-code-mode-host" or comm == "codex-code-mode-host":
        return None, [], []
    if launch_vendor(args[0]) or (comm == "antigravity" and "antigravity-cli" in proc.cmd):
        first = launch_vendor(args[0]) or "agy"
    if CODEX_NATIVE.fullmatch(first) or CODEX_NATIVE.fullmatch(comm) or comm == "codex":
        first = "codex"
    if first in VENDORS:
        if first == "codex" and args[1:2] in (["app-server"], ["mcp-server"]):
            return None, [], []
        if first == "claude" and claude_background(args[1:]):
            return None, [], []
        return first, args[:1], args[1:]
    if len(args) > 1 and first.casefold().startswith(("node", "bun", "python")):
        vendor = Path(args[1]).name.removesuffix(".js")
        if vendor in DSH_COMMANDS:
            vendor = "dsh"
        if vendor == "codex" and args[2:3] in (["app-server"], ["mcp-server"]):
            return None, [], []
        if vendor == "claude" and claude_background(args[2:]):
            return None, [], []
        if vendor in VENDORS:
            return vendor, args[:2], args[2:]
    if comm in VENDORS:
        if comm == "claude" and claude_background(args[1:]):
            return None, [], []
        return comm, args[:1], args[1:]
    return None, [], []


def explicit_session(vendor, args):
    from sessions.agents import resume_flags
    flags = resume_flags(vendor)
    for index, arg in enumerate(args):
        flag, equals, value = arg.partition("=")
        if flag in flags:
            value = value if equals else (args[index + 1] if index + 1 < len(args) else "")
            if SESSION_ID.fullmatch(value):
                return value
    return None


def file_session(vendor, files, *, codex_root=None):
    directories = catalog.roots()
    claude, codex = directories["claude"].resolve(), (codex_root or directories["codex"]).resolve()
    sessions = set()
    for name in files:
        path = Path(name).resolve()
        if vendor == "claude" and claude in path.parents and path.suffix == ".jsonl":
            if len(path.relative_to(claude).parts) == 2 and SESSION_ID.fullmatch(path.stem):
                sessions.add(path.stem)
        if vendor == "codex" and codex in path.parents and path.suffix == ".jsonl":
            match = re.search(rf"^rollout-.*-({UUID})$", path.stem)
            if match:
                sessions.add(match[1])
        if vendor == "cursor-agent" and (identity := catalog.sources.cursor_identity(path)):
            sessions.add(identity[1])
        if vendor == "agy" and path.parent == (catalog.sources.agy_root() / "conversations").resolve() and path.suffix == ".db":
            if SESSION_ID.fullmatch(path.stem):
                sessions.add(path.stem)
    return next(iter(sessions)) if len(sessions) == 1 else None


def codex_writers(proc, files):
    """Ids named by a Codex process's open writer locks and rollouts, under that process's CODEX_HOME.

    /new keeps the process and its launch argument; these name the conversation it writes now.
    """
    from types import SimpleNamespace
    from sessions.codex_cli import writer_records
    from sessions.iterm_process import process_codex_home
    home = process_codex_home(proc.pid)
    root = home / "sessions" if home else catalog.roots()["codex"]
    return writer_records(SimpleNamespace(file_session=file_session), root.resolve(), files)[0]


def live_session(vendor, proc, args, files):
    """The conversation a live agent is on now. Scan, move and the takeover recheck all read it here."""
    if vendor == "codex" and (writers := codex_writers(proc, files)):
        # The launch argument is only the origin. A lock and a rollout naming different ids name none.
        return (next(iter(writers)) if len(writers) == 1 else None), None
    current = catalog.claude_current({proc.pid: proc}).get(proc.pid) if vendor == "claude" else None
    return current or (explicit_session(vendor, args) or file_session(vendor, files), None)


def inspect(proc, processes):
    vendor, launch, args = agent_args(proc)
    cwd, files = processes.files(proc.pid)
    session, name = live_session(vendor, proc, args, files)
    return {"vendor": vendor, "cmd": proc.cmd, "cwd": cwd, "session": session, "name": name,
            "pid": proc.pid, "started": proc.started, "launch": launch, "args": args}


def terminal_tty(tty):
    return Path(tty).name


async def scan(terminal, processes, only=None):
    procs = processes.list()
    rows = []
    workers = agent_workers(procs, agent_args)
    async for tab in terminal.terminals(only):
        if only and tab.iterm.casefold() != only.casefold():
            continue
        if not tab.tty:
            if only:
                raise ImportErrorDetail(NO_TTY)
            continue
        candidates = [proc for proc in procs if proc.tty == terminal_tty(tab.tty)
                      and proc.pid in workers]
        # Some launchers exec a child in the same foreground process group.
        for proc in candidates:
            row = inspect(proc, processes)
            names = tab.env_names
            known = isinstance(names, list) and all(isinstance(name, str) and ENV_NAME.fullmatch(name)
                                                   for name in names)
            row.update(name=row["name"] or tab.name or row["vendor"], tab_name=tab.name, iterm=tab.iterm,
                       live=True, tty=proc.tty,
                       env_names=sorted(set(names)) if known else [], env_known=known,
                       process_count=len(candidates), foreground=proc.active)
            if not row["session"]:
                row["session_reason"] = "命令行和打开的记录文件均未提供唯一可续接会话号"
            rows.append(row)
    return rows


_SHORT_ITERM = re.compile(r"[0-9a-f]{8}")


def same_iterm(saved, live):
    if not isinstance(saved, str) or not isinstance(live, str) or not saved or not live:
        return False
    if saved == live:
        return True
    saved, live = saved.casefold(), live.casefold()
    return saved == live or (len(saved) == 8 and live.startswith(saved) and bool(_SHORT_ITERM.fullmatch(saved)))


def from_table(table, scanned):
    if not isinstance(table, dict) or any(not isinstance(row, dict) for row in scanned):
        raise ImportErrorDetail("清单必须为 JSON 对象")
    rows = [dict(row) for row in scanned]
    for key, old in table.items():
        if key.startswith("_") or not isinstance(old, dict):
            continue
        available = [row for row in rows if row.get("live") and not row.get("legacy_key")]
        by_iterm = [row for row in available if same_iterm(old.get("iterm"), row.get("iterm"))]
        old_session = old.get("session")
        if old_session:
            by_iterm = [row for row in by_iterm if not row.get("session") or row["session"] == old_session]
        by_session = [row for row in available if old_session and row.get("session") == old_session]
        corroborated = [row for row in by_iterm if row in by_session]
        candidates = corroborated or by_session or by_iterm
        if len(candidates) == 1:
            live = candidates[0]
            live["name"] = old.get("name") or live["name"]
            live["legacy_key"] = key
            if old.get("role") in ROLES:
                live["role"] = old["role"]
            live["legacy_captain"] = old.get("captain")
            if not live.get("session") and old_session:
                live["legacy_session"] = old_session
                live["session_reason"] = "旧清单记录了会话号，当前进程尚未核实"
            continue
        rows.append({**old, "name": old.get("name") or key, "legacy_key": key, "live": False,
                     "session_reason": "旧清单未匹配到唯一的当前进程"})
    return rows


def codex_import_options(args):
    """Keep the supported profile and desktop-tool overrides in an imported launch."""
    retained, remaining = [], []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            remaining.extend(args[index:])
            break
        flag, equals, value = word.partition("=")
        if flag in ("-c", "--config", "-p", "--profile"):
            width = 1 if equals else 2
            value = value if equals else args[index + 1] if index + 1 < len(args) else ""
            if flag in ("-c", "--config"):
                keep = desktop_override(value)
            else:
                keep = value == "glm"
            (retained if keep else remaining).extend(args[index:index + width])
            index += width
        else:
            remaining.append(word)
            index += 1
    return retained, remaining


def resume_command(vendor, launch, args, session):
    if not (vendor in VENDORS and launch and session and SESSION_ID.fullmatch(session)):
        return None
    if vendor == "claude":
        remaining = []
        skip_value = False
        for arg in args:
            if skip_value:
                skip_value = False
                if not arg.startswith("-"):
                    continue
            if arg in ("--resume", "-r"):
                skip_value = True
            elif arg not in ("--continue", "-c") and not arg.startswith("--resume="):
                remaining.append(arg)
        args = ["--resume", session, *remaining]
    elif vendor == "codex":
        options, _ = codex_import_options(args)
        args = ["resume", session, *options]
    elif vendor == "opencode":
        args = ["--session", session]
    elif vendor == "cursor-agent":
        args = ["--resume", session]
    else:
        args = ["--conversation", session]
    return shlex.join([*launch, *args])


def session_rows(days=7, include_all=False, link_iterm=False, processes=None, now=None, identifiers=None,
                 warn=lambda _: None, desktop_cursor_ids=()):
    processes = Processes() if processes is None else processes
    activity = catalog.Activity(processes, now)
    pinned = []
    found = []
    used_tabs = set()
    api_reason = None
    if link_iterm:
        try:
            pinned = scan_iterm_available(processes)
        except (ImportErrorDetail, subprocess.SubprocessError) as error:
            api_reason = str(error)
    elif any(catalog.app_location(proc, {}) == ("iterm", "iTerm2")
             for proc in activity.by_pid.values()):
        api_reason = "点「查找 iTerm2 标签」关联标签。如有提示，请允许 iTerm2 的 Python API。"
    terminal_ids = set()
    if not fleet_features.allows_backend("cursor-desktop"):
        terminal_ids.update(item.get("session") for item in pinned if item["vendor"] == "cursor-agent")
        for proc in activity.by_pid.values():
            vendor, _, args = agent_args(proc)
            if vendor == "cursor-agent":
                terminal_ids.add(explicit_session(vendor, args))
                terminal_ids.add(file_session(vendor, activity.files.get(proc.pid, (None, []))[1]))
        table_file = os.environ.get("FLEET_TABLE")
        if not table_file and os.environ.get("FLEET_HOME"):
            table_file = Path(os.environ["FLEET_HOME"]) / "fleet-table.json"
        try:
            table = read_json(table_file) if table_file else {}
            if isinstance(table, dict):
                terminal_ids.update(row.get("agent_session") for row in table.values() if isinstance(row, dict)
                                    and row.get("backend") in ("tmux", "iterm"))
        except (OSError, ValueError):
            pass
    rows = list(catalog.records(days, include_all, now=now, identifiers=identifiers, warn=warn,
                                desktop_cursor_ids=desktop_cursor_ids, cursor_terminal_ids=terminal_ids))
    for row in rows:
        holders = activity.holders(row)
        row.update(activity.status(row, holders))
        if row["vendor"] == "codex":
            for proc, _ in holders:
                if agent_args(proc)[0] == "codex":
                    row["display_vendor"] = vendor_label.identity({**row, "cmd": proc.cmd})[0]
                    break
        matches = [item for item in pinned if item["vendor"] == row["vendor"]
                   and (item.get("session") or "").casefold() == row["session"].casefold()]
        if len(matches) == 1 and all(proc.pid == matches[0]["pid"] for proc, _ in holders):
            match = matches[0]
            used_tabs.add(match["iterm"])
            row.update({key: value for key, value in match.items() if key not in ("name", "session", "cwd")})
            row.update(location="iterm", location_name="iTerm2", live=True)
            if match["cwd"] != row["cwd"]:
                row["session_reason"] = "原标签的工作目录和会话记录不一致，请留在 iTerm2。"
        elif row["location"] == "iterm":
            row["link_reason"] = api_reason or "找不到唯一的 iTerm2 标签，请在原窗口查看或关闭后再导入。"
        found.append(row)
    if identifiers is None:
        present = {(row["vendor"], row["session"].casefold()) for row in rows}
        for item in pinned:
            identity = item["vendor"], (item.get("session") or "").casefold()
            if item["iterm"] not in used_tabs and identity not in present and not item.get("session"):
                found.append(session_tab(item))
    # What is open now comes first; within that, the most recent.
    return sorted(found, key=lambda row: not row.get("live"))


def session_tab(item):
    return {**item, "source": "session", "location": "iterm", "location_name": "iTerm2",
            "entry_type": "cli", "title": "没有可识别的历史记录",
            "name": (Path(item["cwd"]).name or item["cwd"]) if item.get("cwd") else item["name"]}


def scan_iterm_available(processes):
    # Avoid asking macOS to start iTerm2 when the API isn't available.
    if not any(Path(proc.executable).name.casefold() == "iterm2" for proc in processes.list()):
        raise ImportErrorDetail("iTerm2 未运行。请打开原会话所在的 iTerm2 后再查。")
    return with_iterm(lambda term: scan(term, processes))


def table_sessions(table, link_iterm=False):
    if not isinstance(table, dict):
        raise ImportErrorDetail("请选择 JSON 对象格式的舰队清单")
    entries = [(key, row) for key, row in fleet_features.visible_rows(table).items() if not key.startswith("_") and isinstance(row, dict)]
    ids = {sid for _, row in entries for sid in (row.get("agent_session"), row.get("session"))
           if isinstance(sid, str) and SESSION_ID.fullmatch(sid)}
    desktop_rows = []
    selected_desktop_ids = set()
    for vendor, adapter in desktops.PROVIDERS.items():
        selected = {row.get("agent_session") or row.get("session") for _, row in entries
                    if row.get("backend") == adapter.BACKEND}
        if not selected:
            continue
        selected_desktop_ids.update(selected)
        if vendor == "cursor":
            for sid in selected:
                if adapter.valid_id(sid):
                    desktop_rows.extend(adapter.catalog(sid=sid))
        else:
            desktop_rows.extend(row for row in adapter.catalog() if row["session"] in selected)
    remaining = ids - selected_desktop_ids
    scanned = desktop_rows + (list(session_rows(None, True, link_iterm, identifiers=remaining)) if remaining else [])
    need_tabs = link_iterm and any(row.get("iterm") for _, row in entries)
    tabs, lookup_error = [], None
    if need_tabs:
        try:
            tabs = scan_iterm_available(Processes())
        except (ImportErrorDetail, subprocess.SubprocessError) as error:
            lookup_error = str(error)
    for key, old in entries:
        session = old.get("agent_session") or old.get("session")
        linked = [row for row in scanned if row["session"] == session
                  and (not old.get("vendor") or row["vendor"] == old["vendor"])]
        if len(linked) != 1 and old.get("iterm"):
            linked = [session_tab(row) for row in tabs if same_iterm(old["iterm"], row.get("iterm"))
                      and (not session or not row.get("session") or session == row["session"])]
        match = linked[0] if len(linked) == 1 else {
            "source": "session", "location": "unmatched", "live": False,
            "cwd": old.get("cwd") if isinstance(old.get("cwd"), str) else None,
            "link_reason": lookup_error or "清单的这一行找不到唯一会话。请先查找 iTerm2 标签，或从最近的会话中选取。",
        }
        vendor = match.get("vendor") or old.get("vendor") or command_vendor(old.get("cmd"))
        hints = {k: old[k] for k in ("display_vendor", "model", "model_provider") if old.get(k)}
        if vendor == "codex" and old.get("cmd"):
            hints["display_vendor"] = vendor_label.identity({**match, **old})[0]
        yield {**match, **hints, "vendor": vendor, "name": str(old.get("name") or key), "legacy_key": key,
               "role": old.get("role") if old.get("role") in ROLES else
               ("captain" if key == "captain" else "crew"),
               "legacy_captain": old.get("captain") if isinstance(old.get("captain"), str) else None}


def session_options(row, cmd):
    location = row.get("location")
    if location == "unmatched":
        return "wait", row["link_reason"], None
    if location == "iterm" and row.get("iterm"):
        problem = row.get("session_reason")
        if not problem and (not cmd or not row.get("cwd")):
            problem = "缺少会话编号或工作目录，无法在软件里续接。"
        if not problem and (not row.get("foreground") or row.get("process_count") != 1):
            problem = "原标签没有唯一的前台会话，请留在 iTerm2。"
        if not problem and (row.get("env_names") or not row.get("env_known")):
            problem = "原会话用了额外设置，或无法确认这些设置。请先留在 iTerm2。"
        if not problem and not ordinary_launch(row):
            problem = "原会话有额外的启动选项，不能确认搬入后会保持原设置。请先留在 iTerm2。"
        return "register", None, problem
    if location == "iterm":
        return "wait", row.get("link_reason") or "请先查找这个 iTerm2 标签。", None
    if row.get("live"):
        if location == "recent":
            return "wait", "这段对话两分钟内刚有活动。关闭后稍等，再点「我关好了，再查一下」。", None
        where = row.get("location_name") or "原程序"
        return "wait", f"先在 {where} 关闭这段对话，再点「我关好了，再查一下」。", None
    if not cmd or not row.get("cwd") or not Path(row["cwd"]).is_dir():
        return "wait", "会话编号或原工作文件夹已找不到，无法接着这段对话。", None
    if row.get("env_names"):
        return "wait", "这段对话依赖额外设置。请在原程序里继续。", None
    return "resume", None, None


def ordinary_launch(row):
    vendor, args, sid = row.get("vendor"), row.get("args", []), row.get("session")
    if not args:
        return vendor in VENDORS
    if vendor == "claude":
        return args in ([], ["--continue"], ["-c"], ["--resume", sid], ["-r", sid], ["--resume=" + (sid or "")])
    if vendor == "codex":
        _, remaining = codex_import_options(args)
        return remaining in ([], ["resume", sid], ["resume", "--last"])
    flags = {"cursor-agent": ("--resume",), "agy": ("--conversation",), "opencode": ("--session", "-s")}
    return any(args in ([flag, sid], [f"{flag}={sid}"]) for flag in flags.get(vendor, ()))


def catalog_resume(vendor, session, launch=None, *, args=()):
    cmd = resume_command(vendor, launch or [vendor], args if vendor == "codex" else [], session)
    if not cmd:
        return None
    variable = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "opencode": "XDG_DATA_HOME"}.get(vendor)
    override = os.environ.get(variable) if variable else None
    return shlex.join(["env", f"{variable}={Path(override).absolute()}"]) + " " + cmd if override else cmd


def is_secretary_name(value):
    text = str(value or "").strip()
    if not text:
        return False
    if text.casefold() == "secretary":
        return True
    return text.endswith("书记")


def planned_role(row, name, iterm=False):
    given = row.get("role")
    if given in ROLES:
        return given
    if is_secretary_name(name) or is_secretary_name(row.get("tab_name")):
        return "secretary"
    if iterm and (
        "舰员" in str(row.get("tab_name") or name or "")
        or re.search(r"\b(?:fleet-crew|crew-agent|starfix-crew)\b", str(row.get("cmd") or ""))
    ):
        return "crew"
    return "captain"


def fleet_has_main(existing):
    if not isinstance(existing, dict):
        return False
    for key, row in existing.items():
        if not isinstance(key, str) or key.startswith("_") or not isinstance(row, dict):
            continue
        if row.get("main") is not True:
            continue
        if row.get("role") == "captain" or ("role" not in row and key == "captain"):
            return True
    return False


def mark_imported_main(rows, existing):
    if fleet_has_main(existing):
        return rows
    found = False
    marked = []
    for row in rows:
        if not found and row.get("role") == "captain" and "主舰长" in str(row.get("name") or ""):
            marked.append({**row, "main": True})
            found = True
        else:
            marked.append(row)
    return marked


def desktop_row(row):
    adapter = desktops.for_backend(row.get("source"))
    if adapter and (not row.get("vendor") or adapter is desktops.PROVIDERS.get(row["vendor"])):
        return adapter
    if row.get("vendor") == "codex" and row.get("entry") in desktop.ORIGINS and desktop.valid_id(row.get("session")):
        return desktop
    return None


def plan(rows, used=()):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ImportErrorDetail("扫描结果必须为 JSON 数组")
    existing = used if isinstance(used, dict) else {}
    used = set(used)
    result = []
    for row in rows:
        vendor = row.get("vendor")
        name = row.get("name") or vendor or "成员"
        base = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:48].rstrip("-")
        if not base:
            digest = hashlib.blake2s(name.encode("utf-8"), digest_size=4).hexdigest()
            base = f"{vendor or 'member'}-{digest}"
        key, suffix = base, 2
        while key in used:
            key, suffix = f"{base}-{suffix}", suffix + 1
        used.add(key)
        if adapter := desktop_row(row):
            joined = any(isinstance(m, dict) and m.get("agent_session") == row["session"] for m in existing.values())
            result.append({**row, "source": adapter.BACKEND, "key": key, "name": name,
                           "role": planned_role(row, name), "action": "wait" if joined else "desktop",
                           "reason": "该会话已登记" if joined else (
                               "只读登记，可在成员页查看 Cursor 对话" if adapter.READ_ONLY else f"保留在 {adapter.NAME} 桌面版，按会话号收发")})
            continue
        if row.get("source") == "session":
            cmd = catalog_resume(vendor, row.get("session"), row.get("launch"), args=row.get("args", []))
            action, reason, move_reason = session_options(row, cmd)
            result.append({**row, "key": key, "name": name, "role": planned_role(row, name),
                           "original_cmd": row.get("original_cmd") or row.get("cmd"), "cmd": cmd, "action": action,
                           "reason": reason, "move_reason": move_reason})
            continue
        cmd = resume_command(vendor, row.get("launch"), row.get("args", []), row.get("session"))
        reasons = []
        if not row.get("live"):
            reasons.append("未在当前 iTerm2 扫描中匹配")
        if not cmd:
            reasons.append(row.get("session_reason") or "无法构造续接命令")
        if not row.get("cwd"):
            reasons.append("无法确定工作目录")
        if not row.get("foreground", True):
            reasons.append("代理进程未在原标签前台")
        if row.get("process_count", 1) != 1:
            reasons.append("原标签的前台有多个代理进程")
        names = row.get("env_names", [])
        if names:
            reasons.append(f"原会话带了 {'、'.join(names)}。接管前须配置 env_file，否则会以默认身份运行")
        elif not row.get("env_known"):
            reasons.append("原会话额外环境变量未知，接管前须确认")
        role = planned_role(row, name, iterm=True)
        result.append({**row, "key": key, "name": name, "role": role, "captain": row.get("captain"),
                       "original_cmd": row.get("cmd"), "cmd": cmd,
                       "action": "register" if reasons else "takeover",
                       "reason": "；".join(reasons) or "可续接同一会话"})
    return mark_imported_main(result, existing)


class ITermControl(ITermRead):
    def session(self, sid):
        for window in self.app.terminal_windows:
            for tab in window.tabs:
                for session in tab.sessions:
                    if session.session_id.casefold() == sid.casefold():
                        return session
        raise ImportErrorDetail("原 iTerm2 会话已不在")

    async def source(self, sid):
        session = self.session(sid)
        if session.tab is None or len(session.tab.sessions) != 1:
            raise ImportErrorDetail("接管要求原标签只有一个窗格")
        tty = (await self.ttys()).get(session.session_id)
        if not tty:
            raise ImportErrorDetail(NO_TTY)
        return tty

    async def screen(self, sid):
        screen = await self.session(sid).async_get_screen_contents()
        return "\n".join(screen.line(index).string for index in range(screen.number_of_lines))

    async def send(self, sid, text):
        blocked = isolation_guard.check_iterm("fleet-import.ITermControl.send", sid, osascript=None,
                                              iterm2=isolation_guard.iterm2_origin())
        if blocked:
            raise ImportErrorDetail(blocked)
        await asyncio.wait_for(self.session(sid).async_send_text(text, suppress_broadcast=True), 5)

    async def title_format(self, sid):
        return (await self.session(sid).tab.async_get_variable("titleOverrideFormat")) or ""

    async def title(self, sid, title, literal=True):
        tab = self.session(sid).tab
        if tab is None or len(tab.sessions) != 1:
            raise ImportErrorDetail("原标签的窗格已变化")
        title = title.replace("\\", "\\\\") if literal else title
        await asyncio.wait_for(tab.async_set_title(title), 5)

    def registered_session_id(self, saved):
        matches = {session.session_id for window in self.app.terminal_windows for tab in window.tabs
                   for session in tab.sessions if same_iterm(saved, session.session_id)}
        if len(matches) != 1:
            raise ImportErrorDetail("无法唯一确认登记的 iTerm2 窗格")
        return matches.pop()

    async def focus(self, sid):
        await self.session(self.registered_session_id(sid)).async_activate()
        await self.app.async_activate(raise_all_windows=False)


def run_member(*args):
    result = command([sys.executable, SCRIPTS / "fleet-member.py", *args])
    if result.returncode:
        raise ImportErrorDetail((result.stdout or result.stderr).removeprefix("ERR ").strip())
    return result.stderr.strip()


class Store:
    def __init__(self):
        self.notices = {}

    def add(self, row, token=None):
        args = [f"--{key}={row[key]}" for key in ("key", "name", "role", "cwd", "captain") if row.get(key)]
        if row.get("display_vendor") and row["display_vendor"] != "Codex":
            args.append(f"--display-vendor={row['display_vendor']}")
        if row.get("main") is True:
            args.append("--main")
        if row.get("session"):
            args.append(f"--agent-session={row['session']}")
        if adapter := desktop_row(row):
            args.extend(["--desktop", adapter.BACKEND.removesuffix("-desktop"),
                         "--execution-location", row.get("execution_location") or "unknown"])
        elif token:
            args.extend([f"--cmd={row['cmd']}", f"--import-token={token}"])
            if row.get("env_file"):
                args.append(f"--env-file={row['env_file']}")
        else:
            args.append(f"--iterm={row['iterm']}")
            if row.get("original_cmd"):
                args.append(f"--original-cmd={row['original_cmd']}")
        notice = run_member("add", *args)
        if notice:
            self.notices[row["key"]] = notice

    def finish(self, key, token):
        run_member("finish-import", key, f"--import-token={token}")

    def remove(self, key, token):
        run_member("remove", key, f"--import-token={token}")


class Tmux:
    staged_table = None

    @staticmethod
    def typing_blocked(exit_name, target):
        """The refusal line when a test instance may not type into this target through fleet_tmux, else None."""
        return isolation_guard.check_tmux(exit_name, target, isolation_guard.fleet_tmux_options())

    def call(self, *args):
        return command(["/bin/bash", "-c", 'source "$1"; shift; LC_ALL=C fleet_tmux -u "$@"',
                        "fleet-import", SCRIPTS / "tmux/lib.sh", *args])

    def session(self, key):
        result = self.call("list-panes", "-t", f"={key}:", "-F", "#{session_id}|#{pane_tty}")
        if result.returncode == 0:
            fields = result.stdout.partition("\n")[0].split("|")
            if len(fields) == 2 and fields[0].startswith("$"):
                return fields
            raise ImportErrorDetail("tmux 未返回会话标识和终端")
        if re.search(r"no server running|can't find (session|pane)|No such file or directory", result.stderr):
            return None
        raise ImportErrorDetail("无法核实 tmux 会话状态")

    def owned(self, key, token):
        session = self.session(key)
        if session is None:
            return None
        result = self.call("show-environment", "-t", session[0], "FLEET_IMPORT_TOKEN")
        return session if result.stdout.strip() == f"FLEET_IMPORT_TOKEN={token}" else None

    def up(self, key, token):
        stage = ["--import-table", str(self.staged_table)] if self.staged_table else []
        result = command(["/bin/bash", SCRIPTS / "tmux/fleet-tmux.sh", "up", "--import-token", token, *stage, key])
        if result.returncode:
            raise ImportErrorDetail(result.stderr.strip() or "tmux 未能创建本次接管的会话")
        if not self.owned(key, token):
            raise ImportErrorDetail("tmux 未能创建本次接管的会话")

    def stop(self, key, token):
        session = self.owned(key, token)
        if not session:
            return
        sid = session[0]
        if not re.fullmatch(r"\$[0-9]+", sid) or not re.fullmatch(r"[a-f0-9]{32}", token):
            raise ImportErrorDetail("无法核实本次接管的 tmux 会话")
        # Session numbers restart at zero on a replacement server. Check the
        # original creation token on the connection that performs the stop.
        guard = "#{&&:#{==:#{FLEET_IMPORT_TOKEN}," + token + "},#{&&:#{==:#{session_windows},1},#{==:#{window_panes},1}}}"
        snapshot = self.call("if-shell", "-F", "-t", sid, guard,
                             "display-message -p '#{pane_pid}|#{window_linked}|#{pane_dead}'")
        if snapshot.returncode or not snapshot.stdout:
            if not self.owned(key, token):
                return
            raise ImportErrorDetail("无法核实本次接管的 tmux 窗格")
        try:
            pids = tmux_stop_targets(snapshot.stdout)
            (row,) = snapshot.stdout.splitlines()
        except ValueError as error:
            raise ImportErrorDetail("无法核实本次接管的 tmux 窗格") from error
        for field, value in zip(("pane_pid", "window_linked", "pane_dead"), row.split("|")):
            guard = "#{&&:" + guard + ",#{==:#{" + field + "}," + value + "}}"
        try:
            record_tmux_stop(pids, __file__, "kill-session", member=key)
        except OSError as error:
            raise KillAuditUnavailable("无法写入 tmux 关停审计") from error
        self.call("if-shell", "-F", "-t", sid, guard, f"kill-session -t '{sid}'")
        if self.owned(key, token):
            raise ImportErrorDetail("无法停止本次接管的 tmux 会话")

    def owned_pane(self, key, token):
        result = self.call(
            "list-panes", "-s", "-t", f"={key}:", "-F",
            "#{session_id}|#{pane_id}|#{pane_tty}|#{pane_dead}|#{synchronize-panes}|#{session_windows}|#{window_panes}",
        )
        if result.returncode != 0:
            if re.search(r"no server running|can't find (session|pane)|No such file or directory", result.stderr):
                return None
            raise ImportErrorDetail("无法核实 tmux 会话状态")
        lines = [line for line in result.stdout.splitlines() if line]
        if not lines:
            return None
        fields = lines[0].split("|")
        if len(fields) != 7 or not fields[0].startswith("$") or not re.fullmatch(r"%[0-9]+", fields[1]):
            raise ImportErrorDetail("tmux 未返回会话标识和窗格")
        env_check = self.call("show-environment", "-t", fields[0], "FLEET_IMPORT_TOKEN")
        if env_check.stdout.strip() != f"FLEET_IMPORT_TOKEN={token}":
            return None
        return fields

    def send_trust_key(self, sid, pane_id, token, key_name):
        if (not re.fullmatch(r"\$[0-9]+", sid) or not re.fullmatch(r"%[0-9]+", pane_id)
                or not re.fullmatch(r"[a-f0-9]{32}", token) or key_name not in ("Enter", "Up", "Down")):
            raise ImportErrorDetail("无法核实目标窗格或按键")
        blocked = self.typing_blocked("fleet-import.Tmux.send_trust_key", pane_id)
        if blocked:
            raise ImportErrorDetail(blocked)
        guard = (
            "#{&&:#{==:#{FLEET_IMPORT_TOKEN}," + token + "},"
            "#{&&:#{==:#{session_id}," + sid + "},"
            "#{&&:#{==:#{pane_id}," + pane_id + "},"
            "#{&&:#{==:#{pane_dead},0},"
            "#{&&:#{==:#{synchronize-panes},0},"
            "#{&&:#{==:#{session_windows},1},#{==:#{window_panes},1}}}}}}}"
        )
        result = self.call("if-shell", "-F", "-t", pane_id, guard,
                           f"send-keys -t '{pane_id}' {key_name}", "display-message -p changed")
        return result.returncode == 0 and not result.stdout.strip()

    def prompt(self, key, token, vendor):
        session = self.owned(key, token)
        if session is None:
            return None
        result = self.call("capture-pane", "-e", "-p", "-t", f"{session[0]}:")
        return terminal_tty(session[1]) if result.returncode == 0 and composer_ready(vendor, result.stdout) else None


def composer_ready(vendor, screen):
    from lib import member_ready
    return member_ready.is_ready(vendor, screen)


def guard_environment(row, live=None):
    names = row.get("env_names", []) or (live or row).get("env_names", [])
    if names and not row.get("env_file"):
        raise ImportErrorDetail("接管前须配置 env_file")
    if not (live or row).get("env_known") and not (row.get("environment_reviewed") is True or row.get("env_file")):
        raise ImportErrorDetail("额外环境变量未知，接管前须确认或配置 env_file")
    if row.get("env_file"):
        path = Path(row["env_file"]).expanduser().absolute()
        result = command([sys.executable, SCRIPTS / "tmux/env-file.py", "check", path])
        if result.returncode:
            raise ImportErrorDetail("env_file 须为当前用户拥有的 600 普通文件")
        row["env_file"] = str(path)


def demo_agent(launch):
    return len(launch) == 2 and Path(launch[0]).name.casefold().startswith("python") and (
        Path(launch[1]).resolve() == SCRIPTS / "tmux/demo-agent.py")


def session_processes(processes, row, ignore_pid=None, *, foreign=()):
    if row.get("record_path"):
        activity = catalog.Activity(processes)
        known = activity.holders(row)
        if row.get("resume_argv"):
            # The tmux server keeps its first new-session command in argv. It is
            # infrastructure, never the agent. Still retain actual open-file holders.
            known = [(proc, cwd) for proc, cwd in known
                     if Path(proc.executable).name != "tmux" or
                     row["record_path"] in activity.files.get(proc.pid, (None, []))[1]]
        assert_session_visible(row, activity, known, ignore_pid, foreign=foreign)
        return [proc for proc, _ in known if proc.pid != ignore_pid]
    matching = []
    demo = demo_agent(row["launch"])
    for proc in processes.list():
        vendor, launch, args = agent_args(proc)
        if vendor is None or proc.pid == ignore_pid or demo_agent(launch) != demo:
            continue
        _, files = processes.files(proc.pid)
        sid = live_session(vendor, proc, args, files)[0]
        if sid and sid.casefold() == row["session"].casefold():
            matching.append(proc)
        elif sid is None and vendor == row["vendor"]:
            # Recheck disappearance so a process that exited during lsof doesn't block the move.
            if any(other.pid == proc.pid and other.started == proc.started for other in processes.list()):
                raise ImportErrorDetail("有同类代理进程无法核实会话号，不能排除双开")
    return matching


def assert_session_visible(row, activity, holders, ignore_pid=None, *, foreign=()):
    # An agent in the same directory with an unidentified session may be this one.
    # 仅豁免同一个进程实例，终端、父进程或启动时间发生变化就不再匹配。
    known = {proc.pid for proc, _ in holders}
    for proc in activity.by_pid.values():
        if proc.pid in known or proc.pid == ignore_pid or proc in foreign:
            continue
        vendor, _, args = agent_args(proc)
        if vendor != row["vendor"] or explicit_session(vendor, args):
            continue
        cwd, files = activity.files.get(proc.pid, (None, ()))
        if cwd == row["cwd"] and not file_session(vendor, files):
            raise ImportErrorDetail("同一工作目录里还有一个会话，编号无法确认。请在原程序中关闭它再试。")


def load_session(row):
    vendor = row.get("vendor")
    if vendor not in VENDORS or not row.get("record_path"):
        raise ImportErrorDetail("找不到可续接的会话记录，请重新扫描。")
    try:
        fresh = catalog.read_at(vendor, row["record_path"], sid=row.get("session"))
    except catalog.SQL_ERRORS:
        fresh = None
    if not fresh or fresh["session"] != row.get("session") or fresh["cwd"] != row.get("cwd"):
        raise ImportErrorDetail("会话记录或工作目录已变化，请重新扫描。")
    return fresh


def session_in_use(row, processes):
    fresh = load_session(row)
    activity = catalog.Activity(processes)
    holders = activity.holders(fresh)
    status = activity.status(fresh, holders)
    if status["live"]:
        if status["location"] == "iterm":
            return "这段对话还开在 iTerm2，已跳过。可以重新查找标签，或关闭后再导入。"
        return session_options(status, None)[1]
    assert_session_visible(fresh, activity, holders)
    return None


def resume_closed(row, processes, store, tmux, progress=lambda _: None):
    progress("重查原会话是否已关闭")
    if reason := session_in_use(row, processes):
        return "SKIP", reason
    if not row.get("cwd") or not Path(row["cwd"]).is_dir():
        raise ImportErrorDetail("原工作文件夹已找不到，请重新扫描。")
    if row.get("env_names"):
        raise ImportErrorDetail("此会话用了额外设置，请在原程序里继续。")
    row["cmd"] = catalog_resume(row["vendor"], row["session"])
    if not row["cmd"]:
        raise ImportErrorDetail("会话编号无效，请重新扫描。")
    if tmux.session(row["key"]):
        raise ImportErrorDetail("同名终端已存在，请改一下名字再导入。")
    key, token = row["key"], uuid.uuid4().hex
    progress("登记成员")
    store.add(row, token)
    try:
        if reason := session_in_use(row, processes):
            store.remove(key, token)
            return "SKIP", reason
        progress("在软件里续接原对话")
        tmux.up(key, token)
        progress("等待续接后的对话准备好")

        def ready():
            current = tmux.owned(key, token)
            if not current:
                return False
            target = terminal_tty(current[1])
            holders = session_processes(processes, row)
            if any(proc.tty != target for proc in holders):
                raise ImportErrorDetail("发现原程序又打开了这段对话，已停止本次续接。")
            return bool(holders) and tmux.prompt(key, token, row["vendor"])

        if not asyncio.run(until(ready, 30)):
            raise ImportErrorDetail("30 秒内未能确认对话已打开。请检查对应程序已安装且可用，再试一次。")
        store.finish(key, token)
    except Exception as error:
        progress("撤回本次续接")
        failures = []
        for undo, detail in ((tmux.stop, "新终端未确认停止"), (store.remove, "登记未确认清除")):
            try:
                undo(key, token)
            except Exception:
                failures.append(detail)
        raise ImportErrorDetail(str(error) + "；" + ("；".join(failures) or "已撤回本次续接")) from error
    return "OK", "已在软件里接着这段对话"


def verify_source(row, current):
    for key in ("pid", "started", "session", "cwd", "vendor", "original_cmd"):
        value = current["cmd" if key == "original_cmd" else key]
        if row.get(key) != value:
            raise ImportErrorDetail("原代理的进程、命令、目录或会话号已变化，请重新扫描")
    if not current["foreground"] or current["process_count"] != 1:
        raise ImportErrorDetail("原代理须为所在标签唯一的前台代理")
    if row["cmd"] != resume_command(current["vendor"], current["launch"], current["args"], current["session"]):
        raise ImportErrorDetail("续接命令与当前代理不一致")


def alive(processes, pid, started):
    return any(proc.pid == pid and proc.started == started for proc in processes.list())


async def until(predicate, timeout):
    end = time.monotonic() + timeout
    while True:
        if predicate():
            return True
        if time.monotonic() >= end:
            return False
        await asyncio.sleep(0.2)


def is_shell(proc):
    shells = {"bash", "zsh", "fish", "sh", "dash", "ksh"}
    command = proc.cmd.split(None, 1)
    return bool(command) and Path(command[0]).name.lstrip("-") in shells and proc.pid == proc.pgid


def session_shell(procs, tty):
    """The shell iTerm started on a pty: its one process group leader whose parent is login(1).

    iTerm names the tty of each session and spawns its shell through login. Current macOS releases
    no longer return another process's startup environment, so the controlling terminal and the
    process tree are what prove which shell belongs to the registered session. Whether it is in
    the foreground is for the caller to decide: an agent in front leaves its shell behind.
    """
    leaders = [proc for proc in procs if proc.tty == tty and is_shell(proc)
               and any(parent.pid == proc.ppid and Path(parent.executable).name == "login" for parent in procs)]
    return leaders[0] if len(leaders) == 1 else None


def shell_ready(procs, tty):
    foreground = [proc for proc in procs if proc.tty == tty and proc.active]
    return bool(foreground) and all(is_shell(proc) for proc in foreground)


async def close_iterm_session(session, procs, tty, script, *, member=None, root=None):
    pids = sorted({proc.pid for proc in procs if proc.tty == tty}) if tty and tty != "??" else []
    try:
        recorded = record_iterm_close(pids, script, member=member, root=root)
    except OSError as error:
        raise KillAuditUnavailable("无法写入 iTerm2 关停审计") from error
    except ValueError as error:
        raise ImportErrorDetail("无法写入 iTerm2 关停审计") from error
    if not recorded:
        raise ImportErrorDetail("无法核实 iTerm2 关停审计的窗格进程")
    await session.async_close(force=True)


def restore_text(row, source):
    argv = [*source["launch"], *source["args"]]
    if explicit_session(row["vendor"], source["args"]) != row["session"]:
        argv = shlex.split(row["cmd"])
    if row.get("env_file"):
        argv = [sys.executable, str(SCRIPTS / "tmux/env-file.py"), "run", row["env_file"], *argv]
    return f"cd {shlex.quote(row['cwd'])} && {shlex.join(argv)}\r"


async def wait_original_prompt(row, terminal, processes, tty, timeout):
    from fleet_move import iterm_composer

    def owner():
        candidates = {proc.pid: proc for proc in processes.list() if proc.tty == tty and proc.active}
        workers = agent_workers(candidates.values(), agent_args)
        if len(workers) != 1:
            return None
        pid, vendor = next(iter(workers.items()))
        if vendor != row["vendor"]:
            return None
        proc = candidates[pid]
        if vendor == "claude":
            current = catalog.claude_current({pid: proc}).get(pid)
            if current and current[0] == row["session"]:
                return pid, proc.started
        elif codex_writers(proc, processes.files(pid)[1]) == {row["session"]}:
            return pid, proc.started
        return None

    async def ready():
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if terminal_tty(await terminal.source(row["iterm"])) != tty:
                return False
            observed = await asyncio.to_thread(owner)
            if observed and await iterm_composer(terminal, row) == "IDLE":
                if (terminal_tty(await terminal.source(row["iterm"])) == tty
                        and await asyncio.to_thread(owner) == observed):
                    return True
            await asyncio.sleep(min(0.4, max(0, end - time.monotonic())))
        return False

    try:
        return await asyncio.wait_for(ready(), timeout)
    except asyncio.TimeoutError:
        return False


RESTORE_UNCONFIRMED = "原标签续回未确认，需人工"


def alert_unconfirmed_restore(key):
    result = command([sys.executable, SCRIPTS / "relay/local-say.py",
                      "--from", "迁移告警", "--to", "负责人", "--",
                      f"{key}：{RESTORE_UNCONFIRMED}"])
    return result.returncode == 0


async def takeover(row, terminal, processes, store, tmux, progress=lambda _: None, *, registered=False):
    if registered:
        import fleet_move
    progress("核对原标签和会话")
    sid, key, pid, started = (row[name] for name in ("iterm", "key", "pid", "started"))
    tty = terminal_tty(await terminal.source(sid))
    current = await scan(terminal, processes, sid)
    if len(current) != 1:
        raise ImportErrorDetail("原标签没有唯一匹配的代理进程")
    source = current[0]
    verify_source(row, source)
    if row.get("source") == "session":
        if row.get("record_path"):
            load_session(row)
        if not ordinary_launch(source):
            raise ImportErrorDetail("原会话有额外的启动选项。请留在 iTerm2。")
        row["cmd"] = catalog_resume(source["vendor"], source["session"], source["launch"], args=source["args"])
        if not row["cmd"]:
            raise ImportErrorDetail("原标签缺少可续接的会话编号")
    if not registered:
        guard_environment(row, source)
    row["launch"] = source["launch"]
    if not any(proc.tty == tty and is_shell(proc) and not proc.active for proc in processes.list()):
        raise ImportErrorDetail("原标签没有可在代理退出后保留的交互 shell")
    if tmux.session(key):
        raise ImportErrorDetail("同名 tmux 会话已存在")
    if session_processes(processes, row, ignore_pid=pid):
        raise ImportErrorDetail("同一个会话号已在另一进程中运行")
    if registered:
        await fleet_move.source_idle(terminal, row, 0)
        try:
            check_kill_audit_writable(store.path.parent)
        except OSError as error:
            raise KillAuditUnavailable("无法写入关停审计，原标签保留") from error
    elif not composer_ready(row["vendor"], await terminal.screen(sid)):
        raise ImportErrorDetail("原代理输入区未就绪")
    token = uuid.uuid4().hex
    store.add(row, token)
    exit_sent = started_tmux = renamed = restored = published = False
    try:
        # Recheck the exact foreground process after the table write and immediately before input.
        again = await scan(terminal, processes, sid)
        if len(again) != 1 or terminal_tty(await terminal.source(sid)) != tty:
            raise ImportErrorDetail("原标签的进程或终端已变化")
        verify_source(row, again[0])
        if registered:
            await fleet_move.source_idle(terminal, row, 0)
        else:
            guard_environment(row, again[0])
        progress("等待原标签里的程序正常退出")
        exit_sent = True
        if registered and row["vendor"] == "codex":
            await terminal.send(sid, "/quit")
            await asyncio.sleep(0.3)
            if not re.search(r"(?m)^›\s*/quit\s*$", (await terminal.screen(sid)).replace("\0", " ")):
                raise ImportErrorDetail("原标签未显示本次退出命令")
            await terminal.send(sid, "\r")
        elif row["vendor"] in ("claude", "codex"):
            await terminal.send(sid, "/exit\r" if row["vendor"] == "claude" else "/quit\r")
        else:
            await terminal.send(sid, "\x03")
            await asyncio.sleep(0.2)
            if any(proc.pid == pid and proc.started == started and proc.active and proc.tty == tty
                   for proc in processes.list()):
                await terminal.send(sid, "\x03")
        def exited():
            if registered:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return True
                return False
            return not alive(processes, pid, started)

        if not await until(exited, 30):
            raise ImportErrorDetail("30 秒内原代理未退出")
        if session_processes(processes, row):
            raise ImportErrorDetail("同一个会话号仍在另一进程中运行")
        started_tmux = True
        progress("在软件里续接原对话")
        tmux.up(key, token)
        progress("等待续接后的对话准备好")

        def ready():
            target = tmux.prompt(key, token, row["vendor"])
            if not target:
                return False
            holders = session_processes(processes, row)
            if any(proc.tty != target for proc in holders):
                raise ImportErrorDetail("接管期间发现另一终端在运行同一会话")
            return bool(holders)

        if registered:
            offset = await fleet_move.accepted(row, tmux, token)
            owned = tmux.owned(key, token)
            holders = session_processes(processes, row)
            fleet_move.verify_running(row, owned, holders)
            progress("等待原会话回复 TMUX-OK")
            await fleet_move.ask_ack(row, tmux, token, offset)
            actual, permissions = fleet_move.resume_profile(row["vendor"], row["resume_argv"], row["session"], Path(row["record_path"]))
            if actual != row["resume_argv"] or permissions != row["permissions"]:
                raise ImportErrorDetail("验收回合的型号、推理档或权限与原配置不一致")
            if terminal_tty(await terminal.source(sid)) != tty or not shell_ready(processes.list(), tty):
                raise ImportErrorDetail("验收后原标签已变化")
            store.finish(key, token)
            published = True
            if terminal_tty(await terminal.source(sid)) != tty:
                raise ImportErrorDetail("验收后原标签已变化")
            snapshot = processes.list()
            if not shell_ready(snapshot, tty):
                raise ImportErrorDetail("验收后原标签已变化")
            await close_iterm_session(terminal.session(sid), snapshot, tty, __file__,
                                      member=key, root=store.path.parent)
            return
        if not await until(ready, 30):
            raise ImportErrorDetail("30 秒内未确认 tmux 中的续接代理和提示符")
        original_title = await terminal.title_format(sid)
        renamed = True
        await terminal.title(sid, f"{source['tab_name']} · 已移到软件")
        store.finish(key, token)
    except (Exception, asyncio.CancelledError) as error:
        rollback = []
        stopped = not started_tmux
        if started_tmux:
            try:
                tmux.stop(key, token)
                stopped = True
            except KillAuditUnavailable:
                if published and isinstance(error, KillAuditUnavailable):
                    # Both stop requests were refused before dispatch, after the destination was accepted.
                    progress("警告：关停审计无法写入，对话已搬到 tmux，原 iTerm2 标签保留")
                    return
                rollback.append("无法写入关停审计，本次 tmux 会话保留")
            except Exception:
                rollback.append("本次 tmux 会话未确认停止")
        if stopped or not published:
            progress("撤回这次搬入，检查原标签")
            try:
                store.remove(key, token)
            except Exception:
                rollback.append("接管登记未确认删除")
        if exit_sent and stopped:
            try:
                if not alive(processes, pid, started):
                    if terminal_tty(await terminal.source(sid)) != tty:
                        raise ImportErrorDetail("原标签已变化")
                    if not await until(lambda: not session_processes(processes, row), 5):
                        raise ImportErrorDetail("同一会话仍在运行")
                    if not await until(lambda: shell_ready(processes.list(), tty), 5):
                        raise ImportErrorDetail("原标签没有可安全输入的 shell")
                    if session_processes(processes, row):
                        raise ImportErrorDetail("同一会话仍在运行")
                    if registered and (terminal_tty(await terminal.source(sid)) != tty
                                       or not shell_ready(processes.list(), tty)):
                        raise ImportErrorDetail("原标签没有可安全输入的 shell")
                    restore = ("cd " + shlex.quote(row["cwd"]) + " && " + shlex.join(fleet_move.launcher(row)) + "\r"
                               if registered else restore_text(row, source))
                    await terminal.send(sid, restore)
                    if not registered:
                        if not await until(lambda: any(proc.tty == tty for proc in session_processes(processes, row)), 10):
                            raise ImportErrorDetail("原标签未确认恢复")
                        restored = True
                if registered:
                    restored = await wait_original_prompt(row, terminal, processes, tty,
                                                          max(180, row.get("move_wait", 0)))
            except Exception:
                if not registered:
                    rollback.append("原 iTerm2 标签未确认恢复")
        elif exit_sent:
            rollback.append("原 iTerm2 标签未恢复，避免双开")
        if registered and exit_sent and not restored:
            rollback.append(RESTORE_UNCONFIRMED)
            try:
                alerted = alert_unconfirmed_restore(key)
            except (OSError, subprocess.SubprocessError):
                alerted = False
            if not alerted:
                rollback.append("负责人告警写入失败")
        if renamed:
            try:
                await terminal.title(sid, original_title, literal=False)
            except Exception:
                rollback.append("原标签标题未确认恢复")
        detail = str(error) or type(error).__name__
        summary = "已回滚"
        if row.get("source") == "session":
            summary = "已放回原处" if restored else "已撤回搬入，原标签仍在"
        raise ImportErrorDetail(detail + "；" + ("；".join(rollback) if rollback else summary)) from error


def validate_member(row):
    if not isinstance(row.get("key"), str) or not re.fullmatch(r"[a-z0-9-]+", row["key"]):
        raise ImportErrorDetail("成员键格式无效")
    for field in ("name", "role"):
        if not isinstance(row.get(field), str) or not row[field].strip() or any(ord(ch) < 32 for ch in row[field]):
            raise ImportErrorDetail(f"缺少或无法使用 {field}")
    if row["role"] not in ROLES:
        raise ImportErrorDetail("成员角色无效")


def validate_row(row):
    validate_member(row)
    if not isinstance(row.get("iterm"), str) or not SESSION_ID.fullmatch(row["iterm"]):
        raise ImportErrorDetail("iTerm 会话号格式无效")
    if row["action"] == "takeover":
        if not all(row.get(field) for field in ("cwd", "session", "started", "pid", "cmd", "original_cmd", "vendor")):
            raise ImportErrorDetail("接管缺少进程、命令、目录或会话号，请重新扫描")
        guard_environment(row)


def recheck_waiting(row):
    return row.get("location") in ("terminal", "desktop", "other", "recent") and all(
        row.get(key) for key in ("record_path", "cwd", "session", "vendor"))


def apply(rows, dry_run=False, only=None, store=None, move=None, resume=None, register_session=None):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ImportErrorDetail("导入计划必须为 JSON 数组")
    result = []
    for source in rows:
        row = dict(source)
        key = row.get("key") or "?"
        try:
            if only and str(row.get("iterm") or "").casefold() != only.casefold():
                status, reason = "SKIP", "超出本次指定的 iTerm 会话"
            elif row.get("role") == "crew" and not row.get("captain"):
                status, reason = "SKIP", "请先为舰员选择舰长"
            elif adapter := desktop_row(row):
                validate_member(row)
                if row.get("action") != "desktop" or not adapter.valid_id(row.get("session")):
                    status, reason = "SKIP", "桌面版会话只登记，不接管"
                elif dry_run:
                    status, reason = "SKIP", "预演登记桌面会话"
                else:
                    store.add(row)
                    status, reason = "OK", f"已登记 {adapter.NAME} 桌面版会话"
            elif row.get("source") == "session" and row.get("action") in ("wait", "resume"):
                validate_member(row)
                if row["action"] == "wait" and (dry_run or not recheck_waiting(row)):
                    status, reason = "SKIP", row.get("reason") or "请先重新扫描这段会话"
                else:
                    status, reason = ("SKIP", "预演续接对话") if dry_run else resume(row)
            elif row.get("action") not in ("register", "takeover"):
                raise ImportErrorDetail("做法须为 register 或 takeover")
            elif row.get("live") is False:
                status, reason = "SKIP", "当前 iTerm2 扫描没有匹配"
            else:
                validate_row(row)
                if dry_run:
                    status, reason = "SKIP", f"预演 {row['action']}"
                elif row["action"] == "register":
                    if row.get("source") == "session":
                        register_session(row)
                    else:
                        store.add(row)
                    status, reason = "OK", "已登记 iTerm2 会话"
                else:
                    move(row)
                    status, reason = "OK", "已在 tmux 续接同一会话"
        except (ImportErrorDetail, OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
            status, reason = "ERR", " ".join(str(error).splitlines())
        result.append({"status": status, "key": key, "reason": reason})
    return result


def run_apply(rows, dry_run, only, progress=lambda _: None):
    if dry_run:
        return apply(rows, dry_run=True, only=only)
    if not os.environ.get("FLEET_HOME"):
        raise ImportErrorDetail("缺少环境变量 FLEET_HOME")
    # Serialize imports across workspaces for this user.
    path = Path(tempfile.gettempdir()) / f"fleet-import-{os.getuid()}.lock"
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        store = Store()
        def register(row):
            progress("核对 iTerm2 里的原会话")
            processes = Processes()
            current = next((proc for proc in processes.list()
                            if proc.pid == row.get("pid") and proc.started == row.get("started")), None)
            if not current or agent_args(current)[0] != row.get("vendor") or (
                    row.get("tty") and current.tty != row["tty"]):
                raise ImportErrorDetail("原 iTerm2 标签已变化，请重查")
            fresh = inspect(current, processes)
            if fresh["session"] != row.get("session"):
                raise ImportErrorDetail("原 iTerm2 标签里的会话已变化，请重查")
            progress("登记成员，原标签继续运行")
            store.add({**row, "original_cmd": shlex.join(fresh["launch"])})
        results = apply(rows, only=only, store=store, move=lambda row: with_iterm(
            lambda term: takeover(row, term, Processes(), store, Tmux(), progress), ITermControl),
            resume=lambda row: resume_closed(row, Processes(), store, Tmux(), progress), register_session=register)
        for result in results:
            notice = store.notices.get(result["key"])
            if notice and result["status"] == "OK":
                result["reason"] += "；" + notice
        return results


def read_json(path):
    return json.load(sys.stdin) if path == "-" else json.loads(Path(path).read_text(encoding="utf-8-sig"))


def existing_keys():
    home = os.environ.get("FLEET_HOME")
    if not home:
        return ()
    path = Path(os.environ.get("FLEET_TABLE") or Path(home) / "fleet-table.json")
    return read_json(path) if path.exists() else ()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    scanner = commands.add_parser("scan")
    scanner.add_argument("--iterm", help="只输出此完整的 iTerm 会话号")
    scanner.add_argument("--sessions", action="store_true", help="从本地会话记录找最近的对话")
    scanner.add_argument("--days", type=int, default=7)
    scanner.add_argument("--all", action="store_true", help="包括无界面启动的会话")
    scanner.add_argument("--iterm-api", action="store_true", help="用 iTerm2 Python API 关联标签")
    scanner.add_argument("--json", action="store_true")
    for action in ("from-table", "plan"):
        parser = commands.add_parser(action)
        parser.add_argument("file")
        parser.add_argument("--json", action="store_true")
        if action == "from-table":
            parser.add_argument("--sessions", action="store_true")
            parser.add_argument("--iterm-api", action="store_true")
    executor = commands.add_parser("apply")
    executor.add_argument("file")
    executor.add_argument("--iterm", help="只执行此完整的 iTerm 会话号")
    executor.add_argument("--dry-run", action="store_true")
    executor.add_argument("--json", action="store_true")
    executor.add_argument("--progress", action="store_true")
    focus = commands.add_parser("focus")
    focus.add_argument("iterm")
    args = cli.parse_args()
    try:
        if args.action == "focus":
            with_iterm(lambda terminal: terminal.focus(args.iterm), ITermControl)
            return 0
        if args.action == "apply":
            def progress(message):
                if args.progress:
                    print(f"PROGRESS {message}", flush=True)
            results = run_apply(read_json(args.file), args.dry_run, args.iterm, progress)
            if args.json:
                print(json.dumps(results, ensure_ascii=False))
            else:
                for row in results:
                    key = " ".join(str(row["key"]).split())
                    print(f"{row['status']} {key} {row['reason']}")
            return int(any(row["status"] == "ERR" for row in results))
        if args.action == "scan":
            if args.sessions:
                if args.days < 1 or args.iterm:
                    raise ImportErrorDetail("天数须为正整数；按会话扫描时不要指定 iTerm 标签")
                sessions = []
                cursor_ids = set()
                cutoff = time.time() - args.days * 86400
                for adapter in desktops.PROVIDERS.values():
                    if not fleet_features.allows_backend(adapter.BACKEND):
                        continue
                    try:
                        if adapter.BACKEND == "cursor-desktop":
                            sessions.extend(adapter.catalog(cutoff, known_ids=cursor_ids))
                        else:
                            sessions.extend(adapter.catalog(cutoff))
                    except adapter.READ_ERRORS as error:
                        print(f"{adapter.NAME} 桌面会话库暂时不可读：{error}", file=sys.stderr)
                indexed = {(r["vendor"], r["session"]): r for r in sessions}
                rows = list(sessions)
                for row in session_rows(args.days, args.all, args.iterm_api, desktop_cursor_ids=cursor_ids,
                                        warn=lambda warning: print(warning, file=sys.stderr)):
                    match = indexed.get((row.get("vendor"), row.get("session")))
                    if match is None:
                        rows.append(row)
                    elif not match.get("turns") and row.get("turns"):
                        match["turns"] = row["turns"]
            else:
                rows = with_iterm(lambda term: scan(term, Processes(), args.iterm))
        elif args.action == "from-table":
            table = read_json(args.file)
            rows = list(table_sessions(table, args.iterm_api)) if args.sessions else (
                from_table(table, with_iterm(lambda term: scan(term, Processes()))))
        else:
            rows = plan(read_json(args.file), existing_keys())
        for row in rows:
            if row.get("vendor") == "codex" and row.get("source") != "codex-desktop":
                command = row.get("original_cmd") or row.get("cmd")
                if not row.get("display_vendor") or vendor_label.codex_options(command):
                    row["display_vendor"] = vendor_label.identity({**row, "cmd": command})[0]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for row in rows:
                columns = ("title", "display_vendor", "session", "cwd", "entry_type", "modified", "turns", "location_name",
                           "tab_name", "pid", "action", "reason") if row.get("source") == "session" else (
                    "name", "display_vendor", "iterm", "session", "action", "reason", "session_reason")
                row.setdefault("display_vendor", row.get("vendor"))
                print(" | ".join(str(row.get(key) if row.get(key) is not None else "—") for key in columns))
        return 0
    except (ImportErrorDetail, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(f"ERR {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
