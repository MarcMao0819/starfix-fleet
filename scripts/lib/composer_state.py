"""Read a terminal composer with the same parsers as the senders."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

SCRIPTS = Path(__file__).resolve().parents[1]
for path in (SCRIPTS, SCRIPTS / "lib"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from lib import isolation_guard
import agy_composer
import claude_composer
import codex_composer
from lib.member_ready import plain_screen, trust_decision
from sessions.agents import transport_vendor
from sessions.tmux_activity import tmux_command
from steward.handoff_terminal import opencode_box

CODES = {"IDLE": 0, "DRAFT": 10, "STARTING": 11, "BUSY": 12, "UNAVAILABLE": 75}
INSPECT = {"claude": claude_composer.inspect, "codex": codex_composer.inspect,
           "agy": agy_composer.inspect}
NO_READER = {"gemini", "kimi", "zcode", "dsh", "deepseek"}
VENDORS = set(INSPECT) | NO_READER | {"cursor-agent", "opencode"}
STARTUP = {
    "resuming": re.compile(r"resuming session(?:\s|[….]|$)", re.I),
    "mcp": re.compile(r"(?:starting mcp servers?|mcp startup in progress)(?:\s|[….]|$)", re.I),
    "startup": re.compile(r"waiting for startup(?:\s|[….]|$)", re.I),
}
BUSY = {"WORKING": "working", "DIALOG": "dialog", "MENU": "menu", "TARGET_RATE_LIMITED": "rate-limited"}
CURSOR_PROMPT = re.compile(r"〔[^〕]+〕下一句（同一会话，带上下文；/quit 退出）>(.*)")
CURSOR_LIMIT = re.compile(
    r"^(?:error[: ]+|api error[: ]+)?(?:http (?:error )?429\b|429 too many requests|quota exceeded|"
    r"usage limit reached|rate limit exceeded)", re.I)
SHELL_DETECT = 'source "$1"; TAIL="$(cat)"; detect_cli'


def cursor_box(screen):
    """The cursor-crew parser also used by composer.sh."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    match = CURSOR_PROMPT.fullmatch(lines[-1]) if lines else None
    if not match:
        return "BUSY", ""
    draft = match.group(1).strip()
    if draft:
        return "DRAFT_PRESENT", draft
    previous = next((i for i in range(len(lines) - 2, -1, -1) if "〕下一句（同一会话" in lines[i]), -1)
    if any(CURSOR_LIMIT.match(line) for line in lines[previous + 1:-1]):
        return "TARGET_RATE_LIMITED", ""
    return "IDLE", ""


