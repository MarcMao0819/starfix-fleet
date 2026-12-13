"""Switch the seat of one live, registered Claude member after a verified normal exit."""
import asyncio
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import re
import shlex
import tempfile

import fleet_move as move
from fleet_roster import member_vendor, read_table, save_table
from fleet_seat_result import Result, busy, failed, unsupported
from lib import isolation_guard


def with_model(argv, model):
    if model is None:
        return list(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}(?:\[1m\])?", model):
        raise ValueError("型号格式无效")
    result = list(argv)
    if "--model" in result[3:]:
        result[result.index("--model", 3) + 1] = model
    else:
        result.extend(["--model", model])
    return result


def window_tokens(window):
    if not isinstance(window, dict):
        return None
    usage = window.get("current_usage")
    if isinstance(usage, dict):
        fields = [usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
        if "input_tokens" in usage and all(type(v) is int and v >= 0 for v in fields):
            return sum(fields)
    size, pct = window.get("context_window_size"), window.get("used_percentage")
    if type(size) is int and size > 0 and type(pct) in (float, int) and 0 <= pct <= 100:
        return math.ceil(size * pct / 100)
    return None


def context_tokens(row, socket, pane, home):
    path = Path(row["record_path"])
    stamp = path.stat().st_mtime
    root = Path(os.environ.get("CTX_SNAPSHOT_DIR") or Path.home() / ".claude/ctx-snapshot")
    files = [root / "by-tmux" / f"{Path(socket).name}__{pane[1:]}.json",
             Path(home) / "ctx-snapshot/by-member" / (row["key"] + ".json")]
    candidates = []
    for file in files:
        try:
            data = json.loads(file.read_bytes())
            if not isinstance(data, dict) or data.get("session_id") != row["session"]:
                continue
            if file == files[0]:
                saved_socket = data.get("tmux_socket")
                if (not isinstance(saved_socket, str) or os.path.realpath(saved_socket) != os.path.realpath(socket)
                        or data.get("tmux_pane") != pane):
                    continue
            elif data.get("member_key") != row["key"]:
                continue
            updated = data.get("updated_at")
            used = window_tokens(data.get("context_window"))
            if type(updated) in (float, int) and math.isfinite(updated) and updated >= stamp and used is not None:
                candidates.append((updated, used))
        except (ValueError, OSError):
            continue
    if candidates:
        return max(candidates)[1]
    usage = move.transcript.context("claude", path)
    if usage is None:
        raise ValueError("没有可核实的当前上下文用量，已保留原座位")
    return usage["used"]


def source(tools, tmux, row):
    key = row["key"]
    result = tmux.call("list-panes", "-s", "-t", f"={key}:", "-F",
                       "#{pid}|#{session_id}|#{pane_id}|#{pane_tty}|#{socket_path}")
    fields = result.stdout.strip().split("|")
    if (result.returncode or len(fields) != 5 or not fields[0].isdigit()
            or not re.fullmatch(r"\$\d+", fields[1]) or not re.fullmatch(r"%\d+", fields[2])):
        raise ValueError("找不到成员的唯一 tmux 窗格")
    server, session, pane, tty, socket = fields
    holders = tools.session_processes(tools.Processes(), row)
    move.verify_running(row, [session, tty], holders)
    proc = holders[0]
    return (server, session, pane, socket, proc.pid, proc.started), proc.active


def exited(pid):
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


async def exit_source(tools, tmux, identity):
    server, _, pane, _, pid, _ = identity
    # A single client keeps the same server and pane through typing and Enter.
    result = tmux.call("if-shell", "-F", "-t", pane, "#{==:#{pid}," + server + "}",
                       f"send-keys -t {pane} -l /exit ; run-shell -d 0.3 ; send-keys -t {pane} Enter",
                       "display-message -p changed")
    if result.returncode or result.stdout.strip():
        raise ValueError("原窗格已变化或未收到退出命令")
    if not await tools.until(lambda: exited(pid), 30):
        raise ValueError("30 秒内未确认原程序退出")


async def wait_prompt(row, session, timeout):
    try:
        await move.wait_tmux_prompt(row, session, timeout, check_turn=True)
    except move.BackgroundTask:
        return busy("background_task", row["seat"])
    except asyncio.TimeoutError as error:
        return busy(getattr(error, "reason", "turn_busy"), row["seat"])


async def tmux_reseat(tools, path, home, args):
    table, _ = read_table(path)
    key = args.key
    saved = table.get(key)
    if not isinstance(saved, dict) or saved.get("backend") != "tmux" or key.startswith("_"):
        return Result("NOT_FOUND", "找不到已登记的 tmux 成员", reason="member_missing")
    if not re.fullmatch(r"[a-z0-9-]+", key) or not move.session_binding.follows(key, saved):
        return unsupported("binding_required")
    if args.wait < 0 or (args.max_context is not None and args.max_context < 0):
        raise ValueError("等待时间和上下文上限须为非负整数")
    saved = move.session_binding.refresh(path, key, saved, tools)
    result = await switch_tmux(tools, path, home, args, saved)
    return record_recovery(path, key, saved, result)


def record_recovery(path, key, saved, result):
    uncertain = result.recovery == "unverified"
    verified = result.code == "ALREADY" or result.recovery == "restored_original"
    if uncertain or (saved.get("reseat_unverified") and verified):
        updated = dict(saved)
        if uncertain:
            updated["reseat_unverified"] = True
        else:
            updated.pop("reseat_unverified", None)
        if updated != saved and read_table(path)[0].get(key) == saved:
            move.ExistingMember(path, key, saved, None, read_table, save_table).replace(saved, updated)
    return result


async def switch_tmux(tools, path, home, args, saved):
    key = args.key
    sid = saved["agent_session"]
    record = move.record("claude", sid)
    row = {**saved, "key": key, "vendor": "claude", "session": sid, "record_path": str(record)}
    tools.load_session(row)
    tmux = tools.Tmux()
    blocked = isolation_guard.check_tmux("fleet_reseat", row.get("session") or key, isolation_guard.fleet_tmux_options())
    if blocked:
        return Result("FAILED", blocked, saved["seat"], "test_isolation_blocked")
    identity, foreground = source(tools, tmux, row)
    _, session, pane, socket, pid, _ = identity
    row["pid"] = pid
    if not foreground:
        return busy("not_foreground", saved["seat"])
    if saved["seat"] == args.seat:
        return Result("ALREADY", "成员已在目标座位", args.seat)
    skipped = await wait_prompt(row, session, args.wait)
    if skipped:
        return skipped
    effective, permissions = move.resume_profile("claude", saved["resume_argv"], sid, record)
    argv = with_model(effective, args.model)
    new = {**saved, "seat": args.seat, "resume_argv": argv, "cmd": shlex.join(argv)}
    new.pop("reseat_unverified", None)
    if args.max_context is not None:
        used = context_tokens(row, socket, pane, home)
        if used > args.max_context:
            return Result("SKIP_BIG", f"当前上下文 {used} 词元，超过上限 {args.max_context}，已保留原座位", saved["seat"])
    if args.seat == "pro":
        try:
            move.pro_token()
        except (ValueError, OSError):
            return failed("pro_unavailable", saved["seat"])

    with tempfile.TemporaryDirectory() as temp:
        store = move.ExistingMember(path, key, saved, Path(temp) / "resume.json", read_table, save_table)

        def publish(confirmed):
            actual, mode = move.resume_profile("claude", confirmed["resume_argv"], sid, record)
            if (mode != permissions or with_model(actual, args.model) != with_model(effective, args.model)
                    or (args.model and args.model.startswith("claude-") and actual[actual.index("--model") + 1] != args.model)):
                raise ValueError("验收回合的启动配置与目标不一致")
            store.replace(saved, new)

        fresh, foreground = source(tools, tmux, row)
        if fresh != identity or read_table(path)[0].get(key) != saved:
            return failed("binding_changed")
        if not foreground:
            return busy("not_foreground", saved["seat"])
        skipped = await wait_prompt(row, session, 0)
        if skipped:
            return skipped
        try:
            await exit_source(tools, tmux, identity)
            current, _ = read_table(path)
            if current.get(key) != saved:
                raise ValueError("退出后成员登记已变化")
            await move.resume_one(tools, key, new, current, temp, after_ack=publish)
        except (Exception, asyncio.CancelledError) as error:
            reason = "startup_failed" if isinstance(error, move.StartupFailure) else "verification_failed"
            if not exited(row["pid"]):
                return failed("recovery_failed", recovery="unverified")
            try:
                current, _ = read_table(path)
                previous = current.get(key)
                binding = ("backend", "session", "agent_session", "vendor", "seat", "resume_argv", "cwd", "env_file", "import_token")
                if not isinstance(previous, dict) or any(previous.get(k) != saved.get(k) for k in binding):
                    raise ValueError("原座位的成员绑定已变化")
                await move.resume_one(tools, key, previous, current, temp)
            except Exception:
                return failed("recovery_failed", recovery="unverified")
            return failed(reason, saved["seat"], "restored_original")
    return Result("OK", "已在目标座位续接同一会话并收到 TMUX-OK", args.seat)

async def reseat(tools, path, home, args):
    """Legacy Python callers consume the same two CLI fields."""
    result = await tmux_reseat(tools, path, home, args)
    return result.code, result.detail


def verification_failure(error, *, recovery="none"):
    # iTerm 会包装原异常，保留实际失败的类型和首行。
    shown = error
    if (error.__cause__ is not None and type(error).__name__ == "ImportErrorDetail"
            and str(error).startswith("无法完成 iTerm2 操作")):
        shown = error.__cause__
    line = next((part.strip() for part in str(shown).splitlines() if part.strip()), "")
    detail = "座位验收失败：" + type(shown).__name__ + ((" " + line) if line else "")
    return Result("FAILED", detail, reason="verification_failed", recovery=recovery)


def run(tools, path, home, args):
    saved = read_table(path)[0].get(args.key)
    if not isinstance(saved, dict) or args.key.startswith("_") or "import_token" in saved:
        return Result("NOT_FOUND", "找不到已登记的成员", reason="member_missing")
    if member_vendor(saved) != "claude":
        return unsupported("not_claude")
    if args.wait < 0 or (args.max_context is not None and args.max_context < 0):
        raise ValueError("等待时间和上下文上限须为非负整数")
    backend = saved.get("backend", "iterm")
    pending = backend == "iterm" and saved.get("reseat_unverified")
    try:
        if backend == "tmux":
            return asyncio.run(tmux_reseat(tools, path, home, args))
        if backend != "iterm":
            return unsupported("unsupported_backend")
        from fleet_iterm_reseat import binding_reason, switch
        if reason := binding_reason(saved):
            result = unsupported(reason)
        else:
            result = tools.with_iterm(lambda terminal: switch(tools, terminal, path, saved, args), tools.ITermControl)
            pending = pending or result.recovery == "unverified"
            record_recovery(path, args.key, saved, result)
    except move.ProUnavailable:
        result = failed("pro_unavailable")
    except Exception as error:
        result = verification_failure(error)
    # 只有本次核实成功或已核实回滚才能解除待核实状态。
    if pending and result.code not in ("OK", "ALREADY") and result.recovery != "restored_original":
        return replace(result, seat=None, recovery="unverified")
    return result
