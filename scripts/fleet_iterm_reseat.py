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
from fleet_reseat import verification_failure, with_model
from fleet_roster import member_vendor, read_table, save_table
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


class TrustNotConfirmed(Exception):
    """信任框或选中项未核实，禁止继续输入。"""


def screen_lines(text):
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def scheduled_exit_menu(text):
    return screen_lines(text)[-4:] == [
        "❯ 1. Exit and stop tasks", "2. Move to background and exit", "3. Stay",
        "Enter to confirm · Esc to cancel",
    ]


def home_trust_choice(text):
    lines = screen_lines(text)
    # 标题可折行。只认紧贴两项和确认提示的标题，忽略上方残留的命令与光标。
    notice = "This is your home folder, so Yes lasts for this session only."
    if (len(lines) < 4 or lines[-1].casefold() != "enter to confirm · esc to cancel"
            or not " ".join(lines[-3 - len(notice.split()):-3]).endswith(notice)):
        return None
    options = lines[-3:-1]
    if options == ["❯ No, exit", "Yes, I trust this folder"]:
        return "no"
    if options == ["No, exit", "❯ Yes, I trust this folder"]:
        return "yes"
    return None


async def screen_text(terminal, tab):
    """Visible screen text. iTerm leaves NUL in otherwise blank cells."""
    screen = await terminal.session(tab).async_get_screen_contents()
    return "\n".join(screen.line(index).string.replace("\x00", " ")
                     for index in range(screen.number_of_lines))


async def other_member_foregrounds(tools, terminal, processes, table, key, own_tab):
    """只放行本次核实属于另一位成员的完整前台进程实例。"""
    procs = processes.list()
    proven = set()
    for other, row in table.items():
        if other == key or not isinstance(other, str) or other.startswith("_") or not isinstance(row, dict):
            continue
        iterm_id = row.get("iterm")
        if (not isinstance(iterm_id, str) or not iterm_id or "import_token" in row
                or row.get("backend", "iterm") != "iterm" or member_vendor(row) != "claude"
                or row.get("cwd") not in (None, table[key]["cwd"])):
            continue
        try:
            pane = terminal.registered_session_id(iterm_id)
            live = terminal.session(pane)
            if pane == own_tab or live.tab is None or len(live.tab.all_sessions) != 1:
                continue
            if any(k != other and isinstance(r, dict) and tools.same_iterm(r.get("iterm"), pane)
                   for k, r in table.items()):
                continue
            tty = tools.terminal_tty(await terminal.source(pane))
        except tools.ImportErrorDetail:
            continue
        shell = tools.session_shell(procs, tty)
        if shell is None:
            continue
        children = [proc for proc in procs if proc.tty == tty and proc.ppid == shell.pid and proc.active]
        if len(children) == 1 and tools.agent_args(children[0])[0] == "claude":
            proven.add(children[0])
    return proven


async def switch(tools, terminal, path, saved, args):
    try:
        return await switch_bound(tools, terminal, path, saved, args)
    except BindingChanged:
        return failed("binding_changed")


