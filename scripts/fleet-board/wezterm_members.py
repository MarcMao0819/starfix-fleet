"""Enroll agent processes launched in a local pane; identify people by conversation UUID."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

from host_send import acquire_lock
import wezterm_backend as wez

def join(args):
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=["secretary", "captain", "crew"], default="crew")
    parser.add_argument("--name")
    parser.add_argument("--captain")
    parser.add_argument("agent", nargs=argparse.REMAINDER)
    opt = parser.parse_args(args)
    home = Path(os.environ["FLEET_HOME"])
    if opt.agent:
        return launch(opt.agent[0], opt.agent[1:], dict(role=opt.role, name=opt.name, captain=opt.captain))
    print("OK join", wez.register(home, wez.current_member(home), opt.role, opt.name, opt.captain))
    return 0


def launch(vendor, args, registration=None):
    mux, pane = os.getenv("WEZTERM_UNIX_SOCKET"), os.getenv("WEZTERM_PANE", "")
    if vendor not in ("claude", "codex") or not mux or not wez.PANE.fullmatch(pane):
        raise ValueError("请在 WezTerm 窗格里启动舰员")
    folder = Path(os.environ["FLEET_HOME"]) / "wezterm-panes"
    folder.mkdir(parents=True, exist_ok=True)
    # Closing a GUI can terminate the launcher before its finally block runs.
    # A run uses a fresh filename, so an unlocked, published row is retired.
    for old in folder.glob("*.json"):
        lock_path = old.with_suffix(".lock")
        try:
            with lock_path.open("r+b") as lease:
                acquire_lock(lease, wait=False)
                old.unlink(missing_ok=True)
            lock_path.unlink(missing_ok=True)
        except OSError:
            continue
    program = shutil.which(vendor + ".exe") if os.name == "nt" else shutil.which(vendor)
    if not program:
        raise ValueError("请先安装原生 " + vendor + " 并把可执行文件加入 PATH")
    if vendor == "claude":
        base = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    else:
        base = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    lock = folder / (uuid.uuid4().hex + ".lock")
    record = lock.with_suffix(".json")
    try:
        with lock.open("x+b") as lease:
            acquire_lock(lease)
            # Codex draws its own current thread ID, including after /resume or /new.
            options = ["-c", 'tui.status_line=["model-name","session-id"]'] if vendor == "codex" else []
            env = dict(os.environ, FLEET_WEZTERM_MEMBER="1")
            with subprocess.Popen([program, *options, *args], env=env) as agent:
                row = dict(mux=mux, pane=pane, vendor=vendor, base=str(base.resolve()), pid=agent.pid)
                if registration:
                    row["registration"] = registration
                tmp = record.with_suffix(".tmp")
                tmp.write_text(json.dumps(row), encoding="utf-8")
                tmp.replace(record)
                try:
                    return agent.wait()
                finally:
                    record.unlink(missing_ok=True)
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        if len(args) >= 2 and args[0] == "--home":
            os.environ["FLEET_HOME"] = args[1]
            args = args[2:]
        if not args:
            print("Starfix 舰员窗格。输入 claude 或 codex。接回旧会话可输入 claude --resume 会话号 或 codex resume 会话号。")
            args = input("> ").strip().split()
            if not (len(args) == 1 or (len(args) == 3 and
                    (args[0], args[1]) in (("claude", "--resume"), ("codex", "resume")) and
                    re.fullmatch(wez.UUID, args[2]))):
                raise ValueError("请重新打开舰员终端，输入上面列出的启动命令")
        if args[0] == "join":
            sys.exit(join(args[1:]))
        else:
            sys.exit(launch(args[0], args[1:]))
    except (OSError, ValueError) as error:
        sys.exit(str(error))
