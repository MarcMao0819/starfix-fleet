"""Queued receipts are settled when a member leaves, and a codex bookmark does not keep them forever."""
from datetime import datetime, timezone
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
BOARD = SCRIPTS / "fleet-board"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(BOARD))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

import fleet_recall as recall
from fleet_env import child_env
from sessions.terminal_receipts import file_binding


READ = "这句已经进了会话"
UNREAD = "这句屏幕上没有"
UNKEYED = "这句没有收件人键"
OTHER = "别人的排队还在"
SECOND = 1_000_000_000


def _iso(stamp):
    return datetime.fromtimestamp(stamp / SECOND, timezone.utc).isoformat().replace("+00:00", "Z")


class QueueExpiryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "fleet-table.json").write_text("{}\n", encoding="utf-8")
        environment = patch.dict(os.environ, child_env(self.home), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.now = time.time_ns()

    def save(self, ident, **extra):
        row = dict(id=ident, backend="tmux", target="pilot", cli="codex", text="排队里的一句",
                   source="client", at=self.now, status="queued", codexMark={"path": "rollout"})
        row.update(extra)
        if row.get("codexMark") is None:
            row.pop("codexMark")
        recall.save(self.home, row)
        return self.home / ".send-queue" / (ident + ".json")

    def age(self, path):
        old = self.now / SECOND - recall.KEEP_SECONDS - 10
        os.utime(path, (old, old))

    def test_queued_codex_mark_expires_on_the_same_clock_as_any_other_queue(self):
        kept = {
            "young-codex": {},
            "young-plain": {"cli": "claude", "codexMark": None},
            "old-delivered": {"status": "delivered"},
            "old-local": {"local": True, "codexMark": None},
            "old-codex-local": {"local": True},
            "old-taken": {"takenFrom": [1, 2, 3], "codexMark": None},
            "old-settled": {"settledBy": "claim", "codexMark": None},
            "old-unkeyed": {"unkeyedTake": ["aa", None, 0, 4], "codexMark": None},
            "old-not-taken": {"reason": "not-taken", "codexMark": None},
            "old-failed": {"status": "failed", "reason": "not-taken"},
        }
        gone = {
            "old-plain": {"cli": "claude", "codexMark": None},
            "old-codex": {"codexMark": {"path": "rollout"}},
        }
        for ident, extra in {**kept, **gone}.items():
            path = self.save(ident, **extra)
            if ident.startswith("old-"):
                self.age(path)
        recall.record(self.home, "tmux", "pilot", "claude", "新的一句", ident="sweep-now", now=self.now)
        left = {path.stem for path in (self.home / ".send-queue").glob("*.json")}
        self.assertEqual(left, set(kept) | {"sweep-now"})


class CodexUntrackedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        environment = patch.dict(os.environ, child_env(self.home), clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def save(self, ident, text, cli="codex", **extra):
        row = dict(id=ident, backend="tmux", target="pilot", cli=cli, text=text, source="client",
                   at=1, status="queued", codexMark={"path": "rollout", "offset": 0})
        row.update(extra)
        if row.get("codexMark") is None:
            row.pop("codexMark")
        recall.save(self.home, row)
        path = self.home / ".send-queue" / (ident + ".json")
        os.utime(path, (1_700_000_000, 1_700_000_000))
        return path.stat().st_mtime_ns

    def test_codex_mark_follows_the_screen_clock_and_plain_rows_still_do(self):
        clock = self.save("late", "屏幕上已经没有")
        self.save("shown", "还在屏幕上的一句")
        self.save("positioned", "带位置的一句", position=3)
        self.save("plain", "普通的一句", cli="claude", codexMark=None)
        self.assertEqual(recall.mark_untracked(self.home, "pilot", shown=[], cli="codex", screen_at=clock), [])
        self.assertEqual(recall.load(self.home, "late")["status"], "queued")
        self.assertEqual(
            recall.mark_untracked(self.home, "pilot", shown=["还在屏幕上的一句"], cli="codex", screen_at=clock + 1),
            ["late"])
        self.assertEqual(recall.load(self.home, "late")["status"], "untracked")
        self.assertEqual(recall.load(self.home, "shown")["status"], "queued")
        self.assertEqual(recall.load(self.home, "positioned")["status"], "queued")
        self.assertEqual(recall.mark_untracked(self.home, "pilot", shown=[], cli="claude", screen_at=clock + 1), ["plain"])
        self.assertEqual(recall.load(self.home, "plain")["status"], "untracked")


class MemberDepartureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.table = self.home / "fleet-table.json"
        self.socket = str(self.home / "tmux.sock")
        environment = patch.dict(os.environ, child_env(self.home, FLEET_TMUX_SOCKET=self.socket), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        import member_ops
        self.members = member_ops.members
        self.operations = member_ops.Operations
        self.log = self.home / "session.jsonl"
        self.log.write_text("", encoding="utf-8")
        self.at = time.time_ns() + 2 * SECOND
        stamp = _iso(self.at + SECOND)
        self.log.write_text(json.dumps({
            "type": "queue-operation", "operation": "dequeue", "timestamp": stamp,
        }) + "\n" + json.dumps({
            "type": "user", "timestamp": stamp,
            "message": {"role": "user", "content": [{"type": "text", "text": READ}]},
        }) + "\n", encoding="utf-8")
        self.binding = file_binding(self.log, "pilot")
        self.roster({
            "pilot": {"backend": "tmux", "session": "pilot", "role": "crew", "name": "甲", "vendor": "claude"},
            "neighbor": {"backend": "tmux", "session": "neighbor", "role": "crew", "name": "乙", "vendor": "claude"},
        })

    def roster(self, rows):
        self.table.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")

    def queue(self, ident, text, key="pilot", target=None, **extra):
        row = dict(id=ident, backend="tmux", target=target or key, cli="claude", text=text,
                   source="client", recipientKey=key, at=self.at, status="queued")
        row.update(extra)
        if "recipientKey" in extra and extra["recipientKey"] is None:
            row.pop("recipientKey")
        recall.save(self.home, row)

    def plant(self):
        self.queue("read-1", READ)
        self.queue("miss-1", UNREAD)
        self.queue("bare-1", UNKEYED, recipientKey=None)
        self.queue("keep-1", OTHER, key="neighbor", target="neighbor")
        self.queue("done-1", "早就送到了", status="delivered")

    def assert_settled(self):
        read = recall.load(self.home, "read-1")
        missed = recall.load(self.home, "miss-1")
        bare = recall.load(self.home, "bare-1")
        self.assertEqual(read["status"], "delivered")
        self.assertEqual(read["takenFrom"][:2], [self.binding["dev"], self.binding["ino"]])
        self.assertEqual((missed["status"], missed["reason"]), ("failed", "terminal-and-member-gone"))
        self.assertEqual((bare["status"], bare["reason"]), ("failed", "terminal-and-member-gone"))
        self.assertEqual(recall.load(self.home, "keep-1")["status"], "queued")
        self.assertEqual(recall.load(self.home, "done-1")["status"], "delivered")
        self.assertNotIn("reason", recall.load(self.home, "done-1"))
        table = json.loads(self.table.read_text(encoding="utf-8"))
        self.assertNotIn("pilot", table)
        self.assertIn("neighbor", table)

    def test_remove_settles_a_read_queue_and_fails_what_was_not_read(self):
        self.plant()
        table, previous = self.members.read_table(self.table)
        with patch.object(recall, "recall_binding", return_value=self.binding):
            self.members.remove(SimpleNamespace(key="pilot", stop=False, import_token=None),
                                self.table, table, self.members.member_rows(table), previous)
        self.assert_settled()

    def test_close_reads_the_session_file_after_the_terminal_is_gone(self):
        self.plant()
        ops = self.operations(self.table)
        view = ops.preview("pilot")
        self.assertTrue(view["allowed"], view)
        body = dict(member="pilot", preview_id=view["preview_id"], confirmation=view["confirmation"])
        with patch.object(recall, "recall_binding", side_effect=subprocess.CalledProcessError(1, "tmux")), \
             patch("sessions.terminal_receipts.binding", return_value=self.binding):
            ops.close(body, lambda step: None)
        self.assert_settled()

    def test_a_failed_settlement_still_removes_the_member_and_logs_one_line(self):
        self.plant()
        table, previous = self.members.read_table(self.table)
        err = io.StringIO()
        with patch.object(recall, "settle_absent", side_effect=RuntimeError("boom")), \
             patch.object(self.members.sys, "stderr", err):
            self.members.remove(SimpleNamespace(key="pilot", stop=False, import_token=None),
                                self.table, table, self.members.member_rows(table), previous)
        self.assertEqual(err.getvalue().splitlines(), ["WARNING 撤成员 pilot 时排队没能结算"])
        self.assertEqual(recall.load(self.home, "read-1")["status"], "queued")
        self.assertNotIn("pilot", json.loads(self.table.read_text(encoding="utf-8")))

    def test_recall_absence_still_records_not_taken(self):
        self.queue("gone-1", UNREAD)
        row = recall.load(self.home, "gone-1")
        status, detail = recall.settle_absent(self.home, row, {"member": "pilot"})
        saved = recall.load(self.home, "gone-1")
        self.assertEqual((status, detail, saved["status"], saved["reason"]),
                         (recall.FAILED, recall.NOT_TAKEN, "failed", "not-taken"))


if __name__ == "__main__":
    unittest.main()
