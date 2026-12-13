"""Restore one registered tmux member from the roster, the pane journal, and vendor records.

App reopen and the CLI batch both call restore_member. Creating a member still uses
fleet-tmux.sh up and does not come through here. A failed probe is not a dead server.
"""
from copy import deepcopy
import fcntl
import json
import os
from datetime import datetime
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

if __name__ == "__main__" or __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fleet_roster import (MemberError, codex_exec_prefix, launch_family, launch_words,
                          member_vendor, read_table, save_table)
from lib.kill_audit import record_tmux_stop
from sessions.agents import AGENTS, VENDOR_ALIASES, effective_vendor, transport_vendor
from tmux.member_launch import CODEX_CHANGED, codex_entry, codex_file, codex_files_match, codex_search
from tmux.session_binding import history, journal, session_argument, session_owner

DEAD = re.compile(r"no server running|can't find session|No such file or directory|error connecting")
FLAG = {
    "claude": "--resume",
    "codex": "resume",
    "agy": "--conversation",
    "cursor-agent": "--resume",
    "opencode": "--session",
    "kimi": "--session",
    "zcode": "--session",
    "dsh": "--session",
    "gemini": "--session-id",
}
ZONE = ZoneInfo("Asia/Singapore")


class _BoundCwdMismatch(Exception):
    """已绑定的会话记录和当前名册指向不同的工作目录。"""


class Decision:
    def __init__(self, status, reason, session=None, detail=None):
        self.status = status
        self.reason = reason
        self.session = session
        self.detail = detail
        self.row = None


def restore_all(path, home, *, entry):
    """Restore every tmux member. One member's result never drops an earlier line."""
    path, home = Path(path), Path(home)
    try:
        table, _ = read_table(path)
    except MemberError as error:
        print("FAIL", "-", str(error), flush=True)
        return 1
    failed = 0
    for key, row in table.items():
        if not key or key.startswith("_") or not isinstance(row, dict) or row.get("backend") != "tmux":
            continue
        failed += _report(path, home, key, entry)
    return failed


def restore_member(path, key, *, entry, home=None):
    path = Path(path)
    home = Path(home or os.environ["FLEET_HOME"])
    try:
        decision = _restore(path, home, key)
    except (OSError, subprocess.SubprocessError, MemberError, ValueError) as error:
        decision = Decision("FAIL", "launch-failed", detail=_safe(error))
    _log(home, entry, key, decision)
    return decision


def _report(path, home, key, entry):
    decision = restore_member(path, key, entry=entry, home=home)
    if decision.status in ("RESUMED", "ALIVE"):
        print(decision.status, key, flush=True)
        return 0
    if decision.status == "PENDING":
        print("PENDING", key, decision.reason, flush=True)
    elif decision.status == "PROBE":
        print("PROBE", key, decision.reason, flush=True)
    else:
        print("FAIL", key, decision.detail or decision.reason, flush=True)
    return 1


def _restore(path, home, key):
    if not re.fullmatch(r"[a-z0-9-]+", key):
        return Decision("FAIL", "bad-key")
    try:
        table, _ = read_table(path)
    except MemberError as error:
        return Decision("FAIL", "roster", detail=str(error))
    row = table.get(key)
    if not isinstance(row, dict) or row.get("backend") != "tmux":
        return Decision("FAIL", "not-tmux")
    if row.get("import_token"):
        return Decision("PENDING", "import-blocked")
    if row.get("session") not in (None, "", key):
        return Decision("FAIL", "session-name")
    state = probe(key)
    if state == "probe":
        return Decision("PROBE", "probe-error")
    if state == "alive":
        return Decision("ALIVE", "already-running", _registered(row))
    if _original_still_running(row):
        return Decision("ALIVE", "original-process", _registered(row))
    return _launch(path, key, align(path, key, home))


def align(path, key, home):
    """Re-read this member under the roster lock and keep the new id with its resume arguments."""
    path, home = Path(path), Path(home)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table, previous = read_table(path)
        except MemberError as error:
            return Decision("FAIL", "roster", detail=str(error))
        decision = _plan(table, key, home)
        if getattr(decision, "prior", None) is not None:
            table[key] = decision.row
            save_table(path, table, previous)
            decision.wrote = _fields(decision.row)
        return decision


