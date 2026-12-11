import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from sessions.reply_summaries import (
    MAX_CACHE_BYTES,
    ReplySummaries,
    summarize_reply,
    summary_hash,
)


class ReplySummariesTest(unittest.TestCase):
    def test_summarize_reply_zh_and_en(self):
        zh = (
            "我刚刚连续回放了 120 轮流式增量帧，发现抖动并不是消息渲染慢引起的，"
            "而是同一帧内连续触发了两次底端吸附判定。根因在于代码块折行高度变化与状态条显隐竞态，"
            "合并到单次动画帧之后 500 帧零抖动。"
        )
        out_zh = summarize_reply(zh, "zh")
        self.assertTrue(out_zh)
        self.assertLessEqual(len(out_zh), 29)
        self.assertIn("根因", out_zh)

        en = (
            "I just replayed 120 streaming frames and verified that scroll jitter is not caused by slow rendering. "
            "Root cause: scrollHeight recalculates twice per frame before code wrapping settles, snapping the viewport back down."
        )
        out_en = summarize_reply(en, "en")
        self.assertTrue(out_en)
        self.assertLessEqual(len(out_en), 57)

    def test_async_generation_disk_cache_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = (
                "这是一段没有 Markdown 标题的较长排查说明，包含多个句子与技术细节，"
                "根因在于外置浮窗在非激活状态下透明边距触发了滚轮穿透，需要保留可滚动视口的事件命中区域。"
            )
            svc = ReplySummaries(root, demo=False)
            try:
                first = svc.resolve({"lang": "zh", "items": [{"id": "m1", "text": text}]})
                self.assertEqual(first["summaries"], {})
                self.assertEqual(first["pending"], ["m1"])

                deadline = time.monotonic() + 3.0
                got = {}
                while time.monotonic() < deadline:
                    res = svc.resolve({"lang": "zh", "items": [{"id": "m1", "text": text}]})
                    if "m1" in res["summaries"]:
                        got = res
                        break
                    time.sleep(0.05)
                self.assertIn("m1", got.get("summaries", {}))
                self.assertEqual(got.get("pending"), [])
                cache_file = root / ".cache" / "reply-summaries.json"
                self.assertTrue(cache_file.is_file())
                saved = json.loads(cache_file.read_text(encoding="utf-8"))
                self.assertIn(summary_hash(text, "zh"), saved["entries"])
            finally:
                svc.close()

            # Reload from disk cache: immediate hit without re-computation
            calls = []
            svc2 = ReplySummaries(root, demo=False, summarizer=lambda t, l: calls.append((t, l)) or "unexpected")
            try:
                hit = svc2.resolve({"lang": "zh", "items": [{"id": "m1", "text": text}]})
                self.assertIn("m1", hit["summaries"])
                self.assertEqual(hit["pending"], [])
                self.assertEqual(calls, [])
            finally:
                svc2.close()

    def test_lru_eviction_and_demo_no_disk_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo_svc = ReplySummaries(root, demo=True, summarizer=lambda t, l: f"sum:{t[:6]}")
            try:
                demo_svc.resolve({"lang": "zh", "items": [{"id": "d1", "text": "hello world demo"}]})
                time.sleep(0.15)
                hit = demo_svc.resolve({"lang": "zh", "items": [{"id": "d1", "text": "hello world demo"}]})
                self.assertEqual(hit["summaries"].get("d1"), "sum:hello")
                self.assertFalse((root / ".cache" / "reply-summaries.json").exists())
            finally:
                demo_svc.close()

            lru_svc = ReplySummaries(root, demo=False, max_entries=2, summarizer=lambda t, l: f"s:{t}")
            try:
                for idx in range(3):
                    lru_svc.resolve({"lang": "zh", "items": [{"id": f"k{idx}", "text": f"item-{idx}"}]})
                    time.sleep(0.08)
                self.assertLessEqual(len(lru_svc.cache), 2)
                self.assertNotIn(summary_hash("item-0", "zh"), lru_svc.cache)
            finally:
                lru_svc.close()

    def _settle(self, svc, text, item_id):
        body = {"lang": "zh", "items": [{"id": item_id, "text": text}]}
        deadline = time.monotonic() + 3.0
        seen = {}
        while time.monotonic() < deadline:
            seen = svc.resolve(body)
            if item_id in seen.get("summaries", {}):
                return seen
            time.sleep(0.05)
        return seen

    def test_deeply_nested_cache_starts_empty_and_still_summarizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / ".cache"
            cache_dir.mkdir()
            cache_file = cache_dir / "reply-summaries.json"
            depth = 2000
            cache_file.write_text("[" * depth + "]" * depth, encoding="utf-8")
            original = cache_file.read_bytes()
            svc = ReplySummaries(root, summarizer=lambda text, lang: "nested-ok")
            try:
                self.assertEqual(dict(svc.cache), {})
                settled = self._settle(svc, "plain reply text", "m1")
                self.assertEqual(settled.get("summaries", {}).get("m1"), "nested-ok")
            finally:
                svc.close()
            self.assertEqual(cache_file.read_bytes(), original)

    def test_cache_dir_symlink_does_not_write_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "member"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            (root / ".cache").symlink_to(outside, target_is_directory=True)
            before = sorted(entry.name for entry in outside.iterdir())
            svc = ReplySummaries(root, summarizer=lambda text, lang: "dir-ok")
            try:
                self.assertEqual(dict(svc.cache), {})
                settled = self._settle(svc, "plain reply text", "m1")
                self.assertEqual(settled.get("summaries", {}).get("m1"), "dir-ok")
            finally:
                svc.close()
            after = sorted(entry.name for entry in outside.iterdir())
            self.assertEqual(after, before)
            self.assertTrue((root / ".cache").is_symlink())

    def test_cache_file_symlink_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "member"
            outside = base / "outside.json"
            outside.write_text(
                '{"version":1,"entries":{"abc":"ext-value"}}',
                encoding="utf-8",
            )
            outside_bytes = outside.read_bytes()
            cache_dir = root / ".cache"
            cache_dir.mkdir(parents=True)
            cache_file = cache_dir / "reply-summaries.json"
            cache_file.symlink_to(outside)
            svc = ReplySummaries(root, summarizer=lambda text, lang: "file-ok")
            try:
                self.assertNotIn("abc", svc.cache)
                self.assertEqual(dict(svc.cache), {})
                settled = self._settle(svc, "plain reply text", "m1")
                self.assertEqual(settled.get("summaries", {}).get("m1"), "file-ok")
            finally:
                svc.close()
            self.assertTrue(cache_file.is_symlink())
            self.assertEqual(outside.read_bytes(), outside_bytes)
            self.assertNotIn("abc", svc.cache)

    def test_oversize_cache_is_not_loaded_and_file_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / ".cache"
            cache_dir.mkdir()
            cache_file = cache_dir / "reply-summaries.json"
            pad = "x" * (MAX_CACHE_BYTES + 1)
            raw = (
                '{"version":1,"entries":{"abc":"from-file","pad":"' + pad + '"}}'
            ).encode("utf-8")
            self.assertGreater(len(raw), MAX_CACHE_BYTES)
            cache_file.write_bytes(raw)
            original = cache_file.read_bytes()
            svc = ReplySummaries(root, summarizer=lambda text, lang: "size-ok")
            try:
                self.assertFalse("abc" in svc.cache)
                self.assertEqual(len(svc.cache), 0)
                settled = self._settle(svc, "plain reply text", "m1")
                self.assertEqual(settled.get("summaries", {}).get("m1"), "size-ok")
            finally:
                svc.close()
            self.assertEqual(cache_file.read_bytes(), original)

    def test_read_text_recursion_error_propagates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / ".cache"
            cache_dir.mkdir()
            cache_file = cache_dir / "reply-summaries.json"
            cache_file.write_text(
                '{"version":1,"entries":{"abc":"kept"}}',
                encoding="utf-8",
            )
            original = cache_file.read_bytes()
            with patch.object(Path, "read_text", side_effect=RecursionError("injected")):
                with self.assertRaises(RecursionError) as caught:
                    ReplySummaries(root)
            self.assertEqual(str(caught.exception), "injected")
            self.assertEqual(cache_file.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
