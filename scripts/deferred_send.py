"""Hold an unreadable terminal's message locally until its composer is visibly empty."""
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from threading import Lock, Thread

import fleet_recall as queue
import send_feed
import fleet_features
import iterm_resolve
from fleet_roster import MemberError, member_vendor, read_table
from lib import composer_state, isolation_guard
from sessions.screen_guess import tmux_status

WAITING = {"deferred", "submitting"}
HERE = Path(__file__).resolve().parent
FIRST_DELAY = 3
MAX_DELAY = 60
MAX_WAIT = 2 * 60 * 60
FRESH_NS = 30 * 10**9
ITERM_SNAPSHOT = ".iterm-idle"
# A refused delivery waits this long between attempts. The attempt budget is counted per
# delivery id and is charged before the send, so a new idle epoch, a restarted worker or a
# worker that dies while the refusal is being written cannot spend it again.
RETRY_DELAY = 60
MAX_REFUSAL_RETRIES = 3
MAX_ATTEMPTS = 1 + MAX_REFUSAL_RETRIES


class BoardIdleSnapshot:
    """Publish only session ids and idle epochs, using the activity the board just sampled."""

    def __init__(self):
        self.lock = Lock()
        self.home = None
        self.sample = self.written = 0
        self.epochs = {}
        self.drafts = set()

    def publish(self, home, table, activity, sampled, peek_screen=None):
        folder = Path(home) / ".send-queue"
        if not folder.is_dir():
            return
        sessions = {}
        for key, member in table.items():
            if not isinstance(member, dict) or member.get("backend") != "iterm":
                continue
            sid = member.get("iterm")
            if not isinstance(sid, str) or not sid:
                continue
            idle = activity.get(key, {}).get("status") == "idle"
            empty = None
            if idle and peek_screen:
                lines = peek_screen(sid)
                if lines:
                    vendor = member_vendor(member)
                    vendor = vendor.casefold() if isinstance(vendor, str) else ""
                    screen = "\n".join(lines)
                    state = prompt_state(vendor, queue.claude.tmux_rows(screen), True)
                    if state == "IDLE":
                        empty = True
                    elif state in ("DRAFT_PRESENT", "WORKING", "DIALOG"):
                        empty = False
            sessions.setdefault(sid.casefold(), []).append((idle, empty))
        with self.lock:
            if self.home == folder and sampled <= self.sample:
                return
            previous = self.epochs if self.home == folder else {}
            drafts = self.drafts if self.home == folder else set()
            ready = set()
            blocked = set()
            for sid, checks in sessions.items():
                if not all(idle for idle, _ in checks):
                    continue
                screens = [empty for _, empty in checks if empty is not None]
                if (screens and not all(screens)) or (not screens and sid in drafts):
                    blocked.add(sid)
                else:
                    ready.add(sid)
            self.drafts = blocked
            epochs = {sid: previous.get(sid, sampled) for sid in ready}
            self.sample = sampled
            if self.home == folder and epochs == self.epochs and sampled - self.written < FRESH_NS // 3:
                return
            self.home = folder
            path = folder / ITERM_SNAPSHOT
            tmp = folder / (ITERM_SNAPSHOT + "." + str(os.getpid()) + ".tmp")
            try:
                tmp.write_text(json.dumps({"sample": sampled, "idle": epochs}))
                tmp.replace(path)
            except OSError:
                return  # The previous sample expires automatically.
            self.epochs, self.written = epochs, sampled


PANE_FORMAT = "#{session_created}:#{pane_id}:#{pane_pid}|#{pane_id}|#{pane_tty}|#{pane_current_command}|#{pane_dead}|#{synchronize-panes}"


