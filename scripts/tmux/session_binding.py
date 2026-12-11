"""Follow a registered Claude pane across /clear, including a later cold restart."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
from uuid import UUID

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_roster import MemberError, agent_workers, atomic_write, launch_family, member_vendor, read_table, save_table
from sessions.agents import AGENTS, effective_vendor


def valid_id(sid):
    try:
        return isinstance(sid, str) and str(UUID(sid)) == sid.lower()
    except ValueError:
        return False


def _clear_hook(command):
    return {"hooks": {"SessionStart": [{"matcher": "clear", "hooks": [
        {"type": "command", "command": command}]}]}}


def hook_settings():
    command = shlex.join(["python3", str(Path(__file__).resolve())])
    return json.dumps(_clear_hook(command), separators=(",", ":"))


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate setting")
    return fields


def without_clear_hook(argv):
    """The launcher appends one private setting after the member's own arguments."""
    if argv[-2:-1] != ["--settings"]:
        return argv
    try:
        settings = json.loads(argv[-1], object_pairs_hook=_unique_fields)
        command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        if not isinstance(command, str) or settings != _clear_hook(command):
            return argv
        words = shlex.split(command)
        if len(words) != 2 or words[0] != "python3" or command != shlex.join(words):
            return argv
        hook = Path(words[1])
        if (not hook.is_absolute() or hook.parts[-2:] != ("tmux", "session_binding.py")
                or hook != hook.resolve() or not hook.is_file() or not hook.with_name("member_launch.py").is_file()
                or not (hook.parents[1] / "fleet-member.py").is_file()):
            return argv
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        return argv
    return argv[:-2]


def journal(home, key):
    if not re.fullmatch(r"[a-z0-9-]+", key):
        raise ValueError("成员键无效")
    return Path(home) / ".tmux-sessions" / (key + ".json")


def history(path):
    try:
        ids = json.loads(path.read_bytes())
    except FileNotFoundError:
        return []
    if not isinstance(ids, list) or not ids or not all(valid_id(sid) for sid in ids):
        raise ValueError("清会话记录无效")
    return ids


def record_clear(event):
    # Only this pane's launcher installs this synchronous hook. It records IDs
    # while Claude still owns the terminal, before the PID record can disappear.
    if event.get("hook_event_name") != "SessionStart" or event.get("source") != "clear":
        return
    sid = event["session_id"]
    origin = os.environ.get("FLEET_CLAUDE_RESUMED_FROM")
    if not origin:
        home, key = os.environ["FLEET_HOME"], os.environ["FLEET_MEMBER_KEY"]
        table, _ = read_table(Path(os.environ.get("FLEET_TABLE") or Path(home) / "fleet-table.json"))
        row = table.get(key, {})
        if not os.environ.get("FLEET_DIRECT_ID") or row.get("direct_id") != os.environ["FLEET_DIRECT_ID"]:
            return
        origin = row.get("agent_session")
        if not origin:
            return
    if not valid_id(sid) or not valid_id(origin):
        raise ValueError("清会话号无效")
    path = journal(os.environ["FLEET_HOME"], os.environ["FLEET_MEMBER_KEY"])
    ids = history(path)
    if origin not in ids:
        ids = [origin]
    if ids[-1] != sid:
        ids.append(sid)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        atomic_write(path, json.dumps(ids).encode())


def follows(key, row):
    return (row.get("backend") == "tmux" and member_vendor(row) == "claude"
            and (row.get("session") or key) == key and not row.get("import_token")
            and valid_id(row.get("agent_session")) and isinstance(row.get("resume_argv"), list))


def session_owner(table, key, sid):
    """The other member that already registers sid, or None."""
    for other, item in table.items():
        if other and not other.startswith("_") and other != key and isinstance(item, dict):
            registered = item.get("agent_session") or (item.get("session") if item.get("iterm") else None)
            if isinstance(registered, str) and registered.lower() == sid.lower():
                return other
    return None


def check_owner(table, key, sid):
    owner = session_owner(table, key, sid)
    if owner:
        raise ValueError(f"会话已登记在 {owner} 名下，无法给 {key} 换号")


# Every vendor names its session id after its own resume flags; one list so none is missed.
SESSION_FLAGS = tuple(sorted({flag for agent in AGENTS.values() for flag in agent.resume}))
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def session_argument(argv, sid):
    """Offset of the token naming sid after a session flag, or -1 when the arguments do not name it."""
    if not isinstance(argv, list):
        return -1
    for offset, word in enumerate(argv):
        if not isinstance(word, str):
            continue
        flag, equals, value = word.partition("=")
        if flag not in SESSION_FLAGS:
            continue
        if equals and value == sid:
            return offset
        if not equals and argv[offset + 1:offset + 2] == [sid]:
            return offset + 1
    return -1


