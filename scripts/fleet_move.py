"""Move one registered local agent; keep its old roster binding until acceptance."""
import asyncio
from collections import deque
import ctypes
import json
import hmac
import os
from pathlib import Path
import re
import shlex
import signal
import struct
import sys
import time

import fleet_session_catalog as catalog
from fleet_roster import codex_exec_prefix, member_vendor
_LIB_PARENT = str(Path(__file__).resolve().parent)
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.codex_config import desktop_override
from lib.kill_audit import signal_child, summarize_command
from sessions import transcript
from tmux.member_launch import pro_token
from tmux import session_binding

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "lib"))
import claude_composer
import codex_composer
import iterm_draft

ACK = "迁移验收：请只回 TMUX-OK"


class BackgroundTask(ValueError):
    pass


class ProUnavailable(ValueError):
    pass


class StartupFailure(ValueError):
    pass


class PromptBusy(asyncio.TimeoutError):
    def __init__(self, state, message=""):
        super().__init__(message)
        self.reason = {"DRAFT_PRESENT": "draft", "DIALOG": "interactive", "MENU": "interactive",
                       "WORKING": "turn_busy"}.get(state, "state_unknown")


def _process_arguments(pid):
    # macOS ps flattens argv (losing quoted paths). Read only the bound PID.
    # Only argv boundaries, the seat label and the presence of provider overrides matter.
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t()
    sysctl = getattr(ctypes.CDLL(None), "sysctl", None)
    if sysctl is None:
        raise ValueError("当前系统无法核实本机启动配置")
    if sysctl(mib, 3, None, ctypes.byref(size), None, 0) or not size.value:
        raise ValueError("无法核实原程序启动配置")
    buf = ctypes.create_string_buffer(size.value)
    if sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
        raise ValueError("原程序启动配置已变化")
    data = buf.raw[:size.value]
    if len(data) < 4:
        raise ValueError("原程序启动参数不完整")
    argc, = struct.unpack_from("=i", data)
    exec_end = data.index(b"\0", 4)
    offset = exec_end + 1
    while offset < len(data) and data[offset] == 0:
        offset += 1
    args = []
    for _ in range(argc):
        end = data.index(b"\0", offset)
        args.append(os.fsdecode(data[offset:end]))
        offset = end + 1
    return Path(os.fsdecode(data[4:exec_end])), args, data, offset


def process_command(pid):
    """只返回本机进程的程序路径和逐项参数，保留含空格的参数边界。"""
    if sys.platform.startswith("linux"):
        proc = Path("/proc") / str(pid)
        args = (proc / "cmdline").read_bytes().split(b"\0")[:-1]
        return (proc / "exe").resolve(strict=True), [os.fsdecode(arg) for arg in args]
    executable, args, _, _ = _process_arguments(pid)
    return executable, args


def source_profile(pid, vendor, *, resolve_executable=False):
    executable, args, data, offset = _process_arguments(pid)
    if resolve_executable and args[:1] == [vendor]:
        # KERN_PROCARGS2 keeps the exec path even when argv[0] and ps say just "claude".
        if executable.is_absolute() and executable.name == vendor and os.access(executable, os.X_OK):
            args[0] = str(executable)
    pro = False
    credential = None
    while offset < len(data) and data[offset]:
        end = data.index(b"\0", offset)
        eq = data.index(b"=", offset, end)
        name = data[offset:eq]
        if vendor == "claude" and name == b"CC_SEAT":
            if data[eq+1:end] != b"pro":
                raise ValueError("未知 Claude 座位")
            pro = True
        elif vendor == "claude" and name == b"CLAUDE_CODE_OAUTH_TOKEN":
            credential = (eq + 1, end)
        elif name.startswith((b"CLAUDE_", b"ANTHROPIC_", b"OPENAI_", b"CODEX_")):
            raise ValueError("原程序有额外的供应商环境配置，无法确认等价续接")
        offset = end + 1
    if pro != (credential is not None):
        raise ValueError("第二座位与认证来源不一致")
    if pro:
        # Verify only this bound member against the configured provider. No
        # credential from the process is copied into a profile or exported.
        start, end = credential
        try:
            expected = pro_token().encode()
        except (OSError, ValueError) as error:
            raise ProUnavailable("第二座位认证来源不可用") from error
        if not hmac.compare_digest(memoryview(data)[start:end], expected):
            raise ValueError("原程序使用的认证与第二座位来源不一致")
    return args, ("codex" if vendor == "codex" else "pro" if pro else "main")


