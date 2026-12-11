"""Three delivery bugs: dim Claude suggestions, native versioned Claude, and C-locale box rules.

Sends go through a fake tmux in a private FLEET_HOME. The one real process is a throwaway binary on a private pty.
"""
import fcntl
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
import deferred_send as sender
from claude_composer import inspect, tmux_rows

RULE = "─" * 40
SUGGESTION = "fix the failing test"


def dim_box(text=SUGGESTION):
    line = "❯\xa0\x1b[2m" + text + "\x1b[0m"
    return "\n".join([RULE, line, RULE, "  ? for shortcuts"]) + "\n"


def plain_box(text=SUGGESTION):
    return "\n".join([RULE, "❯\xa0" + text, RULE, "  ? for shortcuts"]) + "\n"


class DimSuggestionTests(unittest.TestCase):
    def test_dim_suggestion_is_empty_and_bright_text_is_a_draft(self):
        self.assertEqual(inspect(tmux_rows(dim_box())), ("IDLE", ""))
        mixed = dim_box().replace("\x1b[2m" + SUGGESTION, "hello\x1b[2m " + SUGGESTION)
        self.assertEqual(inspect(tmux_rows(mixed)), ("DRAFT_PRESENT", "hello"))
        self.assertEqual(inspect(tmux_rows(plain_box("hello there"))), ("DRAFT_PRESENT", "hello there"))

    def test_shell_reader_treats_dim_suggestion_as_empty(self):
        script = r'''
source "$1"
dim=$'❯\xc2\xa0\x1b[2mfix the failing test\x1b[0m'
bright=$'❯\xc2\xa0hello there'
mixed=$'❯\xc2\xa0hello\x1b[2m suggestion\x1b[0m'
printf 'dim %s <%s>\n' "$(classify_composer shared-prompt "$dim")" "$(composer_draft_text shared-prompt "$dim")"
printf 'bright %s <%s>\n' "$(classify_composer shared-prompt "$bright")" "$(composer_draft_text shared-prompt "$bright")"
printf 'mixed %s <%s>\n' "$(classify_composer shared-prompt "$mixed")" "$(composer_draft_text shared-prompt "$mixed")"
'''
        env = {"PATH": "/usr/bin:/bin", "HOME": tempfile.mkdtemp(prefix="terminal-delivery-shell-"),
               "TMPDIR": tempfile.gettempdir()}
        proc = subprocess.run(["/usr/bin/env", "-i", *[f"{k}={v}" for k, v in env.items()],
                               "/bin/bash", "-c", script, "bash", str(SCRIPTS / "lib/composer.sh")],
                              capture_output=True, timeout=20)
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0, err + out)
        lines = dict(line.split(" ", 1) for line in out.splitlines())
        self.assertEqual(lines["dim"], "IDLE <>")
        self.assertEqual(lines["bright"], "DRAFT_PRESENT <hello there>")
        self.assertEqual(lines["mixed"], "DRAFT_PRESENT <hello>")