def replace_session(argv, old, new):
    """The same launch arguments naming new instead of old; every other parameter stays in place."""
    offset = session_argument(argv, old)
    if offset < 0:
        raise ValueError("登记的续接参数与会话号不一致")
    replaced = list(argv)
    if replaced[offset] == old:
        replaced[offset] = new
    else:
        replaced[offset] = replaced[offset].partition("=")[0] + "=" + new
    return replaced


def update(table, key, sid):
    row = table[key]
    if not follows(key, row) or not valid_id(sid):
        raise ValueError("无法核实成员的续接登记")
    check_owner(table, key, sid)
    argv = row["resume_argv"]
    if len(argv) < 3 or argv[1] != "--resume" or session_argument(argv, row.get("agent_session")) != 2:
        raise ValueError("登记的续接参数与会话号不一致")
    if argv[2] == sid:
        return False
    row["agent_session"] = sid
    row["resume_argv"] = replace_session(argv, argv[2], sid)
    if row.get("cmd") == shlex.join(argv):
        row["cmd"] = shlex.join(row["resume_argv"])
    return True


def rebound_argv(row, argv, old, new, *, first_agy=False):
    """Two launchers can resume without having the old id in their original argv."""
    program = Path(argv[0]).name
    if session_argument(argv, old) >= 0:
        if program in AGENTS:
            flags = [word.partition("=")[0] for word in argv[1:] if word.partition("=")[0] in SESSION_FLAGS]
            if len(flags) != 1 or flags[0] not in AGENTS[program].resume:
                raise ValueError("续接参数含多个会话或厂商不匹配")
        return replace_session(argv, old, new)
    if (first_agy and launch_family(shlex.join(argv)) == "agy"
            and not any(word.partition("=")[0] in SESSION_FLAGS for word in argv[1:])):
        return [*argv, "--conversation", new]
    if (program == "opencode" and argv[1:4] == ["mini", "--standalone", "--model"]
            and len(argv) == 5 and re.fullmatch(r"[\w./-]+", argv[4]) and new.startswith("ses_")):
        return [*argv, "--session", new]
    if program == "cursor-crew" and row.get("cwd"):
        from steward.cursor_restart import chat_id, wrapper_command
        cwd = Path(row["cwd"])
        if not cwd.is_absolute():
            raise ValueError("无法核实工作目录")
        wrapper_command(argv, cwd)
        if chat_id(Path.home() / "fleet-data/crew/cursor-chats" / (cwd.name + ".json"), cwd) == new:
            # cursor-crew resumes by workspace. Replaying --new would rotate again.
            return [word for word in argv if word != "--new"]
    raise ValueError("登记的续接参数与会话号不一致")


def agy_registration(key, row, session=None):
    """Fingerprint the seat observed before notifying it, without persisting its command line."""
    backend = row.get("backend") or ("iterm" if row.get("iterm") else None)
    if (backend not in ("tmux", "iterm") or row.get("auto_handoff") is not True
            or row.get("role") == "secretary" or "import_token" in row
            or effective_vendor(member_vendor(row) or launch_family(row.get("cmd")), row=row) != "agy"):
        return None
    cmd, argv = row.get("cmd"), row.get("resume_argv")
    if session and isinstance(argv, list) and all(isinstance(word, str) for word in argv):
        # A successful bind can pin or replace this one argument. The seat identity survives a crash after save_table.
        offset = session_argument(argv, session)
        if offset > 0 and (argv[offset] == "--conversation=" + session or argv[offset - 1] == "--conversation"):
            first = offset - 1 if argv[offset] == session else offset
            normalized = argv[:first] + argv[offset + 1:]
            cmd = shlex.join(normalized) if cmd == shlex.join(argv) else cmd
            argv = normalized
    fields = ("session", "iterm", "cwd", "seat", "role", "vendor", "direct_id")
    identity = [key, backend, cmd, argv, *(row.get(k) for k in fields)]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def bind_verified_agy(path, key, old_sid, new_sid, registration, confirm):
    """First binding after a native handoff. Recheck the live new record while holding the roster lock."""
    if (not registration or not callable(confirm) or not valid_id(old_sid) or not valid_id(new_sid)
            or old_sid.lower() == new_sid.lower()):
        return "invalid"
    return _rebind(path, key, old_sid, new_sid, registration, confirm)