async def switch_bound(tools, terminal, path, saved, args):
    processes = tools.Processes()
    try:
        tab = terminal.registered_session_id(saved["iterm"])
        live = terminal.session(tab)
        if live.tab is None or len(live.tab.all_sessions) != 1:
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
        return table

    async def bound():
        try:
            live = terminal.session(tab)
            unchanged = (terminal.registered_session_id(saved["iterm"]) == tab
                         and live.tab is not None and len(live.tab.all_sessions) == 1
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
    store = move.ExistingMember(path, args.key, saved, None, read_table, save_table)
    origin = move.iterm_launch_origin(store, sid, pid, source["started"])
    original_argv = argv
    argv, _ = move.resume_profile("claude", argv, sid, record, origin=origin)
    row = dict(source, key=args.key, record_path=str(record), seat=original, resume_argv=argv)
    tools.load_session(row)

    async def holders():
        table = registered()
        foreign = await other_member_foregrounds(tools, terminal, processes, table, args.key, tab)
        found = tools.session_processes(processes, row, foreign=foreign)
        if foreign and registered() != table:
            raise BindingChanged
        return found

    def verify_instance(agent, *, require_status=True):
        current_pid = agent["pid"]
        directory, files = processes.files(current_pid)
        if directory != cwd or any(
                tools.file_session("claude", [name]) not in (None, sid)
                for name in files if name.endswith(".jsonl")):
            raise BindingChanged
        if not require_status:
            # 新进程确认信任前可能还没写状态文件。已存在的记录必须通过完整核验。
            try:
                move.claude_status_path(current_pid).lstat()
            except FileNotFoundError:
                return
        if move.claude_status_session(current_pid, agent["started"]) != sid:
            raise BindingChanged

    async def verify_holder(agent, *, require_status=True):
        found = await holders()
        if len(found) != 1:
            raise BindingChanged
        proc = found[0]
        if not proc.active or (proc.pid, proc.started, proc.tty, proc.ppid) != (
                agent["pid"], agent["started"], tty, shell.pid):
            raise BindingChanged
        verify_instance(agent, require_status=require_status)

    await verify_holder(source)

    def publish(seat):
        updated = dict(saved, seat=seat)
        updated.pop("reseat_unverified", None)
        if updated != saved:
            store.replace(saved, updated)

    pending = saved.get("reseat_unverified")
    if original != args.seat or pending:
        skipped = await idle(terminal, row, args.wait if original != args.seat else 0)
        if skipped:
            return skipped
    if original == args.seat:
        if pending:
            # 信任框超时后，启动参数只能证明启动过，不能证明已完成续接。
            await verify_holder(source)
            await bound()
            registered()
        publish(original)
        return Result("ALREADY", "成员已在目标座位", original)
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
        return (len(active) == 1 and tools.is_shell(active[0])
                and (active[0].pid, active[0].started) == (shell.pid, shell.started))

    async def before_key(agent, command, seat, *, trust=None, tasks=False):
        """读屏可能跨过一次重绘或换窗。发送前重新核实登记、终端和前台进程。"""
        await verify_holder(agent, require_status=trust is None)
        current = await tools.scan(terminal, processes, tab)
        fields = ("session", "vendor", "pid", "started", "foreground", "cmd", "tty", "cwd")
        if len(current) != 1 or any(current[0].get(k) != agent.get(k) for k in fields):
            raise BindingChanged
        if trust and home_trust_choice(await screen_text(terminal, tab)) != trust:
            return False
        if tasks and not scheduled_exit_menu(await screen_text(terminal, tab)):
            return False
        verify_instance(agent, require_status=trust is None)
        await bound()
        procs = processes.list()
        parent = tools.session_shell(procs, tty)
        active = [p for p in procs if p.tty == tty and p.active]
        if (parent is None or (parent.pid, parent.started) != (shell.pid, shell.started)
                or len(active) != 1 or active[0].ppid != shell.pid
                or (active[0].pid, active[0].started) != (agent["pid"], agent["started"])
                or tools.agent_args(active[0])[0] != "claude"
                or move.source_profile(agent["pid"], "claude", resolve_executable=True) != (command, seat)):
            raise BindingChanged
        registered()
        return True

    async def confirm_trust(agent, command, seat):
        if not await before_key(agent, command, seat, trust="no"):
            return False
        await terminal.send(tab, "\x1b[B")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            choice = home_trust_choice(await screen_text(terminal, tab))
            if choice == "yes" and await before_key(agent, command, seat, trust="yes"):
                await terminal.send(tab, "\r")
                return True
            await asyncio.sleep(0.25)
        raise TrustNotConfirmed

    async def require_free_shell():
        await bound()
        registered()
        if await holders() or not shell_ready():
            raise BindingChanged

    async def launch(seat, command):
        home = Path(cwd).resolve() == Path.home().resolve()
        trust_sent = False
        # Only the trusted launcher and an expiring private plan path enter shell history.
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "launch.json"
            plan.write_text(json.dumps(dict(home=str(Path.home()), cwd=cwd, argv=command, seat=seat)))
            plan.chmod(0o600)
            line = shlex.join([sys.executable, str(move.SCRIPTS / "tmux/member_launch.py"), "--iterm-plan", str(plan)])
            if not line.isprintable():
                raise ValueError
            await bound()
            registered()
            if not shell_ready():
                raise BindingChanged
            await terminal.send(tab, line + "\r")
            end = time.monotonic() + 45
            while time.monotonic() < end:
                await bound()
                current = await tools.scan(terminal, processes, tab)
                if current:
                    if len(current) != 1:
                        raise BindingChanged
                    agent = current[0]
                    if (agent["vendor"], agent["session"], agent["cwd"], agent["tty"], agent["foreground"]) != (
                            "claude", sid, cwd, tty, True):
                        raise BindingChanged
                    effective, observed = move.source_profile(agent["pid"], "claude", resolve_executable=True)
                    if effective != command or observed != seat:
                        raise BindingChanged
                    rested = await idle(terminal, dict(row, pid=agent["pid"], started=agent["started"], seat=seat), 0)
                    if not rested:
                        await verify_holder(agent)
                        await bound()
                        registered()
                        return
                    if (home and not trust_sent
                            and home_trust_choice(await screen_text(terminal, tab)) == "no"):
                        if command[1:3] != ["--resume", sid]:
                            raise BindingChanged
                        trust_sent = await confirm_trust(agent, command, seat)
                elif not plan.exists() and shell_ready():
                    raise ValueError
                await asyncio.sleep(0.3)
            raise TimeoutError

    registered()
    await bound()
    skipped = await idle(terminal, row, 0)
    if skipped:
        return skipped

    async def wait_exit():
        end = time.monotonic() + 30
        stayed = False
        while time.monotonic() < end:
            await bound()
            if not tools.alive(processes, pid, source["started"]):
                if stayed:
                    raise BindingChanged
                if shell_ready():
                    return None
                await asyncio.sleep(0.3)
                continue
            try:
                text = await screen_text(terminal, tab)
            except Exception:
                # 读屏过程中正常退出，下一轮仍须核实原登录 shell。
                if not tools.alive(processes, pid, source["started"]):
                    continue
                raise
            if scheduled_exit_menu(text):
                if not stayed and await before_key(source, original_argv, original, tasks=True):
                    await terminal.send(tab, "3")
                    stayed = True
                else:
                    await asyncio.sleep(0.3)
                continue
            if stayed and not await idle(terminal, row, 0):
                await before_key(source, original_argv, original)
                return busy("scheduled_task", original)
            await asyncio.sleep(0.3)
        raise ValueError("未确认原程序退出或回到空闲，未重新启动")

    await before_key(source, original_argv, original)
    # 退出请求可能已送达。只有确认留在原会话或重新核实座位后才能报告座位。
    try:
        await terminal.send(tab, "/exit\r")
        stayed = await wait_exit()
        if stayed:
            return stayed
        await require_free_shell()
    except BindingChanged:
        return failed("binding_changed", recovery="unverified")
    except (Exception, asyncio.CancelledError) as error:
        return verification_failure(error, recovery="unverified")
    try:
        await launch(args.seat, target_argv)
        publish(args.seat)
        return Result("OK", "已在原标签核实同一会话与目标座位", args.seat)
    except BindingChanged:
        return failed("binding_changed", recovery="unverified")
    except asyncio.CancelledError as error:
        return verification_failure(error, recovery="unverified")
    except TrustNotConfirmed:
        # 原进程已经退出，新进程仍在信任框，原座位也不能算已核实。
        return failed("startup_failed", recovery="unverified")
    except Exception:
        # Never send another exit or start a second process in an ambiguous tab.
        try:
            await require_free_shell()
            await launch(original, argv)
            publish(original)
        except (Exception, asyncio.CancelledError):
            return failed("recovery_failed", recovery="unverified")
        return failed("startup_failed", original, "restored_original")
