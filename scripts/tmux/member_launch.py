"""Start the recorded CLI with the member's seat, resolving credentials only at exec time."""
import json
import os
from datetime import datetime
from pathlib import Path
import shutil
import stat
import sys
from zoneinfo import ZoneInfo

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tmux.launch_env import clean_environment

CODEX_CHANGED = "FLEET_CODEX_TARGET_CHANGED"


def codex_file(path):
    """跟随入口到实际文件。路径拼写和调用名不参与文件身份比较。"""
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        raise ValueError("无法核实可执行文件")
    return {"dev": info.st_dev, "ino": info.st_ino, "ctime_ns": info.st_ctime_ns}


def codex_search(name, path, cwd):
    # 不折叠 .. 或解析链接，保留内核交给脚本的入口。
    for part in path.split(os.pathsep):
        entry = os.path.join(cwd, part, name)
        if shutil.which(entry):
            return entry
    return None


def codex_files_match(target, env=None):
    """开窗前后核对入口所指的文件。窗内另用即将执行的环境复查裸名。"""
    try:
        for item in target.values():
            name, entry = item["name"], item["entry"]
            if codex_file(entry) != item["identity"]:
                return False
            if env is not None:
                found = name if "/" in name else codex_search(name, env.get("PATH", os.defpath), os.getcwd())
                if not found or codex_file(found) != item["identity"]:
                    return False
        return True
    except (OSError, ValueError):
        return False


def codex_entry(program):
    return program["name"] if "/" in program["name"] else program["entry"]


def exec_codex(target, argv, env):
    if Path(argv[0]).name != "codex" or "resume" not in argv[1:-1]:
        raise ValueError
    program = target["program"]
    if not codex_files_match(target, env):
        # 登录提示可能没有换行，保留一条独立的失败标记供恢复端读取。
        sys.exit("\n" + CODEX_CHANGED)
    # 直接执行原入口，脚本的 $0、解释器调用名和首行选项全部交给内核处理。
    os.execve(codex_entry(program), [program["name"], *argv[1:]], env)