def agy_owner(tty):
    """Read only the foreground group on the selected tty. Never persist argv."""
    device = tty.removeprefix("/dev/")
    if not re.fullmatch(r"tty[\w.-]+|pts/\d+", device):
        return ""
    try:
        result = subprocess.run(["/bin/ps", "-ww", "-t", device, "-o",
                                 "pid=,pgid=,tpgid=,lstart=,comm="],
                                capture_output=True, text=True, check=True, timeout=3,
                                env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in result.stdout.splitlines():
        parts = line.split(None, 8)
        if len(parts) != 9 or not parts[0] == parts[1] == parts[2]:
            continue
        binary = Path(parts[8])
        if binary.name == "agy" or (binary.name == "antigravity" and "antigravity-cli" in binary.parts):
            return "|".join((device, parts[0], " ".join(parts[3:8])))
    return ""


VERSION_COMMAND = re.compile(r"\d+(?:\.\d+)+$")


def claude_executable(path):
    """True when this executable is Claude: the file is named claude, or it sits in a native install."""
    if not isinstance(path, str) or not path or "\n" in path or "\x00" in path:
        return False
    parts = Path(path).parts
    if not parts:
        return False
    if parts[-1] == "claude":
        return True
    return len(parts) >= 3 and parts[-3] == "claude" and parts[-2] == "versions"


def executable_path(pid):
    """The process's executable path, or '' when it cannot be read. Not its memory and not its argv."""
    if not isinstance(pid, int) or pid <= 0:
        return ""
    if sys.platform == "darwin":
        import ctypes
        try:
            lib = ctypes.CDLL("/usr/lib/libproc.dylib")
            buf = ctypes.create_string_buffer(4096)
            if lib.proc_pidpath(pid, buf, len(buf)) <= 0:
                return ""
            return buf.value.decode("utf-8", "surrogateescape")
        except (OSError, AttributeError):
            return ""
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def foreground_executable(tty):
    """Executable path of the foreground process on this tty, or '' when it cannot be proved."""
    device = str(tty or "").removeprefix("/dev/")
    if not re.fullmatch(r"tty[\w.-]+|pts/\d+", device):
        return ""
    try:
        result = subprocess.run(["/bin/ps", "-ww", "-t", device, "-o", "pid=,pgid=,tpgid="],
                                capture_output=True, text=True, check=True, timeout=3,
                                env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == parts[1] == parts[2] and parts[0].isdigit():
            return executable_path(int(parts[0]))
    return ""


def claude_native_command(command, tty):
    """A version-shaped pane command is Claude only when that tty's foreground executable is Claude.

    The running file has to be named claude, or be that same version inside a native install directory.
    Any other numeric name, and a path we cannot read, stays unrecognized.
    """
    if not isinstance(command, str) or VERSION_COMMAND.fullmatch(command) is None:
        return False
    path = foreground_executable(tty)
    if not claude_executable(path):
        return False
    name = Path(path).name
    return name == "claude" or name == command


def roster_members(home):
    env = dict(os.environ, FLEET_HOME=str(home))
    path = isolation_guard.roster_path(env.get("FLEET_TABLE") or home / "fleet-table.json",
                                       "deferred_send.roster_members", env)
    if path is None:
        return None
    try:
        table, contents = read_table(Path(path))
    except (OSError, ValueError, MemberError):
        return None
    members = {k: v for k, v in table.items() if not k.startswith("_")}
    if contents is None or any(not isinstance(v, dict) for v in members.values()):
        return None
    return members


def tmux_signal(home, row):
    term = queue.Tmux(row)
    try:
        panes = term.run("list-panes", "-s", "-t", term.target, "-F", PANE_FORMAT).splitlines()
    except subprocess.CalledProcessError:
        # Only a responding server can prove absence. A socket error proves nothing.
        names = term.run("list-sessions", "-F", "#{session_name}").splitlines()
        table = roster_members(home)
        if (names and row["target"] not in names and table is not None
                and (row.get("recipientKey") or row["target"]) not in table
                and not send_feed.member_for(table, "tmux", row["target"])):
            row["reason"] = "terminal-and-member-gone"
        return None
    if len(panes) != 1 or row["target"] != row["endpoint"]:
        return None
    fields = panes[0].split("|")
    if len(fields) != 6 or fields[-2:] != ["0", "0"] or not row.get("binding"):
        return None
    binding, pane, tty, command = fields[:4]
    if binding != row["binding"]:
        row["reason"] = "terminal-binding-changed"
        return None
    if row.get("recipientKey"):
        table = roster_members(home)
        if table is None or send_feed.member_for(table, "tmux", row["target"]) != row["recipientKey"]:
            return None
    if command in ("agy", "antigravity"):
        owner = agy_owner(tty)
        if not owner:
            return None
        if row.get("agyOwner") and row["agyOwner"] != owner:
            row["reason"] = "foreground-changed"
            return None
        row.update(cli="agy", vendor="agy", agyOwner=owner)
    elif row.get("agyOwner") or row["cli"] == "agy":
        return None
    elif command not in (row["cli"], "node", "bun", "cursor-agent", "cursor-crew", "opencode", "gemini"):
        # A native Claude binary is named with its version. Any other numeric name stays unknown.
        if not (row.get("cli") == "claude" and claude_native_command(command, tty)):
            return None
    term.target = pane
    rows, plain = term.capture_rows(joined=row["cli"] != "codex")
    return True if prompt_state(row["cli"], rows, plain) == "IDLE" else None


def cycle_control(row):
    text = (row.get("text") or "").strip()
    if text in ("/clear", "/new"):
        return "reset"
    if row.get("source") == "steward":
        match = re.match(r"^(\[CTX#[0-9a-fA-F]{6}\])(?:\s|$)", text)
        if match:
            return match[1]
    return None


def agy_database(owner):
    """Resolve only the target process's current conversation, including idle closed handles."""
    from fleet_direct import open_paths
    if sys.platform != "darwin" or not owner:
        return None
    tty, pid, _ = owner.split("|")
    if agy_owner(tty) != owner:
        return None
    files = [Path(p) for p in open_paths(int(pid))]

    def conversation_file(p):
        return re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", p.stem)

    locks = {p.parent.parent / "conversations" / (p.stem + ".db") for p in files
             if p.parent.name == "presence" and p.suffix == ".lock" and conversation_file(p)}
    opened = {p for p in files if p.parent.name == "conversations" and p.suffix == ".db" and conversation_file(p)}
    candidates = locks or opened
    if len(candidates) == 1:
        path, = candidates
        if path.is_file() and (not opened or path in opened):
            return path
    return None


def cycle_attempt(home, row, receipt_lock, control):
    """Serialize a replay against steward transitions, then against other terminal senders."""
    from steward._fleet_paths import universal_data_dir
    data, _ = universal_data_dir(home, row.get("stewardData") or os.environ.get("STEWARD_DATA_DIR")
                                 or home / "steward/data")
    table = roster_members(home)
    if table is None:
        return "deferred"
    key = row.get("recipientKey") or send_feed.member_for(table, "tmux", row["endpoint"])
    member = table.get(key, {})
    peers = [k for k, r in table.items() if r.get("backend") == "tmux" and (r.get("session") or k) == row["endpoint"]]
    if (not key or peers != [key] or member.get("auto_handoff") is not True or member.get("role") == "secretary"
            or "import_token" in member or fleet_features.steward_scope() == "off"):
        row["reason"] = "cycle-target-withdrawn"
        return "failed"
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
    try:
        with (Path(data) / "tick.lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = json.loads((Path(data) / ("state-" + safe + ".json")).read_bytes())
            if not isinstance(state, dict) or state.get("key") != key:
                row["reason"] = "cycle-not-owned"
                return "failed"
            cycle = state.get("cycle") or {}
            owner = cycle.get("owner") or {}
            expected = "|".join(str(owner.get(k) or "") for k in ("tty", "pid", "started"))
            endpoint = ["tmux", member.get("iterm"), row["endpoint"], member.get("cwd")]
            if (cycle.get("terminal") != endpoint or row.get("agyOwner") != expected
                    or cycle.get("vendor") != "agy"):
                row["reason"] = "cycle-identity-changed"
                return "failed"
            sid = cycle_session(row, state, cycle, control)
            if not sid or state.get("session_id") != sid or row.get("cycleSession") not in (None, sid):
                row["reason"] = "cycle-action-stale"
                return "failed"
            db = agy_database(expected)
            if db is None:
                return "deferred"
            if db.stem != sid:
                row["reason"] = "cycle-session-changed"
                return "failed"
            previous = queue._load_rows(home, target=row["target"], statuses={"unconfirmed", "submitting"})
            if any(other.get("id") != row["id"] and other.get("binding") == row.get("binding")
                   and other.get("socket") == row.get("socket") and cycle_control(other) == control
                   and (control != "reset" or other.get("cycleSession") in (None, sid)) for other in previous):
                row["reason"] = "earlier-submit-unconfirmed"
                return "unconfirmed"
            if control != "reset":
                from sessions import agy_reader
                with agy_reader.snapshot(db) as conn:
                    payloads = conn.execute("SELECT step_payload FROM steps WHERE step_type=?", (agy_reader.USER_INPUT,))
                    for payload, in payloads:
                        text = agy_reader.text_at(payload, 19, 2)
                        if not text:
                            return "deferred"
                        if text.lstrip().split(maxsplit=1)[:1] == [control]:
                            if text.strip() != row["text"].strip():
                                row["reason"] = "cycle-marker-conflict"
                                return "unconfirmed"
                            row["reason"] = "cycle-marker-already-submitted"
                            return "delivered"
            row["cycleSession"] = sid
            return attempt(home, row, receipt_lock)
    except FileNotFoundError:
        row["reason"] = "cycle-state-missing"
        return "failed"
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return "deferred"


def cycle_session(row, state, cycle, control):
    phase = state.get("phase")
    old, new = cycle.get("old_session"), cycle.get("new_session")
    if control == "reset":
        at = row["at"] / 1e9
        if (phase == "READY" and old and not new and row.get("cycleSession") == old
                and 0 < cycle.get("ready_at", 0) <= cycle.get("clear_attempt", 0) <= at
                and not cycle.get("clear_sent_at") and cycle.get("clear_result") not in ("DELIVERED", "EMPTY_NEW")
                and (not cycle.get("clear_result") or cycle.get("clear_receipt") == row["id"])):
            return old
    elif (phase == "IDLE" and cycle.get("notify_marker") == control and not cycle.get("notified_at")
          and not cycle.get("ready_at") and not cycle.get("clear_attempt") and not new):
        return old
    elif (phase == "CLEARED" and cycle.get("kick_marker") == control and new and new != old
          and cycle.get("kick_attempt") and not cycle.get("kicked_at") and cycle.get("kick_result") != "DELIVERED"):
        return new
    return None


def idle_sample(home, row):
    """The idle epoch and the board sample behind it, or (None, None) without a fresh sample."""
    if row["backend"] == "iterm":
        try:
            snapshot = json.loads((home / ".send-queue" / ITERM_SNAPSHOT).read_bytes())
            sampled = snapshot["sample"]
            if sampled < row["at"] or not 0 <= time.time_ns() - sampled < FRESH_NS:
                return None, None
            # The roster may still use the short id that the original sender resolved.
            ids = snapshot["idle"]
            endpoint = row["endpoint"].casefold()
            if endpoint in ids:
                return ids[endpoint], sampled
            short = endpoint[:8]
            if iterm_resolve.SHORT.fullmatch(short):
                return ids.get(short), sampled
            return None, sampled
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None, None
    try:
        return tmux_signal(home, row), time.time_ns()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None, None


def idle_signal(home, row):
    return idle_sample(home, row)[0]


def prompt_state(cli, rows, plain):
    if cli in composer_state.INSPECT:
        return composer_state.sender_inspection(cli, rows, monochrome=plain, report_rate_limit=False)[0]
    return (tmux_status("\n".join(queue.lines_of(rows))) or "unknown").upper()


def target_key(row):
    socket = row["socket"] if row["backend"] == "tmux" else ""
    endpoint = row["endpoint"] if row["backend"] == "tmux" else row["endpoint"].casefold()
    return json.dumps([row["backend"], socket, endpoint])


def start(home, target):
    # Pass the already-locked descriptor through exec. Concurrent enqueues spawn no spare workers.
    with queue.sender_lock(home, "deferred-start:" + target):
        try:
            with queue.sender_lock(home, "deferred-worker:" + target, wait=0) as owner:
                fd = owner.fileno()
                proc = subprocess.Popen([sys.executable, "-B", __file__, "work", target, str(fd)],
                                        env=dict(os.environ, FLEET_HOME=str(home)), start_new_session=True,
                                        pass_fds=(fd,), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                Thread(target=proc.wait, daemon=True).start()
        except TimeoutError:
            pass  # The target's worker will see the new receipt.


def resume(home):
    targets = {target_key(row) for row in queue._load_rows(home, statuses=WAITING) if row.get("local")}
    for target in targets:
        start(home, target)


def enqueue(home, backend, target, endpoint, cli, vendor, binding, keyword, source, text):
    ident = os.environ.get("FLEET_DELIVERY_ID") or uuid.uuid4().hex
    if not queue.SAFE_ID.fullmatch(ident) or backend not in ("iterm", "tmux"):
        raise ValueError("invalid delivery")
    with queue.sender_lock(home, "deferred:" + ident):
        if queue.load(home, ident) is not None:
            raise ValueError("duplicate delivery id")
        row = dict(id=ident, backend=backend, target=target, endpoint=endpoint, cli=cli, vendor=vendor,
                   binding=binding, keyword=keyword, text=text, source=source, at=time.time_ns(),
                   socket=os.environ.get("FLEET_TMUX_SOCKET", ""), status="deferred", local=True,
                   stage="queued", queue="deferred", attempts=[], position=None,
                   room=queue.room_delivery(source, ident, text))
        if os.environ.get("FLEET_SEND_BODY"):
            row["bodyHash"] = os.environ["FLEET_SEND_BODY"]
        if cycle_control(row):
            if os.environ.get("FLEET_HANDOFF_OLD"):
                row["cycleSession"] = os.environ["FLEET_HANDOFF_OLD"]
            if os.environ.get("STEWARD_DATA_DIR"):
                row["stewardData"] = os.environ["STEWARD_DATA_DIR"]
        if backend == "tmux" and os.environ.get("FLEET_AGY_OWNER"):
            row["agyOwner"] = os.environ["FLEET_AGY_OWNER"]
        table = send_feed.roster(home)
        member = send_feed.member_for(table, backend, target)
        if member:
            row["recipientKey"] = member
        queue.save(home, row)
        try:
            start(home, target_key(row))
        except (OSError, TimeoutError):
            queue.save(home, dict(row, status="failed"))
            raise
        send_feed.note(home, id=ident, status="queued", source=source, text=text, local=True,
                       to=member, **{"from": send_feed.caller(table)}, **send_feed.stage_fields(row))
    return ident


def attempt(home, row, receipt_lock):
    tmux = row["backend"] == "tmux"
    script = "send-to-tmux.sh" if tmux else "send-to-session.sh"
    args = [] if tmux else ["--verbatim"]
    if row["cli"] == "codex":
        args.append("--codex")
    if tmux:
        args.append("--")
    env = dict(os.environ, FLEET_HOME=str(home), FLEET_DEFERRED_RETRY="1",
               FLEET_DELIVERY_ID=row["id"], FLEET_DEFERRED_BINDING=row["binding"],
               FLEET_TARGET_VENDOR=row["vendor"], FLEET_TMUX_SOCKET=row["socket"],
               FLEET_DISPATCH_SOURCE=row["source"])
    for name in ("FLEET_STEWARD_SEND", "FLEET_HANDOFF_OLD", "FLEET_HANDOFF_PID",
                 "FLEET_HANDOFF_TTY", "FLEET_HANDOFF_STARTED"):
        env.pop(name, None)
    env["FLEET_AGY_OWNER"] = row.get("agyOwner", "")
    env.pop("FLEET_ROOM", None)
    if row.get("room") is True:
        env["FLEET_ROOM"] = "1"
        if not queue.room_delivery(row["source"], row["id"], row["text"], env=env):
            del env["FLEET_ROOM"]
    env.pop("FLEET_AGY_SESSION", None)
    if cycle_control(row) and row.get("cycleSession"):
        env.update(FLEET_STEWARD_SEND="1", FLEET_AGY_SESSION=row["cycleSession"])
    try:
        proc = subprocess.run(["/bin/bash", HERE / script, *args, row["endpoint"], row["text"], row["keyword"]],
                              env=env, pass_fds=(receipt_lock.fileno(),), capture_output=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        return "unconfirmed"
    word = next((line.split()[0] for line in proc.stdout.splitlines()
                 if line.strip() and line.strip() not in (b"STEP1_OK", b"STEP2_OK")), b"")
    if proc.returncode == 0 and word in (b"DELIVERED", b"ALREADY_DELIVERED"):
        return "delivered"
    saved = queue.load(home, row["id"]) or {}
    if proc.returncode == 0 and word == b"QUEUED" and saved.get("status") == "queued" and not saved.get("local"):
        return "queued"
    if saved.get("status") == "submitting":
        return "unconfirmed"
    if saved.get("status") == "deferred" and (
            word == b"DEFERRED_WAIT" or (tmux and word in (b"SESSION_GONE", b"TARGET_STATE_UNKNOWN"))):
        return "deferred"
    if word in (b"NO_SESSION", b"SESSION_GONE", b"SESSION_MISMATCH", b"LIVE_TEST_DELIVERY_BLOCKED", b"QUEUE_WRITE_FAILED",
                b"TEST_ISOLATION_BLOCKED"):
        row["reason"] = word.decode().lower().replace("_", "-")
        return "failed"
    return "unconfirmed"


def remaining(row):
    return MAX_WAIT - (time.time_ns() - row["at"]) / 10**9


def attempts_spent(row):
    """Attempts already sent, counting the one a dying worker reserved before sending.

    Receipts written before `idleAttempts` existed counted retries after the first attempt,
    so their `idleRetries` maps to one more attempt than the value says.
    """
    spent = int(row.get("idleAttempts") or 0)
    if spent:
        return spent
    return int(row.get("idleRetries") or 0) + 1 if row.get("idleSample") else 0


def retry_ready(row, sampled, ready_at):
    """A newer sample of a refused delivery, after the interval, within the delivery's budget."""
    if not sampled or sampled <= int(row.get("idleSample") or 0):
        return False
    if attempts_spent(row) >= MAX_ATTEMPTS:
        return False
    # The floor is the last attempt itself, so a worker that died mid-attempt is covered too.
    earliest = max(int(row.get("idleRetryAt") or 0),
                   int(row.get("idleAttemptAt") or 0) + RETRY_DELAY * 10**9)
    return time.monotonic() >= ready_at and time.time_ns() >= earliest


def attempt_due(row, sampled, ready_at):
    """The first attempt goes out at once; every later one waits for the shared gates."""
    if not (row.get("idleAttemptAt") or row.get("idleRetryAt")):
        return True
    return retry_ready(row, sampled, ready_at)


def retry_exhausted(row):
    """A delivery whose attempts are spent, including one a dead worker never settled."""
    return attempts_spent(row) >= MAX_ATTEMPTS


def note_refusal(home, row, signal, sampled):
    """Persist a refusal that provably never reached the target composer.

    The sender writes DEFERRED_WAIT only from require_deferred_idle, before it claims
    the receipt and before any paste; attempt() checks the receipt is still unclaimed.
    The attempt itself was already charged to the delivery before it was sent, so neither
    a new idle epoch nor a restarted worker can spend the budget again. The last refusal
    settles the receipt as failed in the same write, which a restart then finds.
    """
    row.update(idleEpoch=signal, idleSample=sampled,
               idleRetryAt=time.time_ns() + RETRY_DELAY * 10**9)
    if attempts_spent(row) >= MAX_ATTEMPTS:
        row["reason"] = "idle-retry-exhausted"
        queue._note_status(home, row, "failed", [None])
        return "failed"
    queue.save(home, row)
    return "deferred"


def work(home, target, owner):
    delay = FIRST_DELAY
    next_probe = time.monotonic()
    retry_at = 0.0
    while (home / ".send-queue").is_dir():
        # Serialize the last empty scan and release with the enqueuer's election.
        with queue.sender_lock(home, "deferred-start:" + target):
            head = next((r for r in queue._load_rows(home, statuses=WAITING)
                         if r.get("local") and target_key(r) == target), None)
            if head is None:
                owner.close()
                return
        try:
            with queue.sender_lock(home, "deferred:" + head["id"], wait=0) as receipt_lock:
                queue.confirm(head["id"], home=home)
                row = queue.load(home, head["id"])
                if not row or row["status"] not in WAITING or row.get("stage") in ("written", "delivered", "unconfirmed"):
                    continue
                status = "deferred"
                if row["status"] == "submitting":
                    status = "unconfirmed"
                elif remaining(row) > 0 and time.monotonic() >= next_probe:
                    old_owner = row.get("agyOwner")
                    signal, sampled = idle_sample(home, row)
                    if old_owner != row.get("agyOwner"):
                        queue.save(home, row)
                    if row.get("reason"):
                        status = "failed"
                    elif retry_exhausted(row):
                        row["reason"] = "idle-retry-exhausted"
                        status = "failed"
                    elif remaining(row) > 0 and signal is not None and attempt_due(row, sampled, retry_at):
                        # Reserve the attempt before the sender can reach the composer.
                        row["idleAttempts"] = attempts_spent(row) + 1
                        row["idleAttemptAt"] = time.time_ns()
                        queue.save(home, row)
                        control = cycle_control(row)
                        status = (cycle_attempt(home, row, receipt_lock, control) if control
                                  else attempt(home, row, receipt_lock))
                        saved = queue.load(home, row["id"])
                        if saved and saved.get("status") not in WAITING:
                            next_probe, delay = time.monotonic(), FIRST_DELAY
                            continue
                        if status == "deferred":
                            status = note_refusal(home, row, signal, sampled)
                            retry_at = time.monotonic() + RETRY_DELAY
                    next_probe = time.monotonic() + delay
                    delay = min(2 * delay, MAX_DELAY)
                if status == "deferred" and remaining(row) <= 0:
                    row["reason"] = "wait-timeout"
                    status = "failed"
                if status == "queued":
                    next_probe, delay = time.monotonic(), FIRST_DELAY
                    continue
                if status != "deferred":
                    # note_refusal() settles an exhausted budget in its own write.
                    if row.get("status") != status:
                        queue._note_status(home, row, status, [None])
                    if row.get("reason") != "wait-timeout":
                        next_probe, delay = time.monotonic(), FIRST_DELAY
                    continue
        except TimeoutError:
            # A recall or an interrupted submit still holds the receipt.
            if time.monotonic() >= next_probe:
                next_probe = time.monotonic() + delay
                delay = min(2 * delay, MAX_DELAY)
        # A head expiring can wake the worker early, but cannot accelerate terminal probes.
        until_probe = max(0, next_probe - time.monotonic())
        until_expiry = remaining(head)
        time.sleep(min(until_probe, until_expiry) if until_expiry > 0 else until_probe)


if __name__ == "__main__":
    home = queue.fleet_home()
    if sys.argv[1] == "claude-native":
        command = sys.argv[2] if len(sys.argv) > 2 else ""
        tty = sys.argv[3] if len(sys.argv) > 3 else ""
        sys.exit(0 if claude_native_command(command, tty) else 1)
    if sys.argv[1] == "agy-owner":
        owner = agy_owner(sys.argv[2])
        if not owner:
            sys.exit(1)
        print(owner)
    elif sys.argv[1] == "agy-session":
        db = agy_database(os.environ.get("FLEET_AGY_OWNER"))
        sys.exit(0 if db and db.stem == sys.argv[2] else 1)
    elif sys.argv[1] == "enqueue":
        print(enqueue(home, *sys.argv[2:], sys.stdin.buffer.read().decode("utf-8")))
    elif sys.argv[1] == "claim":
        # The sender inherits the worker’s receipt lock. Persist this before the first paste.
        row = queue.load(home, sys.argv[2])
        if not row or row["status"] != "deferred" or remaining(row) <= 0:
            sys.exit(1)
        queue.save(home, dict(row, status="submitting"))
    elif sys.argv[1] == "work":
        with os.fdopen(int(sys.argv[3]), "a") as owner:
            work(home, sys.argv[2], owner)
