"""Regression tests for Claude /clear missing-evidence (X2) fail-closed behavior across tmux and iTerm."""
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
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS / "tests"))
sys.path.insert(0, str(SCRIPTS / "steward" / "tests"))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))

from claude_composer import session_unchanged
from steward import handoff_terminal as terminal
from steward import universal_steward as us
from test_claude_clear_menu import (
    CLEAR_ITEM,
    MOCK_CLAUDE_TUI,
    MODEL_ITEM,
    RULE,
    TMUX_BIN,
    clean_env,
)
from universal_steward_fixture import UniversalStewardCase, card_text


FAKE_ITERM2_MODULE = r'''
import asyncio
import json
import os
from pathlib import Path


class _Style:
    faint = False


class _Line:
    def __init__(self, text):
        self.string = text
        self.hard_eol = True

    def string_at(self, x):
        if x < 0 or x >= len(self.string):
            raise IndexError(x)
        return self.string[x]

    def style_at(self, x):
        if x < 0 or x >= len(self.string):
            raise IndexError(x)
        return _Style()


class _Screen:
    def __init__(self, lines):
        self._lines = [_Line(ln) for ln in lines]
        self.number_of_lines = len(self._lines)

    def line(self, idx):
        return self._lines[idx]


class _Session:
    def __init__(self, state_path):
        self._path = Path(state_path)

    def _load(self):
        return json.loads(self._path.read_text(encoding="utf-8"))

    def _save(self, st):
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._path)

    def _update_session_file(self, st, new_sid):
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        pid = st.get("pid")
        if not cfg or not new_sid or not pid:
            return
        sessions = Path(cfg) / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        record = sessions / f"{pid}.json"
        data = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {"pid": int(pid)}
        data["sessionId"] = new_sid
        record.write_text(json.dumps(data), encoding="utf-8")

    async def async_get_variable(self, name):
        if name == "tty":
            return self._load().get("tty", "")
        return ""

    async def async_get_screen_contents(self):
        st = self._load()
        rule = "─" * 60
        draft = st.get("draft", "")
        lines = list(st.get("history") or [])
        lines.append(rule)
        lines.append("❯\xa0" + draft)
        lines.append(rule)
        footer = st.get("footer")
        if footer is None:
            footer = ["  ? for shortcuts"]
        lines.extend(footer)
        return _Screen(lines)

    async def async_send_text(self, text, suppress_broadcast=True):
        st = self._load()
        mode = st.get("mode", "immediate")
        if text == "\r":
            st["enters"] = st.get("enters", 0) + 1
            enters = st["enters"]
            if mode == "immediate":
                st["cleared"] = st.get("cleared", 0) + 1
                st["draft"] = ""
                st["footer"] = ["  ? for shortcuts"]
                if st.get("new_sid"):
                    self._update_session_file(st, st["new_sid"])
            elif mode == "picker_after_first_enter_clears_on_second":
                if enters == 1:
                    st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
                    if st.get("switch_sid_after_first_enter") and st.get("new_sid"):
                        self._update_session_file(st, st["new_sid"])
                    if st.get("delete_session_after_first_enter"):
                        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
                        if cfg and st.get("pid"):
                            (Path(cfg) / "sessions" / f"{st['pid']}.json").unlink(missing_ok=True)
                elif enters == 2:
                    st["cleared"] = st.get("cleared", 0) + 1
                    st["draft"] = ""
                    st["footer"] = ["  ? for shortcuts"]
                    if st.get("new_sid"):
                        self._update_session_file(st, st["new_sid"])
            elif mode == "picker_stuck":
                st["footer"] = list(st.get("menu_footer") or [st["picker_line"]])
        elif text == "\x03":
            st["draft"] = ""
            st["footer"] = ["  ? for shortcuts"]
        else:
            body = text
            if body.startswith("\x1b[200~") and body.endswith("\x1b[201~"):
                body = body[6:-6]
            st["pastes"] = st.get("pastes", 0) + 1
            st["draft"] = st.get("draft", "") + body
        self._save(st)


class _App:
    def __init__(self, expected_sid, state_path):
        self._expected_sid = expected_sid
        self._session = _Session(state_path)

    def get_session_by_id(self, sid):
        return self._session if sid == self._expected_sid else None


async def async_get_app(connection):
    return _App(os.environ["FAKE_ITERM_SID"], os.environ["FAKE_ITERM_STATE"])


def run_until_complete(coro_fn):
    asyncio.run(coro_fn(object()))
'''