_SESSION_OPTIONS = {"--resume", "-r", "--session-id", "resume"}
_CODEX_SWITCHES = ("--no-daemon", "--no-alt-screen")
_CODEX_ALIASES = {"-m": "--model", "-s": "--sandbox", "-a": "--ask-for-approval",
                  "-C": "--cd", "-c": "--config", "-p": "--profile"}
_VALUE_OPTIONS = {
    "codex": {"--add-dir", *_CODEX_ALIASES, *_CODEX_ALIASES.values()},
    "claude": {"--add-dir", "--model", "--effort", "--permission-mode", "-n", "--name", "--append-system-prompt"},
}


def _launch_option(vendor, args):
    """共用同一组选项及取值规则，值即使是 resume 也只消耗一次。"""
    word = args.popleft()
    flag, eq, value = word.partition("=")
    if flag in _VALUE_OPTIONS[vendor] or flag in _SESSION_OPTIONS:
        return word, flag, value if eq else args.popleft() if args else None
    return word, None, None


def codex_plain_options(argv):
    """按选项组定位唯一的续接目标。只切掉该组，保留其余参数的原始写法和顺序。"""
    args = deque(argv[1:])
    session, base = None, argv
    while args:
        index = len(argv) - len(args)
        word, flag, value = _launch_option("codex", args)
        if flag in _SESSION_OPTIONS:
            if word != "resume" or not value or session is not None:
                raise ValueError("无法确认 Codex 续接目标")
            session = value
            base = argv[:index] + argv[index + 2:]
        elif word not in _CODEX_SWITCHES and (not flag or not value or value.startswith("-")):
            raise ValueError("无法确认 Codex 启动选项")
    return session, base


def codex_resume_options(argv):
    """保留续接位置和选项组次序。结构不完整时只返回此前已确定的目标。"""
    args = deque(argv[1:])
    session, groups = None, []
    while args:
        word, flag, value = _launch_option("codex", args)
        if flag in _SESSION_OPTIONS:
            if word != "resume" or not value or session is not None:
                return session, None
            session = value
        elif flag:
            if not value or value.startswith("-"):
                return session, None
            flag = _CODEX_ALIASES.get(flag, flag)
            if flag == "--config":
                flag += ":" + value.partition("=")[0].strip()
        groups.append((flag or word, value))
    return session, groups


def codex_resume_match(approved, argv):
    """无续接命令的辅助进程返回 None，真正的续接命令才参与核验。"""
    if "resume" not in argv:
        return None
    sid, expected = approved
    session, observed = codex_resume_options(argv)
    if session != sid:
        return False if session_binding.valid_id(session) else None
    if observed is None:
        return False
    remaining = iter(observed)
    if not all(group in remaining for group in expected):
        return False
    # 可多给附加目录。单值选项及同一个配置键不能被额外的不同取值覆盖。
    fixed = {key: value for key, value in expected if value is not None and key != "--add-dir"}
    actual = dict(observed)
    return (all(actual[key] == value for key, value in fixed.items())
            and all(key not in fixed or (key, value) in expected for key, value in observed))


def launch_options(vendor, argv, sid, *, origin=None, options_only=False):
    """origin(old) raises unless old is a recorded predecessor of sid; without it any other id is refused."""
    if not argv or Path(argv[0]).name != vendor or vendor not in ("claude", "codex"):
        raise ValueError("需要可核实的 Claude 或 Codex 本机启动命令")
    if vendor == "claude":
        argv = session_binding.without_clear_hook(argv)
    result = [argv[0], "--resume" if vendor == "claude" else "resume", sid]
    args = deque(argv[1:])
    directories = []
    context_suffix = ""
    switches = []
    while args:
        word, flag, value = _launch_option(vendor, args)
        if flag in _SESSION_OPTIONS:
            if options_only:
                raise ValueError("启动选项中含有额外的会话号")
            if value != sid:
                if origin is None:
                    raise ValueError("启动会话号与当前记录不同")
                origin(value)
        elif word in (("--strict-mcp-config", "--dangerously-skip-permissions") if vendor == "claude" else
                      _CODEX_SWITCHES):
            switches.append(word)
        elif flag:
            if not value or value.startswith("-"):
                raise ValueError("无法还原启动选项")
            if re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value):
                raise ValueError("启动参数含换行或控制字符，无法等价续接")
            if flag in ("--config", "-c") and not desktop_override(value) and not re.fullmatch(
                    r"""model_reasoning_effort=["']?[a-z]+["']?|mcp_servers\.[\w-]+\.(?:enabled|required)=(?:true|false)|"""
                    r"""features\.(?:memories|fast_mode)=(?:true|false)|service_tier=["']?default["']?""", value):
                raise ValueError("无法核实 Codex 配置项")
            if flag in ("--add-dir", "-C", "--cd") and not Path(value).is_absolute():
                raise ValueError("无法核实启动参数中的相对目录")
            if vendor == "claude" and flag == "--model":
                match = re.fullmatch(r"[a-zA-Z0-9._-]{1,100}(\[1m\])?", value)
                if not match:
                    raise ValueError("无法核实型号或上下文后缀")
                context_suffix = match[1] or ""
            elif flag in ("--model", "-m", "--effort", "--permission-mode", "--sandbox", "-s", "-a", "--ask-for-approval", "-p", "--profile") and not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", value):
                raise ValueError("无法核实型号、推理档或权限参数")
            if vendor == "claude" and flag == "--add-dir":
                directories.append(value)
                while args and not args[0].startswith("-"):
                    extra = args.popleft()
                    if not Path(extra).is_absolute() or any(ord(c) < 32 for c in extra):
                        raise ValueError("无法确认附加目录")
                    directories.append(extra)
            else:
                result.extend([flag, value])
        elif not options_only and not word.startswith("-") and not args:
            # A single trailing positional is the original first message. The
            # transcript contains it; replaying it would start another turn.
            break
        else:
            raise ValueError("原程序带有未识别的启动参数，无法等价续接")
    return result, switches, directories, context_suffix


