"""Resume the same Claude conversation inside its registered, unsplit iTerm tab."""
import asyncio
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time

import fleet_move as move
from fleet_reseat import with_model
from fleet_roster import read_table, save_table
from fleet_seat_result import Result, busy, failed, unsupported
from fleet_session_catalog import UUID

ITERM_ID = re.compile("(?i:" + UUID + ")")


def binding_reason(row):
    """Why a registered iTerm member cannot be reseated, or None when its binding fields are complete."""
    if not isinstance(row.get("iterm"), str) or not ITERM_ID.fullmatch(row["iterm"]):
        return "binding_required"
    if "import_token" in row or not move.session_binding.valid_id(row.get("agent_session") or row.get("session")):
        return "binding_required"
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return "binding_required"
    return None


async def idle(terminal, row, timeout):
    end = time.monotonic() + timeout
    while True:
        screen = await terminal.session(row["iterm"]).async_get_screen_contents()
        rows = [move.iterm_draft.cells(screen.line(i)) for i in range(screen.number_of_lines)]
        state = move.claude_composer.inspect(rows, report_rate_limit=False)[0]
        try:
            ready, _ = move.turn_idle(row, None)
        except move.BackgroundTask:
            return busy("background_task", row["seat"])
        if ready and state == "IDLE":
            return None
        reason = move.PromptBusy(state).reason
        if reason in ("draft", "interactive") or time.monotonic() >= end:
            return busy(reason, row["seat"])
        await asyncio.sleep(0.4)


class BindingChanged(ValueError):
    pass


async def switch(tools, terminal, path, saved, args):
    try:
        return await switch_bound(tools, terminal, path, saved, args)
    except BindingChanged:
        return failed("binding_changed")


