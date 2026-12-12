"""Check the read-only command, sharing capture samples with the senders."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(FIXTURES))

from fleet_env import child_env
from lib import composer_state
import agy_composer
import claude_composer
import codex_composer
from steward.handoff_terminal import opencode_box

SAMPLES = json.loads((FIXTURES / "composer-states.json").read_text())


class ComposerCommandTests(unittest.TestCase):
    RELAXED_BUDGET = 5.0

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.sock = self.home / "sock"
        self.screen = self.home / "screen"
        self.tmux = self.home / "tmux"
        self.env = child_env(self.home, FLEET_TMUX=str(self.tmux), FLEET_TMUX_SOCKET=str(self.sock),
                             PYTHONPATH=str(self.home))
        (self.home / "sitecustomize.py").write_text("""import os, sys
sys.dont_write_bytecode = True
_extra = float(os.environ.pop("COMPOSER_TEST_BUDGET_EXTRA", "0") or "0")
if _extra > 0:
    _scripts = os.environ.pop("COMPOSER_TEST_SCRIPTS", "")
    if _scripts and _scripts not in sys.path:
        sys.path.insert(0, _scripts)
    from lib import composer_state as _cs
    _orig_run_reader = _cs.run_reader
    def _run_reader(argv, env, deadline, text=None, *, cwd=None):
        return _orig_run_reader(argv, env, deadline + _extra, text=text, cwd=cwd)
    _cs.run_reader = _run_reader
""")
        self.tmux.write_text("""#!/bin/sh
case "$*" in
  *display-message*' ; capture-pane '*) ;;
  *) exit 9 ;;
esac
cat "$FLEET_HOME/screen"
""")
        self.tmux.chmod(0o700)

    def command(self, args, code, line, *, budget=RELAXED_BUDGET):
        env = dict(self.env)
        timeout = 3
        if budget is not None:
            env["COMPOSER_TEST_BUDGET_EXTRA"] = str(max(0.0, budget - 0.78))
            env["COMPOSER_TEST_SCRIPTS"] = str(SCRIPTS)
            timeout = max(3, budget + 3)
        result = subprocess.run([sys.executable, SCRIPTS / "composer-state.py", *args], env=env,
                                capture_output=True, text=True, timeout=timeout)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stdout, line + "\n")
        return result

    def test_reader_never_writes_or_echoes_a_draft_and_maps_all_codes(self):
        self.screen.write_text("codex\n› private draft\n")
        args = ["--tmux", "pilot"]
        self.command(args, 10, "DRAFT human")
        self.assertFalse((self.home / ".send-drafts").exists())
        drafts = self.home / ".send-drafts"
        drafts.mkdir()
        owner = drafts / hashlib.sha256(b"pilot").hexdigest()
        owner.write_text("private draft")
        self.command(args, 10, "DRAFT own")
        self.assertEqual(list(drafts.iterdir()), [owner])
        self.assertEqual(owner.read_text(), "private draft")
        self.screen.write_text("codex\n› \x1b[2mAsk Codex to do anything\x1b[0m\n")
        self.command(args, 0, "IDLE suggestion")
        self.screen.write_text("codex\n› \n\n  Waiting for startup · esc cancel\n")
        self.command(args, 11, "STARTING startup")
        self.screen.write_text("codex\n• Working (esc to interrupt)\n› \n")
        self.command(args, 12, "BUSY working")
        self.command([*args, "--cli", "gemini"], 75, "UNAVAILABLE no-reader")
        self.command([*args, "--cli", "invalid"], 75, "UNAVAILABLE unknown-cli")
        self.command([*args, "--socket", "/tmp/composer-state-outside"], 75, "UNAVAILABLE no-target")
        result = subprocess.run([sys.executable, SCRIPTS / "composer-state.py", "--iterm", "pilot", "--socket", self.sock],
                                env=self.env, capture_output=True, text=True, timeout=3)
        self.assertEqual((result.returncode, result.stdout), (2, ""))

    def test_slow_reader_is_cut_off_within_the_external_budget(self):
        self.tmux.write_text("#!/bin/sh\nexec sleep 5\n")
        start = time.monotonic()
        self.command(["--tmux", "pilot"], 75, "UNAVAILABLE no-target", budget=None)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_iterm_api_reads_a_styled_frame_without_a_roster(self):
        (self.home / "iterm2.py").write_text("""
from types import SimpleNamespace as NS
import asyncio

def run_until_complete(procedure):
    asyncio.run(procedure(None))

async def async_get_app(connection):
    return NS(get_session_by_id=lambda sid: NS(async_get_screen_contents=screen) if sid == "probe" else None)

async def screen():
    text = "› Ask Codex to do anything"
    line = NS(string=text, string_at=lambda n: text[n], style_at=lambda n: NS(faint=n >= 2))
    return NS(number_of_lines=1, line=lambda _: line)