def direct_argv(vendor, argv, sid):
    result, switches, directories, _ = launch_options(vendor, argv, sid)
    if directories:
        result.extend(["--add-dir", *directories])
    return result + switches


def codex_exec_argv(argv, sid, cwd):
    """Validate the option-only tail before keeping its original spelling and order."""
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise ValueError("无法确认 Codex 工作目录")
    if argv[1:3] == ["resume", sid]:
        argv = [argv[0], *argv[3:]]
    parsed, _, _, _ = launch_options("codex", argv, sid, options_only=True)
    for flag, value in zip(parsed[3::2], parsed[4::2]):
        if flag in ("-C", "--cd") and Path(value).resolve() != Path(cwd).resolve():
            raise ValueError("Codex 启动目录与登记不一致")
    return [argv[0], "resume", sid, *argv[1:]]


def direct_launch(vendor, argv, sid, command, cwd):
    """The roster supplies only the setup prefix. All options come from the live process."""
    prefix = codex_exec_prefix(command, reject_multiple=True) if vendor == "codex" else None
    resume = codex_exec_argv(argv, sid, cwd) if prefix else direct_argv(vendor, argv, sid)
    return resume, (prefix or "") + shlex.join(resume)


def resume_profile(vendor, argv, sid, path, *, origin=None):
    result, switches, directories, context_suffix = launch_options(vendor, argv, sid, origin=origin)
    skip_permissions = "--dangerously-skip-permissions" in switches
    settings = transcript.session_settings(vendor, path)
    model, effort = settings.get("model"), settings.get("effort")
    if vendor == "claude" and isinstance(model, str):
        model = model.removesuffix("[1m]")
    if not all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", v) for v in (model, effort)):
        raise ValueError("最近一轮缺少可确认的型号或推理档")
    # Replace launch defaults by the settings of the most recent actual turn.
    actual = {"--model": model + context_suffix, "--effort" if vendor == "claude" else "-c":
              effort if vendor == "claude" else "model_reasoning_effort=" + effort}
    with path.open("rb") as stream:
        for _, raw in transcript.reverse_lines(stream, path.stat().st_size):
            row = transcript.obj(transcript.decode(raw))
            if vendor == "claude" and not row.get("isSidechain") and row.get("permissionMode"):
                mode = row["permissionMode"]
                if mode not in ("auto", "default", "plan", "acceptEdits", "dontAsk", "bypassPermissions"):
                    raise ValueError("无法确认权限模式")
                permissions = mode
                if skip_permissions and mode != "bypassPermissions":
                    raise ValueError("跳过权限开关与最近一轮权限模式不一致")
                actual["--permission-mode"] = mode
                break
            if vendor == "codex" and row.get("type") == "turn_context":
                ctx = row["payload"]
                policy = ctx.get("sandbox_policy", {})
                if policy.get("type") not in ("workspace-write", "read-only", "danger-full-access") or ctx.get("approval_policy") not in ("never", "on-request", "untrusted", "on-failure"):
                    raise ValueError("无法确认 Codex 权限策略")
                # Compare effective restrictions as well as the CLI mode. Two
                # workspace-write turns can have different roots or network access.
                permissions = {key: ctx[key] for key in (
                    "approval_policy", "approvals_reviewer", "sandbox_policy", "permission_profile",
                    "file_system_sandbox_policy", "network_sandbox_policy") if key in ctx}
                actual.update({"--sandbox": policy["type"], "--ask-for-approval": ctx["approval_policy"]})
                break
        else:
            raise ValueError("缺少当前权限模式记录")
    aliases = {"-m": "--model", "--config": "-c", "-a": "--ask-for-approval", "-s": "--sandbox"}
    kept = result[:3]
    for flag, value in zip(result[3::2], result[4::2]):
        if aliases.get(flag, flag) not in actual or (aliases.get(flag, flag) == "-c" and not value.startswith("model_reasoning_effort=")):
            kept.extend((flag, value))
    if directories:
        kept.extend(["--add-dir", *directories])
    for flag, value in actual.items():
        if skip_permissions and flag == "--permission-mode":
            kept.append("--dangerously-skip-permissions")
        else:
            kept.extend((flag, value))
    kept.extend(word for word in switches if word != "--dangerously-skip-permissions")
    return kept, permissions


