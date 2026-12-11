"""Regression tests for OpenCode ordinary delivery, busy placeholder, and folded-draft safety."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import server
import member_ops as ops
import member_terminal as terminal


SYNTHETIC_OPENCODE = r'''#!/usr/bin/env python3
"""Synthetic OpenCode TUI running on a real tmux pty for busy/draft/fold safety tests."""
import codecs
import json
import os
from pathlib import Path
import signal
import sys
import termios
import tty
import unicodedata

PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"


def write(fd, text):
    os.write(fd, text.encode("utf-8"))


def read_escape(fd):
    seq = bytearray(b"\x1b")
    while True:
        ch = os.read(fd, 1)
        if not ch:
            return bytes(seq)
        seq += ch
        if len(seq) == 2 and ch not in (b"[", b"O"):
            return bytes(seq)
        if len(seq) >= 3 and 0x40 <= ch[0] <= 0x7E:
            return bytes(seq)
        if len(seq) >= 16:
            return bytes(seq)


def main():
    cfg = json.loads(Path(os.environ["OC_TEST_CFG"]).read_text(encoding="utf-8"))
    state_path = Path(os.environ["OC_TEST_STATE"])
    busy = bool(cfg.get("busy", False))
    placeholder = cfg.get("placeholder", 'Ask anything… "Fix a TODO"')
    foreign = cfg.get("drop_paste_as_foreign") or cfg.get("drop_paste_as_foreign_fold")
    visible_suffix = cfg.get("visible_suffix")
    draft = cfg.get("initial_draft", "")
    draft_payload = cfg.get("initial_payload", draft)
    events = {"pastes": 0, "enters": 0, "keys": [], "submitted": [], "final_draft": draft}

    def save():
        events["final_draft"] = draft
        state_path.write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")

    def render(fd):
        if draft:
            if "\n" in draft:
                shown = f"[Pasted ~{draft.count(chr(10)) + 1} lines]"
            elif visible_suffix:
                shown = draft[-visible_suffix:]
            else:
                shown = draft
        else:
            shown = placeholder
        footer = "esc to interrupt  " if busy else ""
        body = f"┃  {shown}" if shown else "┃  "
        screen = (
            "\x1b[2J\x1b[H"
            "  OpenCode Synthetic\r\n"
            "\r\n"
            "┃\r\n"
            f"{body}\r\n"
            "┃\r\n"
            "┃  Build · Sample OpenCode\r\n"
            "╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\r\n"
            f"work  {footer}shift+tab agents  ctrl+p commands\r\n"
        )
        if draft and visible_suffix:
            cells = sum(2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1 for ch in shown)
            column = 4 + (0 if cfg.get("cursor_at_start") else cells)
            screen += f"\x1b[4;{column}H"
        write(fd, screen)

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    save()
    try:
        tty.setraw(fd)
        write(fd, "\x1b[?2004h")
        render(fd)
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        in_paste = False
        paste_buf = bytearray()
        while True:
            ch = os.read(fd, 1)
            if not ch:
                break
            if ch == b"\x1b":
                seq = read_escape(fd)
                if seq == PASTE_START:
                    in_paste = True
                    paste_buf.clear()
                    continue
                if seq == PASTE_END and in_paste:
                    in_paste = False
                    text = paste_buf.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
                    events["pastes"] += 1
                    if foreign:
                        # The pty received input, but the app dropped it and showed a foreign draft.
                        draft = foreign["display"]
                        draft_payload = foreign["secret"]
                    else:
                        draft += text
                        draft_payload += text
                    save()
                    render(fd)
                    continue
                if not in_paste:
                    events["keys"].append(repr(seq))
                    save()
                continue
            if in_paste:
                paste_buf += ch
                continue
            if ch in (b"\r", b"\n"):
                events["enters"] += 1
                events["keys"].append("Enter")
                if draft:
                    events["submitted"].append(draft_payload)
                    draft = ""
                    draft_payload = ""
                save()
                render(fd)
                continue
            if ch == b"\x03":
                events["keys"].append("C-c")
                save()
                break
            if ch == b"\x15":
                events["keys"].append("C-u")
                draft = ""
                draft_payload = ""
                save()
                render(fd)
                continue
            if ch in (b"\x7f", b"\x08"):
                events["keys"].append("BSpace")
                draft = draft[:-1]
                draft_payload = draft_payload[:-1]
                save()
                render(fd)
                continue
            events["keys"].append(decoder.decode(ch))
            draft += events["keys"][-1]
            draft_payload += events["keys"][-1]
            save()
            render(fd)
    finally:
        write(fd, "\x1b[?2004l")
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


if __name__ == "__main__":
    main()
'''


class OpenCodeOrdinaryDeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "fleet"
        self.root.mkdir()
        self.table = self.root / "fleet-table.json"
        self.table.write_text("{}", encoding="utf-8")
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.oc = self.bin / "opencode"
        self.oc.write_text(SYNTHETIC_OPENCODE, encoding="utf-8")
        self.oc.chmod(0o700)
        self.sock = self.home / "tmux.sock"

        env = {
            **os.environ,
            "HOME": str(self.home),
            "FLEET_HOME": str(self.root),
            "FLEET_TABLE": str(self.table),
            "FLEET_TMUX_SOCKET": str(self.sock),
            "FLEET_PREFERENCES_SUITE": "opencode-delivery-test",
            "FLEET_SEND_WAIT": "0",
            "SHELL": "/bin/bash",
            "PATH": str(self.bin) + ":/opt/homebrew/bin:" + os.environ.get("PATH", ""),
        }
        for k in ("TMUX", "TMUX_PANE", "FLEET_TMUX", "FLEET_DELIVERY_ID", "FLEET_STEWARD_SEND"):
            env.pop(k, None)
        environ = patch.dict(os.environ, env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)
        self.addCleanup(lambda: terminal.fleet.Tmux().call("kill-server"))

    def start_oc(self, key, cfg):
        cfg_file = self.home / f"cfg-{key}.json"
        state_file = self.home / f"state-{key}.json"
        cfg_file.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        table = json.loads(self.table.read_text(encoding="utf-8"))
        cmd = shlex.join(["env", f"OC_TEST_CFG={cfg_file}", f"OC_TEST_STATE={state_file}", str(self.oc)])
        table[key] = {"name": key, "role": "captain", "backend": "tmux", "cmd": cmd}
        self.table.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
        up = subprocess.run(["/bin/bash", str(ops.SCRIPTS / "tmux/fleet-tmux.sh"), "up", key],
                            env=dict(os.environ), capture_output=True, text=True)
        self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
        deadline = time.monotonic() + 5
        while not state_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(state_file.exists(), f"{key} did not initialize state file")
        time.sleep(0.35)
        return state_file

    def send(self, key, msg, kw, *, queue_ok=False, steward=False):
        cmd = ["/bin/bash", str(ops.SCRIPTS / "send-to-tmux.sh")]
        if queue_ok:
            cmd.append("--queue-ok")
        cmd.extend(["--", key, msg, kw])
        env = dict(os.environ)
        if steward:
            env.update(FLEET_STEWARD_SEND="1", FLEET_TARGET_VENDOR="OpenCode")
        return subprocess.run(cmd, env=env, capture_output=True, text=True)

    @unittest.skipUnless(sys.platform == "darwin", "OpenCode paste proof uses Darwin pty timestamps")
    def test_steward_never_submits_a_replacement_fold_or_tail(self):
        folded = "\n".join(f"第{i}行内容" for i in range(1, 14)) + "\nFOLDED-DRAFT-CHECK"
        short = "The beginning is clipped from the composer. Unique tail KW-TAIL"
        for key, msg, kw, display, suffix in (
            ("oc-race-fold-steward", folded, "FOLDED-DRAFT-CHECK", "[Pasted ~14 lines]", None),
            ("oc-race-tail", short, "KW-TAIL", "Unique tail KW-TAIL", 19),
        ):
            with self.subTest(target=key):
                state = self.start_oc(key, {
                    "drop_paste_as_foreign": {"display": display, "secret": "FOREIGN_PAYLOAD"},
                    "visible_suffix": suffix,
                })
                result = self.send(key, msg, kw, steward=True)
                events = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual((events["pastes"], events["enters"], events["submitted"]), (1, 0, []))
                self.assertEqual((result.returncode, result.stdout.strip()), (2, "PASTE_NOT_VERIFIED"))
                self.assertEqual(events["keys"], [])
                self.assertEqual(events["final_draft"], display)

    @unittest.skipUnless(sys.platform == "darwin", "OpenCode paste proof uses Darwin pty timestamps")
    def test_steward_short_message_requires_the_whole_line(self):
        msg = "The beginning is clipped from the composer. Unique tail KW-TAIL"
        for suffix, expected in [(None, 0), (19, 2)]:
            with self.subTest(visible_suffix=suffix):
                key = f"oc-short-{suffix}"
                state = self.start_oc(key, {"visible_suffix": suffix})
                result = self.send(key, msg, "KW-TAIL", steward=True)
                events = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertEqual(events["pastes"], 1)
                self.assertEqual(events["keys"], [] if suffix else ["Enter"])
                self.assertEqual(events["submitted"], [] if suffix else [msg])

    @unittest.skipUnless(sys.platform == "darwin", "OpenCode paste proof uses Darwin pty timestamps")
    def test_steward_submits_the_file_tail_with_its_fresh_name_and_cursor_at_the_end(self):
        msg = "[CTX#abc123] " + "交接详情 " * 35 + " 请回 TAKEOVER-DONE"
        sent_files = self.root / ".crew-last-send"
        for at_start, expected in [(False, 0), (True, 2)]:
            with self.subTest(cursor_at_start=at_start):
                key = f"oc-tail-{int(at_start)}"
                state = self.start_oc(key, {"visible_suffix": 42, "cursor_at_start": at_start})
                previous = set(sent_files.glob("*"))
                result = self.send(key, msg, "TAKEOVER-DONE", steward=True)
                events = json.loads(state.read_text(encoding="utf-8"))
                file, = set(sent_files.glob("*")) - previous
                self.assertEqual(file.read_text(encoding="utf-8"), msg)
                line = f"[CTX#abc123] 完整读 {file} 照做。 TAKEOVER-DONE"
                self.assertIn(file.name, line[-42:])
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertEqual(events["pastes"], 1)
                self.assertEqual(events["keys"], [] if at_start else ["Enter"])
                self.assertEqual(events["submitted"], [] if at_start else [line])

    @unittest.skipUnless(sys.platform == "darwin", "OpenCode paste proof uses Darwin pty timestamps")
    def test_steward_sends_even_a_short_multiline_message_by_file_while_working(self):
        key = "oc-multiline"
        state = self.start_oc(key, {"busy": True})
        msg = "first line\nsecond line\nlast line KW-FOLD"
        result = self.send(key, msg, "KW-FOLD", steward=True, queue_ok=True)
        events = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        file, = (self.root / ".crew-last-send").iterdir()
        self.assertEqual(file.read_text(encoding="utf-8"), msg)
        self.assertEqual((events["pastes"], events["keys"], events["submitted"]),
                         (1, ["Enter"], [f"完整读 {file} 照做。"]))

    def test_steward_leaves_someone_elses_existing_fold_untouched(self):
        key = "oc-foreign-fold"
        marker = "[Pasted ~3 lines]"
        state = self.start_oc(key, {"busy": True, "initial_draft": marker})
        result = self.send(key, "first\nsecond\nlast KW-FOREIGN", "KW-FOREIGN", steward=True, queue_ok=True)
        events = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual((events["pastes"], events["keys"], events["submitted"]), (0, [], []))
        self.assertEqual(events["final_draft"], marker)

    def test_busy_placeholder_is_not_human_draft_and_real_drafts_stay_protected(self):
        # 1) Busy + default placeholder, WITHOUT --queue-ok -> blocked as busy WORKING, NOT unsubmitted-text.
        st1 = self.start_oc("oc-busy-noq", {"busy": True, "placeholder": 'Ask anything… "Fix a TODO"'})
        r1 = self.send("oc-busy-noq", "普通单行消息 BUSY-REFUSE", "BUSY-REFUSE", queue_ok=False)
        ev1 = json.loads(st1.read_text(encoding="utf-8"))
        self.assertEqual(r1.returncode, 2, r1.stdout + r1.stderr)
        self.assertIn("COMPOSER_BUSY_ABORT", r1.stdout)
        self.assertIn("state=WORKING", r1.stdout)
        self.assertNotIn("reason=unsubmitted-text", r1.stdout)
        self.assertEqual((ev1["pastes"], ev1["enters"], ev1["submitted"]), (0, 0, []))

        # 2) Busy + default placeholder, WITH --queue-ok -> delivered cleanly once.
        st2 = self.start_oc("oc-busy-q", {"busy": True, "placeholder": 'Ask anything… "Fix a TODO"'})
        r2 = self.send("oc-busy-q", "普通排队消息 BUSY-QUEUE", "BUSY-QUEUE", queue_ok=True)
        ev2 = json.loads(st2.read_text(encoding="utf-8"))
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(r2.stdout.startswith("DELIVERED"), r2.stdout)
        self.assertEqual((ev2["pastes"], ev2["enters"], ev2["submitted"]), (1, 1, ["普通排队消息 BUSY-QUEUE"]))

        # 3) Busy + mini default placeholder, WITH --queue-ok -> delivered cleanly once.
        st3 = self.start_oc("oc-busy-mini", {"busy": True, "placeholder": "Ask anything, / for commands, @ for context…"})
        r3 = self.send("oc-busy-mini", "迷你排队消息 BUSY-SMALL", "BUSY-SMALL", queue_ok=True)
        ev3 = json.loads(st3.read_text(encoding="utf-8"))
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self.assertEqual((ev3["pastes"], ev3["enters"], ev3["submitted"]), (1, 1, ["迷你排队消息 BUSY-SMALL"]))

        # 4) Busy + REAL user draft, WITH --queue-ok -> MUST stay protected (zero keys, draft intact).
        st4 = self.start_oc("oc-busy-draft", {"busy": True, "initial_draft": "别人手写草稿未提交"})
        r4 = self.send("oc-busy-draft", "尝试排队 BUSY-DRAFT", "BUSY-DRAFT", queue_ok=True)
        ev4 = json.loads(st4.read_text(encoding="utf-8"))
        self.assertEqual(r4.returncode, 2, r4.stdout + r4.stderr)
        self.assertIn("reason=unsubmitted-text", r4.stdout)
        self.assertEqual((ev4["pastes"], ev4["enters"], ev4["submitted"]), (0, 0, []))
        self.assertEqual(ev4["final_draft"], "别人手写草稿未提交")

        # 5) Busy + REAL foreign folded draft, WITH --queue-ok -> MUST stay protected (zero keys, draft intact).
        st5 = self.start_oc("oc-busy-fold", {"busy": True, "initial_draft": "[Pasted ~14 lines]"})
        r5 = self.send("oc-busy-fold", "尝试排队 BUSY-FOLDED", "BUSY-FOLDED", queue_ok=True)
        ev5 = json.loads(st5.read_text(encoding="utf-8"))
        self.assertEqual(r5.returncode, 2, r5.stdout + r5.stderr)
        self.assertTrue(r5.stdout.startswith("FOLDED_DRAFT_PRESENT"), r5.stdout)
        self.assertEqual((ev5["pastes"], ev5["enters"], ev5["submitted"]), (0, 0, []))
        self.assertEqual(ev5["final_draft"], "[Pasted ~14 lines]")

        # 6) Idle ordinary single-line message -> delivered exactly once.
        st6 = self.start_oc("oc-idle-one", {"busy": False})
        r6 = self.send("oc-idle-one", "闲态单行消息 IDLE-SUBMIT", "IDLE-SUBMIT", queue_ok=False)
        ev6 = json.loads(st6.read_text(encoding="utf-8"))
        self.assertEqual(r6.returncode, 0, r6.stdout + r6.stderr)
        self.assertEqual((ev6["pastes"], ev6["enters"], ev6["submitted"]), (1, 1, ["闲态单行消息 IDLE-SUBMIT"]))

    def test_real_pty_stamp_change_with_dropped_paste_never_submits_foreign_fold(self):
        # Paste bytes reach the real tmux pty device
        # (advancing st_atime_ns), app drops the paste and renders someone else's 14-line fold.
        st = self.start_oc("oc-race-fold", {
            "busy": False,
            "drop_paste_as_foreign_fold": {
                "display": "[Pasted ~14 lines]",
                "secret": "FOREIGN_14_LINE_CONTENT_MUST_NOT_SUBMIT",
            },
        })
        multiline = "\n".join(f"第{i}行内容" for i in range(1, 14)) + "\nFOLDED-DRAFT-CHECK"
        res = self.send("oc-race-fold", multiline, "FOLDED-DRAFT-CHECK", queue_ok=False)
        ev = json.loads(st.read_text(encoding="utf-8"))
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertTrue(res.stdout.startswith("KW_MISMATCH_ABORT"), res.stdout)
        self.assertEqual(ev["pastes"], 1, "real pty received the paste bytes")
        self.assertEqual(ev["enters"], 0, "must never press Enter on unverifiable folded marker")
        self.assertEqual(ev["keys"], [], f"must send zero keys, got {ev['keys']}")
        self.assertEqual(ev["submitted"], [], "must never submit foreign folded draft")
        self.assertEqual(ev["final_draft"], "[Pasted ~14 lines]", "foreign draft must remain intact")


if __name__ == "__main__":
    unittest.main()
