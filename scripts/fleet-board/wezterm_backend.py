"""Read one enrolled WezTerm pane. Only the user-initiated send retries a frame."""
import errno
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from threading import Lock

from host_send import acquire_lock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import claude_composer
import codex_composer
import isolation_guard

PANE = re.compile(r"[0-9]{1,12}")
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
KEY = re.compile(r"wez-(claude|codex)-(" + UUID + r")")
REFRESH = 65
BATCH = 8
CODEX_FOOTER = re.compile(r"^  (?:[^\n·]+ · )?(" + UUID + r")\s*$", re.I)
CONTROL = re.compile(r"\x1b\][^\x1b\x07]*(?:\x07|\x1b\\)|\x1b\(B|\x1b\[([0-9:;?]*)([A-Za-z])")


def binary():
    override = os.environ.get("FLEET_WEZTERM")
    if override:
        return override
    found = shutil.which("wezterm.exe" if os.name == "nt" else "wezterm")
    if found:
        return found
    if os.name == "nt":
        return os.path.join(os.environ["ProgramFiles"], "WezTerm", "wezterm.exe")
    return "wezterm"


def run_cli(args, text=None, mux=None):
    if "send-text" in args:
        blocked = isolation_guard.check_wezterm("wezterm_backend.run_cli", " ".join(map(str, args)))
        if blocked:
            raise OSError(blocked)
    env = os.environ.copy()
    if mux:
        env["WEZTERM_UNIX_SOCKET"] = mux
    proc = subprocess.run([binary(), "cli", "--no-auto-start", *args], input=text.encode("utf-8") if text is not None else None,
                          capture_output=True, env=env, timeout=3)
    if proc.returncode:
        raise OSError("WezTerm 窗格已关闭或无法连接")
    return proc.stdout.decode("utf-8").replace("\r\n", "\n")


def rows_of(screen):
    # WezTerm emits colon-form RGB, erase-to-EOL, charset switches and OSC hyperlinks.
    # Retain only intensity/reset, the attributes the shared composer readers consume.
    def style(match):
        if match[2] != "m":
            return ""
        codes = match[1].split(";")
        keep = []
        while codes:
            value = codes.pop(0)
            if value in ("38", "48", "58") and codes:
                mode = codes.pop(0)
                del codes[:3 if mode == "2" else 1]
            elif value in ("", "0", "2", "22"):
                keep.append(value or "0")
        return "\x1b[" + ";".join(keep) + "m" if keep else ""

    # Only a reverse-video cursor on the first cell of a known dim suggestion
    # is part of that suggestion. An ordinary typed first character stays a draft.
    screen = re.sub(r'(❯[ \xa0])\x1b\(B\x1b\[0;7m(T)\x1b\(B\x1b\[0;2m(?=ry ")',
                    r'\g<1>' + '\x1b[2m' + r'\2', screen)
    return claude_composer.tmux_rows(CONTROL.sub(style, screen))


def analyze(screen, vendor):
    rows = rows_of(screen)
    lines = ["".join(ch for ch, _ in row).rstrip() for row in rows]
    if vendor == "claude":
        state, body = claude_composer.inspect(rows)
        return state, body, None, claude_composer.queue_marker(lines) is not None
    # A history prompt or plain shell is insufficient. Require the configured
    # session-id footer below the last editable prompt, separated by a blank line.
    last = next((i for i in reversed(range(len(lines))) if lines[i].startswith("›")), -1)
    tail = [line for line in lines if line.strip()][-10:]
    if any("esc to cancel" in line.lower() or "esc to go back" in line.lower() for line in tail):
        return "DIALOG", "", None, False
    for i in range(len(lines) - 1, max(last + 1, 0), -1):
        m = CODEX_FOOTER.fullmatch(lines[i])
        if (m and last >= 0 and not lines[i - 1] and
                all(not line or line.startswith("  ") for line in lines[i + 1:])):
            state, body = codex_composer.inspect(rows[:i - 1])
            if state == "DRAFT_PRESENT" and any(line.strip().startswith("tab to queue") for line in lines[i+1:]):
                state = "WORKING_DRAFT"
            queued = any(line.strip() == "• Queued follow-up inputs" for line in lines[max(0, last - 10):last])
            return state, body, m[1].lower(), queued
    return "BUSY", "", None, False


def paste_matches(body, text, vendor):
    if claude_composer.matches(body, text):
        return True
    if vendor == "claude":
        marker = re.fullmatch(r"\[Pasted text #[1-9]\d*(?: \+(\d+) lines?)?\]", body)
        return bool(marker and int(marker[1] or 0) == text.count("\n"))
    return body == f"[Pasted Content {len(text)} chars]"