class LocaleRuleTests(unittest.TestCase):
    def test_claude_rule_matches_without_caller_locale(self):
        script = r'''
source "$1"
if screen_has_claude_rule <<< "$2"; then echo RULE; else echo MISS; fi
if screen_has_claude_rule <<< "no rule here"; then echo PLAIN; else echo NOPLAIN; fi
PLAIN=$2
STYLED=$3
read_tail() { printf '%s\n' "$PLAIN"; }
read_claude_screen() { printf '%s\n' "$STYLED"; }
read_codex_composer() { printf '%s\n' "$PLAIN" | python3 -B "$COMPOSER_DIR/codex_composer.py" tmux; }
read_agy_composer() { echo BUSY; }
read_cursor_composer() { echo BUSY; }
QUEUE_OK=0; AGY_FRAMED=0; CODEX_TARGET=0; CLAUDE_FRAMED=0; FOREGROUND_VERIFIED=0
TAIL="$PLAIN"
refresh_composer
printf 'state %s %s <%s>\n' "$CLI" "$TARGET_STATE" "$DRAFT_TEXT"
'''
        # Plain tail still shows the suggestion words (tmux -p drops SGR). The styled screen keeps them dim.
        # Without a locale-independent rule, refresh treats that plain text as a Codex draft.
        proc = subprocess.run(["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "HOME=/tmp", "TMPDIR=/tmp",
                               "/bin/bash", "-c", script, "bash", str(SCRIPTS / "lib/composer.sh"),
                               plain_box(), dim_box()],
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("RULE\nNOPLAIN\n", proc.stdout)
        self.assertIn("state claude IDLE <>", proc.stdout)


class NativeClaudeTests(unittest.TestCase):
    def test_version_command_needs_a_claude_executable(self):
        native = "/opt/local/share/claude/versions/2.1.337"
        self.assertTrue(sender.claude_executable(native))
        self.assertTrue(sender.claude_executable("/opt/homebrew/bin/claude"))
        self.assertFalse(sender.claude_executable("/opt/other/2.1.337"))
        self.assertFalse(sender.claude_executable("/tmp/claude/versions/extra/2.1.337"))
        self.assertFalse(sender.claude_executable(""))
        with patch.object(sender, "foreground_executable", return_value=native):
            self.assertTrue(sender.claude_native_command("2.1.337", "/dev/ttys000"))
            self.assertFalse(sender.claude_native_command("9.9.9", "/dev/ttys000"))
            self.assertFalse(sender.claude_native_command("node", "/dev/ttys000"))
        with patch.object(sender, "foreground_executable", return_value=""):
            self.assertFalse(sender.claude_native_command("2.1.337", "/dev/ttys000"))
        with patch.object(sender, "foreground_executable", return_value="/opt/other/2.1.337"):
            self.assertFalse(sender.claude_native_command("2.1.337", "/dev/ttys000"))

    def test_tmux_signal_accepts_native_claude_version(self):
        row = {"target": "pilot", "endpoint": "pilot", "binding": "1:%1:99", "cli": "claude", "socket": ""}
        panes = "1:%1:99|%1|/dev/ttys000|2.1.337|0|0\n"
        idle = "\n".join([RULE, "❯", RULE, "  ? for shortcuts"]) + "\n"
        seen = []

        def run(self, *args, stdin=None):
            seen.append(args)
            if "list-panes" in args:
                return panes
            if args[:1] == ("capture-pane",):
                return idle
            raise AssertionError(args)

        with patch.object(sender.queue.Tmux, "run", run), \
                patch.object(sender, "claude_native_command", return_value=True):
            self.assertIs(sender.tmux_signal(Path("/tmp"), row), True)
        self.assertTrue(any(args[:1] == ("capture-pane",) for args in seen))
        seen.clear()
        with patch.object(sender.queue.Tmux, "run", run), \
                patch.object(sender, "claude_native_command", return_value=False):
            self.assertIsNone(sender.tmux_signal(Path("/tmp"), row))
        self.assertFalse(any(args[:1] == ("capture-pane",) for args in seen))
        codex = dict(row, cli="codex")
        with patch.object(sender.queue.Tmux, "run", run), \
                patch.object(sender, "claude_native_command", return_value=True):
            self.assertIsNone(sender.tmux_signal(Path("/tmp"), codex))

    def test_cli_reads_the_real_foreground_executable(self):
        root = Path(tempfile.mkdtemp(prefix="terminal-delivery-bin-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        native = root / "share" / "claude" / "versions" / "2.1.337"
        other = root / "other" / "2.1.337"
        native_pid, native_tty = self.spawn(native)
        other_pid, other_tty = self.spawn(other)
        self.addCleanup(self.stop, native_pid)
        self.addCleanup(self.stop, other_pid)
        env = ["PATH=/usr/bin:/bin", f"HOME={root}", f"TMPDIR={root}", f"FLEET_HOME={root}",
               "FLEET_TEST_ISOLATED=1", f"FLEET_TABLE={root / 'fleet-table.json'}"]
        (root / "fleet-table.json").write_text("{}\n")

        def ask(command, tty):
            return subprocess.run(["/usr/bin/env", "-i", *env, "/usr/bin/python3", "-B",
                                   str(SCRIPTS / "deferred_send.py"), "claude-native", command, tty],
                                  capture_output=True, text=True, timeout=15)

        yes = ask("2.1.337", native_tty)
        self.assertEqual(yes.returncode, 0, yes.stderr)
        self.assertNotEqual(ask("9.9.9", native_tty).returncode, 0)
        self.assertNotEqual(ask("2.1.337", other_tty).returncode, 0)
        self.assertNotEqual(ask("node", native_tty).returncode, 0)

    def spawn(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        source = path.parent / "stay.c"
        source.write_text("#include <unistd.h>\nint main(void){for(;;)pause();}\n")
        subprocess.run(["cc", "-o", str(path), str(source)], check=True, capture_output=True, text=True)
        master, slave = pty.openpty()
        tty = os.ttyname(slave)
        os.close(slave)
        pid = os.fork()
        if pid == 0:
            os.close(master)
            os.setsid()
            fd = os.open(tty, os.O_RDWR)
            try:
                fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
            except OSError:
                pass
            os.dup2(fd, 0)
            os.dup2(fd, 1)
            os.dup2(fd, 2)
            if fd > 2:
                os.close(fd)
            os.execv(str(path), [str(path)])
        self.addCleanup(os.close, master)
        time.sleep(0.3)
        return pid, tty

    def stop(self, pid):
        try:
            os.kill(pid, 9)
        except OSError:
            return
        os.waitpid(pid, 0)


class SendTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="terminal-delivery-send-"))
        self.root = self.base / "fleet"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.fake = self.root / "tmux"
        self.fake.write_text(
            "#!/usr/bin/python3\n"
            "import json,sys\n"
            "from pathlib import Path\n"
            "root=Path(__file__).resolve().parent\n"
            "cfg=json.loads((root/'screens.json').read_text())\n"
            "args=sys.argv[1:]\n"
            "if args[:1] in (['-S'],['-L']): args=args[2:]\n"
            "cmd=args[0] if args else ''\n"
            "log=root/'calls.log'\n"
            "log.write_text((log.read_text() if log.exists() else '')+cmd+' '+' '.join(args[1:])+'\\n')\n"
            "if cmd=='has-session': sys.exit(0)\n"
            "if cmd=='display-message':\n"
            "    fmt=args[-1]\n"
            "    print(cfg['command'] if 'pane_current_command' in fmt else cfg['tty'] if 'pane_tty' in fmt else '%1' if 'pane_id' in fmt else '')\n"
            "    sys.exit(0)\n"
            "if cmd=='capture-pane':\n"
            "    sys.stdout.write(cfg['styled'] if '-e' in args else cfg['plain'])\n"
            "    sys.exit(0)\n"
            "if cmd=='load-buffer':\n"
            "    (root/'paste').write_text(sys.stdin.read()); sys.exit(0)\n"
            "if cmd in ('paste-buffer','send-keys','delete-buffer','copy-mode'):\n"
            "    (root/'did').write_text(((root/'did').read_text() if (root/'did').exists() else '')+cmd+'\\n')\n"
            "    sys.exit(0)\n"
            "sys.stderr.write('UNHANDLED '+repr(args)+'\\n'); sys.exit(1)\n"
        )
        self.fake.chmod(0o755)
        (self.root / "fleet-table.json").write_text("{}\n")
        (self.root / "userhome").mkdir()

    def send(self, command, tty, styled, plain):
        (self.root / "screens.json").write_text(
            __import__("json").dumps({"command": command, "tty": tty, "styled": styled, "plain": plain}))
        for name in ("calls.log", "did", "paste"):
            path = self.root / name
            if path.exists():
                path.unlink()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.root / "userhome"),
            "TMPDIR": str(self.base),
            "TMUX_TMPDIR": str(self.root),
            "FLEET_HOME": str(self.root),
            "FLEET_TABLE": str(self.root / "fleet-table.json"),
            "FLEET_TEST_ISOLATED": "1",
            "FLEET_TMUX": str(self.fake),
            "FLEET_TMUX_SOCKET": str(self.root / "sock"),
            "FLEET_SEND_WAIT": "0",
            "DISPATCH_LOG": str(self.root / "dispatch.log"),
            "FLEET_OWNER_CHAT": str(self.root / "owner-chat.jsonl"),
        }
        for key in ("FLEET_HOME", "FLEET_TABLE", "FLEET_TMUX_SOCKET", "FLEET_OWNER_CHAT"):
            self.assertTrue(env[key].startswith(str(self.root)), env[key])
        return subprocess.run(
            ["/usr/bin/env", "-i", *[f"{k}={v}" for k, v in env.items()],
             "/bin/bash", str(SCRIPTS / "send-to-tmux.sh"), "--", "pilot", "keyword hello", "keyword"],
            capture_output=True, text=True, timeout=30)

    def test_send_ignores_dim_suggestion_when_locale_is_c(self):
        # Command is node, so only the box rule can select Claude. The caller sets no LANG.
        dim = self.send("node", "/dev/ttys000", dim_box(), plain_box())
        self.assertEqual(dim.returncode, 0, dim.stdout + dim.stderr)
        self.assertIn("DELIVERED", dim.stdout)
        self.assertIn("send-keys", (self.root / "did").read_text())
        for name in ("calls.log", "did", "paste"):
            path = self.root / name
            if path.exists():
                path.unlink()
        typed = self.send("node", "/dev/ttys000", plain_box("hello there"), plain_box("hello there"))
        self.assertNotEqual(typed.returncode, 0, typed.stdout)
        self.assertIn("DRAFT_PRESENT", typed.stdout)
        self.assertFalse((self.root / "did").exists())

    def test_send_recognizes_native_claude_without_a_box_rule(self):
        root = Path(tempfile.mkdtemp(prefix="terminal-delivery-fg-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        native = root / "share" / "claude" / "versions" / "2.1.337"
        other = root / "other" / "2.1.337"
        helper = NativeClaudeTests()
        native_pid, native_tty = helper.spawn(native)
        other_pid, other_tty = helper.spawn(other)
        self.addCleanup(helper.stop, native_pid)
        self.addCleanup(helper.stop, other_pid)
        # No box rule, so a C locale cannot discover Claude from the screen. The version name has to.
        styled = "❯\xa0\x1b[2m" + SUGGESTION + "\x1b[0m\n"
        plain = "❯\xa0" + SUGGESTION + "\n"
        hit = self.send("2.1.337", native_tty, styled, plain)
        self.assertEqual(hit.returncode, 0, hit.stdout + hit.stderr)
        self.assertIn("QUEUED local", hit.stdout)
        self.assertNotIn("DRAFT_PRESENT", hit.stdout)
        self.assertFalse((self.root / "did").exists())
        miss = self.send("2.1.337", other_tty, styled, plain)
        self.assertIn("DRAFT_PRESENT", miss.stdout, miss.stderr)
        self.assertIn("cli=codex", miss.stdout)


if __name__ == "__main__":
    unittest.main()