async def switch_bound(tools, terminal, path, saved, args):
    processes = tools.Processes()
    try:
        tab = terminal.registered_session_id(saved["iterm"])
        if len(terminal.session(tab).tab.all_sessions) != 1:
            return unsupported("binding_required")
        tty = tools.terminal_tty(await terminal.source(tab))
    except tools.ImportErrorDetail:
        return unsupported("binding_required")

    def registered():
        table = read_table(path)[0]
        if table.get(args.key) != saved or any(k != args.key and isinstance(r, dict)
                and tools.same_iterm(r.get("iterm"), tab) for k, r in table.items()):
            raise BindingChanged
        try:
            move.session_binding.check_owner(table, args.key, source["session"])
        except ValueError as error:
            raise BindingChanged from error

    async def bound():
        try:
            unchanged = (terminal.registered_session_id(saved["iterm"]) == tab
                         and tools.terminal_tty(await terminal.source(tab)) == tty)
        except tools.ImportErrorDetail as error:
            raise BindingChanged from error
        if not unchanged:
            raise BindingChanged

    await bound()
    rows = await tools.scan(terminal, processes, tab)
    if len(rows) != 1 or rows[0]["vendor"] != "claude":
        return unsupported("binding_required")
    source = rows[0]
    sid, cwd, pid = (source[k] for k in ("session", "cwd", "pid"))
    expected = saved.get("agent_session") or saved.get("session")
    if (not expected or expected != sid or (saved.get("cwd") and saved["cwd"] != cwd)
            or not cwd or not os.path.isabs(cwd) or source["tty"] != tty):
        return failed("binding_changed")
    # The foreground Claude must be a child of the shell iTerm started on this session's tty.
    procs = processes.list()
    agents = [p for p in procs if p.pid == pid and p.started == source["started"]]
    shell = tools.session_shell(procs, tty)
    if len(agents) != 1 or shell is None or agents[0].ppid != shell.pid:
        return unsupported("binding_required")
    registered()
    if not source["foreground"]:
        return busy("not_foreground")
    record = move.record("claude", sid)
    try:
        argv, original = move.source_profile(pid, "claude", resolve_executable=True)
    except move.ProUnavailable:
        return failed("pro_unavailable")
    if not Path(argv[0]).is_absolute() or set(source["env_names"]) - {"CC_SEAT", "CLAUDE_CODE_OAUTH_TOKEN"}:
        return unsupported("binding_required")
    argv, _ = move.resume_profile("claude", argv, sid, record)
    row = dict(source, key=args.key, record_path=str(record), seat=original, resume_argv=argv)
    tools.load_session(row)
    holders = tools.session_processes(processes, row)
    if len(holders) != 1 or holders[0].pid != pid or holders[0].started != source["started"]:
        return failed("binding_changed")
    shells = [p for p in processes.list() if p.tty == tty and p.pid == holders[0].ppid and tools.is_shell(p)]
    if len(shells) != 1:
        return unsupported("binding_required")
    shell = shells[0]
    store = move.ExistingMember(path, args.key, saved, None, read_table, save_table)

    def publish(seat):
        updated = dict(saved, seat=seat)
        updated.pop("reseat_unverified", None)
        if updated != saved:
            store.replace(saved, updated)

    if original == args.seat:
        publish(original)
        return Result("ALREADY", "成员已在目标座位", original)
    skipped = await idle(terminal, row, args.wait)
    if skipped:
        return skipped
    if args.max_context is not None:
        usage = move.transcript.context("claude", record)
        if usage is None:
            return failed("verification_failed", original)
        if usage["used"] > args.max_context:
            return Result("SKIP_BIG", "当前上下文超过上限，已保留原座位", original)
    target_argv = with_model(argv, args.model)
    if args.seat == "pro":
        try:
            move.pro_token()
        except (ValueError, OSError):
            return failed("pro_unavailable", original)

    def shell_ready():
        active = [p for p in processes.list() if p.tty == tty and p.active]
        return len(active) == 1 and (active[0].pid, active[0].started) == (shell.pid, shell.started)

    async def launch(seat, command):
        await bound()
        registered()
        if tools.session_processes(processes, row) or not shell_ready():
            raise ValueError
        # Only the trusted launcher and an expiring private plan path enter shell history.
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "launch.json"
            plan.write_text(json.dumps(dict(home=str(Path.home()), cwd=cwd, argv=command, seat=seat)))
            plan.chmod(0o600)
            line = shlex.join([sys.executable, str(move.SCRIPTS / "tmux/member_launch.py"), "--iterm-plan", str(plan)])
            if not line.isprintable():
                raise ValueError
            await terminal.send(tab, line + "\r")
            end = time.monotonic() + 45
            while time.monotonic() < end:
                await bound()
                current = await tools.scan(terminal, processes, tab)
                if current:
                    if len(current) != 1:
                        raise ValueError
                    agent = current[0]
                    if (agent["vendor"], agent["session"], agent["cwd"], agent["foreground"]) != ("claude", sid, cwd, True):
                        raise ValueError
                    effective, observed = move.source_profile(agent["pid"], "claude", resolve_executable=True)
                    if effective != command or observed != seat:
                        raise ValueError
                    if not await idle(terminal, dict(row, pid=agent["pid"], seat=seat), 0):
                        owners = tools.session_processes(processes, row)
                        if len(owners) != 1 or (owners[0].pid, owners[0].started) != (agent["pid"], agent["started"]):
                            raise ValueError
                        await bound()
                        registered()
                        return
                elif not plan.exists() and shell_ready():
                    raise ValueError
                await asyncio.sleep(0.3)
            raise TimeoutError

    registered()
    await bound()
    current = await tools.scan(terminal, processes, tab)
    if len(current) != 1 or any(current[0].get(k) != source.get(k) for k in
                                ("session", "vendor", "pid", "started", "foreground", "cmd", "tty", "cwd")):
        return failed("binding_changed")
    skipped = await idle(terminal, row, 0)
    if skipped:
        return skipped
    try:
        await terminal.send(tab, "/exit\r")
        if not await tools.until(lambda: not tools.alive(processes, pid, source["started"]) and shell_ready(), 30):
            raise ValueError
        await launch(args.seat, target_argv)
        publish(args.seat)
        return Result("OK", "已在原标签核实同一会话与目标座位", args.seat)
    except Exception:
        # Never send another exit or start a second process in an ambiguous tab.
        try:
            await launch(original, argv)
            publish(original)
        except Exception:
            return failed("recovery_failed", recovery="unverified")
        return failed("startup_failed", original, "restored_original")