def bind_first_session(path, key, old_sid, new_sid, confirm):
    """First binding for a seat whose row never named a session. Recheck the handoff while holding the roster lock."""
    if not callable(confirm) or not isinstance(old_sid, str) or not old_sid:
        return "invalid"
    return _rebind(path, key, old_sid, new_sid, first=confirm)


def align_observed(path, key, old_sid, new_sid, confirm):
    """Align one live external session change under the roster lock.

    confirm(row) must still prove this pane and this new session while the lock is held.
    A registration that no longer names old_sid is left untouched.
    """
    path = Path(path)
    if (not callable(confirm) or not valid_id(old_sid) or not valid_id(new_sid)
            or old_sid.lower() == new_sid.lower()):
        return "invalid"
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table, previous = read_table(path)
        except MemberError as error:
            raise ValueError(str(error)) from error
        row = table.get(key)
        if not isinstance(row, dict) or row.get("import_token"):
            return "stale"
        registered = row.get("agent_session")
        if registered == new_sid:
            return "unchanged"
        if registered != old_sid:
            return "stale"
        if session_owner(table, key, new_sid):
            return "owned"
        if not confirm(row):
            return "unverified"
        argv = row.get("resume_argv")
        replaced = None
        if argv:
            if not isinstance(argv, list) or not all(isinstance(word, str) for word in argv):
                return "argv"
            try:
                replaced = rebound_argv(row, argv, old_sid, new_sid)
            except (ValueError, OSError):
                return "argv"
        row["agent_session"] = new_sid
        if replaced is not None:
            row["resume_argv"] = replaced
            if isinstance(row.get("cmd"), str) and row["cmd"] == shlex.join(argv):
                row["cmd"] = shlex.join(replaced)
        save_table(path, table, previous)
        return "moved"


def rebind(path, key, old_sid, new_sid):
    """Move one member's registered session to an observed new id under the roster lock.

    Only agent_session, the session argument inside resume_argv and a cmd that merely joins
    resume_argv change; every other field is left as other writers saved it. Returns "moved",
    "unchanged", "stale" (the registration no longer names the cleared session), "owned"
    (another member already holds the new id), "argv" (resume_argv does not name the old id)
    or "invalid" (the new id is not a session id).
    """
    return _rebind(path, key, old_sid, new_sid)


def _rebind(path, key, old_sid, new_sid, registration=None, confirm=None, first=None):
    path = Path(path)
    if not isinstance(old_sid, str) or not old_sid or not isinstance(new_sid, str) or not SESSION_ID.fullmatch(new_sid):
        return "invalid"
    if new_sid == old_sid:
        return "unchanged"
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table, previous = read_table(path)
        except MemberError as error:
            raise ValueError(str(error)) from error
        row = table.get(key)
        if not isinstance(row, dict) or row.get("import_token"):
            return "stale"
        legacy = row.get("backend") in ("iterm", None) and bool(row.get("iterm"))
        registered = row.get("agent_session") or (row.get("session") if legacy else None)
        if registration is not None:
            from sessions.handoff_target import shares_terminal
            target = dict(row, backend="iterm") if legacy else row
            if (registered not in (None, "", new_sid) or row.get("agent_session") not in (None, "", new_sid)
                    or agy_registration(key, row, new_sid if registered == new_sid else old_sid) != registration):
                return "stale"
            if session_owner(table, key, old_sid) or session_owner(table, key, new_sid):
                return "owned"
            if any(shares_terminal(target, key, other, name) for name, other in table.items()
                   if name != key and not name.startswith("_") and isinstance(other, dict)):
                return "owned"
            if not confirm():
                return "stale"
            if registered == new_sid:
                return "unchanged"
        elif first is not None:
            # An empty row is nobody's to move. Only a handoff the steward verified on this seat may write its first id.
            from sessions.handoff_target import shares_terminal
            target = dict(row, backend="iterm") if legacy else row
            if (registered not in (None, "", new_sid)
                    or (registered == new_sid and row.get("agent_session") != new_sid)):
                return "stale"
            if session_owner(table, key, old_sid) or session_owner(table, key, new_sid):
                return "owned"
            if any(shares_terminal(target, key, other, name) for name, other in table.items()
                   if name != key and not name.startswith("_") and isinstance(other, dict)):
                return "owned"
            if not first():
                return "stale"
            if registered == new_sid:
                return "unchanged"
        elif registered != old_sid:
            return "stale" if registered else "unchanged"
        if ((old_sid.startswith("ses_") and not re.fullmatch(r"ses_[A-Za-z0-9]+", new_sid))
                or (valid_id(old_sid) and not valid_id(new_sid))):
            return "invalid"
        if session_owner(table, key, new_sid):
            return "owned"
        argv = row.get("resume_argv")
        replaced = None
        if argv:
            if not isinstance(argv, list) or not all(isinstance(word, str) for word in argv):
                return "argv"
            try:
                replaced = rebound_argv(row, argv, old_sid, new_sid, first_agy=registration is not None)
            except (ValueError, OSError):
                return "argv"
        row["agent_session"] = new_sid
        if legacy and row.get("session") == old_sid:
            row["session"] = new_sid
        if replaced is not None:
            row["resume_argv"] = replaced
            if row.get("cmd") == shlex.join(argv):
                row["cmd"] = shlex.join(replaced)
        save_table(path, table, previous)
        return "moved"