def _plan(table, key, home):
    """只核准这一行的副本。开窗前重判时不能修改后来登记的行。"""
    row = table.get(key)
    if (not isinstance(row, dict) or row.get("import_token") or row.get("backend") != "tmux"
            or row.get("session") not in (None, "", key)):
        return Decision("PENDING", "roster-changed")
    registered = row.get("agent_session") if isinstance(row.get("agent_session"), str) else ""
    vendor = _vendor(row)
    trusted, problem = _journal_target(home, key, registered, table)
    if problem:
        return Decision("PENDING", problem, registered or None)
    sid = trusted or registered
    if vendor == "cursor-agent" and not sid:
        sid = _cursor_signal(row)
    try:
        if not sid or not _record_ok(vendor, sid, row, table, key):
            return Decision("PENDING", "no-signal", registered or None)
    except _BoundCwdMismatch:
        return Decision("PENDING", "cwd-mismatch", registered or None)
    if session_owner(table, key, sid):
        return Decision("PENDING", "journal-neighbor", registered or None)
    argv, bare, rewritten = _arguments(row, vendor, sid)
    if argv is None and not bare and not rewritten:
        return Decision("PENDING", "no-signal", registered or None)
    row = deepcopy(row)
    before = _fields(row)
    if rewritten:
        changed = False
        if row.get("cmd") != rewritten:
            row["cmd"] = rewritten
            changed = True
        if row.get("agent_session") != sid:
            row["agent_session"] = sid
            changed = True
    elif bare:
        if registered and registered != sid:
            return Decision("PENDING", "no-signal", registered or None)
        changed = False
        if row.get("agent_session") != sid:
            row["agent_session"] = sid
            changed = True
    else:
        changed = _store(row, sid, argv)
    decision = Decision("LAUNCH", "ready", sid)
    decision.row = row
    decision.home = home
    if changed:
        decision.prior = before
    return decision


