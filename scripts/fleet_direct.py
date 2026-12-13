"""Bind a freshly opened native agent to its registered tmux member."""
import ctypes
import hmac
import os
from pathlib import Path
import re
import shlex
import struct
import sys
import time

from fleet_roster import agent_workers, member_vendor
import fleet_move as move


def safe_command(command):
    # Substitute the private-file reference before even the first roster/backup write.
    oauth = "CLAUDE_CODE_OAUTH_TOKEN"
    reference = '"$(cat "$HOME/.claude-pro-token")"'
    minimax = '"$(cat "$HOME/.local/share/minimax/api.key")"'
    def replace(match):
        name, value = match.group(1, 2)
        allowed = {oauth: (".claude-pro-token", reference), "MINIMAX_API_KEY": (".local/share/minimax/api.key", minimax)}
        if name in allowed:
            relative, canonical = allowed[name]
            # Shell references can use ~, $HOME or an absolute private file.
            expression = value.removeprefix('"').removesuffix('"')
            if expression.startswith("$(") and expression.endswith(")"):
                try:
                    words = shlex.split(expression[2:-1])
                except ValueError:
                    words = []
                if len(words) == 2 and words[0] in ("cat", "/bin/cat") and words[1] in {
                    root + "/" + relative for root in ("~", "$HOME", "${HOME}", str(Path.home()))
                }:
                    return name + "=" + canonical
        if value in ("$" + name, '"$' + name + '"', '"${' + name + '}"'):
            return match[0]
        if name == oauth:
            try:
                literal, = shlex.split(value)
                if hmac.compare_digest(literal.encode(), move.pro_token().encode()):
                    return name + "=" + reference
            except (ValueError, OSError):
                pass
        raise ValueError("启动命令含内联凭据，请使用私有凭据文件或 --env-file")

    pattern = r"""\b((?:[A-Za-z_][A-Za-z0-9_]*)?(?:TOKEN|API_KEY|PASSWORD|SECRET))=("?[$][(][^)]*[)]"?|'[^']*'|"[^"]*"|[^\s;&|]+)"""
    return re.sub(pattern, replace, command, flags=re.I)


def open_paths(pid):
    """Darwin libproc: inspect just this PID, without spawning repeated lsof processes."""
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    # proc_fdinfo is an int fd and a uint32 type. PROC_PIDLISTFDS returns bytes.
    size = lib.proc_pidinfo(pid, 1, 0, None, 0)
    if size <= 0:
        return []
    fds = ctypes.create_string_buffer(size + 256)
    size = lib.proc_pidinfo(pid, 1, 0, fds, len(fds))
    paths = []
    info = ctypes.create_string_buffer(4096)
    for fd, kind in struct.iter_unpack("=iI", fds.raw[:max(0, size)]):
        if kind != 1:  # PROX_FDTYPE_VNODE
            continue
        n = lib.proc_pidfdinfo(pid, fd, 2, info, len(info))  # PROC_PIDFDVNODEPATHINFO
        # vnode_fdinfowithpath ends in char vip_path[MAXPATHLEN] on macOS.
        if n >= 1024:
            paths.append(os.fsdecode(info.raw[n-1024:n].partition(b"\0")[0]))
    return paths


def live_id(tools, proc, vendor, files):
    if vendor == "claude":
        current = tools.catalog.claude_current({proc.pid: proc}).get(proc.pid)
        return current[0] if current else None
    from sessions.codex_cli import writer_records
    from sessions.iterm_process import process_codex_home
    home = process_codex_home(proc.pid)
    root = home / "sessions" if home else tools.catalog.roots()["codex"]
    ids, _ = writer_records(tools, root.resolve(), files)
    return next(iter(ids)) if len(ids) == 1 else None


def bind(tools, table, key, *, wait=0):
    saved = table.get(key)
    if (not isinstance(saved, dict) or saved.get("backend") != "tmux" or saved.get("import_token")
            or not saved.get("cmd") or saved.get("session", key) != key):
        raise ValueError("需要已登记的直接新开 tmux 成员")
    if saved.get("resume_argv"):
        return False
    tmux = tools.Tmux()

    def pane():
        result = tmux.call("list-panes", "-s", "-t", "=" + key + ":", "-F",
                           "#{pid}|#{session_name}|#{pane_id}|#{pane_tty}|#{pane_dead}|#{FLEET_DIRECT_ID}")
        fields = result.stdout.strip().split("|")
        if (result.returncode or len(result.stdout.splitlines()) != 1 or len(fields) != 6
                or fields[1] != key or fields[4] != "0"
                or (saved.get("direct_id") and fields[5] != saved["direct_id"])):
            raise ValueError("没有可核实的原启动窗格")
        return fields

    original = pane()
    tty = Path(original[3]).name
    processes = tools.Processes()
    listed = processes.list()
    workers = agent_workers(listed, tools.agent_args)
    candidates = [(p, workers.get(p.pid)) for p in listed if p.tty == tty]
    candidates = [(p, v) for p, v in candidates if v in ("claude", "codex")]
    if len(candidates) != 1:
        raise ValueError("窗格内尚无唯一的 Claude 或 Codex 进程")
    proc, vendor = candidates[0]
    expected = member_vendor(saved)
    if expected and vendor != expected:
        raise ValueError("登记的供应商与窗格进程不符")
    cwd, files = processes.files(proc.pid)
    sid = live_id(tools, proc, vendor, files)
    deadline = time.monotonic() + wait
    while not sid and time.monotonic() < deadline and sys.platform == "darwin":
        time.sleep(0.25)
        files = open_paths(proc.pid) if vendor == "codex" else []
        sid = live_id(tools, proc, vendor, files)
    if not move.session_binding.valid_id(sid):
        raise ValueError("尚未找到该进程唯一的代理会话号")
    if saved.get("agent_session") not in (None, sid):
        raise ValueError("窗格会话号与已有登记不一致")
    if not cwd or not Path(cwd).is_absolute():
        raise ValueError("无法确认启动目录")
    move.session_binding.check_owner(table, key, sid)
    argv, seat = move.source_profile(proc.pid, vendor, resolve_executable=True)
    if argv[:1] == [vendor] and Path(proc.executable).name == vendor and os.path.isabs(proc.executable):
        argv = [proc.executable, *argv[1:]]
    if not argv or not os.path.isabs(argv[0]):
        raise ValueError("无法确认代理可执行文件")
    resume, command = move.direct_launch(vendor, argv, sid, saved["cmd"], cwd)
    if (pane() != original or not any(p.pid == proc.pid and p.started == proc.started and p.tty == tty
                                      for p in processes.list())):
        raise ValueError("绑号期间窗格或进程已经变化")
    current_files = processes.files(proc.pid)[1] if vendor == "codex" else []
    if live_id(tools, proc, vendor, current_files) != sid:
        raise ValueError("绑号期间代理会话号已变化")
    saved.update(vendor=vendor, seat=seat, agent_session=sid, session=key, cwd=cwd, resume_argv=resume,
                 cmd=command, initial_process=[proc.pid, proc.started])
    return True