def deliver(pane, text, run=None, queue=False, vendor="claude", identity=None):
    if not isinstance(pane, str) or not PANE.fullmatch(pane) or not isinstance(text, str) or not text.strip():
        raise ValueError("窗格或正文不对")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    run = run or run_cli

    def frame():
        return analyze(run(["get-text", "--pane-id", pane, "--escapes"]), vendor)

    state, _, sid, _ = frame()
    if state in ("DIALOG", "MENU"):
        return "TARGET_INTERACTIVE"
    if identity and not identity(sid):
        return "TARGET_STATE_UNKNOWN"
    if state in ("DRAFT_PRESENT", "WORKING_DRAFT") or (state == "WORKING" and not queue):
        return "COMPOSER_BUSY_ABORT"
    if state not in ("IDLE", "WORKING"):
        return "TARGET_STATE_UNKNOWN"
    busy = state == "WORKING"
    run(["send-text", "--pane-id", pane], text)
    for delay in (0, .08, .18, .34):
        if delay:
            time.sleep(delay)
        state, body, sid, _ = frame()
        if (state in ("DRAFT_PRESENT", "WORKING_DRAFT") and paste_matches(body, text, vendor)
                and (not identity or identity(sid))):
            busy = busy or state == "WORKING_DRAFT"
            break
    else:
        return "PASTE_NOT_VERIFIED"
    key = "\t" if busy and vendor == "codex" else "\r"
    run(["send-text", "--pane-id", pane, "--no-paste", "--", key])
    for delay in (0, .08, .18, .34, .65):
        if delay:
            time.sleep(delay)
        state, body, sid, queued = frame()
        if state in ("IDLE", "WORKING") and not body and (not identity or identity(sid)):
            if busy and queued:
                return "QUEUED"
            if not busy:
                return "DELIVERED"
    return "UNCONFIRMED"


def member_for_key(key):
    m = KEY.fullmatch(key)
    if m:
        return {"key": key, "backend": "wezterm", "vendor": m[1], "agent_session": m[2]}


def leased(record):
    """The launcher keeps the OS lock while the agent owns this pane."""
    try:
        with record.with_suffix(".lock").open("r+b") as handle:
            try:
                acquire_lock(handle, wait=False)
            except OSError as error:
                return error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)
    except OSError:
        pass
    return False


def active(root):
    for record in sorted((Path(root) / "wezterm-panes").glob("*.json")):
        try:
            data = json.loads(record.read_bytes())
            if (isinstance(data, dict) and data.get("vendor") in ("claude", "codex")
                    and isinstance(data.get("pane"), str) and PANE.fullmatch(data["pane"])
                    and isinstance(data.get("mux"), str) and data["mux"]
                    and isinstance(data.get("base"), str) and type(data.get("pid")) is int
                    and leased(record)):
                yield record, data
        except (OSError, ValueError):
            continue


def claude_info(row):
    try:
        record = Path(row["base"]) / "sessions" / (str(row["pid"]) + ".json")
        data = json.loads(record.read_bytes())
        if (isinstance(data, dict) and data.get("pid") == row["pid"]
                and isinstance(data.get("sessionId"), str) and re.fullmatch(UUID, data["sessionId"])):
            return data["sessionId"], {"idle": "idle", "busy": "busy", "waiting": "waiting"}.get(data.get("status"))
    except (OSError, ValueError):
        pass
    return None, None


def read_frame(row):
    screen = run_cli(["get-text", "--escapes", "--pane-id", row["pane"]], mux=row["mux"])
    return analyze(screen, row["vendor"])


def register(home, member, role, name=None, captain=None, lease=None):
    if role not in ("secretary", "captain", "crew") or (name and len(name) > 80):
        raise ValueError("请核对角色和名称")
    from fleet_roster import read_table, save_table
    home = Path(home)
    path = Path(os.environ.get("FLEET_TABLE") or (home / "fleet-table.json"))
    checked = isolation_guard.roster_path(
        path, "wezterm_backend.register",
        dict(os.environ, FLEET_HOME=os.environ.get("FLEET_HOME") or str(home)),
    )
    if checked is None:
        raise ValueError("测试实例只能登记到本实例自己的名册")
    path = Path(checked)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as handle:
        acquire_lock(handle)
        table, previous = read_table(path)
        key = member["key"]
        old = table.get(key, {})
        if lease and old.get("wez_join") == lease:
            return key
        if role == "secretary" and any(k != key and isinstance(v, dict) and v.get("role") == role for k, v in table.items()):
            raise ValueError("本机已有书记，请先将原书记改为其他角色")
        if captain and (role != "crew" or table.get(captain, {}).get("role") != "captain"):
            raise ValueError("请填写已登记舰长的成员键")
        row = dict(member, role=role, name=name or old.get("name") or key)
        if lease or old.get("wez_join"):
            row["wez_join"] = lease or old["wez_join"]
        if role == "crew" and (captain or old.get("captain")):
            row["captain"] = captain or old["captain"]
        table[key] = row
        save_table(path, table, previous)
    return key