def pane_session(tools, key, pane=None, *, vendor="claude"):
    result = tools.Tmux().call("list-panes", "-s", "-t", f"={key}:", "-F",
                               "#{session_name}|#{pane_id}|#{pane_tty}|#{pane_dead}")
    if result.returncode:
        if re.search(r"no server running|can't find (session|pane)|No such file or directory", result.stderr):
            return None
        raise ValueError("无法核实成员的 tmux 窗格")
    panes = [line.split("|") for line in result.stdout.splitlines()]
    if pane:
        panes = [p for p in panes if len(p) == 4 and p[1] == pane]
    if len(panes) != 1 or len(panes[0]) != 4 or panes[0][0] != key or panes[0][3] != "0":
        raise ValueError("无法唯一核实成员的 tmux 窗格")
    tty = Path(panes[0][2]).name
    processes = tools.Processes()
    listed = processes.list()
    if vendor == "codex":
        from fleet_direct import live_id as direct_live_id
        workers = agent_workers(listed, tools.agent_args)
        candidates = [p for p in listed if p.tty == tty and workers.get(p.pid) == vendor]
        if len(candidates) == 1:
            proc = candidates[0]
            sid = direct_live_id(tools, proc, vendor, processes.files(proc.pid)[1])
            if valid_id(sid):
                return sid
        raise ValueError("无法核实窗格里 Codex 的当前会话号")
    return live_id(tools, tty, listed, required=True)


def live_id(tools, tty, processes, *, required=False):
    procs = {p.pid: p for p in processes if p.tty == tty and tools.agent_args(p)[0] == "claude"}
    current = tools.catalog.claude_current(procs) if procs else {}
    if len(procs) == len(current) == 1:
        return next(iter(current.values()))[0]
    if required or len(procs) > 1:
        raise ValueError("无法核实窗格里 Claude 的当前会话号")
    return None


def join_target(tools):
    pane = os.environ.get("TMUX_PANE", "")
    address = os.environ.get("TMUX", "").rsplit(",", 2)
    if len(address) != 3 or not address[1].isdigit() or not re.fullmatch(r"%[0-9]+", pane):
        raise ValueError("调用 join 的 tmux 窗格标识无效")
    socket, server_pid, _ = address
    expected = os.environ.get("FLEET_TMUX_SOCKET")
    matches = os.path.realpath(socket) == os.path.realpath(expected) if expected else Path(socket).name == "fleet"
    if not matches:
        raise ValueError("当前 tmux 不属于此舰队")
    found = tools.Tmux().call("display-message", "-p", "-t", pane, "#{pid}|#{socket_path}|#{session_name}")
    pid, _, target = found.stdout.strip().partition("|")
    actual, _, key = target.rpartition("|")
    if (found.returncode or pid != server_pid or os.path.realpath(actual) != os.path.realpath(socket)
            or not re.fullmatch(r"[a-z0-9-]+", key)):
        raise ValueError("无法核实调用 join 的窗格")
    return key, pane


def refresh(path, key, row, tools, *, observed=None):
    if not follows(key, row):
        return row
    if observed == row.get("agent_session") and observed is not None:
        return row
    # Observations from the board may have been cached. Recheck only a changed
    # binding using the live pane, under the same lock as add, join and remove.
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table, previous = read_table(path)
        except MemberError as error:
            raise ValueError(str(error)) from error
        saved = table.get(key)
        if not isinstance(saved, dict) or not follows(key, saved):
            raise ValueError("成员登记已变化")
        if observed is not None:
            check_owner(table, key, observed)
        sid = pane_session(tools, key)
        if sid is None:
            ids = history(journal(os.environ.get("FLEET_HOME") or path.parent, key))
            sid = ids[-1] if saved["agent_session"] in ids else saved["agent_session"]
        if update(table, key, sid):
            save_table(path, table, previous)
        return saved


if __name__ == "__main__":
    record_clear(json.load(sys.stdin))