class MissingRecord(ValueError):
    pass


def record(vendor, sid):
    if vendor not in ("claude", "codex") or not re.fullmatch(catalog.UUID, sid or ""):
        raise ValueError("缺少可验证的代理会话号")
    paths = list(catalog.roots()[vendor].glob(("*/" + sid if vendor == "claude" else "**/rollout-*-" + sid) + ".jsonl"))
    if not paths:
        raise MissingRecord("尚未找到该会话的本地记录")
    if len(paths) != 1:
        raise ValueError("无法唯一定位原会话记录")
    return paths[0]


# One line of the handoff steward's log: "<date> <time> [<member>] <EVENT> {json}".
STEWARD_LINE = re.compile(r"\S+ \S+ \[([^\]]*)\] ([A-Z_]+) (\{.*\})")


def steward_chain(log, key, old, current):
    """Follow this member's own steward clears from old to current.

    CLEARED and ROSTER_SYNCED come only from the steward's own clear. The log keeps the
    first eight characters of each id; a fork on the path makes the chain ambiguous.
    """
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return False
    successors, path = {}, [old[:8]]
    for line in lines:
        match = STEWARD_LINE.fullmatch(line)
        if not match or match[1] != key or match[2] not in ("CLEARED", "ROSTER_SYNCED"):
            continue
        try:
            fields = json.loads(match[3])
        except ValueError:
            continue
        before, after = (fields.get(name) if isinstance(fields, dict) else None for name in ("old", "new"))
        if not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{8}", v) for v in (before, after)) or before == after:
            continue
        successors.setdefault(before, set()).add(after)
        if before == path[-1]:
            path.append(after)
    return (len(path) > 1 and path[-1] == current[:8] != old[:8]
            and all(len(successors[node]) == 1 for node in path[:-1]))


def roster_current(store, current):
    """Raise unless this member's roster names current and no other member owns it."""
    refused = "启动会话号与当前记录不同："
    table, _ = store.read(store.path)
    row = table.get(store.key)
    if not isinstance(row, dict) or row.get("agent_session") != current:
        raise ValueError(refused + "名册登记的不是当前会话号")
    owner = session_binding.session_owner(table, store.key, current)
    if owner:
        raise ValueError(refused + f"当前会话号已登记在 {owner} 名下")


def claude_status_path(pid):
    return catalog.roots()["claude"].parent / "sessions" / f"{pid}.json"


def claude_status_session(pid, started):
    """The session Claude records for this process, when the file belongs to that process.

    procStart is UTC and the process start is local; the same two-second window as the
    session catalog. A missing file, a different pid, or a start time that does not match
    is not proof, including after a pid is reused.
    """
    if type(pid) is not int or not isinstance(started, str):
        return None
    path = claude_status_path(pid)
    try:
        data = catalog.read_claude_session_json(path)
        recorded = catalog._utc_lstart(data["procStart"])
        observed = catalog._local_lstart(started)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    sid = data.get("sessionId")
    if data.get("pid") != pid or abs(recorded - observed) > 2 or not session_binding.valid_id(sid):
        return None
    return sid