class Roster:
    def __init__(self):
        self.cache = {}
        self.registered = {}
        self.next_read = 0
        self.lock = Lock()

    def members(self, root):
        with self.lock:
            rows = dict(active(root))
            self.cache = {path: value for path, value in self.cache.items() if path in rows}
            self.registered = {p:s for p,s in self.registered.items() if p in rows}
            now = time.monotonic()
            candidates = [k for k, row in rows.items() if row["vendor"] == "codex"]
            if candidates and now >= self.next_read:
                self.next_read = now + REFRESH
                for path in sorted(candidates, key=lambda k: self.cache.get(k, (0,))[0])[:BATCH]:
                    if time.monotonic() - now >= 1:
                        break
                    row = rows[path]
                    try:
                        state, _, sid, _ = read_frame(row)
                    except (OSError, subprocess.SubprocessError, UnicodeError):
                        sid, state = None, "BUSY"
                    # A modal can hide the live footer. Retain this lease's identity
                    # for display; send always reads and checks the live pane anew.
                    last = self.cache.get(path, (0, None, None))
                    if state == "DIALOG":
                        sid = sid or last[1]
                    live = {"IDLE": "idle", "WORKING": "busy", "DIALOG": "waiting",
                            "DRAFT_PRESENT": "idle", "WORKING_DRAFT": "busy"}.get(state)
                    self.cache[path] = (now, sid, live)
            members = {}
            for path, row in rows.items():
                vendor = row["vendor"]
                if vendor == "claude":
                    sid, live = claude_info(row)
                else:
                    _, sid, live = self.cache.get(path, (0, None, None))
                if sid:
                    key = f"wez-{vendor}-{sid}"
                    options = row.get("registration")
                    if options and self.registered.get(path, (None,))[0] != key:
                        note = ""
                        try:
                            register(Path(root), dict(member_for_key(key), base=row["base"]), lease=path.stem, **options)
                        except ValueError as error:
                            note = str(error)
                        self.registered[path] = (key, note)
                    members[key] = dict(key=key, vendor=vendor, backend="wezterm", agent_session=sid,
                                        name=vendor.title() + " · " + sid[:8], live=live, base=row["base"])
                    if options and self.registered[path][1]:
                        members[key]["terminal_note"] = self.registered[path][1]
            return members


def current_member(home):
    rows = [r for _, r in active(home)
            if r["pane"] == os.getenv("WEZTERM_PANE") and r["mux"] == os.getenv("WEZTERM_UNIX_SOCKET")]
    if len(rows) != 1:
        raise ValueError("请在已打开的 Starfix 舰员会话里登记")
    row = rows[0]
    sid = claude_info(row)[0] if row["vendor"] == "claude" else read_frame(row)[2]
    if not sid:
        raise ValueError("会话号尚未显示，请确认当前会话后再登记")
    key = "wez-" + row["vendor"] + "-" + sid
    return dict(member_for_key(key), key=key, base=row["base"])


def send_member(root, target, text):
    sid = target.get("agent_session") or target.get("session") or ""
    vendor = str(target.get("vendor") or "").lower()
    if not isinstance(sid, str) or not re.fullmatch(UUID, sid) or vendor not in ("claude", "codex"):
        return "TARGET_STATE_UNKNOWN"
    matches = []
    for path, row in active(root):
        if row["vendor"] != vendor:
            continue
        if vendor == "claude":
            known, _ = claude_info(row)
        else:
            try:
                state, _, known, _ = read_frame(row)
            except (OSError, subprocess.SubprocessError):
                continue
            if state == "DIALOG" and not known:
                # Never act on a modal, even if its usual footer is hidden.
                continue
        if known == sid:
            matches.append((path, row))
    if len(matches) != 1:
        return "TARGET_STATE_UNKNOWN"
    path, row = matches[0]

    def identity(displayed):
        return (leased(path) and
                (claude_info(row)[0] if vendor == "claude" else displayed) == sid)

    def run(args, text=None):
        if not leased(path):
            raise OSError("会话已关闭")
        return run_cli(args, text, mux=row["mux"])

    return deliver(row["pane"], text, run=run, queue=True, vendor=vendor, identity=identity)


def record_path(row):
    base, sid = Path(row["base"]), row["agent_session"]
    paths = ((base / "projects").glob("*/" + sid + ".jsonl") if row["vendor"] == "claude" else
             (base / "sessions").glob("*/*/*/rollout-*-" + sid + ".jsonl"))
    found = list(paths)
    return found[0] if len(found) == 1 else None
