"""Prove the calling iTerm window and resolve its registered member."""

import os
import re
import subprocess
from pathlib import Path

from fleet_roster import MemberError
from sessions import member_transcript as terminal

fleet_import = terminal.fleet_import
NO_TTY = ("", "??", "-")


def agent_ancestor(by_pid):
    caller = by_pid.get(os.getpid())
    if caller is None:
        raise MemberError("找不到调用命令的进程，请在 iTerm 标签内重试")
    tty = caller.tty
    pid, seen = caller.ppid, {caller.pid}
    while pid in by_pid and pid not in seen:
        seen.add(pid)
        proc = by_pid[pid]
        if proc.tty not in NO_TTY:
            if tty not in NO_TTY and tty != proc.tty:
                raise MemberError("调用进程与代理程序的控制终端不符，请在本标签内重试")
            tty = proc.tty
        vendor, _, arguments = fleet_import.agent_args(proc)
        if vendor:
            if proc.tty in NO_TTY:
                raise MemberError("找不到代理程序的控制终端，请在 iTerm 标签内重试")
            return proc, vendor, arguments
        pid = proc.ppid
    raise MemberError("没找到调用它的代理程序（Claude Code、Codex、Cursor）。 Run join from inside the agent session.")


def calling_agent():
    """Use the agent ancestor's controlling tty, even from a detached command shell."""
    try:
        processes = fleet_import.Processes()
        procs = processes.list()
        proc, vendor, arguments = agent_ancestor({proc.pid: proc for proc in procs})
        tabs = terminal.read_iterm_tabs_once()
        if not isinstance(tabs, list) or any(
            not isinstance(item, (list, tuple)) or len(item) != 2
            or not isinstance(item[0], str) or not re.fullmatch(fleet_import.UUID, item[0])
            or (item[1] is not None and not isinstance(item[1], str))
            for item in tabs
        ):
            raise MemberError("iTerm 窗口快照无法核实")
        live = [sid for sid, tty in tabs if tty == proc.tty]
        if len(live) != 1 or sum(terminal.windows_match(live[0], sid) for sid, _ in tabs) != 1:
            raise MemberError("找不到当前窗口的唯一终端，请在本标签内重试")
        cwd, files = processes.files(proc.pid)
        proof, name = fleet_import.live_session(vendor, proc, arguments, files)
        session = proof
        thread = os.environ.get("CODEX_THREAD_ID", "")
        if vendor == "codex" and re.fullmatch(fleet_import.UUID, thread):
            session = thread
            if session_id(thread) in process_sessions(fleet_import, vendor, proc, arguments, files):
                proof = thread
        return dict(iterm=live[0], tty=proc.tty, vendor=vendor, session=session, proof=proof,
                    name=name, cwd=cwd, cmd=vendor, process_iterm=terminal.process_iterm_session(proc.pid),
                    tabs=tabs, procs=procs, processes=processes)
    except (OSError, ValueError, subprocess.SubprocessError, fleet_import.ImportErrorDetail) as error:
        raise MemberError("无法核实当前 iTerm 窗口和代理进程，请在本标签内重试") from error


def session_id(value):
    # UUIDs may be printed in either case. Other providers can use opaque chat IDs.
    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        return value.lower()
    return value


def process_sessions(tools, vendor, proc, args, files):
    if vendor == "codex":
        # A process can open more threads after launch. Its resume argument can be stale.
        threads = {session_id(tools.file_session(vendor, [f])) for f in files
                   if f.endswith(".jsonl") and Path(f).name.startswith("rollout-")}
        threads.discard(None)
        if threads:
            return threads
    session, _ = tools.live_session(vendor, proc, args, files)
    return {session_id(session)} if session else set()