def run_reader(argv, env, deadline, text=None, *, cwd=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(argv, 0)
    return subprocess.run(argv, input=text, capture_output=True, text=True, check=True,
                          timeout=remaining, env=env, cwd=cwd).stdout


def normalized_vendor(value):
    name = transport_vendor(value)
    if name == "antigravity":
        return "agy"
    if name in ("codsh", "dsh-cc", "dshline"):
        return "dsh"
    if name and name.startswith(("codex-", "claude-")):
        name = name.partition("-")[0]
    return name


def detected_vendor(rows, plain, command, env, deadline):
    name = normalized_vendor(command)
    if name in VENDORS:
        return name
    if CURSOR_PROMPT.fullmatch(next((line.strip() for line in reversed(plain.splitlines()) if line.strip()), "")):
        return "cursor-agent"
    if agy_composer.inspect(rows)[0] != "BUSY":
        return "agy"
    if claude_composer.inspect(rows)[0] != "BUSY" or re.search(r"^\s*(?:Claude Code|Claude\s+v\d)", plain, re.M):
        return "claude"
    caption = re.search(r"^\s*[│┃>• ]*(?:Google\s+)?(Gemini|Kimi|ZCode|DSH)\s+(?:CLI|v?\d|\()", plain, re.M | re.I)
    if caption:
        return caption[1].lower()
    detected = run_reader(["/bin/bash", "-c", SHELL_DETECT, "composer-state", str(SCRIPTS / "lib/composer.sh")],
                          env, deadline, plain).strip()
    if detected == "codex":
        return "codex" if re.search(r"(?m)^›(?:\s|$)|OpenAI Codex", plain) else None
    return detected if detected in VENDORS else None


def visible_text(rows):
    return "\n".join("".join(ch.replace("\0", " ") for ch, _ in line).rstrip() for line in rows)


def sender_inspection(vendor, rows, monochrome=False, *, report_rate_limit=True):
    if vendor == "codex":
        return codex_composer.inspect(rows)
    inspector = INSPECT.get(vendor)
    if inspector is not None:
        return inspector(rows, monochrome=monochrome, report_rate_limit=report_rate_limit)
    plain = visible_text(rows)
    return (cursor_box if vendor == "cursor-agent" else opencode_box)(plain)


def inspect(vendor, rows):
    """Return a sender state and its draft, with a separate startup reason."""
    plain = visible_text(rows)
    tail = "\n".join(plain.splitlines()[-25:])
    if trust_decision(vendor, tail, None) is not None:
        return "DIALOG", "", None
    state, body = sender_inspection(vendor, rows)
    if state not in ("DIALOG", "MENU"):
        draft_lines = {line.strip() for line in body.splitlines()}
        for line in reversed([line for line in tail.splitlines() if line.strip()][-9:]):
            if line.strip() in draft_lines:
                continue
            status = line.lstrip(" │┃•◦✢✻·⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
            for detail, pattern in STARTUP.items():
                if pattern.match(status):
                    return "STARTING", "", detail
    return state, body, None


def suggestion(vendor, rows):
    start = next((line for line in reversed(rows) if line and line[0][0] in ("❯", "›", ">")), ())
    tail = start[1:]
    if any(faint and ch.strip() for ch, faint in tail):
        return True
    if vendor == "claude":
        return bool(re.fullmatch(r'Try "[^"\n]+"', "".join(ch for ch, _ in tail).strip()))
    if vendor == "opencode":
        return bool(re.search(r"^\s*┃\s*Ask anything", visible_text(rows), re.M))
    return False


def own_draft(home, target, draft, env):
    path = Path(home) / ".send-drafts" / hashlib.sha256(target.encode()).hexdigest()
    path = isolation_guard.record_path(path, env)
    try:
        if path is None or not path.is_file() or path.stat().st_size > 256 * 1024:
            return False
        saved = path.read_text(encoding="utf-8")
        if saved.startswith("\0"):
            saved, _, _ = json.loads(saved[1:])
        return isinstance(saved, str) and claude_composer.same_paste(draft, saved)
    except (OSError, ValueError, TypeError):
        return False


def map_state(vendor, rows, home, target, env):
    state, draft, reason = inspect(vendor, rows)
    if state == "STARTING":
        return state, reason
    if state == "IDLE":
        return "IDLE", "suggestion" if suggestion(vendor, rows) else "empty"
    if state == "DRAFT_PRESENT":
        return "DRAFT", "own" if own_draft(home, target, draft, env) else "human"
    return "BUSY", BUSY.get(state, "frame")


def read_target(backend, target, socket, env, deadline):
    if backend == "tmux":
        options = ["-S", socket] if socket is not None else isolation_guard.fleet_tmux_options(env)
        checked, blocked = isolation_guard._checked_tmux_socket("composer-state", target, options, env)
        if blocked or not target:
            return None, None, "no-target"
        pane = target if target.startswith(("%", "$")) or ":" in target else "=" + target.removeprefix("=") + ":"
        argv = [tmux_command()[0], *(["-S", checked] if checked else options), "-N", "-u"]
        try:
            frame = run_reader([*argv, "display-message", "-p", "-t", pane, "#{pane_current_command}",
                                ";", "capture-pane", "-e", "-p", "-t", pane], env, deadline)
            command, _, screen = frame.partition("\n")
            return claude_composer.tmux_rows(screen), command, None
        except (OSError, subprocess.SubprocessError):
            return None, None, "no-target"
    # The read-only command never consults the roster. The release demo exception
    # for sending to a live iTerm target remains local to delivery paths.
    env = dict(env)
    env.pop(isolation_guard.ITERM_ALLOW, None)
    origin = isolation_guard.iterm2_origin()
    if not origin or isolation_guard.check_iterm("composer-state", target, env, osascript=None, iterm2=origin):
        return None, None, "iterm-api"
    source = ("import json, sys; from lib.iterm_draft import read; "
              "json.dump(read(sys.argv[1]), sys.stdout)")
    try:
        rows = json.loads(run_reader([sys.executable, "-B", "-c", source, target.rsplit(":", 1)[-1]],
                                     env, deadline, cwd=SCRIPTS))
    except (OSError, subprocess.SubprocessError):
        return None, None, "iterm-api"
    return (rows, None, None) if rows else (None, None, "no-target")


def query(backend, target, *, socket=None, vendor=None):
    deadline = time.monotonic() + 0.78
    env = dict(os.environ)
    home = Path(env.get("FLEET_HOME") or Path.home() / "fleet-data")
    if vendor is not None:
        vendor = normalized_vendor(vendor)
        if vendor not in VENDORS:
            return "UNAVAILABLE", "unknown-cli"
        if vendor in NO_READER:
            return "UNAVAILABLE", "no-reader"
    rows, command, error = read_target(backend, target, socket, env, deadline)
    if error:
        return "UNAVAILABLE", error
    if vendor is None:
        try:
            vendor = detected_vendor(rows, visible_text(rows), command, env, deadline)
        except (OSError, subprocess.TimeoutExpired):
            return "UNAVAILABLE", "unknown-cli"
    if vendor in NO_READER:
        return "UNAVAILABLE", "no-reader"
    if vendor not in VENDORS:
        return "UNAVAILABLE", "unknown-cli"
    return map_state(vendor, rows, home, target, env)


def read_retry_frame(home, backend, target, socket=""):
    """Use only the selected terminal, without starting an application or taking a send lock."""
    from steward.clear_proof import ITERM_SCRIPT
    env = dict(os.environ, FLEET_HOME=str(home))
    deadline = time.monotonic() + 0.8

    def read(argv, script=None):
        return run_reader(argv, env, deadline, script)

    try:
        if backend == "tmux":
            if socket:
                env["FLEET_TMUX_SOCKET"] = socket
            opts = isolation_guard.fleet_tmux_options(env)
            checked, blocked = isolation_guard._checked_tmux_socket("composer-state", target, opts, env)
            if not blocked:
                argv = [tmux_command()[0], *(["-S", checked] if checked else opts), "-N", "-u"]
                return read([*argv, "capture-pane", "-e", "-p", "-t", "=" + target + ":"])
        elif backend == "iterm":
            runner = shutil.which("osascript")
            if runner and not isolation_guard.check_iterm("composer-state", target, env, osascript=runner,
                                                            iterm2=None):
                if read([runner, "-e", 'application "iTerm2" is running']).strip().lower() == "true":
                    return read([runner, "-", target], ITERM_SCRIPT)
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def empty_and_unqueued(vendor, screen):
    """A complete idle frame with no queue block proves the composer is empty."""
    rows = claude_composer.tmux_rows(screen)
    lines = ["".join(cell for cell, _ in row).rstrip() for row in rows]
    if inspect(vendor, rows) != ("IDLE", "", None):
        return False
    if vendor == "claude":
        return claude_composer.queue_marker(lines) is None
    if vendor == "codex":
        return (codex_composer.queue_count(screen, "") == 0
                and not any("queued follow-up inputs" in line.lower() for line in lines))
    return False


if __name__ == "__main__":
    if sys.argv[1:] != ["cursor"]:
        raise SystemExit(2)
    state, draft = cursor_box(sys.stdin.read())
    print(state)
    if draft:
        sys.stdout.write(draft)
