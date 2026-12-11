"""A queue remove is recalled when the member leaves. A real read is still delivered."""
from datetime import datetime, timezone
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

import fleet_recall as recall
from fleet_env import child_env
from sessions.terminal_receipts import file_binding
from sessions.transcript import queue_removed, queue_taken


SECOND = 1_000_000_000
REMOVED = "入队后又被撤回、从没送出的这句"


def _iso(stamp):
    return datetime.fromtimestamp(stamp / SECOND, timezone.utc).isoformat().replace("+00:00", "Z")


def _op(operation, content, at, **extra):
    row = {"type": "queue-operation", "operation": operation, "timestamp": _iso(at)}
    if content:
        row["content"] = content
    row.update(extra)
    return row


def _said(body, at):
    return {"type": "user", "timestamp": _iso(at),
            "message": {"role": "user", "content": [{"type": "text", "text": body}]}}


def _card(prompt, at):
    return {"type": "attachment", "timestamp": _iso(at),
            "attachment": {"type": "queued_command", "prompt": prompt}}


def _system(at):
    return {"type": "system", "timestamp": _iso(at)}


def _tool_gap(at):
    return {"type": "user", "timestamp": _iso(at), "toolUseResult": {}}


class DepartureRecallTests(unittest.TestCase):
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
        self.at = time.time_ns() + 2 * SECOND
        self.roster({
            "pilot": {"backend": "tmux", "session": "pilot", "role": "crew", "name": "甲", "vendor": "claude"},
        })

    def roster(self, rows):
        self.table.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")

    def queue(self, ident, text, at=None, key="pilot"):
        row = dict(id=ident, backend="tmux", target=key, cli="claude", text=text,
                   source="client", recipientKey=key, at=self.at if at is None else at, status="queued")
        recall.save(self.home, row)
        return row

    def write_log(self, name, rows):
        path = self.home / name
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        return path

    def settle(self, log):
        from sessions.terminal_receipts import settle_member
        settle_member(self.home, {"backend": "tmux", "target": "pilot", "cli": "claude", "socket": ""},
                      "pilot", [log], lambda: None)

    def depart(self, log):
        binding = file_binding(log, "pilot")
        table, previous = self.members.read_table(self.table)
        with patch.object(recall, "recall_binding", return_value=binding):
            self.members.remove(SimpleNamespace(key="pilot", stop=False, import_token=None),
                                self.table, table, self.members.member_rows(table), previous)
        return binding

    def test_e1_removed_line_is_recalled_when_the_member_leaves(self):
        log = self.write_log("session.jsonl", [
            _op("enqueue", REMOVED, self.at + SECOND),
            _op("remove", REMOVED, self.at + 2 * SECOND),
        ])
        self.queue("withdrawn", REMOVED)
        self.depart(log)
        row = recall.load(self.home, "withdrawn")
        self.assertEqual(row["status"], "recalled")
        self.assertEqual(row["reason"], "removed-from-queue")
        self.assertNotIn("takenFrom", row)
        self.assertNotIn("pilot", json.loads(self.table.read_text(encoding="utf-8")))

    def test_e3_absent_terminal_recall_is_not_told_it_was_delivered(self):
        log = self.write_log("session.jsonl", [
            _op("enqueue", REMOVED, self.at + SECOND),
            _op("remove", REMOVED, self.at + 2 * SECOND),
        ])
        self.queue("withdrawn", REMOVED)
        binding = file_binding(log, "pilot")

        def absent(row, procedure, waiting):
            return None, (lambda: (recall.ABSENT, "", []))

        with patch.object(recall, "run_terminal", side_effect=absent), \
             patch.object(recall, "recall_binding", return_value=binding), \
             patch.object(recall.isolation_guard, "check_tmux", return_value=False):
            status, detail = recall.recall(self.home, "withdrawn")
        row = recall.load(self.home, "withdrawn")
        self.assertEqual(status, recall.RECALLED)
        self.assertNotEqual(detail, recall.GONE)
        self.assertEqual(row["status"], "recalled")
        self.assertEqual(row["reason"], "removed-from-queue")

    def test_e4_one_remove_recalls_one_of_two_copies_when_the_member_leaves(self):
        text = "同一句排了两条只撤了一条"
        log = self.write_log("session.jsonl", [
            _op("enqueue", text, self.at + SECOND),
            _op("remove", text, self.at + 2 * SECOND),
        ])
        self.queue("copy-1", text)
        self.queue("copy-2", text, at=self.at + 1)
        self.depart(log)
        first = recall.load(self.home, "copy-1")
        second = recall.load(self.home, "copy-2")
        self.assertEqual(
            [(first["status"], first.get("reason")), (second["status"], second.get("reason"))],
            [("recalled", "removed-from-queue"), ("failed", "terminal-and-member-gone")])

    def test_binding_mismatch_recalls_a_remove_from_the_bound_file(self):
        log = self.write_log("session.jsonl", [_op("remove", REMOVED, self.at + SECOND)])
        self.queue("withdrawn", REMOVED)
        saved = file_binding(log, "pilot")
        row = recall.load(self.home, "withdrawn")
        row["sessionBinding"] = saved
        recall.save(self.home, row)
        status, detail = recall.settle_absent(self.home, row, {"member": "someone-else"})
        fresh = recall.load(self.home, "withdrawn")
        self.assertEqual(status, recall.RECALLED)
        self.assertNotEqual(detail, recall.GONE)
        self.assertEqual((fresh["status"], fresh["reason"]), ("recalled", "removed-from-queue"))

    def test_old_session_remove_is_recalled_at_departure(self):
        sid = "oldsession1"
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home / ".claude")
        folder = self.home / ".claude" / "projects" / "proj"
        folder.mkdir(parents=True)
        old = folder / (sid + ".jsonl")
        old.write_text(json.dumps(_op("remove", REMOVED, self.at + SECOND), ensure_ascii=False) + "\n",
                       encoding="utf-8")
        current = self.write_log("current.jsonl", [])
        self.roster({
            "pilot": {
                "backend": "tmux", "session": "pilot", "role": "crew", "name": "甲", "vendor": "claude",
                "session_history": [{"vendor": "claude", "agent_session": sid, "ended_at": datetime.fromtimestamp(self.at // SECOND - 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}],
            },
        })
        self.queue("withdrawn", REMOVED)
        self.depart(current)
        row = recall.load(self.home, "withdrawn")
        self.assertEqual((row["status"], row["reason"]), ("recalled", "removed-from-queue"))

    def test_absorbed_remove_with_the_same_user_line_is_delivered_live(self):
        text = "并进正在跑的回合"
        when = self.at + SECOND
        log = self.write_log("live.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _said(text, when),
        ])
        self.queue("absorbed", text)
        self.assertEqual(queue_removed(log), [])
        self.assertTrue(queue_taken(log))
        changed = recall.deliver_from_log(self.home, log, "pilot")
        row = recall.load(self.home, "absorbed")
        self.assertEqual(changed, ["absorbed"])
        self.assertEqual(row["status"], "delivered")
        self.assertNotEqual(row.get("reason"), "removed-from-queue")

    def test_absorbed_remove_with_the_same_user_line_is_delivered_at_departure(self):
        text = "并进正在跑的回合"
        when = self.at + SECOND
        log = self.write_log("leave.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _said(text, when),
        ])
        self.queue("absorbed", text)
        self.assertEqual(queue_removed(log), [])
        binding = self.depart(log)
        row = recall.load(self.home, "absorbed")
        self.assertEqual(row["status"], "delivered")
        self.assertEqual(row["takenFrom"][:2], [binding["dev"], binding["ino"]])
        self.assertNotEqual(row.get("reason"), "removed-from-queue")

    def test_absorbed_attachment_is_delivered_on_the_live_path(self):
        text = "并进正在跑的回合"
        when = self.at + SECOND
        log = self.write_log("live-card.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _tool_gap(when),
            _card(text, when),
        ])
        self.queue("absorbed", text)
        self.settle(log)
        row = recall.load(self.home, "absorbed")
        binding = file_binding(log, "pilot")
        self.assertEqual(row["status"], "delivered")
        self.assertEqual(row["takenFrom"][:2], [binding["dev"], binding["ino"]])
        self.assertNotEqual(row.get("reason"), "removed-from-queue")

    def test_absorbed_attachment_is_delivered_when_the_member_leaves(self):
        text = "并进正在跑的回合"
        when = self.at + SECOND
        log = self.write_log("leave-card.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _card(text, when),
        ])
        self.queue("absorbed", text)
        binding = self.depart(log)
        row = recall.load(self.home, "absorbed")
        self.assertEqual(row["status"], "delivered")
        self.assertEqual(row["takenFrom"][:2], [binding["dev"], binding["ino"]])
        self.assertNotIn("pilot", json.loads(self.table.read_text(encoding="utf-8")))

    def test_absorbed_reason_without_attachment_is_still_delivered(self):
        text = "没有附件也并进了回合"
        when = self.at + SECOND
        log = self.write_log("reason-only.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
        ])
        self.queue("absorbed", text)
        self.settle(log)
        row = recall.load(self.home, "absorbed")
        self.assertEqual(row["status"], "delivered")
        self.assertNotEqual(row.get("reason"), "removed-from-queue")

    def test_delivered_to_agent_is_delivered(self):
        text = "交给代理的这句"
        when = self.at + SECOND
        log = self.write_log("to-agent.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="delivered_to_agent"),
        ])
        self.queue("handed", text)
        self.settle(log)
        self.assertEqual(recall.load(self.home, "handed")["status"], "delivered")

    def test_one_absorbed_remove_delivers_one_of_two_copies(self):
        text = "同一句排了两条只并进了一条"
        when = self.at + SECOND
        log = self.write_log("one-card.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _card(text, when),
        ])
        self.queue("copy-1", text)
        self.queue("copy-2", text, at=self.at + 1)
        self.depart(log)
        first = recall.load(self.home, "copy-1")
        second = recall.load(self.home, "copy-2")
        self.assertEqual(first["status"], "delivered")
        self.assertIn("takenFrom", first)
        self.assertEqual((second["status"], second.get("reason")), ("failed", "terminal-and-member-gone"))

    def test_dequeue_skips_system_lines_until_the_user_line(self):
        text = "出队后隔着系统行才出现"
        when = self.at + SECOND
        log = self.write_log("systems.jsonl", [
            _op("enqueue", text, when),
            _op("dequeue", "", when),
            _system(when),
            _system(when),
            _said(text, when),
        ])
        self.queue("skipped", text)
        self.assertEqual([body for _, body in queue_taken(log)], [text])
        self.settle(log)
        self.assertEqual(recall.load(self.home, "skipped")["status"], "delivered")

    def _feed_events(self):
        path = self.home / ".send-feed.jsonl"
        if not path.exists():
            return []
        return [json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_departure_delivered_notes_feed_and_updates_stage(self):
        text = "撤成员时并进回合也要写送达事件与阶段"
        when = self.at + SECOND
        log = self.write_log("leave-feed.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _said(text, when),
        ])
        row = self.queue("dep-feed", text)
        row["stage"] = "queued"
        recall.save(self.home, row)
        self.depart(log)
        stored = recall.load(self.home, "dep-feed")
        self.assertEqual(stored["status"], "delivered")
        self.assertEqual(stored["stage"], "delivered")
        delivered_events = [
            ev for ev in self._feed_events()
            if ev.get("id") == "dep-feed" and ev.get("status") == "delivered"
        ]
        self.assertEqual(len(delivered_events), 1)
        self.assertEqual(delivered_events[0].get("to"), "pilot")

    def test_settle_absent_does_not_overwrite_manually_dismissed_row(self):
        from sessions import terminal_receipts
        text = "撤成员扫描期间被负责人手动撤回的一句"
        when = self.at + SECOND
        log = self.write_log("leave-dismissed.jsonl", [
            _op("enqueue", text, when),
            _op("remove", text, when, reason="absorbed_mid_turn"),
            _said(text, when),
        ])
        row = self.queue("dep-dismissed", text)
        row["status"] = "untracked"
        row["stage"] = "queued"
        recall.save(self.home, row)
        binding = file_binding(log, "pilot")
        real_taken_ids = terminal_receipts.taken_ids

        def dismiss_during_scan(*args, **kwargs):
            found = real_taken_ids(*args, **kwargs)
            res = recall.dismiss_untracked(self.home, "dep-dismissed", "pilot")
            self.assertEqual(res["outcome"], "recalled")
            return found

        with patch.object(terminal_receipts, "taken_ids", side_effect=dismiss_during_scan):
            status, detail = recall.settle_absent(self.home, row, binding)
        stored = recall.load(self.home, "dep-dismissed")
        self.assertEqual(status, recall.RECALLED)
        self.assertEqual(detail, text)
        self.assertEqual(stored["status"], "recalled")
        self.assertTrue(stored.get(recall.DISMISSED))
        delivered_events = [
            ev for ev in self._feed_events()
            if ev.get("id") == "dep-dismissed" and ev.get("status") == "delivered"
        ]
        self.assertEqual(delivered_events, [])


if __name__ == "__main__":
    unittest.main()