def launch_origin(store, current):
    """Accept an earlier launch id only when this member's clear records lead from it to current.

    current must be the roster's agent_session, owned by no other member, and the steward's
    state must not name another id. The proof is the clear journal or the steward's log.
    """
    refused = "启动会话号与当前记录不同："

    def check(old):
        if not session_binding.valid_id(old) or not session_binding.valid_id(current):
            raise ValueError(refused + "会话号无法核实")
        roster_current(store, current)
        from steward._fleet_paths import universal_data_dir
        home = Path(os.environ.get("FLEET_HOME") or store.path.parent)
        data = Path(universal_data_dir(home, os.environ.get("STEWARD_DATA_DIR") or home / "steward/data")[0])
        try:
            observed = json.loads((data / ("state-" + store.key + ".json")).read_text())["session_id"]
        except FileNotFoundError:
            observed = None
        except (ValueError, OSError, TypeError, KeyError):
            raise ValueError(refused + "交接管家状态无法读取") from None
        if observed not in (None, current):
            raise ValueError(refused + "交接管家记录的当前会话号与名册不同")
        try:
            ids = session_binding.history(session_binding.journal(home, store.key))
        except ValueError:
            raise ValueError(refused + "清会话记录无效") from None
        if old in ids[:-1] and ids[-1] == current:
            return
        if observed == current and steward_chain(data / "steward.log", store.key, old, current):
            return
        raise ValueError(refused + "启动会话号是旧号，但找不到它换到当前号的记录")
    return check


def iterm_launch_origin(store, current, pid, started):
    """iTerm reseat accepts an old launch id when this process's Claude status names current.

    That proof does not consult the universal steward's state. Anything the status file
    does not prove falls through to launch_origin, whose errors stay as they were.
    """
    fallback = launch_origin(store, current)

    def check(old):
        if (session_binding.valid_id(old) and session_binding.valid_id(current)
                and claude_status_session(pid, started) == current):
            roster_current(store, current)
            return
        fallback(old)
    return check


def launcher(row):
    return [sys.executable, str(SCRIPTS / "tmux/member_launch.py"), row["seat"], *row["resume_argv"]]


def composer(vendor, rows):
    return (claude_composer if vendor == "claude" else codex_composer).inspect(rows)[0]


async def iterm_composer(terminal, row):
    screen = await terminal.session(row["iterm"]).async_get_screen_contents()
    rows = [iterm_draft.cells(screen.line(i)) for i in range(screen.number_of_lines)]
    return composer(row["vendor"], rows)


def turn_idle(row, known):
    if row["vendor"] == "claude":
        status_file = claude_status_path(row["pid"])
        try:
            status = json.loads(status_file.read_text())
        except (ValueError, OSError):
            return False, None
        if status.get("sessionId") != row["session"]:
            return False, None
        if status.get("status") == "shell":
            raise BackgroundTask("原标签挂着后台任务（监听、后台命令），迁走会断，先停掉再迁")
        return status.get("status") == "idle", None
    from sessions.member_activity import codex_tail
    tail = codex_tail(Path(row["record_path"]), known)
    return bool(tail[2] and tail[2][1] == "idle"), tail


async def source_idle(terminal, row, timeout):
    end = time.monotonic() + timeout
    known = None
    while True:
        state = await iterm_composer(terminal, row)
        idle, known = turn_idle(row, known)
        if state == "IDLE" and idle:
            return
        if time.monotonic() >= end:
            raise ValueError("等候空闲超时，原标签与清单均保留")
        await asyncio.sleep(0.5)


async def accepted(row, tmux, token):
    key = row["key"]
    session = tmux.owned(key, token)
    if not session:
        raise ValueError("无法核实本次 tmux 会话")
    path = Path(row["record_path"])
    before = path.stat().st_size
    move_wait = row.get("move_wait")
    await wait_tmux_prompt(row, session[0], move_wait if move_wait is not None else 45,
                           startup=move_wait is not None)
    return before


