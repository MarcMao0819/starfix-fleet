import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from sessions import agents
from sessions.transcript import estimate_context_from_messages, session_settings
from steward import universal_steward as us


class ContextWindowTests(unittest.TestCase):
    def test_fable_needs_the_confirmed_context_variant(self):
        self.assertEqual(agents.known_model_window("claude-fable-5-2[1m]"), 1_000_000)
        self.assertIsNone(agents.known_model_window("claude-fable-5-2"))
        self.assertIsNone(agents.known_model_window("claude-unlisted"))

    def test_deepseek_window_requires_a_known_model(self):
        self.assertEqual(agents.known_model_window("opencode-go/deepseek-v4.1-flash"), 1_000_000)
        self.assertEqual(agents.known_model_window("deepseek-v3"), 128_000)
        self.assertIsNone(agents.known_model_window("deepseek-unknown"))

    def test_gpt_6_family_reads_one_million_tokens(self):
        for model in ("gpt-6", "gpt-6.2-example", "gpt-6.2-sample", " GPT-6.2-EXAMPLE "):
            with self.subTest(model=model):
                self.assertEqual(agents.model_context_window("codex", model), 1_000_000)

    def test_other_models_and_vendors_keep_their_windows(self):
        cases = {
            ("claude", "claude-sonnet-4-6"): 200_000,
            ("claude", "claude-opus-4-6[1m]"): 1_000_000,
            ("claude", "claude-opus-4-6-1m"): 1_000_000,
            ("agy", "gemini-3.1-pro"): 1_000_000,
            ("codex", "gpt-5.4"): 200_000,
            ("codex", "gpt-4.1"): 200_000,
            ("codex", "o3"): 200_000,
            ("codex", "o4-mini"): 200_000,
            ("kimi", "kimi-k2"): 256_000,
            ("dsh", "deepseek-v3"): 128_000,
            ("codex", None): 200_000,
            ("agy", None): 1_000_000,
            ("kimi", None): 256_000,
            ("unknown-vendor", "gpt-6"): 1_000_000,
            ("unknown-vendor", "something-else"): 200_000,
        }
        for (vendor, model), expected in cases.items():
            with self.subTest(vendor=vendor, model=model):
                self.assertEqual(agents.model_context_window(vendor, model), expected)

    def test_steward_fallback_estimate_uses_the_recorded_model_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            sid = str(uuid.UUID(int=0))
            rollout = Path(tmp) / f"rollout-1999-01-01T08-00-00-{sid}.jsonl"
            rows = [
                {"type": "session_meta", "payload": {"id": sid, "source": "cli"}},
                {"type": "turn_context", "payload": {"model": "gpt-6.2-example", "effort": "high"}},
                {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                      "content": [{"type": "input_text", "text": "请继续交接后的工作"}]}},
            ]
            rollout.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            self.assertEqual(session_settings("codex", rollout)["model"], "gpt-6.2-example")
            usage = us.read_usage("codex", rollout)
            self.assertTrue(usage["estimated"])
            self.assertEqual(usage["window"], 1_000_000)
            self.assertGreater(usage["used"], 0)
            estimate = estimate_context_from_messages([{"role": "user", "type": "text", "text": "hello"}],
                                                      vendor="codex", model="gpt-6")
            self.assertEqual(estimate["window"], 1_000_000)


if __name__ == "__main__":
    unittest.main()