def write_claude_session_record(claude_dir, pid, started, sid):
    lstart_fmt = "%a %b %d %H:%M:%S %Y"
    epoch = time.mktime(time.strptime(started, lstart_fmt))
    proc_start_utc = time.strftime(lstart_fmt, time.gmtime(epoch))
    sessions_dir = Path(claude_dir) / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    record = sessions_dir / f"{pid}.json"
    record.write_text(
        json.dumps({
            "pid": int(pid),
            "sessionId": sid,
            "procStart": proc_start_utc,
            "status": "idle",
        }),
        encoding="utf-8",
    )
    return record


class SessionUnchangedStrictUnitTests(unittest.TestCase):
    def test_require_record_fails_closed_on_missing_or_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            sid = str(uuid.uuid4())
            started = "Tue Nov 14 22:13:20 2023"
            write_claude_session_record(cfg, 4242, started, sid)

            self.assertTrue(session_unchanged("4242", started, sid, require_record=True, config_dir=cfg))
            self.assertFalse(session_unchanged("", started, sid, require_record=True, config_dir=cfg))
            self.assertFalse(session_unchanged("4242", "", sid, require_record=True, config_dir=cfg))
            self.assertFalse(session_unchanged("4242", started, "", require_record=True, config_dir=cfg))
            self.assertFalse(session_unchanged("4242", started, "not-a-uuid", require_record=True, config_dir=cfg))
            self.assertFalse(session_unchanged("9999", started, sid, require_record=True, config_dir=cfg))