async def wait_tmux_prompt(row, target, timeout, *, check_turn=False, startup=False):
    # One control client for the bounded startup wait. No subprocess per redraw.
    binary = os.environ.get("FLEET_TMUX") or "/opt/homebrew/bin/tmux"
    socket = os.environ.get("FLEET_TMUX_SOCKET")
    args = ["-S", socket] if socket else ["-L", "fleet"]
    argv = [binary, *args, "-C", "attach", "-t", target]
    proc = await asyncio.create_subprocess_exec(*argv,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    async def capture():
        result = []
        while line := await proc.stdout.readline():
            if line.startswith(b"%end "):
                return b"".join(result).decode(errors="replace")
            if line.startswith(b"%error "):
                raise ValueError("tmux 读屏失败")
            if not line.startswith(b"%"):
                result.append(line)
        raise ValueError("tmux 续接进程提前退出")
    async def wait_prompt():
        await capture()
        end = time.monotonic() + timeout
        while True:
            proc.stdin.write(("capture-pane -e -p -t " + target + ":\n").encode())
            await proc.stdin.drain()
            screen = await capture()
            starting = row["vendor"] == "codex" and any(marker in screen for marker in
                    ("Resuming session…", "Waiting for startup", "Starting MCP servers"))
            idle = not check_turn or turn_idle(row, None)[0]
            rows = claude_composer.tmux_rows(screen)
            # /exit is a local command. A completed request's error banner can
            # coexist with an empty idle composer. Draft and dialog checks still apply.
            state = claude_composer.inspect(rows, report_rate_limit=False)[0] if check_turn else composer(row["vendor"], rows)
            if idle and not starting and state == "IDLE":
                return
            left = end - time.monotonic()
            if (check_turn or startup) and state in ("DRAFT_PRESENT", "DIALOG", "MENU"):
                raise PromptBusy(state, state if startup else "")
            if left <= 0:
                if startup:
                    raise StartupFailure(f"续回仍在加载，已等 {timeout} 秒")
                raise PromptBusy(state)
            await asyncio.sleep(min(left, 0.4))
    try:
        await asyncio.wait_for(wait_prompt(), timeout + 2)
    except PromptBusy:
        raise
    except asyncio.TimeoutError as error:
        if startup:
            raise StartupFailure(f"续回读屏超时，等候上限 {timeout} 秒") from error
        raise
    finally:
        proc.stdin.close()
        if proc.returncode is None:
            try:
                signal_child(proc, signal.SIGTERM, __file__, summarize_command(argv, "tmux"),
                             member=row.get("key"))
            except ProcessLookupError:
                pass
        await proc.wait()


async def ask_ack(row, tmux, token, offset):
    if not tmux.owned(row["key"], token):
        raise ValueError("验收前终端绑定变化")
    from subprocess import DEVNULL
    send = await asyncio.create_subprocess_exec("/bin/bash", str(SCRIPTS / "send-to-tmux.sh"),
            "--codex" if row["vendor"] == "codex" else "--queue-ok", "--", row["key"], ACK, "TMUX-OK",
            stdout=DEVNULL, stderr=DEVNULL)
    # Exit 1 means Enter was sent but the UI did not acknowledge it. The new
    # user/assistant pair in the pinned record is authoritative; never resend.
    if await send.wait() not in (0, 1):
        raise ValueError("验收消息未确认送达")
    end = time.monotonic() + 60
    asked = False
    with open(row["record_path"], "rb") as stream:
        stream.seek(offset)
        while time.monotonic() < end:
            pos = stream.tell()
            line = stream.readline()
            if not line.endswith(b"\n"):
                stream.seek(pos)
                await asyncio.sleep(0.3)
                continue
            entry = transcript.obj(transcript.decode(line))
            role, blocks = transcript.blocks(entry, row["vendor"])
            body = transcript.content(blocks).strip()
            if role == "user":
                asked = body == ACK
            if asked and role == "assistant" and body == "TMUX-OK":
                return
    raise ValueError("未读到本轮代理的 TMUX-OK 回话")


class ExistingMember:
    """Stage outside the live table. Publish by compare-and-swap under its writer lock."""
    def __init__(self, path, key, original, stage, read, save):
        self.path, self.key, self.original, self.stage = path, key, original, stage
        self.read, self.save = read, save
        self.new = None
        self.published = False

    def replace(self, old, new):
        import fcntl
        with self.path.with_suffix(self.path.suffix + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            table, previous = self.read(self.path)
            if table.get(self.key) != old:
                raise ValueError("成员登记在迁移期间变化")
            for key, other in table.items():
                if key != self.key and isinstance(other, dict) and (
                        other.get("agent_session") == new.get("agent_session") and new.get("agent_session")
                        or other.get("backend") == "tmux" and (other.get("session") or key) == self.key):
                    raise ValueError("另一成员已占用会话")
            table[self.key] = new
            self.save(self.path, table, previous)

    def add(self, row, token):
        self.new = {**self.original, "backend": "tmux", "session": self.key, "vendor": row["vendor"],
                    "moved_from_iterm": row["iterm"],
                    "agent_session": row["session"], "cwd": row["cwd"], "seat": row["seat"],
                    "resume_argv": row["resume_argv"], "cmd": shlex.join(row["resume_argv"])}
        self.new.pop("iterm", None)
        self.stage.write_text(json.dumps({self.key: {**self.new, "import_token": token}}))

    def finish(self, key, token):
        self.replace(self.original, self.new)
        self.published = True

    def remove(self, key, token):
        if self.published:
            self.replace(self.new, self.original)


async def move(tools, terminal, store, tmux, wait):
    original = store.original
    sid = original.get("iterm")
    if original.get("backend", "iterm") != "iterm" or not sid:
        raise ValueError("迁移需要已登记的 iTerm 标签")
    sid = terminal.registered_session_id(sid)
    processes = tools.Processes()
    rows = await tools.scan(terminal, processes, sid)
    if len(rows) != 1:
        raise ValueError("原标签没有唯一代理")
    source = rows[0]
    vendor, session = source["vendor"], source["session"]
    if original.get("agent_session") not in (None, session) or original.get("vendor") not in (None, vendor):
        raise ValueError("登记与当前代理身份不一致")
    if vendor == "codex" and not original.get("agent_session"):
        # Without a writer lock or rollout the scan falls back to the launch id, which /new may have left.
        proc = next((p for p in processes.list() if p.pid == source["pid"] and p.started == source["started"]), None)
        if proc is None or not tools.codex_writers(proc, processes.files(proc.pid)[1]):
            raise ValueError("读不到 Codex 的写入记录，名册也没登记会话号，无法确认当前会话")
    path = record(vendor, session)
    row = {**source, "key": store.key, "original_cmd": source["cmd"], "record_path": str(path),
           "move_wait": max(wait, 120),
           "cmd": tools.resume_command(vendor, source["launch"], source["args"], session)}
    tools.load_session(row)
    await source_idle(terminal, row, wait)
    argv, seat = source_profile(source["pid"], vendor, resolve_executable=True)
    # A clear keeps the process: its launch id is the member's origin, the target stays the current id.
    resume_argv, permissions = resume_profile(vendor, argv, session, path, origin=launch_origin(store, session))
    row.update(seat=seat, resume_argv=resume_argv, permissions=permissions)
    if source.get("env_names") and set(source["env_names"]) - {"CC_SEAT", "CLAUDE_CODE_OAUTH_TOKEN"}:
        raise ValueError("原标签登记了其他环境变量，无法等价续接")
    if not os.path.isabs(row["resume_argv"][0]):
        # argv[0] can be just "claude"; use the executable of the verified foreground PID.
        binary = next(p.executable for p in processes.list() if p.pid == source["pid"] and p.started == source["started"])
        if not Path(binary).is_absolute() or not os.access(binary, os.X_OK):
            raise ValueError("无法确认代理可执行文件")
        row["resume_argv"][0] = binary
    print("将续接 " + session, flush=True)
    await tools.takeover(row, terminal, processes, store, tmux, lambda text: print(text, flush=True), registered=True)


def snapshot(home, key, row):
    """Refresh the named member's watermark on demand, including after Fleet was closed."""
    if row.get("backend") != "tmux" or not re.fullmatch(r"[a-z0-9-]+", key):
        raise ValueError("上下文快照需要已登记的 tmux 成员")
    vendor, sid = member_vendor(row), row.get("agent_session")
    path = record(vendor, sid)
    usage = transcript.context(vendor, path)
    if not usage:
        raise ValueError("原会话尚无上下文用量")
    return save_snapshot(home, key, vendor, sid, path, usage)


def save_snapshot(home, key, vendor, sid, path, usage):
    from tempfile import NamedTemporaryFile
    if not re.fullmatch(r"[a-z0-9-]+", key) or not re.fullmatch(catalog.UUID, sid or ""):
        raise ValueError("快照绑定无效")
    root = Path(os.environ.get("CTX_SNAPSHOT_DIR") or Path.home() / ".claude/ctx-snapshot")
    window = {"current_usage": {"input_tokens": usage["used"]}, "context_window_size": usage["window"]}
    if usage["window"]:
        window["used_percentage"] = round(usage["used"] * 100 / usage["window"], 2)
    if vendor == "claude":
        try:
            status = json.loads((root / (sid + ".json")).read_text())
            if status.get("session_id") == sid and isinstance(status.get("context_window"), dict):
                window = status["context_window"]
        except (ValueError, OSError):
            pass
    payload = dict(member_key=key, session_id=sid, updated_at=path.stat().st_mtime, context_window=window)
    directory = Path(home) / "ctx-snapshot/by-member"
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / (key + ".json")
    try:
        if json.loads(dest.read_text()) == payload:
            return dest
    except (FileNotFoundError, ValueError):
        pass
    with NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
        json.dump(payload, stream)
    try:
        os.replace(stream.name, dest)
    finally:
        Path(stream.name).unlink(missing_ok=True)
    return dest


async def resume_one(tools, key, saved, table, temporary, *, after_ack=None):
    if not re.fullmatch(r"[a-z0-9-]+", key) or saved.get("import_token") or saved.get("session", key) != key:
        raise ValueError("成员键、终端或迁移状态无法核实")
    vendor, sid = member_vendor(saved), saved.get("agent_session")
    if not sid and saved.get("cmd") and not saved.get("resume_argv"):
        raise ValueError(f"这位是直接新开的、没记下会话号，续不上；仍在运行可在原窗格执行 join，或运行 fleet-member.py bind {key} 补绑，否则须重新开")
    try:
        path = record(vendor, sid)
    except MissingRecord:
        if not saved.get("initial_process") or after_ack is not None:
            raise
        # A brand-new idle agent can own an ID before its first durable turn.
        # Confirm only the original running instance; never re-create an empty history.
        from fleet_direct import bind
        if tools.Tmux().session(key):
            observed = dict(saved)
            del observed["resume_argv"]
            bind(tools, {key: observed}, key)
            if all(observed[k] == saved[k] for k in ("initial_process", "resume_argv", "seat", "agent_session")):
                return "ALIVE"
        raise ValueError("会话号已登记，但没有可核实的本地记录，无法冷续接；请核对原会话是否完成首轮并落盘") from None
    argv, seat = saved.get("resume_argv"), saved.get("seat")
    if (not isinstance(argv, list) or len(argv) < 3 or argv[1:3] != ["--resume" if vendor == "claude" else "resume", sid]
            or seat not in (("main", "pro") if vendor == "claude" else ("codex",))):
        raise ValueError("旧登记没有完整的续接配置")
    if any(other != key and isinstance(row, dict) and row.get("agent_session") == sid for other, row in table.items()):
        raise ValueError("会话号在清单中重复")
    row = {**saved, "key": key, "vendor": vendor, "session": sid, "record_path": str(path)}
    tools.load_session(row)
    tmux = tools.Tmux()
    processes = tools.Processes()
    live = tmux.session(key)
    original = saved.get("initial_process")
    if not live and isinstance(original, list) and len(original) == 2:
        # kill-server closes the PTY before the original CLI has finished exiting.
        # Wait only for the recorded generation, then apply the usual duplicate checks.
        pid, started = original
        if type(pid) is int and any(p.pid == pid and p.started == started for p in processes.list()):
            def gone():
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return True
                return False
            await tools.until(gone, 5)
    holders = tools.session_processes(processes, row)
    if live:
        if after_ack is not None:
            raise ValueError("原终端尚未关闭，未创建新的换座终端")
        verify_running(row, live, holders)
        return "ALIVE"
    if holders:
        raise ValueError("会话已在别处运行")
    token = tools.uuid.uuid4().hex
    tmux.staged_table = Path(temporary) / "resume.json"
    tmux.staged_table.write_text(json.dumps({key: {**saved, "import_token": token}}))
    try:
        try:
            tmux.up(key, token)
        except Exception as error:
            if after_ack is None:
                raise
            raise StartupFailure("目标程序无法启动") from error
        await accepted(row, tmux, token)
        live = tmux.owned(key, token)
        holders = tools.session_processes(processes, row)
        verify_running(row, live, holders)
        if after_ack is not None:
            await ask_ack(row, tmux, token, path.stat().st_size)
            verify_running(row, tmux.owned(key, token), tools.session_processes(processes, row))
            after_ack(row)
    except (Exception, asyncio.CancelledError):
        tmux.stop(key, token)
        raise
    return "RESUMED"


def verify_running(row, live, holders):
    if not live or len(holders) != 1 or holders[0].tty != Path(live[1]).name:
        raise ValueError("未核实续接代理与终端的唯一绑定")
    direct = row.get("initial_process") and row["initial_process"] == [holders[0].pid, holders[0].started]
    if direct:
        argv, seat = source_profile(holders[0].pid, row["vendor"], resolve_executable=True)
        if argv[:1] == [row["vendor"]]:
            argv = [holders[0].executable, *argv[1:]]
        argv, _ = direct_launch(row["vendor"], argv, row["session"], row.get("cmd"), row.get("cwd"))
    else:
        argv, seat = source_profile(holders[0].pid, row["vendor"])
    if row["vendor"] == "claude":
        argv = session_binding.without_clear_hook(argv)
        if argv[1:2] == ["--resume"] and argv[2:3] != [row["session"]]:
            current = catalog.claude_current({holders[0].pid: holders[0]}).get(holders[0].pid)
            if current and current[0] == row["session"]:
                argv = [*argv[:2], row["session"], *argv[3:]]
    if seat != row["seat"] or argv != row["resume_argv"]:
        raise ValueError("续接后的座位或启动参数与原配置不一致")