def verify_released(old_tabs, agent):
    """Allow a resumed conversation to move only after its former tab released it."""
    if not old_tabs:
        return
    from sessions.member_activity import cursor_wrapper

    unknown = MemberError(
        "无法核实旧窗口的会话，请检查旧窗口后重试。",
        "Could not verify the old window's session. Check it and try again.",
    )
    if len(old_tabs) != 1 or not old_tabs[0][1]:
        raise unknown
    old_tab, tty = old_tabs[0]
    processes = agent["processes"]
    procs = [proc for proc in agent["procs"] if proc.tty == tty]
    if not procs:
        raise unknown
    proof = session_id(agent["proof"])
    try:
        current = (fleet_import.catalog.claude_current({p.pid: p for p in procs})
                   if agent["vendor"] == "claude" else {})
        launchers, identified_parents = set(), set()
        unidentified = False
        for proc in procs:
            if agent["vendor"] == "cursor-agent" and cursor_wrapper(proc):
                launchers.add(proc.pid)
                continue
            launch = ()
            if proc.pid in current:
                sessions = {session_id(current[proc.pid][0])}
            else:
                vendor, launch, args = fleet_import.agent_args(proc)
                if vendor != agent["vendor"]:
                    continue
                _, files = processes.files(proc.pid)
                sessions = process_sessions(fleet_import, vendor, proc, args, files)
            if proof in sessions:
                raise MemberError(
                    f"旧窗口 {old_tab[:8]} 仍在运行同一会话，请先关闭其中一处。",
                    "The old window is still running this session. Close one copy first.",
                )
            if sessions:
                identified_parents.add(proc.ppid)
            elif len(launch) > 1:
                launchers.add(proc.pid)
            else:
                unidentified = True
        # A CLI launcher may leave all session evidence on its child.
        if unidentified or launchers - identified_parents:
            raise unknown
    except (OSError, ValueError, subprocess.SubprocessError, fleet_import.ImportErrorDetail) as error:
        raise unknown from error


def registered_session(row):
    return session_id(row.get("agent_session") or (row.get("session") if row.get("iterm") else None))


def identify_member(members, agent, *, key=None, matter=False):
    """Resolve a proved tab inside the roster lock. Return the owner and whether its tab was restored."""
    if key is not None and key not in members:
        raise MemberError(f"找不到已登记成员：{key}")

    live = agent["iterm"]
    initial = agent["process_iterm"]
    direct, restored, sessions, mentioned = [], [], [], []
    old_windows = {}
    proof = session_id(agent["proof"])
    session = session_id(agent["session"])
    for member, row in members.items():
        saved = row.get("iterm")
        recorded = registered_session(row)
        if proof and recorded == proof:
            sessions.append(member)
        if session and recorded == session:
            mentioned.append(member)
        if not saved or row.get("backend") not in (None, "iterm"):
            continue
        old_tabs = [(sid, tty) for sid, tty in agent["tabs"] if terminal.windows_match(saved, sid)]
        old_windows[member] = old_tabs
        if terminal.windows_match(saved, live):
            if len(old_tabs) != 1:
                raise MemberError("名册窗号对应多个 iTerm 窗口")
            direct.append(member)
        elif terminal.windows_match(saved, initial):
            if not old_tabs:
                restored.append(member)
            elif any(not tty for _, tty in old_tabs):
                raise MemberError("无法核实旧窗口的终端")

    if restored:
        # The old id comes from the caller's agent process, and must not
        # identify a process still running on another controlling terminal.
        ttys = terminal._env_ttys(initial, terminal.process_tabs(agent["procs"]))
        if ttys - {agent["tty"]}:
            raise MemberError("旧窗号对应多个终端，无法核实当前成员")

    owners = set(direct + restored + sessions)
    if len(owners) > 1:
        if direct and owners - set(direct):
            occupied = ", ".join(direct)
            raise MemberError(f"当前窗口已登记在 {occupied} 名下，请核对窗口。",
                              f"This window is registered to {occupied}. Check the tab.")
        raise MemberError("当前窗口或会话对应多个成员，请核对清单")
    owner = next(iter(owners), None)
    if set(mentioned) - {owner}:
        raise MemberError("当前代理报出的会话号与成员登记冲突")
    if key is not None and owner != key:
        raise MemberError(f"成员 {key} 与当前终端或代理进程不符")
    if owner is None:
        return None, False

    row = members[owner]
    if "import_token" in row:
        raise MemberError(f"成员 {owner} 尚未完成登记")
    if owner not in old_windows:
        raise MemberError(f"会话已登记在 {owner} 名下，无法从 iTerm 换号。",
                          f"Session owned by {owner} has no iTerm binding.")
    if matter and registered_session(row) and session and registered_session(row) != session:
        raise MemberError("当前会话未唯一绑定成员，请先在本标签 join")
    if owner not in direct and owner not in restored:
        verify_released(old_windows[owner], agent)
    return owner, owner in restored


def stage_rebind(table, key, live):
    old = table[key]["iterm"]
    result = terminal.stage_iterm_window(table, key, old, live)
    if result not in ("unchanged", "moved"):
        raise MemberError("当前窗口的成员登记无法改绑")
    return old if result == "moved" else None