def private_token(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError
        value = stream.read(8193).strip()
        if not value or len(value) > 8192 or any(ch.isspace() for ch in value):
            raise ValueError
        return value


def pro_token():
    return private_token(Path.home() / ".claude-pro-token")


def recorded_resume(argv):
    """A non-seat vendor already carries exactly one of its own session arguments."""
    if not isinstance(argv, list) or len(argv) < 2 or not all(isinstance(word, str) and "\0" not in word for word in argv):
        return False
    program = Path(argv[0]).name
    if program == "cursor-crew":
        return (Path(argv[1]).is_absolute() and not any(
            word in ("--new", "--auto", "--resume") or word.startswith("--resume=") for word in argv[2:]))
    from sessions.agents import AGENTS, VENDOR_ALIASES, transport_vendor
    from tmux.session_binding import SESSION_FLAGS
    vendor = transport_vendor(VENDOR_ALIASES.get(program, program))
    if vendor not in AGENTS:
        from fleet_roster import launch_family
        family = launch_family(argv[0])
        vendor = transport_vendor(family) if family else ""
    if vendor not in AGENTS or vendor in ("claude", "codex"):
        return False
    flags, seen, skip = [], [], False
    for word in argv[1:]:
        if skip:
            if not word or word.startswith("-") or any(ch.isspace() for ch in word):
                return False
            seen.append(word)
            skip = False
            continue
        flag, eq, value = word.partition("=")
        if flag not in SESSION_FLAGS:
            continue
        flags.append(flag)
        if eq:
            if not value or any(ch.isspace() for ch in value):
                return False
            seen.append(value)
        else:
            skip = True
    return not skip and len(flags) == len(seen) == 1 and flags[0] in AGENTS[vendor].resume


_LEAN_CONFIG = "claude-lean.json"
_LEAN_LOG = "claude-lean.log"


def _log_lean(env, reason):
    """One fallback line next to the fleet home. A log failure must not stop the launch."""
    try:
        home = env.get("FLEET_HOME")
        if not isinstance(home, str) or not home or "\0" in home:
            return
        if not isinstance(reason, str) or not reason.replace("-", "").isalnum():
            reason = "lean-error"
        key = env.get("FLEET_MEMBER_KEY")
        if not isinstance(key, str) or not key or any(ch.isspace() for ch in key):
            key = "-"
        stamp = datetime.now(ZoneInfo("Asia/Singapore")).isoformat(timespec="seconds")
        line = f"{stamp} {key} fallback {reason}\n"
        fd = os.open(Path(home) / _LEAN_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except Exception:
        return


def _read_private_config(path):
    """Bytes of a config file at the --iterm-plan bar. FileNotFoundError when it is absent."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        # Same bar as --iterm-plan: a regular file owned by this user, with no group/other bits.
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            payload = stream.read((64 * 1024) + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(payload) > 64 * 1024:
        raise ValueError
    return payload


def _lean_role(env):
    """未经过恢复核准的启动才需要从名册读取原始角色。"""
    key = env.get("FLEET_MEMBER_KEY")
    home = env.get("FLEET_HOME")
    if not isinstance(key, str) or not key or not isinstance(home, str) or "\0" in home:
        return None
    table = env.get("FLEET_TABLE") or str(Path(home) / "fleet-table.json")
    if not isinstance(table, str) or "\0" in table:
        return None
    try:
        from fleet_roster import MemberError, read_table
        rows, _ = read_table(Path(table))
    except (OSError, ValueError, TypeError, MemberError):
        return None
    row = rows.get(key) if isinstance(rows, dict) else None
    if not isinstance(row, dict):
        return None
    return row.get("role")


def _has_exact_flag(argv, flag):
    """True only for the whole word. claude-lean treats an equals form as a different argument."""
    return any(word == flag for word in argv[1:] if isinstance(word, str))


def _directory_refusal(info):
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return "launcher-not-regular"
    if info.st_uid != os.getuid() and info.st_uid != 0:
        return "launcher-owner"
    if info.st_mode & 0o022:
        return "launcher-writable"
    return None


def _file_refusal(path, info):
    if not stat.S_ISREG(info.st_mode):
        return "launcher-not-regular"
    if info.st_uid != os.getuid() and info.st_uid != 0:
        return "launcher-owner"
    if info.st_mode & 0o022:
        return "launcher-writable"
    if not os.access(path, os.X_OK):
        return "launcher-not-executable"
    return None


def _resolve_launcher(launcher):
    """Return the real file to exec, or a refusal code.

    One realpath, then every directory from the root through that file's parent.
    The exec uses the resolved path, so a later change to the original symlink cannot retarget it.
    """
    if "\0" in launcher or not os.path.isabs(launcher):
        return "launcher-not-absolute"
    try:
        real = os.path.realpath(launcher)
    except OSError:
        return "launcher-missing"
    if not real.startswith("/") or "\0" in real:
        return "launcher-missing"
    try:
        refusal = _directory_refusal(os.lstat("/"))
    except OSError:
        return "launcher-missing"
    if refusal:
        return refusal
    parts = [part for part in real.split("/") if part]
    if not parts:
        return "launcher-not-regular"
    acc = ""
    for index, part in enumerate(parts):
        acc += "/" + part
        try:
            info = os.lstat(acc)
        except OSError:
            return "launcher-missing"
        if index < len(parts) - 1:
            refusal = _directory_refusal(info)
        else:
            refusal = _file_refusal(acc, info)
        if refusal:
            return refusal
    return acc


def _lean_command(argv, env, restore_role):
    """Prefix a checked launcher when this member's switch is on; otherwise return argv unchanged."""
    try:
        return _lean_command_for(argv, env, restore_role)
    except Exception:
        _log_lean(env, "lean-error")
        return argv


def _lean_command_for(argv, env, restore_role):
    home = env.get("FLEET_HOME")
    if not isinstance(home, str) or not home or "\0" in home:
        return argv
    try:
        payload = _read_private_config(Path(home) / _LEAN_CONFIG)
    except FileNotFoundError:
        return argv
    except (OSError, ValueError):
        _log_lean(env, "config-private")
        return argv
    try:
        config = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _log_lean(env, "config-invalid")
        return argv
    if not isinstance(config, dict):
        _log_lean(env, "config-invalid")
        return argv
    launcher = config.get("launcher")
    if launcher is None or launcher == "":
        return argv
    if not isinstance(launcher, str):
        _log_lean(env, "launcher-not-absolute")
        return argv
    if config.get("crew") is not True and config.get("captain") is not True:
        return argv
    from fleet_roster import LEADS
    role = _lean_role(env) if restore_role is None else restore_role
    if role in LEADS:
        role = "captain"
    if role not in ("crew", "captain") or config.get(role) is not True:
        return argv
    resolved = _resolve_launcher(launcher)
    if not resolved.startswith("/"):
        _log_lean(env, resolved)
        return argv
    # claude-lean adds --strict-mcp-config unless CLAUDE_LEAN_MCP=1 or the exact flag is already present.
    # An equals form is not that flag. clean_environment still drops CLAUDE_* on every other path.
    if not _has_exact_flag(argv, "--strict-mcp-config"):
        env["CLAUDE_LEAN_MCP"] = "1"
    return [resolved, role, *argv[1:]]


def main(seat, argv, *, iterm=False, fresh=False, restore_role=None, codex_target=None):
    if seat in ("main", "pro", "codex"):
        vendor = "codex" if seat == "codex" else "claude"
        if fresh:
            if not argv or Path(argv[0]).name != vendor:
                sys.exit("这个启动器只用于启动 claude 或 codex")
        elif len(argv) < 3 or Path(argv[0]).name != vendor or argv[1] != ("resume" if vendor == "codex" else "--resume"):
            sys.exit("这个启动器只用于续接：要 claude --resume <会话号> 或 codex resume <会话号>")
    elif fresh:
        raise ValueError
    elif not recorded_resume(argv):
        sys.exit("这个启动器只用于续接：要带上这家的会话参数")
    else:
        vendor = ""
    env = clean_environment()
    if vendor == "codex" and not fresh:
        from lib.codex_config import refresh_desktop_tools
        argv = refresh_desktop_tools(argv, Path.home() / ".codex", Path.cwd())
    if iterm:
        for name in ("ITERM_SESSION_ID", "TERM_SESSION_ID"):
            if name in os.environ:
                env[name] = os.environ[name]
    if not fresh and not iterm and vendor == "claude" and env.get("TMUX_PANE") and env.get("FLEET_MEMBER_KEY") and env.get("FLEET_HOME"):
        from tmux.session_binding import hook_settings
        env["FLEET_CLAUDE_RESUMED_FROM"] = argv[2]
        argv = [*argv, "--settings", hook_settings()]
    if env.pop("FLEET_LOAD_MINIMAX_KEY", None) == "1" and vendor == "codex":
        try:
            env["MINIMAX_API_KEY"] = private_token(Path.home() / ".local/share/minimax/api.key")
        except (ValueError, OSError):
            sys.exit("读不到 MiniMax 凭据：~/.local/share/minimax/api.key")
    if seat == "pro":
        try:
            token = pro_token()
        except (ValueError, OSError):
            sys.exit("读不到座位凭据：~/.claude-pro-token")
        env.update(CC_SEAT="pro", CLAUDE_CODE_OAUTH_TOKEN=token)
    if codex_target is not None:
        if vendor != "codex":
            raise ValueError
        return exec_codex(codex_target, argv, env)
    if vendor == "claude":
        chosen = _lean_command(argv, env, restore_role)
        if chosen is not argv:
            try:
                os.execvpe(chosen[0], chosen, env)
            except OSError:
                env.pop("CLAUDE_LEAN_MCP", None)
                _log_lean(env, "launcher-exec-failed")
            else:
                # A real exec does not return. A test double that returns must not start claude as well.
                return
    os.execvpe(argv[0], argv, env)


if __name__ == "__main__":
    try:
        if sys.argv[1] == "--iterm-plan":
            path = Path(sys.argv[2])
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError
                plan = json.load(stream)
            path.unlink()
            os.chdir(plan["cwd"])
            os.environ["HOME"] = plan["home"]
            main(plan["seat"], plan["argv"], iterm=True)
        elif sys.argv[1] == "--new":
            main(sys.argv[2], sys.argv[3:], fresh=True)
        elif sys.argv[1] == "--restore-role":
            main(sys.argv[3], sys.argv[4:], restore_role=sys.argv[2])
        elif sys.argv[1] == "--restore-codex":
            target = json.loads(sys.argv[2])
            if sys.argv[3] == "--raw":
                exec_codex(target, sys.argv[4:], os.environ)
            else:
                main(sys.argv[3], sys.argv[4:], codex_target=target)
        else:
            main(sys.argv[1], sys.argv[2:])
    except (IndexError, ValueError, OSError):
        sys.exit("无法载入座位或运行指定程序")