@unittest.skipUnless(TMUX_BIN and Path(TMUX_BIN).is_file(), "tmux binary required")
class ClaudeClearX2TransportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cl-clear-x2-")
        self.root = Path(self._tmp.name)
        self.sock = self.root / "tmux.sock"
        self.claude_dir = self.root / ".claude"
        self.claude_dir.mkdir(parents=True, exist_ok=True)
        self.tui_script = self.root / "mock_claude_tui.py"
        self.tui_script.write_text(MOCK_CLAUDE_TUI, encoding="utf-8")
        self.fake_pkg_dir = self.root / "fake_py"
        self.fake_pkg_dir.mkdir(parents=True, exist_ok=True)
        (self.fake_pkg_dir / "iterm2.py").write_text(FAKE_ITERM2_MODULE, encoding="utf-8")
        # The osascript stand-in answers as iTerm does for a session it does not have; the test-instance gate
        # lets send-to-session.sh run only this test's own osascript.
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        (self.fake_bin / "osascript").write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n", encoding="utf-8")
        (self.fake_bin / "osascript").chmod(0o700)
        self.env = clean_env(self.root, self.sock, self.claude_dir)
        (self.root / "fleet-table.json").write_text("{}\n", encoding="utf-8")
        self.addCleanup(self._cleanup_tmux)

    def _cleanup_tmux(self):
        subprocess.run([TMUX_BIN, "-S", str(self.sock), "kill-server"],
                       env=self.env, capture_output=True, check=False)
        self._tmp.cleanup()

    def _start_tmux_tui(self, key, state, *, write_record_sid=None):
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
        subprocess.run([
            TMUX_BIN, "-S", str(self.sock), "-f", "/dev/null",
            "new-session", "-d", "-x", "120", "-y", "30", "-s", key,
            "-c", str(self.root),
            "-e", f"CLAUDE_CONFIG_DIR={self.claude_dir}",
            sys.executable, "-u", str(self.tui_script), str(state_path),
        ], env=self.env, check=True, capture_output=True, text=True)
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
        if write_record_sid:
            write_claude_session_record(self.claude_dir, int(pane_pid), started, write_record_sid)
        live = {"pid": int(pane_pid), "tty": Path(tty).name, "started": started}
        return state_path, live

    def _start_live_fg_holder(self, key, *, write_record_sid=None):
        subprocess.run([
            TMUX_BIN, "-S", str(self.sock), "-f", "/dev/null",
            "new-session", "-d", "-x", "120", "-y", "30", "-s", key,
            "-c", str(self.root), "/bin/sleep", "60",
        ], env=self.env, check=True, capture_output=True, text=True)
        info = subprocess.check_output(
            [TMUX_BIN, "-S", str(self.sock), "display-message", "-p", "-t", f"={key}:",
             "#{pane_pid}|#{pane_tty}"],
            env=self.env, text=True,
        ).strip()
        pane_pid, tty = info.split("|", 1)
        ps = subprocess.check_output(
            ["/bin/ps", "-p", pane_pid, "-o", "lstart="],
            env=dict(self.env, LC_ALL="C"), text=True,
        ).strip()
        started = " ".join(ps.split())
        if write_record_sid:
            write_claude_session_record(self.claude_dir, int(pane_pid), started, write_record_sid)
        return {"pid": int(pane_pid), "tty": Path(tty).name, "started": started}

    def _send_tmux(self, key, msg, *, steward=True, live=None, old_sid=None):
        env = dict(self.env, FLEET_TARGET_VENDOR="Claude")
        if steward:
            env["FLEET_STEWARD_SEND"] = "1"
        if live:
            if live.get("pid") is not None:
                env["FLEET_HANDOFF_PID"] = str(live["pid"])
            if live.get("tty") is not None:
                env["FLEET_HANDOFF_TTY"] = str(live["tty"])
            if live.get("started") is not None:
                env["FLEET_HANDOFF_STARTED"] = str(live["started"])
        if old_sid is not None:
            env["FLEET_HANDOFF_OLD"] = old_sid
        return subprocess.run(
            ["bash", str(SCRIPTS / "send-to-tmux.sh"), "--", key, msg, msg],
            env=env, text=True, capture_output=True, timeout=20,
        )

    def _iterm_env(self, sid, state_path):
        return dict(
            self.env,
            FLEET_TARGET_VENDOR="Claude",
            PYTHONPATH=str(self.fake_pkg_dir) + os.pathsep + str(SCRIPTS / "lib"),
            PATH=str(self.fake_bin) + os.pathsep + self.env["PATH"],
            FAKE_ITERM_SID=sid,
            FAKE_ITERM_STATE=str(state_path),
        )

    def _send_iterm(self, sid, state_path, msg, *, steward=True, live=None, old_sid=None):
        env = self._iterm_env(sid, state_path)
        if steward:
            env["FLEET_STEWARD_SEND"] = "1"
        if live:
            if live.get("pid") is not None:
                env["FLEET_HANDOFF_PID"] = str(live["pid"])
            if live.get("tty") is not None:
                env["FLEET_HANDOFF_TTY"] = str(live["tty"])
            if live.get("started") is not None:
                env["FLEET_HANDOFF_STARTED"] = str(live["started"])
        if old_sid is not None:
            env["FLEET_HANDOFF_OLD"] = old_sid
        return subprocess.run(
            ["bash", str(SCRIPTS / "send-to-session.sh"), "--verbatim", sid, msg, msg],
            env=env, text=True, capture_output=True, timeout=20,
        )

    def test_tmux_x2_missing_old_session_record_never_sends_second_enter(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self._start_tmux_tui(
            "x2",
            {"mode": "picker_after_first_enter_clears_on_second", "new_sid": new_sid},
            write_record_sid=None,
        )
        proc = self._send_tmux("x2", "/clear", steward=True, live=live, old_sid=old_sid)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith("UNCONFIRMED"), proc.stdout)
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 1, f"X2 without old session proof must press only 1st Enter: {st}")
        self.assertEqual(st["cleared"], 0)

    def test_tmux_x1_rotated_to_new_session_contrast_blocked(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self._start_tmux_tui(
            "x1",
            {
                "mode": "picker_after_first_enter_clears_on_second",
                "new_sid": new_sid,
                "switch_sid_after_first_enter": True,
            },
            write_record_sid=None,
        )
        proc = self._send_tmux("x1", "/clear", steward=True, live=live, old_sid=old_sid)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith("UNCONFIRMED"), proc.stdout)
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 1, f"X1 rotated session must not receive 2nd Enter: {st}")
        self.assertEqual(st["cleared"], 0)

    def test_tmux_c_matching_old_session_record_allows_bounded_confirm_enter(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path, live = self._start_tmux_tui(
            "c-ok",
            {"mode": "picker_after_first_enter_clears_on_second", "new_sid": new_sid},
            write_record_sid=old_sid,
        )
        proc = self._send_tmux("c-ok", "/clear", steward=True, live=live, old_sid=old_sid)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith("DELIVERED"), proc.stdout)
        self.assertEqual(st["pastes"], 1)
        self.assertEqual(st["enters"], 2, f"C with verified old binding should get 1 confirm Enter: {st}")
        self.assertEqual(st["cleared"], 1)

    def test_tmux_missing_handoff_metadata_blocks_second_enter(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        for label, drop_field in (("missing-old-sid", "old_sid"), ("missing-started", "started")):
            with self.subTest(label=label):
                key = f"meta-{label}"
                state_path, live = self._start_tmux_tui(
                    key,
                    {"mode": "picker_after_first_enter_clears_on_second", "new_sid": new_sid},
                    write_record_sid=old_sid,
                )
                call_live = dict(live)
                call_old = old_sid
                if drop_field == "old_sid":
                    call_old = ""
                elif drop_field == "started":
                    call_live["started"] = ""
                proc = self._send_tmux(key, "/clear", steward=True, live=call_live, old_sid=call_old)
                st = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertLessEqual(st["enters"], 1, f"{label} must never send 2nd Enter: {st}")
                self.assertEqual(st["cleared"], 0)

    def test_tmux_preserves_first_enter_clear_without_record_and_interactive_menu(self):
        old_sid = str(uuid.uuid4())
        for key, mode in (("imm-norec", "immediate"), ("paste-1st", "picker_on_paste_clears_on_first_enter")):
            with self.subTest(mode=mode):
                state_path, live = self._start_tmux_tui(key, {"mode": mode}, write_record_sid=None)
                proc = self._send_tmux(key, "/clear", steward=True, live=live, old_sid=old_sid)
                st = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertTrue(proc.stdout.strip().startswith("DELIVERED"), proc.stdout)
                self.assertEqual((st["pastes"], st["enters"], st["cleared"]), (1, 1, 1))

        state_path, _ = self._start_tmux_tui("menu-model", {"mode": "model_menu", "picker_line": MODEL_ITEM})
        proc = self._send_tmux("menu-model", "/model", steward=False)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.strip().startswith("DELIVERED"), proc.stdout)
        self.assertEqual(st["enters"], 1)

    def test_iterm_shares_strict_x2_x1_c_and_first_enter_behavior(self):
        cases = [
            ("it-x2", "picker_after_first_enter_clears_on_second", False, False, False, 1, "UNCONFIRMED", 1, 0),
            ("it-x1", "picker_after_first_enter_clears_on_second", False, True, False, 1, "UNCONFIRMED", 1, 0),
            ("it-del", "picker_after_first_enter_clears_on_second", True, False, True, 1, "UNCONFIRMED", 1, 0),
            ("it-c", "picker_after_first_enter_clears_on_second", True, False, False, 0, "DELIVERED", 2, 1),
            ("it-imm", "immediate", False, False, False, 0, "DELIVERED", 1, 1),
        ]
        for key, mode, has_record, switch_after, del_after, exp_rc, exp_word, exp_enters, exp_cleared in cases:
            with self.subTest(case=key):
                old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
                live = self._start_live_fg_holder(key, write_record_sid=old_sid if has_record else None)
                iterm_sid = f"fake-{key}"
                state_path = self.root / f"iterm-{key}.json"
                state_path.write_text(json.dumps({
                    "pid": live["pid"],
                    "tty": "/dev/" + live["tty"],
                    "draft": "",
                    "history": [],
                    "footer": ["  ? for shortcuts"],
                    "picker_line": CLEAR_ITEM,
                    "mode": mode,
                    "new_sid": new_sid,
                    "switch_sid_after_first_enter": switch_after,
                    "delete_session_after_first_enter": del_after,
                    "pastes": 0,
                    "enters": 0,
                    "cleared": 0,
                }), encoding="utf-8")
                proc = self._send_iterm(iterm_sid, state_path, "/clear", steward=True, live=live, old_sid=old_sid)
                st = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(proc.returncode, exp_rc, proc.stdout + proc.stderr)
                self.assertTrue(proc.stdout.strip().startswith(exp_word), proc.stdout)
                self.assertEqual(st["pastes"], 1)
                self.assertEqual(st["enters"], exp_enters, f"{key}: {st}")
                self.assertEqual(st["cleared"], exp_cleared, f"{key}: {st}")

    def test_iterm_steward_direct_keeps_source_and_stays_out_of_owner_chat(self):
        import board
        import send_feed

        sid, key, ident = "fake-steward", "pilot", "steward-probe"
        message = "Synthetic steward handoff"
        state_path = self.root / "iterm-steward.json"
        state_path.write_text(json.dumps({"tty": "/dev/fixture", "draft": ""}), encoding="utf-8")
        fallback = self.fake_pkg_dir / "osascript"
        fallback.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fallback.chmod(0o700)
        row = dict(backend="iterm", iterm=sid, vendor="Claude")
        (self.root / "fleet-table.json").write_text(json.dumps({key: row}), encoding="utf-8")
        dispatch_log = self.root / "dispatch.log"
        env = dict(self._iterm_env(sid, state_path), FLEET_DELIVERY_ID="ambient-id", FLEET_TEST_ISOLATED="1",
                   DISPATCH_LOG=str(dispatch_log), PATH=str(self.fake_pkg_dir) + os.pathsep + self.env["PATH"])
        with patch.dict(os.environ, env, clear=True):
            target = dict(row, _handoff_delivery_id=ident)
            self.assertEqual(terminal.deliver_to_member(self.root, key, target, "claude", message), "DELIVERED")

        dispatch, = dispatch_log.read_text(encoding="utf-8").splitlines()
        _, target, source, status = dispatch.split("\t")
        with self.subTest(record="dispatch"):
            self.assertEqual((target, source, status), (sid, "steward", "delivered"))
        event, = send_feed.feed(self.root, "0")["events"]
        with self.subTest(record="feed"):
            self.assertEqual((event["id"], event["to"], event["source"], event["status"]),
                             (ident, key, "steward", "delivered"))
            self.assertNotIn("text", event)

        chat = self.root / "owner-chat.jsonl"
        self.assertEqual(board.load_chat(chat, root=self.root), [])
        chat.write_text(json.dumps({"from": "负责人", "text": message, "deliveryId": ident, "recipientKey": key}) + "\n",
                        encoding="utf-8")
        entry, = board.load_chat(chat, root=self.root)
        self.assertNotIn("deliveryStatus", entry)


