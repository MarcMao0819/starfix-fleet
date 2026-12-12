"""Restore one registered tmux member from the roster, the pane journal, and vendor records.

App reopen and the CLI batch both call restore_member. Creating a member still uses
fleet-tmux.sh up and does not come through here. A failed probe is not a dead server.
"""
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
import time
from zoneinfo import ZoneInfo

if __name__ == "__main__" or __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fleet_roster import MemberError, launch_family, launch_words, member_vendor, read_table, save_table
from sessions.agents import AGENTS, VENDOR_ALIASES, effective_vendor, transport_vendor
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


class Decision:
    def __init__(self, status, reason, session=None, detail=None):
        self.status = status
        self.reason = reason
        self.session = session
        self.detail = detail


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
        row = table.get(key)
        if not isinstance(row, dict) or row.get("import_token") or row.get("backend") != "tmux":
            return Decision("PENDING", "roster-changed")
        registered = row.get("agent_session") if isinstance(row.get("agent_session"), str) else ""
        vendor = _vendor(row)
        trusted, problem = _journal_target(home, key, registered, table)
        if problem:
            return Decision("PENDING", problem, registered or None)
        sid = trusted or registered
        if vendor == "cursor-agent" and not sid:
            sid = _cursor_signal(row)
        if not sid or not _record_ok(vendor, sid, row, table, key):
            return Decision("PENDING", "no-signal", registered or None)
        if session_owner(table, key, sid):
            return Decision("PENDING", "journal-neighbor", registered or None)
        argv, bare, rewritten = _arguments(row, vendor, sid)
        if argv is None and not bare and not rewritten:
            return Decision("PENDING", "no-signal", registered or None)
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
        if changed:
            save_table(path, table, previous)
        decision = Decision("LAUNCH", "ready", sid)
        if changed:
            decision.prior = before
            decision.wrote = _fields(row)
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
    try:
        result = subprocess.run(["/bin/bash", str(script), "up", key],
                                capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as error:
        _revert(path, key, decision)
        return Decision("FAIL", "launch-failed", decision.session, _safe(error))
    text = result.stdout or ""
    if result.returncode == 0 and f"SKIP {key}" in text:
        return Decision("ALIVE", "already-running", decision.session)
    if result.returncode != 0 or f"UP {key}" not in text:
        _revert(path, key, decision)
        return Decision("FAIL", "launch-failed", decision.session, (result.stderr or "").strip() or "launch-failed")
    if not decision.session or not _opened(path, key, decision.session):
        _revert(path, key, decision)
        return Decision("FAIL", "verify-failed", decision.session)
    return Decision("RESUMED", "opened", decision.session)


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
        return _catalog_record("codex", sid)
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


def _catalog_record(vendor, sid):
    from fleet_move import MissingRecord, record
    try:
        record(vendor, sid)
    except (MissingRecord, ValueError, OSError):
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
    command = row.get("cmd") or ""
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
    if words and session_argument(words, sid) >= 0:
        return None, True, None
    flag = FLAG.get(vendor)
    if not words or not flag or not _program_matches(words[0], vendor):
        return None, False, None
    base = _without_session(words)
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
    new_cmd = old_cmd
    if isinstance(old_cmd, str) and (
            (old_argv is not None and old_cmd == shlex.join(old_argv)) or shlex.join(launch_words(old_cmd)) == old_cmd.strip()):
        new_cmd = shlex.join(argv)
    if row.get("agent_session") == sid and row.get("resume_argv") == argv and row.get("cmd") == new_cmd:
        return False
    row["agent_session"] = sid
    row["resume_argv"] = argv
    if new_cmd != old_cmd:
        row["cmd"] = new_cmd
    return True


def _opened(path, key, sid):
    commands = _commands(key)
    if any(re.search(r"(^|[\s=])" + re.escape(sid) + r"($|\s)", command) for command in commands):
        return True
    try:
        table, _ = read_table(path)
    except MemberError:
        return False
    row = table.get(key) if isinstance(table.get(key), dict) else {}
    cwd = row.get("cwd")
    if _vendor(row) != "cursor-agent" or not isinstance(cwd, str) or not cwd:
        return False
    # The wrapper resumes from the workspace file, so the id is not on its command line.
    return (any(cwd in command and "--new" not in command.split() for command in commands)
            and _cursor_owned(row, sid))


def _commands(session):
    try:
        listed = subprocess.run(_tmux("list-panes", "-t", f"={session}:", "-F", "#{pane_pid}|#{pane_dead}"),
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    pid_text, _, dead = (listed.stdout or "").strip().partition("|")
    if listed.returncode or dead != "0" or not pid_text.isdigit():
        return []
    return _tree(int(pid_text))


def _tree(root):
    try:
        listed = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,ppid=,command="],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    command, children = {}, {}
    for line in listed.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, parent = int(parts[0]), int(parts[1])
        command[pid] = parts[2]
        children.setdefault(parent, []).append(pid)
    found, stack = [], [root]
    while stack:
        pid = stack.pop()
        if pid in command:
            found.append(command[pid])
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
    argv = row.get("resume_argv")
    history = row.get("session_history")
    copied = json.loads(json.dumps(history)) if isinstance(history, list) else None
    return (
        row.get("agent_session") if isinstance(row.get("agent_session"), str) else None,
        list(argv) if isinstance(argv, list) else None,
        row.get("cmd") if isinstance(row.get("cmd"), str) else None,
        copied,
        isinstance(row.get("agent_session"), str),
        isinstance(argv, list),
        isinstance(history, list),
    )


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
        if not isinstance(row, dict) or _fields(row) != after:
            return
        sid, argv, cmd, history, had_sid, had_argv, had_history = before
        if had_sid:
            row["agent_session"] = sid
        else:
            row.pop("agent_session", None)
        if had_argv:
            row["resume_argv"] = argv
        else:
            row.pop("resume_argv", None)
        if isinstance(cmd, str):
            row["cmd"] = cmd
        if had_history:
            row["session_history"] = history
        else:
            row.pop("session_history", None)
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
