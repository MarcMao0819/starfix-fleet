"""Reproducible Claude /clear autocomplete menu tests through real tmux and CORE entry points."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS / "steward" / "tests"))

from claude_composer import clear_picker, inspect, session_unchanged, tmux_rows
from steward import handoff_terminal as terminal
from steward import universal_steward as us
from universal_steward_fixture import UniversalStewardCase, card_text

TMUX_BIN = shutil.which("tmux") or ("/opt/homebrew/bin/tmux" if Path("/opt/homebrew/bin/tmux").is_file() else None)
RULE = "─" * 60
CLEAR_ITEM = "  ❯ /clear                      Start a new session with empty context; loops…"
COMPACT_ITEM = "  ❯ /compact                    Clear conversation history but keep a summary"
CLEAR_OTHER_ITEM = "  ❯ /clear-history              Clear saved command history"
MODEL_ITEM = "  ❯ /model                      Select or change the active model"


MOCK_CLAUDE_TUI = r'''
import json
import os
import select
import sys
import termios
import time
import tty
from pathlib import Path

state_path = Path(sys.argv[1])
RULE = "─" * 60


def load():
    return json.loads(state_path.read_text(encoding="utf-8"))


def save(st):
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(state_path)


def render(st):
    lines = list(st.get("history") or [])
    lines.append(RULE)
    draft = st.get("draft", "")
    draft_lines = draft.split("\n") if draft else [""]
    lines.append("❯\xa0" + draft_lines[0])
    for extra in draft_lines[1:]:
        lines.append("  " + extra)
    lines.append(RULE)
    footer = st.get("footer")
    if footer is None:
        footer = ["  ? for shortcuts"]
    lines.extend(footer)
    sys.stdout.write("\x1b[2J\x1b[H" + "\r\n".join(lines))
    sys.stdout.flush()


def update_session_file(st, new_sid):
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if not cfg or not new_sid:
        return
    sessions = Path(cfg) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    record = sessions / f"{os.getpid()}.json"
    if record.exists():
        data = json.loads(record.read_text(encoding="utf-8"))
    else:
        data = {"pid": os.getpid()}
    data["sessionId"] = new_sid
    record.write_text(json.dumps(data), encoding="utf-8")


fd = sys.stdin.fileno()
old_attrs = termios.tcgetattr(fd)
tty.setraw(fd)
try:
    sys.stdout.write("\x1b[?2004h")
    sys.stdout.flush()
    st = load()
    st["pid"] = os.getpid()
    save(st)
    render(st)
    buf = b""
    in_paste = False
    paste_buf = b""
    while True:
        r, _, _ = select.select([fd], [], [], 0.05)
        if not r:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        buf += chunk
        while buf:
            if not in_paste:
                idx = buf.find(b"\x1b[200~")
                if idx == 0:
                    in_paste = True
                    buf = buf[6:]
                    paste_buf = b""
                    continue
                if buf[0:1] in (b"\r", b"\n"):
                    buf = buf[1:]
                    st = load()
                    st["enters"] = st.get("enters", 0) + 1
                    st.setdefault("events", []).append(f"enter:{st['enters']}:{st.get('draft', '')}")
                    mode = st.get("mode", "immediate")
                    enters = st["enters"]
                    if mode == "immediate":
                        st["cleared"] = st.get("cleared", 0) + 1
                        st["draft"] = ""
                        st["footer"] = ["  ? for shortcuts"]
                        if st.get("new_sid"):
                            update_session_file(st, st["new_sid"])
                    elif mode == "picker_on_paste_clears_on_first_enter":
                        st["cleared"] = st.get("cleared", 0) + 1
                        st["draft"] = ""
                        st["footer"] = ["  ? for shortcuts"]
                        if st.get("new_sid"):
                            update_session_file(st, st["new_sid"])
                    elif mode in ("picker_on_paste_clears_on_second_enter", "picker_after_first_enter_clears_on_second"):
                        if enters == 1:
                            st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                            if st.get("switch_sid_after_first_enter") and st.get("new_sid"):
                                update_session_file(st, st["new_sid"])
                            if st.get("mutate_draft_after_first_enter") is not None:
                                st["draft"] = st["mutate_draft_after_first_enter"]
                        elif enters == 2:
                            st["cleared"] = st.get("cleared", 0) + 1
                            st["draft"] = ""
                            st["footer"] = ["  ? for shortcuts"]
                            if st.get("new_sid"):
                                update_session_file(st, st["new_sid"])
                    elif mode == "picker_stuck":
                        st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                    elif mode == "model_menu":
                        st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                    elif mode == "spawn_split_after_first_enter":
                        st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                        if enters == 1 and st.get("split_cmd"):
                            os.system(st["split_cmd"])
                    elif mode == "exit_fg_after_first_enter":
                        st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                        save(st)
                        render(st)
                        if enters == 1:
                            raise SystemExit(0)
                    save(st)
                    render(st)
                    continue
                if buf[0:1] == b"\x03":
                    buf = buf[1:]
                    st = load()
                    st.setdefault("events", []).append("ctrl-c")
                    st["draft"] = ""
                    st["footer"] = ["  ? for shortcuts"]
                    save(st)
                    render(st)
                    continue
                if buf[0:1] == b"\x04":
                    raise SystemExit(0)
                # Plain character input
                ch = buf[:1].decode("utf-8", errors="ignore")
                buf = buf[1:]
                st = load()
                st["draft"] = st.get("draft", "") + ch
                save(st)
                render(st)
            else:
                end = buf.find(b"\x1b[201~")
                if end < 0:
                    paste_buf += buf
                    buf = b""
                    break
                paste_buf += buf[:end]
                buf = buf[end + 6:]
                in_paste = False
                pasted = paste_buf.decode("utf-8", errors="replace")
                st = load()
                st["pastes"] = st.get("pastes", 0) + 1
                st["draft"] = st.get("draft", "") + pasted + st.pop("append_on_paste", "")
                st.setdefault("events", []).append(f"paste:{pasted}")
                mode = st.get("mode", "immediate")
                if mode in ("picker_on_paste_clears_on_first_enter",
                            "picker_on_paste_clears_on_second_enter",
                            "picker_stuck"):
                    st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                save(st)
                render(st)
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
'''


def clean_env(root, sock, claude_dir):
    env = {k: v for k, v in os.environ.items()
           if k not in ("TMUX", "TMUX_PANE", "FLEET_HOME", "FLEET_TABLE",
                        "FLEET_TMUX_SOCKET", "FLEET_PREFERENCES_SUITE",
                        "FLEET_STEWARD_SEND", "FLEET_TARGET_VENDOR",
                        "FLEET_HANDOFF_OLD", "FLEET_HANDOFF_PID",
                        "FLEET_HANDOFF_TTY", "FLEET_HANDOFF_STARTED",
                        "CLAUDE_CONFIG_DIR")}
    env.update(
        HOME=str(root),
        FLEET_HOME=str(root),
        FLEET_TABLE=str(root / "fleet-table.json"),
        FLEET_TMUX=TMUX_BIN,
        FLEET_TMUX_SOCKET=str(sock),
        FLEET_SEND_WAIT="0",
        CLAUDE_CONFIG_DIR=str(claude_dir),
        TZ="Asia/Singapore",
    )
    return env


@unittest.skipUnless(TMUX_BIN and Path(TMUX_BIN).is_file(), "tmux binary required")
class ClaudeClearMenuTransportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cl-clear-menu-")
        self.root = Path(self._tmp.name)
        self.sock = self.root / "tmux.sock"
        self.claude_dir = self.root / ".claude"
        self.claude_dir.mkdir(parents=True, exist_ok=True)
        self.tui_script = self.root / "mock_claude_tui.py"
        self.tui_script.write_text(MOCK_CLAUDE_TUI, encoding="utf-8")
        self.env = clean_env(self.root, self.sock, self.claude_dir)
        (self.root / "fleet-table.json").write_text("{}\n", encoding="utf-8")
        self.addCleanup(self._cleanup_tmux)

    def _cleanup_tmux(self):
        subprocess.run([TMUX_BIN, "-S", str(self.sock), "kill-server"],
                       env=self.env, capture_output=True, check=False)
        self._tmp.cleanup()

    def start_pane(self, key, state, *, old_sid=None):
        state_path = self.root / f"state-{key}.json"
        initial = {
            "draft": "",
            "history": [],
            "footer": ["  ? for shortcuts"],
            "picker_line": CLEAR_ITEM,
            "enters": 0,
            "pastes": 0,
            "cleared": 0,
            "events": [],
        }
        initial.update(state)
        state_path.write_text(json.dumps(initial), encoding="utf-8")
        cmd = [
            TMUX_BIN, "-S", str(self.sock), "-f", "/dev/null",
            "new-session", "-d", "-x", "120", "-y", "30", "-s", key,
            "-c", str(self.root),
            "-e", f"CLAUDE_CONFIG_DIR={self.claude_dir}",
            sys.executable, "-u", str(self.tui_script), str(state_path),
        ]
        subprocess.run(cmd, env=self.env, check=True, capture_output=True, text=True)
        deadline = time.monotonic() + 5.0
        pane_pid = tty = ""
        while time.monotonic() < deadline:
            info = subprocess.check_output(
                [TMUX_BIN, "-S", str(self.sock), "display-message", "-p", "-t", f"={key}:",
                 "#{pane_pid}|#{pane_tty}"],
                env=self.env, text=True,
            ).strip()
            pane_pid, tty = info.split("|", 1)
            screen = subprocess.check_output(
                [TMUX_BIN, "-S", str(self.sock), "capture-pane", "-p", "-J", "-t", f"={key}:"],
                env=self.env, text=True,
            )
            if "❯" in screen and "────" in screen:
                break
            time.sleep(0.05)
        ps = subprocess.check_output(
            ["/bin/ps", "-p", pane_pid, "-o", "lstart="],
            env=dict(self.env, LC_ALL="C"), text=True,
        ).strip()
        started = " ".join(ps.split())
        if old_sid:
            # Write Claude's per-process session record matching fleet_session_catalog.claude_current().
            import calendar
            lstart_fmt = "%a %b %d %H:%M:%S %Y"
            epoch = time.mktime(time.strptime(started, lstart_fmt))
            proc_start_utc = time.strftime(lstart_fmt, time.gmtime(epoch))
            sessions_dir = self.claude_dir / "sessions"
            sessions_dir.mkdir(parents=True, exist_ok=True)
            (sessions_dir / f"{pane_pid}.json").write_text(json.dumps({
                "pid": int(pane_pid),
                "sessionId": old_sid,
                "procStart": proc_start_utc,
                "status": "idle",
            }), encoding="utf-8")
        live = {"pid": int(pane_pid), "tty": Path(tty).name, "started": started}
        return state_path, live

    def read_state(self, state_path):
        return json.loads(state_path.read_text(encoding="utf-8"))

    def run_send_tmux(self, key, msg, *, steward=True, live=None, old_sid=None):
        env = dict(self.env, FLEET_TARGET_VENDOR="Claude")
        if steward:
            env["FLEET_STEWARD_SEND"] = "1"
        if live:
            env["FLEET_HANDOFF_PID"] = str(live["pid"])
            env["FLEET_HANDOFF_TTY"] = str(live["tty"])
            env["FLEET_HANDOFF_STARTED"] = str(live["started"])
        if old_sid:
            env["FLEET_HANDOFF_OLD"] = old_sid
        return subprocess.run(
            ["bash", str(SCRIPTS / "send-to-tmux.sh"), "--", key, msg, msg],
            env=env, text=True, capture_output=True, timeout=20,
        )

    def run_core_reset(self, key, live, old_sid):
        row = {
            "backend": "tmux",
            "session": key,
            "vendor": "claude",
            "_handoff_live": live,
        }
        old_env = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(self.env)
            return terminal.reset_terminal(self.root, key, row, "claude", old_sid)
        finally:
            os.environ.clear()
            os.environ.update(old_env)

    def test_01_picker_on_paste_executes_once_and_clears(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self.start_pane(
            "p1",
            {"mode": "picker_on_paste_clears_on_first_enter", "new_sid": new_sid},
            old_sid=old_sid,
        )
        proc = self.run_send_tmux("p1", "/clear", steward=True, live=live, old_sid=old_sid)
        st = self.read_state(state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith("DELIVERED"), proc.stdout)
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 1, f"expected 1 Enter (0 extra), got {st}")
        self.assertEqual(st["cleared"], 1)
        self.assertEqual(st["draft"], "")

    def test_02_picker_after_first_enter_gets_one_bounded_confirm_enter_and_clears(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self.start_pane(
            "p2",
            {"mode": "picker_after_first_enter_clears_on_second", "new_sid": new_sid},
            old_sid=old_sid,
        )
        res = self.run_core_reset("p2", live, old_sid)
        st = self.read_state(state_path)
        self.assertEqual(res, "DELIVERED")
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 2, f"expected 1 initial + 1 bounded confirm Enter, got {st}")
        self.assertEqual(st["cleared"], 1)
        self.assertEqual(st["draft"], "")

    def test_03_picker_on_paste_and_still_open_after_first_enter_clears_on_second(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self.start_pane(
            "p3",
            {"mode": "picker_on_paste_clears_on_second_enter", "new_sid": new_sid},
            old_sid=old_sid,
        )
        res = self.run_core_reset("p3", live, old_sid)
        st = self.read_state(state_path)
        self.assertEqual(res, "DELIVERED")
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 2, f"expected 1 initial + 1 bounded confirm Enter, got {st}")
        self.assertEqual(st["cleared"], 1)
        self.assertEqual(st["draft"], "")

    def test_04_stuck_picker_stops_at_one_extra_enter_and_returns_unconfirmed(self):
        old_sid = str(uuid.uuid4())
        state_path, live = self.start_pane(
            "p4",
            {"mode": "picker_stuck"},
            old_sid=old_sid,
        )
        res = self.run_core_reset("p4", live, old_sid)
        st = self.read_state(state_path)
        self.assertEqual(res, "UNCONFIRMED", f"stuck /clear picker must NOT return DELIVERED: {res}")
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 2, f"must cap at 1 initial + 1 bounded confirm Enter, got {st}")
        self.assertEqual(st["cleared"], 0)
        # Late / second steward call while /clear + picker remain must send ZERO keys.
        res2 = self.run_core_reset("p4", live, old_sid)
        st2 = self.read_state(state_path)
        self.assertEqual(res2, "BUSY")
        self.assertEqual(st2["pastes"], 1)
        self.assertEqual(st2["enters"], 2)

    def test_05_immediate_one_enter_clear_sends_zero_extra_enters(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self.start_pane(
            "p5",
            {"mode": "immediate", "new_sid": new_sid},
            old_sid=old_sid,
        )
        res = self.run_core_reset("p5", live, old_sid)
        st = self.read_state(state_path)
        self.assertEqual(res, "DELIVERED")
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 1, f"normal immediate clear must NOT send extra Enter: {st}")
        self.assertEqual(st["cleared"], 1)

    def test_06_non_steward_interactive_menu_keeps_delivered_semantics(self):
        state_path, _ = self.start_pane(
            "p6",
            {"mode": "model_menu", "picker_line": MODEL_ITEM},
        )
        proc = self.run_send_tmux("p6", "/model", steward=False)
        st = self.read_state(state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith("DELIVERED"), proc.stdout)
        self.assertEqual(st["enters"], 1, "interactive /model menu must not receive extra Enter")

    def test_07_protection_negatives_never_send_extra_enter(self):
        # (a) Human draft present before clear
        old_sid = str(uuid.uuid4())
        state_path, live = self.start_pane("neg-draft", {"draft": "human unfinished"}, old_sid=old_sid)
        self.assertEqual(self.run_core_reset("neg-draft", live, old_sid), "DRAFT")
        st = self.read_state(state_path)
        self.assertEqual((st["pastes"], st["enters"], st["draft"]), (0, 0, "human unfinished"))

        # (b) Different command selected (/compact or /clear-history) after 1st Enter
        for tag, item in (("compact", COMPACT_ITEM), ("clearhist", CLEAR_OTHER_ITEM)):
            with self.subTest(tag=tag):
                sid = str(uuid.uuid4())
                sp, lv = self.start_pane(
                    f"neg-{tag}",
                    {"mode": "picker_after_first_enter_clears_on_second", "picker_line": item},
                    old_sid=sid,
                )
                res = self.run_core_reset(f"neg-{tag}", lv, sid)
                st = self.read_state(sp)
                self.assertEqual(res, "UNCONFIRMED")
                self.assertEqual(st["enters"], 1, f"wrong selected menu {tag} must NOT get extra Enter: {st}")

        # (c) Human edits draft after 1st Enter while /clear menu line still visible
        sid = str(uuid.uuid4())
        sp, lv = self.start_pane(
            "neg-edit",
            {"mode": "picker_after_first_enter_clears_on_second",
             "mutate_draft_after_first_enter": "/clear extra"},
            old_sid=sid,
        )
        self.assertEqual(self.run_core_reset("neg-edit", lv, sid), "UNCONFIRMED")
        st = self.read_state(sp)
        self.assertEqual(st["enters"], 1, f"edited draft must NOT get extra Enter: {st}")
        self.assertEqual(st["draft"], "/clear extra")

        # (d) Confirmation dialog instead of /clear picker
        sid = str(uuid.uuid4())
        sp, lv = self.start_pane(
            "neg-dialog",
            {"mode": "picker_after_first_enter_clears_on_second",
             "menu_footer": ["Do you want to proceed?", " ❯ 1. Yes", "   2. No", "Esc to cancel"]},
            old_sid=sid,
        )
        self.assertEqual(self.run_core_reset("neg-dialog", lv, sid), "UNCONFIRMED")
        self.assertEqual(self.read_state(sp)["enters"], 1)

        # (e) New session ID already recorded in Claude sessions/<pid>.json after 1st Enter
        old_s, new_s = str(uuid.uuid4()), str(uuid.uuid4())
        sp, lv = self.start_pane(
            "neg-newsid",
            {"mode": "picker_after_first_enter_clears_on_second",
             "new_sid": new_s, "switch_sid_after_first_enter": True},
            old_sid=old_s,
        )
        self.assertEqual(self.run_core_reset("neg-newsid", lv, old_s), "UNCONFIRMED")
        self.assertEqual(self.read_state(sp)["enters"], 1, "already-rotated session must NOT get extra Enter")

        # (f) Pane layout changed (second pane added) after 1st Enter
        sid = str(uuid.uuid4())
        split_cmd = f"{TMUX_BIN} -S {self.sock} split-window -d -t =neg-pane: /bin/sleep 30"
        sp, lv = self.start_pane(
            "neg-pane",
            {"mode": "spawn_split_after_first_enter", "split_cmd": split_cmd},
            old_sid=sid,
        )
        self.assertEqual(self.run_core_reset("neg-pane", lv, sid), "UNCONFIRMED")
        self.assertEqual(self.read_state(sp)["enters"], 1, "changed pane binding must NOT get extra Enter")

        # (g) Wrong command selected immediately on paste -> 0 Enters
        sid = str(uuid.uuid4())
        sp, lv = self.start_pane(
            "neg-paste-compact",
            {"mode": "picker_on_paste_clears_on_first_enter", "picker_line": COMPACT_ITEM},
            old_sid=sid,
        )
        self.assertEqual(self.run_core_reset("neg-paste-compact", lv, sid), "UNCONFIRMED")
        self.assertEqual(self.read_state(sp)["enters"], 0, "wrong picker on paste must send 0 Enters")

        # (h) Foreground process exits/changes after 1st Enter while /clear picker stays on screen -> 0 extra Enters
        sid = str(uuid.uuid4())
        sp_fg = self.root / "state-neg-fg.json"
        sp_fg.write_text(json.dumps({
            "draft": "", "history": [], "footer": ["  ? for shortcuts"],
            "picker_line": CLEAR_ITEM, "mode": "exit_fg_after_first_enter",
            "enters": 0, "pastes": 0, "cleared": 0, "events": [],
        }), encoding="utf-8")
        subprocess.run([
            TMUX_BIN, "-S", str(self.sock), "-f", "/dev/null",
            "new-session", "-d", "-x", "120", "-y", "30", "-s", "neg-fg",
            "-c", str(self.root),
            "/bin/sh", "-c", f'{sys.executable} -u "{self.tui_script}" "{sp_fg}"; exec /bin/sleep 30',
        ], env=self.env, check=True, capture_output=True, text=True)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = self.read_state(sp_fg)
            if cur.get("pid"):
                break
            time.sleep(0.05)
        fg_pid = str(self.read_state(sp_fg)["pid"])
        fg_tty = subprocess.check_output(
            [TMUX_BIN, "-S", str(self.sock), "display-message", "-p", "-t", "=neg-fg:", "#{pane_tty}"],
            env=self.env, text=True,
        ).strip()
        fg_started = " ".join(subprocess.check_output(
            ["/bin/ps", "-p", fg_pid, "-o", "lstart="],
            env=dict(self.env, LC_ALL="C"), text=True,
        ).strip().split())
        lstart_fmt = "%a %b %d %H:%M:%S %Y"
        fg_utc = time.strftime(lstart_fmt, time.gmtime(time.mktime(time.strptime(fg_started, lstart_fmt))))
        (self.claude_dir / "sessions").mkdir(parents=True, exist_ok=True)
        (self.claude_dir / "sessions" / f"{fg_pid}.json").write_text(json.dumps({
            "pid": int(fg_pid), "sessionId": sid, "procStart": fg_utc, "status": "idle",
        }), encoding="utf-8")
        lv_fg = {"pid": int(fg_pid), "tty": Path(fg_tty).name, "started": fg_started}
        self.assertEqual(self.run_core_reset("neg-fg", lv_fg, sid), "UNCONFIRMED")
        self.assertEqual(self.read_state(sp_fg)["enters"], 1, "changed foreground PID must NOT get extra Enter")

        # (i) Mismatched PID before paste -> NO_WINDOW, 0 pastes, 0 Enters
        sp2, lv2 = self.start_pane(
            "neg-pid-gone",
            {"mode": "picker_after_first_enter_clears_on_second", "picker_line": CLEAR_ITEM},
            old_sid=sid,
        )
        bad_live = dict(lv2, pid=lv2["pid"] + 99999)
        self.assertEqual(self.run_core_reset("neg-pid-gone", bad_live, sid), "NO_WINDOW")
        self.assertEqual(self.read_state(sp2)["pastes"], 0)
        self.assertEqual(self.read_state(sp2)["enters"], 0)


class ClaudeClearPickerUnitTests(unittest.TestCase):
    def test_clear_picker_accepts_only_exact_clear_menu(self):
        base = "\n".join([RULE, "❯\xa0/clear\x1b[7m \x1b[0m", RULE, CLEAR_ITEM])
        self.assertEqual(inspect(tmux_rows(base)), ("MENU", ""))
        self.assertTrue(clear_picker(tmux_rows(base), "/clear"))

        # Faint ghost suffix after /clear, unselected sibling row, wrapped description.
        faint = "\n".join([
            RULE,
            "❯\xa0/clear\x1b[2m history\x1b[0m",
            RULE,
            CLEAR_ITEM,
            "                                continuation of description",
            "    /clear-cache                Clear cached artifacts",
        ])
        self.assertTrue(clear_picker(tmux_rows(faint), "/clear"))

        negatives = [
            ("non-clear-msg", base, "/model"),
            ("wrong-selected", base.replace(CLEAR_ITEM, COMPACT_ITEM), "/clear"),
            ("prefix-cmd", base.replace(CLEAR_ITEM, CLEAR_OTHER_ITEM), "/clear"),
            ("bare-clear-footer", base.replace(CLEAR_ITEM, "  ❯ /clear"), "/clear"),
            ("two-selected", base + "\n  ❯ /help   Show help", "/clear"),
            ("edited-draft", base.replace("/clear\x1b[7m \x1b[0m", "/clear extra"), "/clear"),
            ("human-draft", base.replace("/clear\x1b[7m \x1b[0m", "hello"), "/clear"),
            ("empty-box", base.replace("/clear\x1b[7m \x1b[0m", ""), "/clear"),
            ("multiline-box", "\n".join([RULE, "❯\xa0/clear", "  second line", RULE, CLEAR_ITEM]), "/clear"),
            ("dialog-footer", base + "\nDo you want to proceed?\n ❯ 1. Yes\n   2. No\nEsc to cancel", "/clear"),
            ("history-only", "\n".join(["❯ /clear", RULE, "❯\xa0", RULE, "  ? for shortcuts"]), "/clear"),
            ("unrecognized-col0", base + "\nAllow this action?", "/clear"),
            ("refused-clear", "Unrecognized command '/clear'\n" + base, "/clear"),
        ]
        for name, screen, msg in negatives:
            with self.subTest(name=name):
                self.assertFalse(clear_picker(tmux_rows(screen), msg))

    def test_session_unchanged_checks_pid_proc_start_and_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            sessions = cfg / "sessions"
            sessions.mkdir()
            old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
            started = "Tue Nov 14 22:13:20 2023"
            lstart_fmt = "%a %b %d %H:%M:%S %Y"
            epoch = time.mktime(time.strptime(started, lstart_fmt))
            utc_start = time.strftime(lstart_fmt, time.gmtime(epoch))

            # Missing record allowed unless require_record=True.
            self.assertTrue(session_unchanged("4242", started, old_sid, config_dir=cfg))
            self.assertFalse(session_unchanged("4242", started, old_sid, require_record=True, config_dir=cfg))

            rec = sessions / "4242.json"
            rec.write_text(json.dumps({"pid": 4242, "sessionId": old_sid, "procStart": utc_start}), encoding="utf-8")
            self.assertTrue(session_unchanged("4242", started, old_sid, require_record=True, config_dir=cfg))

            # Rotated to new_sid -> False.
            rec.write_text(json.dumps({"pid": 4242, "sessionId": new_sid, "procStart": utc_start}), encoding="utf-8")
            self.assertFalse(session_unchanged("4242", started, old_sid, config_dir=cfg))

            # Wrong PID / procStart / corrupt JSON -> False.
            rec.write_text(json.dumps({"pid": 9999, "sessionId": old_sid, "procStart": utc_start}), encoding="utf-8")
            self.assertFalse(session_unchanged("4242", started, old_sid, config_dir=cfg))
            rec.write_text(json.dumps({"pid": 4242, "sessionId": old_sid, "procStart": "Wed Nov 15 00:00:00 2023"}),
                           encoding="utf-8")
            self.assertFalse(session_unchanged("4242", started, old_sid, config_dir=cfg))
            rec.write_text("{bad json", encoding="utf-8")
            self.assertFalse(session_unchanged("4242", started, old_sid, config_dir=cfg))


@unittest.skipUnless(TMUX_BIN and Path(TMUX_BIN).is_file(), "tmux binary required")
class ClaudeClearStewardIntegrationTests(UniversalStewardCase):
    def setUp(self):
        super().setUp()
        self.sock = self.root / "steward-tmux.sock"
        self.claude_dir = self.root / ".claude"
        self.claude_dir.mkdir(parents=True, exist_ok=True)
        self.tui_script = self.root / "mock_claude_tui.py"
        self.tui_script.write_text(MOCK_CLAUDE_TUI, encoding="utf-8")
        self.env = clean_env(self.root, self.sock, self.claude_dir)
        self.env["FLEET_TABLE"] = str(self.table_path)
        self.addCleanup(self._cleanup_tmux)

    def _cleanup_tmux(self):
        subprocess.run([TMUX_BIN, "-S", str(self.sock), "kill-server"],
                       env=self.env, capture_output=True, check=False)

    def _prepare_ready_steward(self, key, mode, *, new_sid=None):
        old_sid = str(uuid.uuid4())
        state_path = self.root / f"tui-{key}.json"
        state_path.write_text(json.dumps({
            "draft": "", "history": [], "footer": ["  ? for shortcuts"],
            "picker_line": CLEAR_ITEM, "mode": mode, "new_sid": new_sid,
            "enters": 0, "pastes": 0, "cleared": 0, "events": [],
        }), encoding="utf-8")
        subprocess.run([
            TMUX_BIN, "-S", str(self.sock), "-f", "/dev/null",
            "new-session", "-d", "-x", "120", "-y", "30", "-s", key,
            "-c", str(self.root), "-e", f"CLAUDE_CONFIG_DIR={self.claude_dir}",
            sys.executable, "-u", str(self.tui_script), str(state_path),
        ], env=self.env, check=True, capture_output=True, text=True)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            screen = subprocess.check_output(
                [TMUX_BIN, "-S", str(self.sock), "capture-pane", "-p", "-J", "-t", f"={key}:"],
                env=self.env, text=True,
            )
            if "❯" in screen and "────" in screen:
                break
            time.sleep(0.05)
        pane_pid, tty = subprocess.check_output(
            [TMUX_BIN, "-S", str(self.sock), "display-message", "-p", "-t", f"={key}:",
             "#{pane_pid}|#{pane_tty}"],
            env=self.env, text=True,
        ).strip().split("|", 1)
        started = " ".join(subprocess.check_output(
            ["/bin/ps", "-p", pane_pid, "-o", "lstart="],
            env=dict(self.env, LC_ALL="C"), text=True,
        ).strip().split())
        lstart_fmt = "%a %b %d %H:%M:%S %Y"
        proc_utc = time.strftime(lstart_fmt, time.gmtime(time.mktime(time.strptime(started, lstart_fmt))))
        (self.claude_dir / "sessions").mkdir(parents=True, exist_ok=True)
        (self.claude_dir / "sessions" / f"{pane_pid}.json").write_text(json.dumps({
            "pid": int(pane_pid), "sessionId": old_sid, "procStart": proc_utc, "status": "idle",
        }), encoding="utf-8")
        live = {"pid": int(pane_pid), "tty": Path(tty).name, "started": started}
        old_rec = self.root / f"{old_sid}.jsonl"
        old_rec.write_text("seed-line\n", encoding="utf-8")
        self.records[key] = ("claude", old_rec, old_sid)
        self.usages[old_rec.name] = {"used": 190000, "window": 200000, "percent": 95.0, "estimated": False}
        self.msgs[old_rec.name] = [{"role": "user", "type": "text", "text": "seed"}]
        self.live[key] = {"status": "idle"}
        row = {"name": key, "backend": "tmux", "session": key, "vendor": "claude",
               "agent_session": old_sid, "auto_handoff": True, "handoff_percent": 80}

        def deliver_real_clear(root, member, entry, vendor, text, *, allow_queue=False):
            if text == "/clear":
                target = dict(entry, _handoff_live=live)
                old_env = os.environ.copy()
                try:
                    os.environ.clear()
                    os.environ.update(self.env)
                    return terminal.deliver_to_member(root, member, target, vendor, text, allow_queue=allow_queue)
                finally:
                    os.environ.clear()
                    os.environ.update(old_env)
            return self.fake_deliver(root, member, entry, vendor, text, allow_queue=allow_queue)

        self.write_legacy(heartbeat=self.clock() - 1000, mode="live")
        steward = self.build({key: row}, scope="all", legacy="keep", deliver=deliver_real_clear)
        steward.tick()
        self.assertEqual(steward.load_state(key)["phase"], "NOTIFIED")
        card = Path(steward.card_path(old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding="utf-8")
        self.msgs[old_rec.name].append({"role": "assistant", "type": "text", "text": us.READY_TOKEN})
        self.note_matter(key)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state(key)["phase"], "READY")
        return steward, state_path, old_sid, old_rec

    def test_stuck_menu_never_logs_clear_sent_and_raises_clear_unconfirmed(self):
        steward, state_path, old_sid, _ = self._prepare_ready_steward("cl", "picker_stuck")
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state("cl")["phase"], "READY")
        self.assertEqual(self.log_lines("CLEAR_SENT"), [], "stuck /clear picker must NOT log CLEAR_SENT")
        self.assertIn("CLEAR_UNCONFIRMED", steward.alerts().get("cl", {}))
        self.assertEqual(json.loads(self.table_path.read_text(encoding="utf-8"))["cl"]["agent_session"], old_sid)

        # Next tick must not retry /clear once CLEAR_UNCONFIRMED is recorded.
        before_enters = json.loads(state_path.read_text(encoding="utf-8"))["enters"]
        self.clock.advance(70)
        steward.tick()
        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["enters"], before_enters)

    def test_confirmed_clear_waits_for_unique_new_session_then_completes_handoff(self):
        new_sid = str(uuid.uuid4())
        steward, state_path, _, old_rec = self._prepare_ready_steward(
            "cl-ok", "picker_after_first_enter_clears_on_second", new_sid=new_sid
        )
        new_rec = self.root / f"{new_sid}.jsonl"
        self.usages[new_rec.name] = {"used": 1200, "window": 200000, "percent": 0.6, "estimated": False}
        self.msgs[new_rec.name] = []

        # Tick clears via bounded confirmation Enter, but stays READY until unique new session appears.
        self.clock.advance(10)
        steward.tick()
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual((st["pastes"], st["enters"], st["cleared"]), (1, 2, 1))
        self.assertEqual(steward.load_state("cl-ok")["phase"], "READY")
        self.assertEqual(len(self.log_lines("CLEAR_SENT")), 1)
        old_size_after_clear = old_rec.stat().st_size

        # Still same old session after 10s -> still READY, no kick yet.
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state("cl-ok")["phase"], "READY")
        self.assertFalse(any(us.DONE_TOKEN in s[2] for s in self.sent))

        # Unique new session appears while old transcript stops growing -> ROSTER_SYNCED, CLEARED, KICKED.
        new_rec.write_text("new-session\n", encoding="utf-8")
        self.records["cl-ok"] = ("claude", new_rec, new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(old_rec.stat().st_size, old_size_after_clear)
        self.assertEqual(steward.load_state("cl-ok")["phase"], "KICKED")
        self.assertEqual(json.loads(self.table_path.read_text(encoding="utf-8"))["cl-ok"]["agent_session"], new_sid)
        self.assertEqual(sum(us.DONE_TOKEN in s[2] for s in self.sent), 1)

        # New session replies TAKEOVER-DONE -> HANDOFF_COMPLETE.
        self.msgs[new_rec.name].append({"role": "assistant", "type": "text", "text": us.DONE_TOKEN})
        self.clock.advance(10)
        self.assertFalse(steward.tick())
        self.assertEqual(steward.load_state("cl-ok")["phase"], "IDLE")
        self.assertEqual(len(self.log_lines("HANDOFF_COMPLETE")), 1)


if __name__ == "__main__":
    unittest.main()