@unittest.skipUnless(TMUX_BIN and Path(TMUX_BIN).is_file(), "tmux binary required")
class ClaudeClearX2StewardTests(UniversalStewardCase):
    def setUp(self):
        super().setUp()
        self.sock = self.root / "steward-x2.sock"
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

    def test_steward_x2_missing_record_leaves_clear_unconfirmed_without_clear_sent(self):
        key = "cl-x2"
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        state_path = self.root / f"tui-{key}.json"
        state_path.write_text(json.dumps({
            "draft": "", "history": [], "footer": ["  ? for shortcuts"],
            "picker_line": CLEAR_ITEM,
            "mode": "picker_after_first_enter_clears_on_second",
            "new_sid": new_sid, "enters": 0, "pastes": 0, "cleared": 0, "events": [],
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
        card = Path(steward.card_path(old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding="utf-8")
        self.msgs[old_rec.name].append({"role": "assistant", "type": "text", "text": us.READY_TOKEN})
        self.note_matter(key)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state(key)["phase"], "READY")

        # X2: no sessions/<pid>.json exists -> only 1st Enter, UNCONFIRMED, no CLEAR_SENT, CLEAR_UNCONFIRMED alert.
        self.clock.advance(10)
        steward.tick()
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual((st["pastes"], st["enters"], st["cleared"]), (1, 1, 0), st)
        self.assertEqual(steward.load_state(key)["phase"], "READY")
        self.assertEqual(self.log_lines("CLEAR_SENT"), [], "X2 missing evidence must NOT log CLEAR_SENT")
        self.assertIn("CLEAR_UNCONFIRMED", steward.alerts().get(key, {}))
        self.assertEqual(json.loads(self.table_path.read_text(encoding="utf-8"))[key]["agent_session"], old_sid)


if __name__ == "__main__":
    unittest.main()