def probe(session):
    """alive, dead, or probe. A probe error is not a stopped server."""
    try:
        result = subprocess.run(_tmux("has-session", "-t", f"={session}"),
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return "probe"
    if result.returncode == 0:
        return "alive"
    if DEAD.search(result.stderr or ""):
        return "dead"
    return "probe"


def _launch(path, key, decision):
    if decision.status != "LAUNCH":
        return decision
    script = Path(__file__).with_name("fleet-tmux.sh")
    row, target = decision.row, None
    if _vendor(row) == "codex" and row.get("vendor") in ("codex", "", None):
        try:
            row, target = _codex_launch(row, decision.session)
        except (OSError, ValueError, subprocess.SubprocessError):
            _revert(path, key, decision)
            return Decision("PENDING", "program-unverified", decision.session)
    try:
        # 持有共享锁直到启动端完成开窗，期间只用核准快照构造命令。
        with path.with_suffix(path.suffix + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            current, _ = read_table(path)
            if current.get(key) != decision.row or session_owner(current, key, decision.session):
                latest = _plan(current, key, decision.home)
                # 即便新行本身可续，也不能用旧决定授权另一条命令。
                return latest if latest.status != "LAUNCH" else Decision("PENDING", "roster-changed")
            snapshot = {key: row}
            if target:
                snapshot["_codex_target"] = target[0]
                if not codex_files_match(target[0]):
                    raise _ProgramChanged
            result = subprocess.run(["/bin/bash", str(script), "up", "--restore", key],
                                    input=json.dumps(snapshot), env=dict(os.environ, FLEET_TABLE=str(path)),
                                    capture_output=True, text=True, timeout=90)
    except _ProgramChanged:
        _revert(path, key, decision)
        return Decision("PENDING", "program-unverified", decision.session)
    except (OSError, subprocess.TimeoutExpired) as error:
        _revert(path, key, decision)
        return Decision("FAIL", "launch-failed", decision.session, _safe(error))
    text = result.stdout or ""
    if result.returncode == 0 and f"SKIP {key}" in text:
        return Decision("ALIVE", "already-running", decision.session)
    if result.returncode != 0 or f"UP {key}" not in text:
        _revert(path, key, decision)
        if target and CODEX_CHANGED in (result.stderr or "").splitlines():
            return Decision("PENDING", "program-unverified", decision.session)
        return Decision("FAIL", "launch-failed", decision.session, (result.stderr or "").strip() or "launch-failed")
    if not decision.session or not _opened(row, key, decision.session, target):
        detail = None
        try:
            _stop_unverified(key, text)
        except (OSError, ValueError, subprocess.SubprocessError):
            detail = "verify-failed，未能确认本次新建会话已停止"
        finally:
            _revert(path, key, decision)
        return Decision("FAIL", "verify-failed", decision.session, detail)
    return Decision("RESUMED", "opened", decision.session)


def _stop_unverified(key, output):
    """只清理本次启动的单窗格会话。审计之后由 tmux 在关停时再次核对身份。"""
    match = re.fullmatch(rf"UP {re.escape(key)}\nSTARTED ([1-9]\d*)\|(\$\d+)\|(%\d+)\|([1-9]\d*)\n?", output)
    if not match:
        raise ValueError("缺少本次启动的窗格身份")
    server, session, pane, pid = match.groups()
    fields = ("#{pid}|#{session_id}|#{pane_id}|#{pane_pid}|#{session_name}|"
              "#{session_windows}|#{window_panes}|#{window_linked}|#{pane_dead}")
    expected = f"{server}|{session}|{pane}|{pid}|{key}|1|1|0|0"
    snapshot = subprocess.run(_tmux("list-panes", "-s", "-t", f"={key}:", "-F", fields),
                              capture_output=True, text=True, timeout=5)
    if snapshot.returncode or snapshot.stdout.splitlines() != [expected]:
        return
    record_tmux_stop([int(pid)], __file__, "kill-session", member=key)
    guard = "#{==:" + fields + "," + expected + "}"
    subprocess.run(_tmux("if-shell", "-F", "-t", pane, guard, f"kill-session -t '{session}'"),
                   capture_output=True, timeout=5, check=True)


def _journal_target(home, key, registered, table):
    path = journal(str(home), key)
    if not path.exists():
        return None, None
    try:
        ids = history(path)
    except ValueError:
        return None, "journal-invalid"
    latest = ids[-1]
    if session_owner(table, key, latest):
        return None, "journal-neighbor"
    if not registered or registered not in ids:
        return None, "journal-stale" if registered else "journal-unbound"
    return latest, None


def _vendor(row):
    raw = member_vendor(row) or launch_family(row.get("cmd") or "")
    if not raw and isinstance(row.get("resume_argv"), list) and row["resume_argv"]:
        raw = Path(str(row["resume_argv"][0])).name
    if not isinstance(raw, str):
        return ""
    return transport_vendor(effective_vendor(raw, row=row))


def _record_ok(vendor, sid, row, table, key):
    if session_owner(table, key, sid):
        return False
    if vendor == "claude":
        return _catalog_record("claude", sid)
    if vendor == "codex":
        return _catalog_record("codex", sid, row)
    if vendor == "agy":
        return (Path.home() / ".gemini/antigravity-cli/conversations" / f"{sid}.db").is_file()
    if vendor == "cursor-agent":
        return _cursor_owned(row, sid)
    if vendor == "opencode":
        if profile := row.get("profile"):
            from sessions import opencode_reader
            return opencode_reader.has_session(opencode_reader.database_path(profile), sid)
        return bool(sid)
    argv = row.get("resume_argv")
    return isinstance(argv, list) and session_argument(argv, sid) >= 0


def _catalog_record(vendor, sid, row=None):
    from fleet_move import MissingRecord, record
    try:
        path = record(vendor, sid)
        if row and row.get("vendor") == "codex" and codex_exec_prefix(row.get("cmd")):
            from sessions.codex_cli import rollout_header
            header = rollout_header(path, sid)
            work = header["payload"].get("cwd") if header else None
            cwd = row.get("cwd")
            if not all(isinstance(d, str) and Path(d).is_absolute() for d in (work, cwd)):
                return False
            if Path(work).resolve() != Path(cwd).resolve():
                if row.get("resume_argv"):
                    raise _BoundCwdMismatch
                return False
    except (MissingRecord, ValueError, OSError, RuntimeError):
        return False
    return True


def _cursor_owned(row, sid):
    from steward.cursor_restart import chat_id
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    state = Path.home() / "fleet-data/crew/cursor-chats" / (Path(cwd).name + ".json")
    try:
        return chat_id(state, Path(cwd)) == sid
    except OSError:
        return False


def _arguments(row, vendor, sid):
    """Return (argv, bare, rewritten). bare launches the saved command; rewritten keeps a shell prefix."""
    argv = row.get("resume_argv")
    command = row.get("cmd") or ""
    try:
        # 旧行也须先核实命令。只有原始厂商明确为 Codex 时才补写前缀续接参数和座位。
        checked = codex_exec_prefix(command, reject_multiple=True) if member_vendor(row) == "codex" else None
        prefix = checked if row.get("vendor") == "codex" else None
    except ValueError:
        return None, False, None
    if prefix:
        if row.get("seat") not in (None, "", "codex"):
            return None, False, None
        if argv is None or argv == []:
            from fleet_move import codex_exec_argv
            try:
                return codex_exec_argv(launch_words(command), sid, row.get("cwd")), False, None
            except (ValueError, OSError, RuntimeError):
                return None, False, None
        if not isinstance(argv, list) or not all(isinstance(word, str) for word in argv):
            return None, False, None
    if isinstance(argv, list) and all(isinstance(word, str) for word in argv) and argv:
        if vendor == "cursor-agent":
            built = _cursor_argv(argv, row, sid)
            if built:
                return built, False, None
        if session_argument(argv, sid) >= 0:
            return list(argv), False, None
        old = row.get("agent_session")
        if isinstance(old, str) and old and old != sid and session_argument(argv, old) >= 0:
            from tmux.session_binding import rebound_argv
            try:
                return rebound_argv(row, argv, old, sid, first_agy=vendor == "agy"), False, None
            except (ValueError, OSError):
                return None, False, None
        return None, False, None
    words = launch_words(command)
    plain = bool(words) and shlex.join(words) == command.strip()
    if vendor == "cursor-agent":
        built = _cursor_argv(words, row, sid) if words else None
        if not built:
            return None, False, None
        # A plain command is stored as resume arguments. A prefix stays in front, even when --new is removed.
        if plain:
            return built, False, None
        rewritten = _splice(command, words, [word for word in words if word != "--new"])
        return (None, False, rewritten) if rewritten else (None, False, None)
    if plain and vendor == "codex" and row.get("vendor") in ("codex", "", None):
        from fleet_move import codex_plain_options
        try:
            target, base = codex_plain_options(words)
        except ValueError:
            return None, False, None
        if target == sid:
            return None, True, None
        if target is not None and target != row.get("agent_session"):
            return None, False, None
    else:
        if words and session_argument(words, sid) >= 0:
            return None, True, None
        base = _without_session(words)
    flag = FLAG.get(vendor)
    if not words or not flag or not _program_matches(words[0], vendor):
        return None, False, None
    if vendor in ("claude", "codex"):
        if not plain or row.get("seat") not in (("main", "pro") if vendor == "claude" else ("codex",)):
            return None, False, None
        return [base[0], flag, sid, *base[1:]], False, None
    new_words = [*base, flag, sid]
    if plain:
        return new_words, False, None
    rewritten = _splice(command, words, new_words)
    return (None, False, rewritten) if rewritten else (None, False, None)


def _splice(command, words, new_words):
    """Replace the executable tail only when that tail is already in canonical form."""
    if not words or not isinstance(command, str):
        return None
    canonical = shlex.join(words)
    body = command.rstrip()
    if not canonical or not body.endswith(canonical):
        return None
    position = len(body) - len(canonical)
    if command[position:].strip() != canonical:
        return None
    return command[:position] + shlex.join(new_words)


def _cursor_signal(row):
    from steward.cursor_restart import chat_id
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return ""
    try:
        found = chat_id(Path.home() / "fleet-data/crew/cursor-chats" / (Path(cwd).name + ".json"), Path(cwd))
    except OSError:
        return ""
    return found or ""


def _program_matches(token, vendor):
    name = Path(token).name
    name = VENDOR_ALIASES.get(name, name)
    return transport_vendor(name) == vendor or launch_family(token) == vendor


def _without_session(words):
    from tmux.session_binding import SESSION_FLAGS
    result = []
    skip = False
    for word in words:
        if skip:
            skip = False
            continue
        flag, eq, _value = word.partition("=")
        if flag in SESSION_FLAGS:
            skip = not eq
            continue
        result.append(word)
    return result


def _cursor_argv(argv, row, sid):
    from steward.cursor_restart import wrapper_command
    if not isinstance(argv, list) or not argv or not _cursor_owned(row, sid):
        return None
    try:
        checked = wrapper_command([word for word in argv if word != "--new"], Path(row["cwd"]))
    except (ValueError, OSError):
        return None
    return [word for word in checked if word != "--new"]


def _store(row, sid, argv):
    old_argv = row.get("resume_argv") if isinstance(row.get("resume_argv"), list) else None
    old_cmd = row.get("cmd")
    updates = {"agent_session": sid, "resume_argv": argv}
    prefix = codex_exec_prefix(old_cmd) if row.get("vendor") == "codex" and Path(argv[0]).name == "codex" else None
    if prefix:
        updates.update(cmd=prefix + shlex.join(argv), seat="codex")
    elif isinstance(old_cmd, str) and (
            (old_argv is not None and old_cmd == shlex.join(old_argv)) or shlex.join(launch_words(old_cmd)) == old_cmd.strip()):
        updates["cmd"] = shlex.join(argv)
    if all(row.get(key) == value for key, value in updates.items()):
        return False
    row.update(updates)
    return True


def _opened(row, key, sid, codex_target):
    if codex_target is not None:
        return _codex_opened(key, codex_target)
    commands = _commands(key)
    if any(re.search(r"(^|[\s=])" + re.escape(sid) + r"($|\s)", command) for command in commands):
        return True
    cwd = row.get("cwd")
    if _vendor(row) != "cursor-agent" or not isinstance(cwd, str) or not cwd:
        return False
    # The wrapper resumes from the workspace file, so the id is not on its command line.
    return (any(cwd in command and "--new" not in command.split() for command in commands)
            and _cursor_owned(row, sid))


class _ProgramChanged(Exception):
    """文件已变化，等共享锁释放后再按原快照回滚。"""


def _program_path(name, row):
    """用实际登录目录定位相对入口。只有裸名才查 PATH。"""
    work = row.get("cwd") or "."
    if not isinstance(work, str) or not isinstance(row.get("env_file") or "", str):
        raise ValueError("无法核实启动环境")
    cwd = Path(work).expanduser() if work == "~" or work.startswith("~/") else Path(os.environ["FLEET_HOME"]) / work
    if os.path.isabs(name):
        entry = name
    else:
        directory = Path(__file__).parent
        lookup = [sys.executable, str(directory / "launch_env.py")]
        if row.get("env_file"):
            lookup.extend([sys.executable, str(directory / "env-file.py"), "run", row["env_file"]])
        shell = os.environ.get("SHELL") or "/bin/zsh"
        # 登录配置的提示、甚至看起来像路径的输出，都不能混入查找结果。
        with tempfile.TemporaryFile() as result:
            fd = result.fileno()
            # 与窗内一致，只有 PATH 未设置才用默认目录。空分量仍表示当前目录。
            query = r'{ pwd -P && printf "\0%s\0" "${PATH-$2}"; } >&"$1"'
            subprocess.run([*lookup, shell, "-lc", query, shell, str(fd), os.defpath],
                           cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, pass_fds=(fd,), timeout=10, check=True)
            result.seek(0)
            output = result.read().split(b"\0")
        if len(output) != 3 or output[2] or not output[0].startswith(b"/") or not output[0].endswith(b"\n"):
            raise ValueError("查找结果不唯一")
        actual = os.fsdecode(output[0][:-1])
        entry = os.path.join(actual, name) if "/" in name else codex_search(name, os.fsdecode(output[1]), actual)
    if not entry or not Path(entry).is_absolute():
        raise ValueError("无法核实可执行文件")
    return {"name": name, "entry": entry, "identity": codex_file(entry)}


def _script_interpreter(header, row):
    """只为执行前核对提取固定解释器名，实际分词和启动交给系统。"""
    if not header.endswith(b"\n"):
        return None
    line = os.fsdecode(header[2:])
    words = line.split()
    if not words or not Path(words[0]).is_absolute():
        return None
    if os.path.samefile(words[0], "/usr/bin/env"):
        if words[1:2] == ["-S"]:
            if len(words) < 3:
                return None
            try:
                words = shlex.split(line.split(None, 2)[2], comments=True)
            except ValueError:
                return None
        else:
            words = words[1:]
        if words[:1] == ["--"]:
            words = words[1:]
        if not words or words[0].startswith("-") or not re.fullmatch(r"[\w./+-]+", words[0]):
            return None
    try:
        interpreter = _program_path(words[0], row)
    except (OSError, ValueError, subprocess.SubprocessError):
        # 调用方查不到 env 的裸名时，已有服务器仍可能有它。原程序的身份已经固定。
        if "/" in words[0]:
            raise
        return None
    path = Path(interpreter["entry"]).resolve()
    # 选项结束符仍是独立参数。拒绝把别的命令或标准输入当作登记脚本。
    options = words[1:]
    if not options and path.samefile("/usr/bin/env"):
        raise ValueError("无法核实脚本边界")
    for option in options:
        if option in ("-c", "--command", "--eval") or re.fullmatch(r"\$\w+", option):
            raise ValueError("无法核实脚本边界")
        if option == "--" or not re.fullmatch(r"-[\w-]*", option):
            break
        if path.name.endswith("sh") and not option.startswith("--") and ("c" in option or "s" in option):
            raise ValueError("无法核实脚本边界")
    return interpreter


def _codex_launch(row, sid):
    """固定执行前要核对的入口身份，以及启动后要核对的续接参数。"""
    from fleet_move import codex_resume_options
    from lib.codex_config import refresh_desktop_tools

    argv = row.get("resume_argv") or launch_words(row.get("cmd"))
    if (not isinstance(argv, list) or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
            or len(argv) < 3 or Path(argv[0]).name != "codex"):
        raise ValueError("无法核实 Codex 续接参数")
    expected = list(argv)
    if row.get("resume_argv") and row.get("seat") == "codex":
        expected = refresh_desktop_tools(expected, Path.home() / ".codex", row.get("cwd"))
    session, options = codex_resume_options(expected)
    if session != sid or options is None:
        raise ValueError("无法核实 Codex 续接参数")
    program = _program_path(argv[0], row)
    if row.get("resume_argv"):
        row = dict(row, resume_argv=[codex_entry(program), *argv[1:]])
    target = {"program": program}
    try:
        with open(program["entry"], "rb") as stream:
            header = stream.readline(1024)
    except PermissionError:
        header = b""
    if header.startswith(b"#!"):
        interpreter = _script_interpreter(header, row)
        if interpreter:
            target["interpreter"] = interpreter
    # macOS 的系统 sh 还可能引导 bash，执行前一并固定。
    if sys.platform == "darwin" and target.get("interpreter", program)["identity"] == codex_file("/bin/sh"):
        target["shell"] = _program_path("/bin/bash", row)
    return row, (target, (sid, options))


def _codex_opened(key, target):
    """按父子次序核对，等待中的包装进程不能替明确续错的下游确认。"""
    from fleet_move import codex_resume_match, process_command

    _, expected = target
    parents, matched = {}, set()
    for pid in _commands(key, parents=parents):
        try:
            _, args = process_command(pid)
        except (OSError, ValueError, RuntimeError):
            continue
        match = codex_resume_match(expected, args)
        if match:
            matched.add(pid)
        elif match is False:
            parent = parents.get(pid)
            while parent is not None:
                if parent in matched:
                    return False
                parent = parents.get(parent)
    return bool(matched)


def _commands(session, *, pids=False, parents=None):
    try:
        listed = subprocess.run(_tmux("list-panes", "-t", f"={session}:", "-F", "#{pane_pid}|#{pane_dead}"),
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    pid_text, _, dead = (listed.stdout or "").strip().partition("|")
    if listed.returncode or dead != "0" or not pid_text.isdigit():
        return []
    return _tree(int(pid_text), pids=pids, parents=parents)


def _tree(root, *, pids=False, parents=None):
    pids = pids or parents is not None
    try:
        columns = "pid=,ppid=" if pids else "pid=,ppid=,command="
        listed = subprocess.run(["/bin/ps", "-ax", "-o", columns],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    command, children = {}, {}
    for line in listed.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < (2 if pids else 3) or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, parent = int(parts[0]), int(parts[1])
        command[pid] = pid if pids else parts[2]
        children.setdefault(parent, []).append(pid)
    found, stack = [], [root]
    while stack:
        pid = stack.pop()
        if pid in command:
            found.append(command[pid])
        if parents is not None:
            parents.update((child, pid) for child in children.get(pid, []))
        stack.extend(children.get(pid, []))
    return found


def _original_still_running(row):
    original = row.get("initial_process")
    if not isinstance(original, list) or len(original) != 2 or type(original[0]) is not int:
        return False
    pid, started = original
    if _started(pid) != started:
        return False
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if _started(pid) != started:
            return False
        time.sleep(0.2)
    return _started(pid) == started


def _started(pid):
    try:
        result = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="],
                                capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (result.stdout or "").strip()
    return text if result.returncode == 0 and text else None


def _tmux(*args):
    binary = _tmux_binary()
    socket = os.environ.get("FLEET_TMUX_SOCKET")
    prefix = [binary, "-S", socket] if socket else [binary, "-L", "fleet"]
    return [*prefix, *args]


def _tmux_binary():
    chosen = os.environ.get("FLEET_TMUX")
    if chosen:
        return chosen
    found = shutil.which("tmux")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"):
        if os.access(candidate, os.X_OK):
            return candidate
    return "tmux"


def _fields(row):
    # Keep absent fields distinct from explicit empty values, including a legacy seat.
    fields = ("agent_session", "resume_argv", "cmd", "session_history", "seat")
    return deepcopy({key: row[key] for key in fields if key in row})


def _revert(path, key, decision):
    """Drop only the session fields this restore wrote, and only while that write is still the row."""
    before = getattr(decision, "prior", None)
    after = getattr(decision, "wrote", None)
    if before is None or after is None:
        return
    path = Path(path)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table, previous = read_table(path)
        except MemberError:
            return
        row = table.get(key)
        if not isinstance(row, dict) or _fields(row) != after or row != getattr(decision, "row", row):
            return
        for field in after.keys() - before.keys():
            row.pop(field, None)
        row.update(before)
        # The forward write already recorded the session change. Restoring it must not append another one.
        save_table(path, table, None)


def _registered(row):
    sid = row.get("agent_session")
    return sid if isinstance(sid, str) and sid else None


def _safe(error):
    text = " ".join(str(error).split())
    if re.search(r"(token|password|secret|api[_-]?key|authorization)\s*[=:]", text, re.I):
        return "launch-failed"
    return text[:240] or "launch-failed"


def _log(home, entry, key, decision):
    if entry not in ("app", "cli"):
        entry = "unknown"
    payload = {"entry": entry, "result": decision.status, "reason": decision.reason}
    line = "%s [%s] RESTORE %s\n" % (
        datetime.now(ZONE).strftime("%Y-%m-%d %H:%M:%S"), key, json.dumps(payload, ensure_ascii=False, sort_keys=True))
    try:
        directory = Path(home) / "diagnostics"
        directory.mkdir(mode=0o700, exist_ok=True)
        with (directory / "restore.log").open("a", encoding="utf-8") as stream:
            stream.write(line)
    except OSError:
        pass


def main(argv):
    if len(argv) < 3 or argv[1] != "--entry" or argv[2] not in ("app", "cli"):
        sys.exit("用法：member_restore.py --entry app|cli <成员键>...")
    home = os.environ.get("FLEET_HOME")
    if not home:
        sys.exit("缺少环境变量 FLEET_HOME")
    path = Path(os.environ.get("FLEET_TABLE") or Path(home) / "fleet-table.json")
    keys = argv[3:]
    if not keys:
        sys.exit("缺少成员键")
    failed = 0
    for key in keys:
        failed += _report(path, Path(home), key, argv[2])
    return 3 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (MemberError, OSError, ValueError) as error:
        sys.exit(_safe(error))
