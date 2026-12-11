#!/usr/bin/env python3
"""Regression tests for stat-keyed caches in board.py, report.py, and matters.py."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

BOARD_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BOARD_DIR))
sys.path.insert(0, str(BOARD_DIR.parent))
import board  # noqa: E402
import matters  # noqa: E402
import report  # noqa: E402
import send_feed  # noqa: E402


class BoardAndReportCacheTests(unittest.TestCase):
    def test_load_json_returns_isolated_copies_and_invalidates_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fleet-table.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"crew": {"name": "甲", "tags": ["a"]}}, handle, ensure_ascii=False)

            first = board.load_json(path)
            first["crew"]["name"] = "被调用方篡改"
            first["crew"]["tags"].append("mutated")

            with patch("builtins.open", wraps=open) as opened:
                second = board.load_json(path)
                self.assertEqual(opened.call_count, 0)
            self.assertEqual(second, {"crew": {"name": "甲", "tags": ["a"]}})

            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"crew": {"name": "乙", "tags": ["b"]}}, handle, ensure_ascii=False)
            self.assertEqual(board.load_json(path)["crew"]["name"], "乙")

    def test_file_head_caches_unchanged_docs_and_refreshes_on_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = os.path.join(tmp, "receipt.md")
            with open(doc, "w", encoding="utf-8") as handle:
                handle.write("PASS 111\n初版内容\n")

            first = board.file_head(tmp, "receipt.md")
            self.assertIn("PASS 111", first["text"])
            with patch("builtins.open", wraps=open) as opened:
                second = board.file_head(tmp, "receipt.md")
                self.assertEqual(opened.call_count, 0)
            self.assertEqual(first, second)

            time.sleep(0.002)
            with open(doc, "w", encoding="utf-8") as handle:
                handle.write("FAIL 222\n更新内容\n")
            updated = board.file_head(tmp, "receipt.md")
            self.assertIn("FAIL 222", updated["text"])

    def test_load_chat_warm_hit_incremental_append_and_queue_status_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            day_str = date.today().isoformat()
            qdir = os.path.join(tmp, ".send-queue")
            os.mkdir(qdir)
            chat_path = os.path.join(tmp, "owner-chat.jsonl")
            qpath = os.path.join(qdir, "deliv-1.json")
            with open(qpath, "w", encoding="utf-8") as handle:
                json.dump({"id": "deliv-1", "recipientKey": "crew", "local": True, "status": "queued"}, handle)
            with open(chat_path, "w", encoding="utf-8") as handle:
                for idx in range(50):
                    handle.write(json.dumps({
                        "ts": f"{day_str} 21:00:{idx:02d}",
                        "from": "负责人",
                        "to": "甲",
                        "text": f"消息 {idx}",
                    }, ensure_ascii=False) + "\n")
                handle.write(json.dumps({
                    "ts": f"{day_str} 21:05:00",
                    "from": "负责人",
                    "to": "甲",
                    "text": "带投递状态",
                    "deliveryId": "deliv-1",
                    "recipientKey": "crew",
                }, ensure_ascii=False) + "\n")

            cold = board.load_chat(chat_path, limit=200, root=tmp)
            self.assertEqual(len(cold), 51)
            self.assertEqual(cold[-1].get("deliveryStatus"), "queued")

            # Warm poll without file changes opens neither owner-chat.jsonl nor .send-queue/deliv-1.json.
            with patch("builtins.open", wraps=open) as opened:
                warm = board.load_chat(chat_path, limit=200, root=tmp)
                self.assertEqual(opened.call_count, 0)
            self.assertEqual(cold, warm)

            # Updating only .send-queue/deliv-1.json refreshes deliveryStatus without rescanning owner-chat.jsonl.
            time.sleep(0.002)
            with open(qpath, "w", encoding="utf-8") as handle:
                json.dump({"id": "deliv-1", "recipientKey": "crew", "local": True, "status": "delivered"}, handle)
            with patch("builtins.open", wraps=open) as opened:
                settled = board.load_chat(chat_path, limit=200, root=tmp)
                chat_opens = sum(
                    os.path.realpath(call.args[0]) == os.path.realpath(chat_path)
                    for call in opened.call_args_list
                    if call.args and isinstance(call.args[0], (str, os.PathLike))
                )
                self.assertEqual(chat_opens, 0)
            self.assertEqual(settled[-1].get("deliveryStatus"), "delivered")

            # Appending a new line incrementally picks up the new message.
            with open(chat_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "ts": f"{day_str} 21:06:00",
                    "from": "甲",
                    "to": "负责人",
                    "text": "收到并处理完毕",
                }, ensure_ascii=False) + "\n")
            appended = board.load_chat(chat_path, limit=200, root=tmp)
            self.assertEqual(len(appended), 52)
            self.assertEqual(appended[-1]["text"], "收到并处理完毕")

            # Middle-line in-place edit followed by append on the same inode refreshes the edited middle line.
            def raw_line(body):
                return (json.dumps({"from": "负责人", "to": "甲", "text": body, "ts": f"{day_str} 22:10:00"},
                                   ensure_ascii=False) + "\n").encode("utf-8")

            base_blob = raw_line("first-" + "a" * 250) + raw_line("erase-me") + raw_line("last-" + "c" * 250)
            with open(chat_path, "wb") as handle:
                handle.write(base_blob)
            self.assertEqual([r["text"][:8] for r in board.load_chat(chat_path, limit=200)],
                             ["first-aa", "erase-me", "last-ccc"])
            with open(chat_path, "r+b") as handle:
                handle.seek(base_blob.index(b"erase-me"))
                handle.write(b"keep-new")
                handle.seek(0, os.SEEK_END)
                handle.write(raw_line("one-more"))
            mid_edited = board.load_chat(chat_path, limit=200)
            self.assertEqual([r["text"][:8] for r in mid_edited],
                             ["first-aa", "keep-new", "last-ccc", "one-more"])

            # Truncation / full rewrite invalidates cleanly.
            with open(chat_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "ts": f"{day_str} 22:00:00",
                    "from": "负责人",
                    "to": "甲",
                    "text": "重写后的唯一消息",
                }, ensure_ascii=False) + "\n")
            rewritten = board.load_chat(chat_path, limit=200, root=tmp)
            self.assertEqual(len(rewritten), 1)
            self.assertEqual(rewritten[0]["text"], "重写后的唯一消息")

    def test_load_chat_refreshes_changed_feed_without_reopening_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chat_path = root / "owner-chat.jsonl"
            chat_path.write_text("".join(json.dumps(dict(
                deliveryId=ident, recipientKey="crew", text="同一句", **{"from": "负责人"})) + "\n"
                for ident in ("say-one", "say-two")))
            for ident in ("say-one", "say-two"):
                send_feed.note(root, id=ident, status="queued", source="client", to="crew")
            statuses = lambda rows: [row.get("deliveryStatus") for row in rows]

            cold = board.load_chat(chat_path, root=root)
            self.assertEqual(statuses(cold), ["queued", "queued"])
            with patch("builtins.open", wraps=open) as opened, patch("io.open", wraps=io.open) as io_opened:
                self.assertEqual(board.load_chat(chat_path, root=root), cold)
                opened.assert_not_called()
                io_opened.assert_not_called()

            send_feed.note(root, id="say-two", status="delivered", source="client", to="crew")
            with patch("builtins.open", wraps=open) as opened, patch("io.open", wraps=io.open) as io_opened:
                refreshed = board.load_chat(chat_path, root=root)
            self.assertEqual(statuses(refreshed), ["queued", "delivered"])
            reads = [Path(call.args[0]) for call in opened.call_args_list + io_opened.call_args_list]
            self.assertEqual(reads, [root / send_feed.NAME])
            self.assertEqual(statuses(cold), ["queued", "queued"])

    def test_more_than_32_daily_reports_scan_owner_chat_once_per_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = os.path.join(tmp, "reports")
            os.mkdir(reports_dir)
            today = date.today()
            roster = {"lead": {"name": "甲舰长"}, "desk": {"role": "secretary"}}
            for back in range(45):
                day_str = (today - timedelta(days=back)).isoformat()
                with open(os.path.join(reports_dir, day_str + ".json"), "w", encoding="utf-8") as handle:
                    json.dump({
                        "asks": [{"id": f"ask-{back}", "question": f"第 {back} 天是否继续？", "member": "lead", "options": ["是", "否"]}],
                        "done": [{"who": "甲", "what": "完成"}],
                    }, handle, ensure_ascii=False)
            answered_day = (today - timedelta(days=40)).isoformat()
            chat_path = os.path.join(tmp, "owner-chat.jsonl")
            with open(chat_path, "w", encoding="utf-8") as handle:
                for idx in range(2000):
                    handle.write(json.dumps({"from": "负责人", "to": "甲舰长", "text": f"日常沟通 {idx}"}, ensure_ascii=False) + "\n")
                handle.write(json.dumps({
                    "from": "负责人",
                    "to": "值班书记",
                    "text": f"【负责人答 日报 {answered_day}】第 40 天是否继续？ → 是",
                    "ts": answered_day + " 09:00:00",
                }, ensure_ascii=False) + "\n")

            send_feed.note(tmp, id="say-report", status="queued", source="client", to="desk",
                           text=f"【负责人答 日报 {answered_day}】第 40 天是否继续？ → 否")
            report.day_replies.cache_clear()
            with patch("builtins.open", wraps=open) as opened:
                first = matters.snapshot(tmp, roster, time.time())
                second = matters.snapshot(tmp, roster, time.time())
                chat_opens = sum(
                    os.path.realpath(call.args[0]) == os.path.realpath(chat_path)
                    for call in opened.call_args_list
                    if call.args and isinstance(call.args[0], (str, os.PathLike))
                )
                self.assertEqual(chat_opens, 1)
            self.assertEqual(first, second)
            by_id = {q["id"]: q for q in first["questions"]}
            self.assertEqual(len(by_id), 45)
            self.assertEqual(by_id["report/ask-40"]["answer"]["text"], "是")


if __name__ == "__main__":
    unittest.main()
