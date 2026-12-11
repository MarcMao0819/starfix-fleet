"""Targeted regression tests for member creation backend fixes."""
from http.server import ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

import server
import member_ops as ops
import member_terminal as terminal


FAKE_OPENCODE = r'''#!/usr/bin/env python3
"""Minimal OpenCode-like TUI: folds multiline pastes into [Pasted ~N lines]."""
import codecs
import os
import signal
import sys
import termios
import tty

PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"


def write(fd, text):
    os.write(fd, text.encode("utf-8"))


def read_escape(fd):
    seq = bytearray(b"\x1b")
    nxt = os.read(fd, 1)
    if not nxt:
        return bytes(seq)
    seq.extend(nxt)
    if nxt == b"[":
        while True:
            b = os.read(fd, 1)
            if not b:
                break
            seq.extend(b)
            if 0x40 <= b[0] <= 0x7E:
                break
    return bytes(seq)


def render(fd, draft, submitted):
    out = ["\x1b[2J\x1b[H"]
    for item in submitted[-3:]:
        out.append("› " + item.splitlines()[0][:120] + "\r\n")
    out.append("┃\r\n")
    if draft:
        lines = draft.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" in lines:
            shown = f"[Pasted ~{lines.count(chr(10)) + 1} lines]"
        else:
            shown = lines
        out.append("┃  " + shown + "\r\n")
    else:
        out.append('┃  Ask anything… "Fix a TODO"\r\n')
    out.append("┃\r\n")
    out.append("┃  Build · Sample OpenCode\r\n")
    out.append("╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\r\n")
    out.append("work  shift+tab agents  ctrl+p commands\r\n")
    write(fd, "".join(out))


def main():
    log = Path(os.environ["FAKE_LOG"]) if "FAKE_LOG" in os.environ else None
    in_fd, out_fd = sys.stdin.fileno(), sys.stdout.fileno()
    old = termios.tcgetattr(in_fd) if os.isatty(in_fd) else None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    if old is not None:
        tty.setraw(in_fd)
    try:
        write(out_fd, "\x1b[?2004h")
        buf, submitted = [], []
        in_paste = False
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        render(out_fd, "", submitted)
        while True:
            b = os.read(in_fd, 1)
            if not b:
                break
            if b == b"\x1b":
                seq = read_escape(in_fd)
                if seq == PASTE_START:
                    in_paste = True
                    dec.reset()
                elif seq == PASTE_END:
                    tail = dec.decode(b"", final=True)
                    if tail:
                        buf.append(tail)
                    dec.reset()
                    in_paste = False
                    render(out_fd, "".join(buf), submitted)
                continue
            if in_paste:
                if b == b"\r":
                    buf.append("\n")
                elif b == b"\n":
                    if not (buf and buf[-1] == "\n"):
                        buf.append("\n")
                else:
                    ch = dec.decode(b, final=False)
                    if ch:
                        buf.append(ch)
                continue
            if b in (b"\r", b"\n"):
                tail = dec.decode(b"", final=True)
                if tail:
                    buf.append(tail)
                dec.reset()
                text = "".join(buf)
                buf.clear()
                if text.strip():
                    submitted.append(text)
                    if log is not None:
                        with log.open("a", encoding="utf-8") as handle:
                            handle.write(json.dumps(text, ensure_ascii=False) + "\n")
                render(out_fd, "", submitted)
            elif b in (b"\x03", b"\x04"):
                break
            else:
                ch = dec.decode(b, final=False)
                if ch:
                    buf.append(ch)
                    render(out_fd, "".join(buf), submitted)
    finally:
        if old is not None:
            try:
                write(out_fd, "\x1b[?2004l")
                termios.tcsetattr(in_fd, termios.TCSANOW, old)
            except OSError:
                pass


import json
from pathlib import Path

if __name__ == "__main__":
    main()
'''


class MemberCreateFixBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "roster"
        self.root.mkdir()
        self.table = self.root / "fleet-table.json"
        self.table.write_text("{}")
        self.decoy = self.home / "decoy"
        self.decoy.mkdir()
        self.decoy_table = self.decoy / "fleet-table.json"
        self.decoy_bytes = b'{"sentinel":{"role":"crew","name":"Sentinel"}}\n'
        self.decoy_table.write_bytes(self.decoy_bytes)
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.submitted_log = self.home / "submitted.jsonl"

        env = {
            **os.environ,
            "HOME": str(self.home),
            "FLEET_HOME": str(self.decoy),
            "CODEX_HOME": str(self.home / ".codex"),
            "FLEET_TABLE": str(self.table),
            "FLEET_TMUX_SOCKET": str(self.home / "socket"),
            "FLEET_PREFERENCES_SUITE": "member-creation-test",
            "SHELL": "/bin/bash",
            "FAKE_LOG": str(self.submitted_log),
            "PATH": str(self.bin) + ":/opt/homebrew/bin:" + os.environ.get("PATH", ""),
        }
        for k in ("TMUX", "TMUX_PANE", "FLEET_TMUX", "CC_SEAT", "CLAUDE_CODE_OAUTH_TOKEN"):
            env.pop(k, None)
        environ = patch.dict(os.environ, env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)

        self.ops = ops.Operations(self.table)

        class Handler(server.Handler):
            paths = dict(root=str(self.decoy), fleet_table=str(self.table), demo=False)
            member_ops = self.ops

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.owner = httpd.owner_token = uuid.uuid4().hex
        self.port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(self.cleanup_targets)
        self.addCleanup(self.ops.pool.shutdown)

    def cleanup_targets(self):
        terminal.fleet.Tmux().call("kill-server")
        self.assertEqual(list(self.decoy.iterdir()), [self.decoy_table])
        self.assertEqual(self.decoy_table.read_bytes(), self.decoy_bytes)

    def write_executable(self, name, body):
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o700)
        return path

    def api(self, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            headers.setdefault("X-Starfix-Owner", self.owner)
            conn.request(
                "GET" if body is None else "POST",
                "/api/member-" + path,
                body=None if body is None else json.dumps(body),
                headers={"Content-Type": "application/json", **headers},
            )
            response = conn.getresponse()
            data = response.read()
            return response.status, json.loads(data) if data.startswith(b"{") else {}
        finally:
            conn.close()

    def done(self, rid, ticks=650):
        for _ in range(ticks):
            status, result = self.api("operation?request_id=" + rid)
            self.assertEqual(status, 200)
            if result["state"] == "done":
                return result
            time.sleep(0.1)
        self.fail("operation timed out")


class MemberCreateFixTests(MemberCreateFixBase):
    def test_nm01_opencode_long_welcome_uses_file_and_trailing_keyword(self):
        self.write_executable("opencode", FAKE_OPENCODE)
        body = dict(request_id="nm01-oc", name="oc-one", role="captain", vendor="opencode")
        status, reply = self.api("create", body)
        self.assertEqual(status, 202, reply)
        result = self.done("nm01-oc")
        self.assertEqual(result["code"], "OK", result)
        submitted = [json.loads(line) for line in self.submitted_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(submitted), 1)
        line = submitted[0]
        self.assertNotIn("\n", line)
        self.assertTrue(line.startswith("完整读 "), line)
        self.assertIn(" 照做。", line)
        # Verification keyword sits at the very end of the single-line prompt.
        tail = line.rsplit(" ", 1)[-1]
        self.assertTrue(tail.startswith("舰队欢迎-"), line)
        welcome_path = Path(line.removeprefix("完整读 ").partition(" 照做。")[0])
        self.assertTrue(welcome_path.is_file(), welcome_path)
        self.assertEqual(welcome_path.parent.resolve(), (self.root / ".welcome-messages").resolve())
        content = welcome_path.read_text(encoding="utf-8")
        self.assertIn("你是舰长「oc-one」", content)
        self.assertIn(str(self.table), content)

    def test_nm01_send_to_tmux_never_auto_submits_unverifiable_opencode_fold(self):
        self.write_executable("opencode", FAKE_OPENCODE)
        self.table.write_text(json.dumps({
            "oc": {"name": "oc", "role": "captain", "backend": "tmux", "cmd": str(self.bin / "opencode")}
        }))
        env = dict(os.environ, FLEET_HOME=str(self.root), FLEET_TABLE=str(self.table), FLEET_SEND_WAIT="2")
        up = subprocess.run(["/bin/bash", str(ops.SCRIPTS / "tmux/fleet-tmux.sh"), "up", "oc"],
                            env=env, capture_output=True, text=True)
        self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
        time.sleep(0.4)
        multiline = "\n".join(f"第{i}行内容" for i in range(1, 14)) + "\nKW-FOLD-TAIL"
        sent = subprocess.run(["/bin/bash", str(ops.SCRIPTS / "send-to-tmux.sh"), "--", "oc", multiline, "KW-FOLD-TAIL"],
                              env=env, capture_output=True, text=True)
        self.assertEqual(sent.returncode, 2, sent.stdout + sent.stderr)
        self.assertTrue(sent.stdout.startswith("KW_MISMATCH_ABORT"), sent.stdout)
        self.assertFalse(self.submitted_log.exists(), "must never auto-submit unverifiable folded OpenCode draft")

    def test_nm01_opencode_folded_marker_rejects_wrong_line_count(self):
        env = dict(os.environ, FLEET_HOME=str(self.root))
        check = lambda marker, msg: subprocess.run(
            ["/bin/bash", "-c", 'source "$0"; draft_store marker sample opencode "$1" "$2"',
             str(ops.SCRIPTS / "lib/own-draft.sh"), marker, msg],
            env=env, capture_output=True, text=True,
        ).returncode
        msg13 = "\n".join(f"line {i}" for i in range(13))
        self.assertEqual(check("[Pasted ~13 lines]", msg13), 0)
        self.assertNotEqual(check("[Pasted ~9 lines]", msg13), 0)
        self.assertNotEqual(check("human [Pasted ~13 lines]", msg13), 0)

    def test_nm01_opencode_folded_draft_requires_observed_pty_write(self):
        import pty

        multiline = "\n".join(f"第{i}行内容" for i in range(1, 14)) + "\nKW-OWN-TAIL"
        # Fake tmux lets us simulate:
        # (a) unchanged pty stamp when paste-buffer did not actually write into the pane,
        # (b) unavailable pane_tty stamp, and
        # (c) pre-existing foreign folded draft.
        fake_tmux_path = self.home / "fake-tmux.py"
        fake_tmux_path.write_text(
            '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state_path = Path(os.environ["FAKE_TMUX_STATE"])
state = json.loads(state_path.read_text(encoding="utf-8"))
args = sys.argv[1:]
while args and args[0] in ("-S", "-L"):
    args = args[2:]
cmd = args[0] if args else ""


def screen(draft):
    body = f"┃  {draft}" if draft else '┃  Ask anything… "Fix a TODO"'
    return (
        "┃\\n"
        f"{body}\\n"
        "┃\\n"
        "┃  Build · Sample OpenCode\\n"
        "╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\\n"
        "work  shift+tab agents  ctrl+p commands\\n"
    )


if cmd == "has-session":
    sys.exit(0)
if cmd == "display-message":
    fmt = args[-1]
    if fmt == "#{pane_current_command}":
        print("opencode")
    elif fmt == "#{pane_tty}":
        print(state.get("tty", ""))
    elif fmt == "#{pane_id}":
        print("%1")
    sys.exit(0)
if cmd == "capture-pane":
    shown = state["after_draft"] if state.get("pasted") else state["before_draft"]
    sys.stdout.write(screen(shown))
    sys.exit(0)
if cmd == "load-buffer":
    _ = sys.stdin.read()
    sys.exit(0)
if cmd == "paste-buffer":
    # Intentionally do NOT write to the slave tty so st_atime_ns does not advance.
    state["pasted"] = True
    state_path.write_text(json.dumps(state), encoding="utf-8")
    sys.exit(0)
if cmd == "send-keys":
    state.setdefault("keys", []).append(args[-1])
    if args[-1] == "Enter":
        draft = state["after_draft"] if state.get("pasted") else state["before_draft"]
        state.setdefault("submitted", []).append(draft)
        state["after_draft"] = ""
    state_path.write_text(json.dumps(state), encoding="utf-8")
    sys.exit(0)
sys.exit(0)
''',
            encoding="utf-8",
        )
        fake_tmux_path.chmod(0o700)

        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        slave_tty = os.ttyname(slave)

        scenarios = [
            ("unchanged-pty-stamp", slave_tty, "", "[Pasted ~14 lines]", "KW_MISMATCH_ABORT"),
            ("missing-pty-stamp", "", "", "[Pasted ~14 lines]", "KW_MISMATCH_ABORT"),
            ("existing-foreign-folded", slave_tty, "[Pasted ~14 lines]", "[Pasted ~14 lines]", "FOLDED_DRAFT_PRESENT"),
        ]
        for label, tty_name, before_draft, after_draft, expected_word in scenarios:
            with self.subTest(case=label):
                state_file = self.home / f"state-{label}.json"
                state_file.write_text(
                    json.dumps(
                        dict(
                            tty=tty_name,
                            before_draft=before_draft,
                            after_draft=after_draft,
                            pasted=False,
                            keys=[],
                            submitted=[],
                        )
                    ),
                    encoding="utf-8",
                )
                env = dict(
                    os.environ,
                    FLEET_HOME=str(self.root),
                    FLEET_TABLE=str(self.table),
                    FLEET_TMUX=str(fake_tmux_path),
                    FLEET_SEND_WAIT="0",
                    FAKE_TMUX_STATE=str(state_file),
                )
                proc = subprocess.run(
                    ["/bin/bash", str(ops.SCRIPTS / "send-to-tmux.sh"), "--", "oc-" + label, multiline, "KW-OWN-TAIL"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                final_state = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertTrue(proc.stdout.startswith(expected_word), proc.stdout)
                self.assertEqual(final_state["keys"], [], f"{label} sent keys: {final_state['keys']}")
                self.assertEqual(final_state["submitted"], [], f"{label} submitted foreign draft")
                self.assertEqual(final_state["after_draft"], after_draft)

    def test_nm02_cursor_uses_wrapper_and_completes_welcome(self):
        fake_cursor = '''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if args == ["create-chat"]:
    print("chat-nm02-fixture")
    sys.exit(0)
if "-p" in args and "--trust" in args and "--workspace" in args:
    log = Path(os.environ["FAKE_LOG"])
    ws = args[args.index("--workspace") + 1]
    resume = args[args.index("--resume") + 1]
    prompt = args[-1]
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ws": ws, "resume": resume, "prompt": prompt, "args": args}, ensure_ascii=False) + "\\n")
    print(json.dumps({"type": "assistant", "message": {"content": [{"text": "OK"}]}}), flush=True)
    print(json.dumps({"type": "result", "duration_ms": 10, "usage": {}}), flush=True)
    sys.exit(0)
# Bare interactive launch simulates the real Workspace Trust Required block.
print("⚠ Workspace Trust Required\\n▶ [a] Trust this workspace\\n  [q] Quit", flush=True)
time.sleep(60)
'''
        self.write_executable("cursor-agent", fake_cursor)
        body = dict(request_id="nm02-cursor", name="cur-one", role="captain", vendor="cursor-agent")
        status, reply = self.api("create", body)
        self.assertEqual(status, 202, reply)
        result = self.done("nm02-cursor")
        self.assertEqual(result["code"], "OK", result)
        row = json.loads(self.table.read_text(encoding="utf-8"))["cur-one"]
        self.assertIn("cursor-crew", row["cmd"])
        # Chat state stays inside this isolated roster root, never touching real ~/fleet-data.
        self.assertTrue((self.root / "cursor-chats" / "cur-one.json").is_file())
        records = [json.loads(line) for line in self.submitted_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["resume"], "chat-nm02-fixture")
        self.assertEqual(Path(records[0]["ws"]).resolve(), Path(row["cwd"]).resolve())
        self.assertIn("--force", records[0]["args"])
        self.assertTrue(records[0]["prompt"].startswith("完整读 "), records[0]["prompt"])
        self.assertTrue(records[0]["prompt"].rsplit(" ", 1)[-1].startswith("舰队欢迎-"))
        # classify_composer cursor must recognize cursor-crew prompt directly.
        classified = subprocess.run(
            ["/bin/bash", "-c", 'source "$0"; classify_composer cursor "$1"',
             str(ops.SCRIPTS / "lib/composer.sh"),
             "〔cur-one〕下一句（同一会话，带上下文；/quit 退出）> "],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(classified, "IDLE")

    def make_fake_agy(self, *, trust_path=None, mode="trust", exit_after=None):
        script = f'''#!/usr/bin/env python3
import codecs, json, os, signal, sys, termios, time, tty
from pathlib import Path

MODE = {mode!r}
TRUST_PATH = {trust_path!r}
EXIT_AFTER = {exit_after!r}
PASTE_START = b"\\x1b[200~"
PASTE_END = b"\\x1b[201~"
RULE = "─" * 76


def write(fd, text):
    os.write(fd, text.encode("utf-8"))


def read_escape(fd):
    seq = bytearray(b"\\x1b")
    nxt = os.read(fd, 1)
    if not nxt:
        return bytes(seq)
    seq.extend(nxt)
    if nxt == b"[":
        while True:
            b = os.read(fd, 1)
            if not b:
                break
            seq.extend(b)
            if 0x40 <= b[0] <= 0x7E:
                break
    return bytes(seq)


def render_trust(fd, display_path):
    # Deliberately wrap the path at column 60 to mirror real 80-col wrapped agy screens.
    wrapped = "\\r\\n".join(display_path[i:i + 60] for i in range(0, len(display_path), 60)) if display_path else ""
    screen = (
        "\\x1b[2J\\x1b[H"
        "Accessing workspace:\\r\\n\\r\\n"
        + wrapped + "\\r\\n\\r\\n"
        "Do you trust the contents of this project?\\r\\n\\r\\n"
        "Antigravity CLI requires permission to read, edit, and execute files here.\\r\\n\\r\\n"
        "> Yes, I trust this folder\\r\\n"
        "  No, exit\\r\\n\\r\\n"
        "  ↑/↓ Navigate · enter Confirm\\r\\n"
        "                                 accept-edits · Gemini 4 Neon · high\\r\\n"
    )
    write(fd, screen)


def render_tool_dialog(fd):
    screen = (
        "\\x1b[2J\\x1b[H"
        "Run this command?\\r\\n"
        "  rm -rf /tmp/example\\r\\n"
        "> 1. Yes, allow\\r\\n"
        "  2. No, deny\\r\\n"
        "  Esc to cancel\\r\\n"
    )
    write(fd, screen)


def render_composer(fd, draft, submitted):
    lines = ["\\x1b[2J\\x1b[H"]
    for item in submitted[-2:]:
        lines.append("  • " + item.splitlines()[0][:80] + "\\r\\n")
    lines.append(RULE + "\\r\\n")
    if draft:
        parts = draft.replace("\\r\\n", "\\n").replace("\\r", "\\n").split("\\n")
        if len(parts) > 1:
            lines.append(f"> [Pasted text #1 +{{len(parts)}} lines]\\r\\n")
        else:
            lines.append("> " + parts[0] + "\\r\\n")
    else:
        lines.append("> \\r\\n")
    lines.append(RULE + "\\r\\n")
    lines.append("? for shortcuts  accept-edits · Gemini 4 Neon · high\\r\\n")
    write(fd, "".join(lines))


def main():
    log = Path(os.environ["FAKE_LOG"])
    keys_log = Path(os.environ["FAKE_LOG"] + ".keys")
    in_fd, out_fd = sys.stdin.fileno(), sys.stdout.fileno()
    old = termios.tcgetattr(in_fd) if os.isatty(in_fd) else None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    if old is not None:
        tty.setraw(in_fd)
    try:
        write(out_fd, "\\x1b[?2004h")
        if EXIT_AFTER is not None:
            write(out_fd, "\\x1b[2J\\x1b[HStarting Antigravity CLI...\\r\\n")
            time.sleep(EXIT_AFTER)
            sys.exit(0)
        if MODE == "tool":
            render_tool_dialog(out_fd)
            stage = "tool"
        else:
            render_trust(out_fd, os.getcwd() if TRUST_PATH is None else TRUST_PATH)
            stage = "trust"
        buf, submitted = [], []
        in_paste = False
        last_was_cr = False
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            b = os.read(in_fd, 1)
            if not b:
                break
            if stage in ("trust", "tool"):
                with keys_log.open("a", encoding="utf-8") as handle:
                    handle.write(repr(b) + "\\n")
                if stage == "trust" and b in (b"\\r", b"\\n"):
                    stage = "composer"
                    render_composer(out_fd, "", submitted)
                continue
            if b == b"\\x1b":
                seq = read_escape(in_fd)
                if seq == PASTE_START:
                    in_paste = True
                    last_was_cr = False
                    dec.reset()
                elif seq == PASTE_END:
                    tail = dec.decode(b"", final=True)
                    if tail:
                        buf.append(tail)
                    dec.reset()
                    in_paste = False
                    last_was_cr = False
                    render_composer(out_fd, "".join(buf), submitted)
                continue
            if in_paste:
                if b == b"\\r":
                    buf.append("\\n")
                    last_was_cr = True
                elif b == b"\\n":
                    if last_was_cr:
                        last_was_cr = False
                    else:
                        buf.append("\\n")
                else:
                    last_was_cr = False
                    ch = dec.decode(b, final=False)
                    if ch:
                        buf.append(ch)
                continue
            if b in (b"\\r", b"\\n"):
                tail = dec.decode(b"", final=True)
                if tail:
                    buf.append(tail)
                dec.reset()
                text = "".join(buf)
                buf.clear()
                if text.strip():
                    submitted.append(text)
                    with log.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(text, ensure_ascii=False) + "\\n")
                render_composer(out_fd, "", submitted)
            elif b in (b"\\x03", b"\\x04"):
                break
            else:
                ch = dec.decode(b, final=False)
                if ch:
                    buf.append(ch)
                    render_composer(out_fd, "".join(buf), submitted)
    finally:
        if old is not None:
            try:
                write(out_fd, "\\x1b[?2004l")
                termios.tcsetattr(in_fd, termios.TCSANOW, old)
            except OSError:
                pass


if __name__ == "__main__":
    main()
'''
        self.write_executable("agy", script)

    def test_nm03_agy_matching_wrapped_trust_confirms_and_completes(self):
        self.make_fake_agy(trust_path=None, mode="trust")
        body = dict(request_id="nm03-agy-ok", name="agy-one", role="captain", vendor="agy")
        self.assertEqual(self.api("create", body)[0], 202)
        result = self.done("nm03-agy-ok")
        self.assertEqual(result["code"], "OK", result)
        submitted = [json.loads(line) for line in self.submitted_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(submitted), 1)
        self.assertIn("你是舰长「agy-one」", submitted[0])

    def test_nm03_agy_mismatched_or_tool_dialog_refuses_without_keys(self):
        other = self.home / "other-dir"
        other.mkdir()
        for case_id, kwargs in [
            ("nm03-mismatch", dict(trust_path=str(other), mode="trust")),
            ("nm03-truncated", dict(trust_path=str(self.root / "captains/agy..."), mode="trust")),
            ("nm03-unknown", dict(trust_path="", mode="trust")),
            ("nm03-tool", dict(trust_path=None, mode="tool")),
        ]:
            with self.subTest(case=case_id):
                keys_log = Path(str(self.submitted_log) + ".keys")
                keys_log.unlink(missing_ok=True)
                self.make_fake_agy(**kwargs)
                body = dict(request_id=case_id, name=case_id, role="captain", vendor="agy")
                self.assertEqual(self.api("create", body)[0], 202)
                started = time.monotonic()
                result = self.done(case_id)
                elapsed = time.monotonic() - started
                self.assertEqual(result["code"], "FAILED", result)
                self.assertEqual(result["reason"], "trust_required", result)
                self.assertLess(elapsed, 12.0)
                self.assertFalse(keys_log.exists(), "Must never press keys on refused trust/tool dialog")

    def test_nm03_terminal_exit_during_ready_fails_fast(self):
        # Survives fleet-tmux.sh's 2s launch check, then exits during ready.
        self.make_fake_agy(trust_path=str(self.home / "not-used"), mode="trust", exit_after=2.8)
        body = dict(request_id="nm03-exit", name="agy-exit", role="captain", vendor="agy")
        self.assertEqual(self.api("create", body)[0], 202)
        started = time.monotonic()
        result = self.done("nm03-exit")
        elapsed = time.monotonic() - started
        self.assertEqual(result["code"], "FAILED", result)
        self.assertEqual(result["reason"], "terminal_exited", result)
        self.assertLess(elapsed, 12.0)

    def test_nm03_claude_and_codex_trust_dialog_path_checks(self):
        from lib import member_ready

        work = self.home / "work dir 中文"
        work.mkdir()
        other = self.home / "elsewhere"
        other.mkdir()

        codex_ok = (
            "Folder access\n"
            f"{work}\n"
            "Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. "
            "Folder settings can run code automatically, even without a model request. "
            "Continue only if you trust these files. Your trust decision will be saved.\n"
            "› 1. Trust and continue\n"
            "  2. Back to Agent Command Center\n"
            "enter continue · esc back\n"
        )
        self.assertEqual(member_ready.trust_decision("codex", codex_ok, str(work)), "Enter")
        self.assertEqual(member_ready.trust_decision("codex", codex_ok, str(other)), "refuse")
        codex_up = codex_ok.replace("› 1. Trust and continue\n  2. Back", "  1. Trust and continue\n› 2. Back")
        self.assertEqual(member_ready.trust_decision("codex", codex_up, str(work)), "Up")

        claude_ok = (
            "Accessing workspace:\n\n"
            f"{work}\n\n"
            "Quick safety check: Is this a project you created or one you trust?\n"
            "❯ 1. Yes, I trust this folder\n"
            "  2. No, exit\n"
        )
        self.assertEqual(member_ready.trust_decision("claude", claude_ok, str(work)), "Enter")
        self.assertEqual(member_ready.trust_decision("claude", claude_ok, str(other)), "refuse")
        claude_no_above_yes = (
            "Accessing workspace:\n\n"
            f"{work}\n\n"
            "Quick safety check: Is this a project you created or one you trust?\n"
            " ❯ No, exit\n"
            "   Yes, I trust this folder\n"
            "\n"
            " Enter to confirm · Esc to cancel\n"
        )
        self.assertEqual(member_ready.trust_decision("claude", claude_no_above_yes, str(work)), "Down")
        self.assertEqual(member_ready.trust_decision("claude", claude_no_above_yes, str(other)), "refuse")
        claude_no_below_yes = claude_ok.replace("❯ 1. Yes, I trust this folder\n  2. No, exit",
                                                "  1. Yes, I trust this folder\n❯ 2. No, exit")
        self.assertEqual(member_ready.trust_decision("claude", claude_no_below_yes, str(work)), "Up")
        claude_tool = "Do you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"
        self.assertEqual(member_ready.trust_decision("claude", claude_tool, str(work)), "refuse")
        self.assertEqual(member_ready.trust_decision("cursor-agent", "⚠ Workspace Trust Required\n", str(work)), "refuse")


if __name__ == "__main__":
    unittest.main()