""")
        self.command(["--iterm", "probe"], 0, "IDLE suggestion")
        self.command(["--iterm", "missing"], 75, "UNAVAILABLE no-target")
        self.assertFalse(Path(self.env["FLEET_TABLE"]).exists())
        (self.home / "iterm2.py").write_text("raise ImportError('unavailable test API')\n")
        self.command(["--iterm", "probe"], 75, "UNAVAILABLE iterm-api")

    def test_opencode_mini_without_a_shortcut_footer_matches_the_sender(self):
        screen = '┃ Ask anything… "Improve this function"\n\nBuild · Example model\n'
        self.screen.write_text("node\n" + screen)
        self.command(["--tmux", "pilot"], 0, "IDLE suggestion")
        sender = subprocess.run(
            ["/bin/bash", "-c", 'source "$1"; read_tail() { cat; }; refresh_composer; '
             'printf "%s %s\\n" "$CLI" "$TARGET_STATE"', "test", SCRIPTS / "lib/composer.sh"],
            input=screen, env=self.env | {"AGY_FRAMED": "0"}, capture_output=True, text=True, check=True,
        )
        self.assertEqual(sender.stdout, "opencode IDLE\n")

    def test_opencode_mini_busy_footer_with_interrupt(self):
        screen = (FIXTURES / "opencode-mini-working.txt").read_text()
        self.assertEqual(opencode_box(screen), ("WORKING", ""))
        self.screen.write_text("opencode\n" + screen)
        self.command(["--tmux", "pilot"], 12, "BUSY working")

    def test_bundled_states_match_the_sender_parsers(self):
        claude_rule = "────────────────────────"
        agy_box = f"{claude_rule}\n> {{}}\n{claude_rule}\n  ? for shortcuts"
        cursor = "〔工位〕下一句（同一会话，带上下文；/quit 退出）>"
        opencode = "┃ {}\n┃\n┃  Build · model\n╹"
        dialog = "Do you trust the contents of this project?\n❯ 1. Yes, I trust this folder\n  2. No\nEnter to select"
        samples = {
            "claude": (claude_composer.inspect, [
                ("\n".join(SAMPLES["idle"]), ("IDLE", "empty")),
                (f"{claude_rule}\n❯ text\n{claude_rule}", ("DRAFT", "human")),
                ("\n".join(SAMPLES["working"]), ("BUSY", "working")),
                ("\n".join(SAMPLES["permission"]), ("BUSY", "dialog")),
                ("\n".join(SAMPLES["menu"]), ("BUSY", "menu")),
                ("\n".join(SAMPLES["rate"]), ("BUSY", "rate-limited")),
                ("Resuming session…", ("STARTING", "resuming")),
            ]),
            "codex": (codex_composer.inspect, [
                ("\n".join(SAMPLES["codex-idle"]), ("IDLE", "suggestion")),
                ("\n".join(SAMPLES["codex-draft"]), ("DRAFT", "human")),
                ("• Working (esc to interrupt)\n› ", ("BUSY", "working")),
                ("\n".join(SAMPLES["codex-working"]), ("STARTING", "mcp")),
                ("Trust this folder?\n› 1. Yes\n  2. No", ("BUSY", "dialog")),
            ]),
            "agy": (agy_composer.inspect, [
                (agy_box.format(""), ("IDLE", "empty")),
                (agy_box.format("text"), ("DRAFT", "human")),
                ("⠋ Working\n" + agy_box.format(""), ("BUSY", "working")),
                ("Starting MCP servers", ("STARTING", "mcp")),
                (dialog, ("BUSY", "dialog")),
            ]),
            "opencode": (lambda rows: opencode_box(composer_state.visible_text(rows)), [
                (opencode.format(""), ("IDLE", "empty")),
                (opencode.format("text"), ("DRAFT", "human")),
                ("esc to interrupt\n" + opencode.format(""), ("BUSY", "working")),
                ("Waiting for startup", ("STARTING", "startup")),
                (dialog, ("BUSY", "dialog")),
            ]),
            "cursor-agent": (self.cursor_sender, [
                (cursor, ("IDLE", "empty")),
                (cursor + " text", ("DRAFT", "human")),
                ("processing", ("BUSY", "frame")),
                ("Resuming session…", ("STARTING", "resuming")),
                (dialog, ("BUSY", "dialog")),
            ]),
        }
        with patch.dict(os.environ, self.env):
            for vendor, (sender, screen_samples) in samples.items():
                for index, (screen, expected) in enumerate(screen_samples):
                    with self.subTest(vendor=vendor, sample=index):
                        rows = claude_composer.tmux_rows(screen)
                        actual = composer_state.map_state(vendor, rows, self.home, "pilot", self.env)
                        self.assertEqual(actual, expected)
                        if expected not in (("BUSY", "dialog"),) and expected[0] != "STARTING":
                            state, body = sender(rows)
                            self.assertEqual(composer_state.sender_inspection(vendor, rows), (state, body))

    @staticmethod
    def cursor_sender(rows):
        output = subprocess.run(["/bin/bash", "-c", 'source "$1"; read_cursor_composer', "test",
                                 SCRIPTS / "lib/composer.sh"], input=composer_state.visible_text(rows),
                                capture_output=True, text=True, check=True).stdout
        state, _, draft = output.partition("\n")
        return state, draft
