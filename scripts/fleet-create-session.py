#!/usr/bin/env python3
"""Run one step of the native new-member form against an owned tmux session."""

import argparse
import asyncio
import fcntl
import hashlib
import importlib.util
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from lib import member_ready, member_rules


class StepFailure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def sibling(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fleet = sibling("fleet_import", "fleet-import.py")
members = sibling("fleet_member", "fleet-member.py")


def pending(path, key):
    table, previous = members.read_table(path)
    return table, previous, table.get(key) or {}


def start(tmux, key, token):
    if tmux.owned(key, token):
        return
    if tmux.session(key):
        raise fleet.ImportErrorDetail("同名终端已存在。请撤销这次创建，换个名字再试。")
    tmux.up(key, token)
    pane = f"={key}:"
    tmux.call("resize-window", "-t", pane, "-x", "168", "-y", "42",
              ";", "set-window-option", "-ut", pane, "window-size")


def creation_vendor(requested, row):
    # MiniMax is a form choice. The staged command identifies its actual terminal client.
    if requested == "minimax" and members.launch_family(row.get("cmd")) == "opencode":
        return "opencode"
    return requested


def finish(path, key, token, main, vendor=None):
    # Clear the pending marker and switch the main captain in the same table write.
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        table, previous, row = pending(path, key)
        if row.get("import_token") != token:
            raise fleet.ImportErrorDetail("这次创建的登记已变化，请重新打开表单。")
        if main:
            if members.role(key, row) != "captain":
                raise fleet.ImportErrorDetail("只有舰长才能设为主舰长。")
            for other_key, member in members.member_rows(table).items():
                if members.role(other_key, member) == "captain":
                    member.pop("main", None)
            row["main"] = True
        if vendor == "minimax" and creation_vendor(vendor, row) == "opencode":
            row["vendor"] = "opencode"
        row["creation_id"] = token
        del row["import_token"]
        for meta in ("_create_artifacts", "_cursor_chat_existed", "_draft_existed", "_lock_existed"):
            row.pop(meta, None)
        members.save_table(path, table, previous)


TRUST_KEY_LIMITS = {"Down": (3, 1.5), "Up": (3, 1.5), "Enter": (2, 2.0)}


def wait_for_prompt(tmux, key, token, vendor, expected_cwd=None, *, allow_start=False):
    if allow_start:
        start(tmux, key, token)
    timeout = 75.0 if vendor in ("cursor", "cursor-agent", "cursor-crew") else 30.0
    deadline = time.monotonic() + timeout
    sent_counts = {}
    last_sent_at = {}
    seen_trust = None
    stable_codex_pane = None
    first_idle_at = 0.0
    while True:
        pane = tmux.owned_pane(key, token)
        if pane is None or pane[3] != "0":
            raise StepFailure("terminal_exited", "终端会话在就绪前已退出。")
        sid, pane_id, _tty, _dead, sync, windows, pane_count = pane
        if sync != "0" or windows != "1" or pane_count != "1":
            raise StepFailure("trust_required", "目标终端结构异常，已停止自动确认。")
        captured = tmux.call("capture-pane", "-e", "-p", "-t", pane_id)
        if captured.returncode != 0:
            recheck = tmux.owned_pane(key, token)
            if recheck is None or recheck[3] != "0":
                raise StepFailure("terminal_exited", "终端会话在就绪前已退出。")
            frame = ""
        else:
            frame = captured.stdout
        decision = member_ready.trust_decision(vendor, frame, expected_cwd)
        if decision is not None:
            stable_codex_pane = None
        if decision == "refuse":
            raise StepFailure("trust_required", "工作目录信任框未通过路径核对或出现其他确认框，已停止自动确认。")
        if decision in TRUST_KEY_LIMITS:
            now = time.monotonic()
            max_tries, retry_delay = TRUST_KEY_LIMITS[decision]
            count = sent_counts.get(decision, 0)
            stable = seen_trust == decision
            seen_trust = decision
            ready_to_send = (
                stable and count < max_tries and
                (count == 0 or now - last_sent_at[decision] >= retry_delay)
            )
            if ready_to_send:
                fresh_pane = tmux.owned_pane(key, token)
                if fresh_pane is None or fresh_pane[3] != "0":
                    raise StepFailure("terminal_exited", "终端会话在就绪前已退出。")
                if fresh_pane != pane:
                    raise StepFailure("trust_required", "目标终端在核对期间发生变化，已停止自动确认。")
                fresh_cap = tmux.call("capture-pane", "-e", "-p", "-t", pane_id)
                if fresh_cap.returncode != 0:
                    raise StepFailure("terminal_exited", "终端会话在就绪前已退出。")
                if member_ready.trust_decision(vendor, fresh_cap.stdout, expected_cwd) == decision:
                    if not tmux.send_trust_key(sid, pane_id, token, decision):
                        raise StepFailure("trust_required", "目标终端状态已变化，未能确认工作目录信任。")
                    sent_counts[decision] = count + 1
                    last_sent_at[decision] = time.monotonic()
                    seen_trust = None
        else:
            seen_trust = None
            if not member_ready.is_ready(vendor, frame):
                stable_codex_pane = None
            elif vendor not in ("codex", "glm", "minimax"):
                return
            elif stable_codex_pane != (sid, pane_id):
                stable_codex_pane = (sid, pane_id)
                first_idle_at = time.monotonic()
            elif time.monotonic() - first_idle_at >= 0.5:
                return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise StepFailure("ready_failed", "还没看到可以输入的提示。可以打开终端检查登录或启动命令，再点重试。")
        time.sleep(min(0.2, remaining))


WELCOME_FILE_LIMITS = {
    "cursor-agent": 500,
    "opencode": 1024,
    "codex": 1024,
    "glm": 1024,
    "minimax": 1024,
}


def welcome_file_path(path, key, token):
    return path.parent / ".welcome-messages" / f"{key}-{token[:12]}.md"


def _unlink_regular(target):
    try:
        info = os.lstat(target)
    except OSError:
        return
    if stat.S_ISREG(info.st_mode):
        try:
            os.unlink(target)
        except OSError:
            pass


def cleanup_creation_files(path, key, token, artifacts, *,
                           cursor_chat_existed=False, lock_existed=False):
    home = path.parent.resolve()
    _unlink_regular(welcome_file_path(home / path.name, key, token))
    drafts = home / ".send-drafts"
    _unlink_regular(member_rules.welcome_draft_path(drafts, key, token))
    sock = os.environ.get("FLEET_TMUX_SOCKET") or "fleet"
    lock_file = drafts / (hashlib.sha256(f"tmux:{sock}:{key}".encode("utf-8")).hexdigest() + ".lock")
    if not lock_existed:
        _unlink_regular(lock_file)
    if not cursor_chat_existed:
        _unlink_regular(home / "cursor-chats" / f"{key}.json")
    member_rules.rollback(artifacts)


def prepare_welcome(path, key, token, vendor, message):
    keyword = "舰队欢迎-" + token[:12]
    limit = WELCOME_FILE_LIMITS.get(vendor)
    if limit is None:
        return message + "\n\n" + keyword, keyword
    stripped = message.strip()
    full = message + "\n\n" + keyword
    if len(full.encode("utf-8")) >= limit or re.search(r"[\x00-\x1f\x7f]", stripped):
        target = welcome_file_path(path, key, token)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(message)
        prompt = f"完整读 {target.resolve()} 照做。 {keyword}"
        if len(prompt.encode("utf-8")) >= limit or re.search(r"[\x00-\x1f\x7f]", prompt):
            raise fleet.ImportErrorDetail("欢迎语文件路径无效")
        return prompt, keyword
    return f"{stripped} {keyword}", keyword


def run(args):
    path = Path(os.environ["FLEET_TABLE"])
    key, token = args.key, args.token
    tmux = fleet.Tmux()
    _, _, row = pending(path, key)
    if args.step == "register":
        if row.get("import_token") == token:
            return
        if row or tmux.session(key):
            raise fleet.ImportErrorDetail("这个名字对应的编号已被占用，请修改名字后再创建。")
        if args.env_file and fleet.command([sys.executable, fleet.SCRIPTS / "tmux/env-file.py",
                                            "check", args.env_file]).returncode:
            raise fleet.ImportErrorDetail("请选只有自己能读写的环境变量文件，或清空此项。")
        if not args.default_folder and not Path(args.cwd).is_dir():
            raise fleet.ImportErrorDetail("工作文件夹找不到，请重新选择。")
        values = {"key": key, "name": args.name, "role": args.role, "brief": args.brief,
                  "cmd": args.command, "cwd": args.cwd, "captain": args.captain, "env-file": args.env_file,
                  "profile": getattr(args, "profile", None), "seat": args.seat, "model": args.model, "effort": args.effort,
                  "display-vendor": args.display_vendor, "import-token": token}
        defaults = ["--default-folder"] if args.default_folder else []
        if args.minimax_key_file:
            defaults.append("--minimax-key-file")
        notice = fleet.run_member("add", *defaults, *(f"--{name}={value}" for name, value in values.items() if value is not None))
        if notice:
            print(notice)
        return
    if args.step == "undo" and not row and not tmux.owned(key, token):
        return
    if row.get("import_token") != token:
        raise fleet.ImportErrorDetail("这次创建的登记已变化，无法确认它属于这次操作。")
    vendor = creation_vendor(args.vendor, row)
    if args.step == "launch":
        start(tmux, key, token)
    elif args.step == "ready":
        wait_for_prompt(tmux, key, token, vendor, row.get("cwd"))
    elif args.step == "welcome":
        if not tmux.owned(key, token):
            raise StepFailure("terminal_exited", "终端会话已退出。")
        message = sys.stdin.read()
        outgoing, keyword = prepare_welcome(path, key, token, vendor, message)
        send_env = {**os.environ, "FLEET_SEND_WAIT": "3", "FLEET_WELCOME_DRAFT_TOKEN": token}
        if vendor == "claude":
            send_env["FLEET_CLAUDE_WELCOME_CWD"] = row.get("cwd") or ""
        elif vendor == "agy":
            send_env["FLEET_TARGET_VENDOR"] = "agy"
        elif vendor == "cursor-agent":
            send_env["FLEET_TARGET_VENDOR"] = "Cursor"
        elif vendor in ("codex", "glm", "minimax"):
            send_env["FLEET_CODEX_WELCOME_TOKEN"] = token
        result = fleet.command(["/bin/bash", fleet.SCRIPTS / "send-to-tmux.sh", "--", key,
                                outgoing, keyword],
                               env=send_env)
        answer = result.stdout.split()
        if answer[:1] == ["TRUST_REQUIRED"]:
            raise StepFailure("trust_required", "Claude 的工作目录或审批状态待确认，未输入欢迎语。")
        if result.returncode == 0 and answer[:1] == ["DELIVERED"]:
            return
        if answer[:1] and (answer[0].startswith("UNCONFIRMED") or answer[0] == "KW_MISMATCH_ABORT"):
            print("UNCERTAIN")
            return
        raise fleet.ImportErrorDetail("第一句话还没发出去，终端可能正忙。请稍后重试。")
    elif args.step == "finish":
        finish(path, key, token, args.main, args.vendor)
    elif args.step == "undo":
        artifacts = row.get("_create_artifacts") or []
        cursor_chat_existed = bool(row.get("_cursor_chat_existed"))
        lock_existed = bool(row.get("_lock_existed"))
        tmux.stop(key, token)
        fleet.run_member("remove", key, f"--import-token={token}")
        cleanup_creation_files(path, key, token, artifacts,
                               cursor_chat_existed=cursor_chat_existed,
                               lock_existed=lock_existed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("register", "launch", "ready", "welcome", "finish", "undo"))
    for field in ("name", "role", "brief", "command", "cwd", "captain", "env-file",
                  "vendor", "profile", "seat", "model", "effort", "display-vendor"):
        parser.add_argument("--" + field)
    parser.add_argument("--key", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--default-folder", action="store_true")
    parser.add_argument("--minimax-key-file", action="store_true")
    parser.add_argument("--main", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]+", args.key) or not re.fullmatch(r"[a-f0-9]{32}", args.token):
        parser.error("创建编号无效")
    try:
        run(args)
    except StepFailure as error:
        print(f"CODE {error.code}")
        print(f"ERR {error.message}", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError, members.MemberError, fleet.ImportErrorDetail) as error:
        print(f"ERR {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
