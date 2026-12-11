"""Take evidence can change the queue and feed only once."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

import fleet_recall as recall
from fleet_env import child_env


SECOND = 10**9
TARGET = "pilot"
TEXT = "同一句"


class DeliveryIdempotenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "fleet-table.json").write_text(json.dumps({
            TARGET: {"backend": "tmux", "session": TARGET, "vendor": "claude"},
        }), encoding="utf-8")
        environment = patch.dict(os.environ, child_env(self.home), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(recall._seen_taken.clear)
        self.log = self.home / "session.jsonl"
        self.now = int(time.time()) * SECOND

    def record(self, ident, text=TEXT, at=None):
        recall.record(self.home, "tmux", TARGET, "claude", text, source="client", ident=ident,
                      now=self.now if at is None else at, status="queued")

    def append_take(self, stamp, text):
        timestamp = datetime.fromtimestamp(stamp / SECOND, timezone.utc).isoformat()
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "queue-operation", "operation": "dequeue",
                                     "timestamp": timestamp}) + "\n")
            stream.write(json.dumps({"type": "user", "timestamp": timestamp,
                                     "message": {"role": "user", "content": [{"type": "text", "text": text}]}}) + "\n")

    def deliver(self, events):
        return recall.deliver_taken(self.home, events)

    def deliver_path(self):
        return recall.deliver_paths(self.home, TARGET, "claude", [self.log])

    def snapshot(self):
        rows = sorted((self.home / ".send-queue").glob("*.json"))
        rows.append(self.home / ".send-feed.jsonl")
        return {path.name: path.read_bytes() for path in rows}

    def assert_replay(self, deliver, *, restart=False):
        saved = self.snapshot()
        if restart:
            recall._seen_taken.clear()
        self.assertEqual(deliver(), [], "replay changed one or more delivery receipts")
        self.assertEqual(self.snapshot(), saved, "replay changed queue or feed bytes")

    def test_paper_plane_replay_keeps_the_second_copy_queued(self):
        self.record("old", at=self.now - SECOND)
        self.record("new")
        event = [(self.now + SECOND, TEXT)]
        self.assertEqual(self.deliver(event), ["old"])
        self.assert_replay(lambda: self.deliver(event))
        self.assertEqual(recall.load(self.home, "new")["status"], "queued")

    def test_log_replay_after_restart_keeps_the_second_copy_queued(self):
        self.record("old", at=self.now - SECOND)
        self.record("new")
        self.append_take(self.now + SECOND, TEXT)
        self.assertEqual(self.deliver_path(), ["old"])
        self.assert_replay(self.deliver_path)
        self.assert_replay(self.deliver_path, restart=True)
        self.assertEqual(recall.load(self.home, "new")["status"], "queued")

    def test_native_origin_still_claims_the_original_key(self):
        self.record("old", at=self.now - SECOND)
        self.record("new")
        origin = {"key": "claude:fixture:offset", "dev": 1, "ino": 2, "offset": 3}
        event = [(self.now + SECOND, TEXT, origin)]
        self.assertEqual(self.deliver(event), ["old"])
        old = recall.load(self.home, "old")
        self.assertEqual(old["settledBy"], origin["key"])
        self.assertNotIn("unkeyedTake", old)
        self.assert_replay(lambda: self.deliver(event), restart=True)
        self.assertEqual(recall.load(self.home, "new")["status"], "queued")

    def test_same_time_distinct_log_occurrences_and_paper_plane_replay(self):
        for index in range(3):
            self.record(f"copy-{index}", at=self.now + index)
        taken_at = self.now + SECOND
        self.append_take(taken_at, TEXT)
        self.assertEqual(self.deliver_path(), ["copy-0"])
        self.assert_replay(lambda: self.deliver([(taken_at, TEXT)]))
        self.append_take(taken_at, TEXT)
        self.assertEqual(self.deliver_path(), ["copy-1"])
        self.assert_replay(self.deliver_path, restart=True)
        self.assertEqual(recall.load(self.home, "copy-2")["status"], "queued")

    def test_paper_plane_claim_also_blocks_the_matching_log_replay(self):
        self.record("old", at=self.now - SECOND)
        self.record("new")
        taken_at = self.now + SECOND
        self.assertEqual(self.deliver([(taken_at, TEXT)]), ["old"])
        self.append_take(taken_at, TEXT)
        self.assert_replay(self.deliver_path, restart=True)

    def test_new_receipt_keeps_an_old_record_that_still_claims_a_take(self):
        self.record("old", at=self.now - SECOND)
        self.record("new")
        event = [(self.now + SECOND, TEXT)]
        self.assertEqual(self.deliver(event), ["old"])
        prior = self.home / ".send-queue" / "old.json"
        expired = self.now // SECOND - recall.KEEP_SECONDS - 1
        os.utime(prior, (expired, expired))
        self.record("another", "另一句话")
        self.assert_replay(lambda: self.deliver(event), restart=True)
        self.assertEqual(recall.load(self.home, "new")["status"], "queued")

    def test_combined_take_claims_each_distinct_line_once(self):
        for index, text in enumerate(("第一行已收下", "第二行已收下", "第一行已收下")):
            self.record(f"row-{index}", text, at=self.now + index)
        taken = [(self.now + SECOND, "第一行已收下\n第二行已收下")]
        self.assertEqual(self.deliver(taken), ["row-0", "row-1"])
        self.assert_replay(lambda: self.deliver(taken), restart=True)
        self.assertEqual(recall.load(self.home, "row-2")["status"], "queued")

    def test_same_evidence_is_byte_idempotent_in_seeded_interleaving(self):
        rng = random.Random(1205)
        texts = (TEXT, "另一句话", "这句有\n两行", "最后一种消息")
        # Force two equal receipts at the start and vary both the sequence and
        # the number of competing receipts with every subsequent operation.
        self.record("seed-0", at=self.now - SECOND)
        self.record("seed-1")
        first = [(self.now + SECOND, TEXT)]
        self.assertEqual(self.deliver(first), ["seed-0"])
        self.assert_replay(lambda: self.deliver(first), restart=True)
        for step in range(1, 81):
            with self.subTest(step=step):
                stamp = self.now + (2 * step + 1) * SECOND
                action = rng.choice(("record", "record", "direct", "path", "restart"))
                text = rng.choice(texts)
                if action == "record":
                    self.record(f"random-{step}", text, stamp)
                elif action == "direct":
                    event = [(stamp, text)]
                    if rng.choice((True, False)):
                        event.append((stamp, rng.choice(texts), {"key": f"native:{step}"}))
                    self.deliver(event)
                    self.assert_replay(lambda: self.deliver(event), restart=rng.choice((True, False)))
                elif action == "path":
                    self.append_take(stamp, text)
                    self.deliver_path()
                    self.assert_replay(self.deliver_path, restart=rng.choice((True, False)))
                else:
                    recall._seen_taken.clear()


if __name__ == "__main__":
    unittest.main()
