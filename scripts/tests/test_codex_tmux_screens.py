"""Replay capture-pane -e bytes from two disposable Codex terminals."""
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "tests/fixtures"))
from codex_screens import account_screen, codex_screen
import codex_composer as composer
from steward import codex_status, handoff_terminal

MESSAGE = "Fixture queued follow-up"


class CodexScreenTests(unittest.TestCase):
    def test_editable_text_and_submit_key(self):
        samples = {
            "idle": ("IDLE", "", "Enter"),
            "cleared": ("IDLE", "", "Enter"),
            "draft": ("DRAFT_PRESENT", "Fixture idle draft", "Enter"),
            "working": ("WORKING", "", "unknown"),
            "working-draft": ("DRAFT_PRESENT", MESSAGE, "Tab"),
            "queued": ("WORKING", "", "unknown"),
        }
        for version in ("0.171.0", "0.175.0"):
            for name, (state, draft, key) in samples.items():
                with self.subTest(version=version, name=name):
                    screen = codex_screen(version, name)
                    self.assertEqual(composer.inspect(composer.tmux_rows(screen)), (state, draft))
                    self.assertEqual(composer.submit_key(screen), key)
                    self.assertEqual(composer.queue_count(screen, MESSAGE), int(name == "queued"))
                    self.assertEqual(composer.queue_count(screen, "unrelated input"), 0)

    def test_bright_placeholder_and_footer_words_typed_in_the_box_are_drafts(self):
        for version in ("0.171.0", "0.175.0"):
            screen = codex_screen(version, "working-draft")
            typed = screen.replace(MESSAGE, "Ask Codex to do anything")
            self.assertEqual(composer.inspect(composer.tmux_rows(typed)),
                             ("DRAFT_PRESENT", "Ask Codex to do anything"))
        screen = codex_screen("0.175.0", "draft")
        typed = screen.replace("Fixture idle draft", "first line\n  tab to queue message")
        self.assertEqual(composer.inspect(composer.tmux_rows(typed)),
                         ("DRAFT_PRESENT", "first line\ntab to queue message"))
        self.assertEqual(composer.submit_key(typed), "Enter")

    def test_warning_beside_or_below_the_busy_hint(self):
        frame = codex_screen("0.175.0", "working-draft")
        for separator in ("     ", "\n  "):
            with self.subTest(separator=separator):
                screen = frame.replace("to queue message", "to queue message" + separator + "⚠ 2 warnings · f2 to view")
                self.assertEqual(composer.submit_key(screen), "Tab")
                self.assertEqual(composer.inspect(composer.tmux_rows(screen)), ("DRAFT_PRESENT", MESSAGE))

    def test_status_requires_the_live_native_display(self):
        before = codex_screen("0.171.0", "old-status")
        after = codex_screen("0.171.0", "status")
        old = handoff_terminal.status_session("codex", before)
        self.assertTrue(old)
        self.assertTrue(handoff_terminal.new_boundary("Codex", "/status", old, before, after))
        for name in ("overview", "configuration"):
            page = codex_screen("0.175.0", "status-" + name)
            self.assertEqual(codex_status.panel(page), (name, ""))
            self.assertIsNone(handoff_terminal.status_session("codex", before + page))
        page = codex_screen("0.175.0", "status")
        tab, new = codex_status.panel(page)
        self.assertEqual(tab, "session")
        self.assertRegex(new, "^" + codex_status.SESSION_ID + "$")
        self.assertNotEqual(new, codex_status.panel(codex_screen("0.175.0", "old-status"))[1])
        self.assertEqual(codex_status.panel(page + codex_screen("0.175.0", "idle")), ("", ""))
        duplicate = page.replace("Collaboration mode:", "Session:")
        self.assertEqual(codex_status.panel(duplicate), ("", ""))

    def test_signed_in_status_on_a_detached_pane(self):
        frame = account_screen("0.171.0", "inline")
        sid = codex_status.clipped_inline_session(frame)
        self.assertRegex(sid, "^" + codex_status.SESSION_ID + "$")
        self.assertEqual(codex_status.clipped_inline_session(account_screen("0.171.0", "named-inline")), sid)
        self.assertFalse(codex_status.clipped_inline_session(frame.replace("Account:", "Note:")))
        self.assertFalse(codex_status.clipped_inline_session(frame.replace("Account:", "Session:")))
        self.assertFalse(codex_status.clipped_inline_session(handoff_terminal.plain(frame)))
        self.assertFalse(codex_status.clipped_inline_session(frame + account_screen("0.171.0", "startup")))
        for name in ("overview", "session"):
            self.assertEqual(codex_status.panel(account_screen("0.175.0", name)),
                             (name, sid if name == "session" else ""))
        self.assertEqual(codex_status.panel(account_screen("0.175.0", "closed")), ("", ""))
