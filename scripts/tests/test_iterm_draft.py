import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import iterm_draft  # noqa: E402


def row(text, faint_from=None):
    return [(ch, faint_from is not None and i >= faint_from) for i, ch in enumerate(text)]


class TypedTests(unittest.TestCase):
    def test_faint_suggestion_is_not_a_draft(self):
        rows = [row("earlier output"), row("─" * 20), row("❯\xa0keep watching the group", faint_from=2), row("─" * 20),
                row("  ? for shortcuts")]
        self.assertEqual(iterm_draft.typed(rows), "")

    def test_typed_text_is_a_draft_and_wraps(self):
        rows = [row("─" * 20), row("❯ first part of a long"), row("  second line"), row("─" * 20)]
        self.assertEqual(iterm_draft.typed(rows), "first part of a long\n  second line".strip())

    def test_typed_then_suggestion_tail_keeps_only_typed(self):
        rows = [row("❯ ship it now", faint_from=7)]
        self.assertEqual(iterm_draft.typed(rows), "ship")

    def test_codex_placeholder_and_no_prompt(self):
        self.assertEqual(iterm_draft.typed([row("› Ask Codex to do anything", faint_from=2)]), "")
        self.assertIsNone(iterm_draft.typed([row("plain shell $ ")]))

    def test_last_prompt_wins(self):
        rows = [row("❯ old message already sent"), row("reply"), row("❯ ")]
        self.assertEqual(iterm_draft.typed(rows), "")


if __name__ == "__main__":
    unittest.main()
