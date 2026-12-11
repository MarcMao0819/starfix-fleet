"""手动把一条 untracked 投递标成已撤回：状态机、并发、各处投影与结算。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))

import board
import fleet_recall

TEXT = "第一行提醒\n第二行也要原样留着\n"
CHAT = {"ts": "1999-01-01 10:00", "from": "负责人", "to": "crew-a", "text": TEXT}


class DismissCase(unittest.TestCase):
    """一份名单、一套投递记录，都在这个用例自己的临时目录里。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.roster = {
            "crew-a": {"backend": "tmux", "session": "pane-a", "vendor": "claude"},
            "crew-b": {"backend": "tmux", "session": "pane-b", "vendor": "claude"},
        }
        self.write_roster(self.roster)
        self.saved = {name: os.environ.get(name)
                      for name in ("FLEET_HOME", "FLEET_TABLE", "TMUX", "TMUX_PANE")}
        for name in self.saved:
            os.environ.pop(name, None)
        os.environ["FLEET_HOME"] = str(self.home)
        os.environ["FLEET_TABLE"] = str(self.home / "fleet-table.json")
        self.addCleanup(self.restore_env)

    def restore_env(self):
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def write_roster(self, roster):
        (self.home / "fleet-table.json").write_text(
            json.dumps(roster, ensure_ascii=False), encoding="utf-8")

    def queue_row(self, ident, text=TEXT, status="untracked", target="pane-a",
                  key="crew-a", at=1, **extra):
        row = dict(id=ident, text=text, status=status, backend="tmux", target=target,
                   socket="", cli="claude", at=at, local=False)
        if key:
            row["recipientKey"] = key
        row.update(extra)
        fleet_recall.save(self.home, row)
        return row

    def events(self):
        path = self.home / ".send-feed.jsonl"
        if not path.exists():
            return []
        return [json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def owner_chat(self, ident, key="crew-a"):
        path = self.home / "owner-chat.jsonl"
        entry = dict(CHAT, deliveryId=ident, recipientKey=key)
        path.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
        return path


class WithdrawState(DismissCase):
    def test_untracked_becomes_recalled_and_keeps_its_text(self):
        row = self.queue_row("d-1")
        result = fleet_recall.dismiss_untracked(self.home, "d-1", "crew-a")
        self.assertEqual(result["outcome"], "recalled")
        self.assertEqual(result["text"], TEXT)
        stored = fleet_recall.load(self.home, "d-1")
        self.assertEqual(stored["status"], "recalled")
        self.assertEqual(stored["text"], TEXT)
        self.assertEqual(stored["at"], row["at"])
        self.assertEqual(stored["target"], "pane-a")
        self.assertEqual(stored["recipientKey"], "crew-a")
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.events()[0]["status"], "recalled")
        self.assertEqual(self.events()[0]["id"], "d-1")
        self.assertEqual(self.events()[0]["to"], "crew-a")

    def test_the_checked_member_key_is_kept_on_a_row_that_has_none(self):
        self.queue_row("d-13", key=None)
        result = fleet_recall.dismiss_untracked(self.home, "d-13", "crew-a")
        self.assertEqual(result["outcome"], "recalled")
        stored = fleet_recall.load(self.home, "d-13")
        self.assertEqual(stored["status"], "recalled")
        self.assertEqual(stored["recipientKey"], "crew-a")
        self.assertTrue(stored.get("dismissed"))

    def test_a_row_that_cannot_be_pinned_down_is_not_settled(self):
        # 两位成员共用一个终端：认不出归属，就不许结算，也不许写成员键。
        self.write_roster({
            "crew-a": {"backend": "tmux", "session": "pane-shared", "vendor": "claude"},
            "crew-b": {"backend": "tmux", "session": "pane-shared", "vendor": "claude"},
        })
        self.queue_row("d-14", key=None, target="pane-shared")
        result = fleet_recall.dismiss_untracked(self.home, "d-14", "crew-a")
        self.assertEqual(result["outcome"], "not_found")
        stored = fleet_recall.load(self.home, "d-14")
        self.assertEqual(stored["status"], "untracked")
        self.assertNotIn("recipientKey", stored)
        self.assertNotIn("dismissed", stored)
        self.assertEqual(self.events(), [])

    def test_the_stored_member_key_is_never_overwritten(self):
        self.queue_row("d-15", key="crew-b")
        result = fleet_recall.dismiss_untracked(self.home, "d-15", "crew-b")
        self.assertEqual(result["outcome"], "recalled")
        self.assertEqual(fleet_recall.load(self.home, "d-15")["recipientKey"], "crew-b")

    def test_every_other_state_is_refused(self):
        for status in ("queued", "recalled", "delivered", "failed", "deferred", "submitting"):
            with self.subTest(status=status):
                ident = "s-" + status
                self.queue_row(ident, status=status)
                result = fleet_recall.dismiss_untracked(self.home, ident, "crew-a")
                self.assertEqual(result["outcome"], "not_untracked")
                self.assertEqual(result["status"], status)
                self.assertNotIn("text", result)
                self.assertEqual(fleet_recall.load(self.home, ident)["status"], status)
        self.assertEqual(self.events(), [])

    def test_an_unknown_delivery_is_not_found(self):
        result = fleet_recall.dismiss_untracked(self.home, "missing", "crew-a")
        self.assertEqual(result["outcome"], "not_found")
        self.assertNotIn("text", result)
        self.assertEqual(self.events(), [])

    def test_another_members_delivery_is_not_found(self):
        self.queue_row("d-2", key="crew-a")
        result = fleet_recall.dismiss_untracked(self.home, "d-2", "crew-b")
        self.assertEqual(result["outcome"], "not_found")
        self.assertNotIn("text", result)
        self.assertEqual(fleet_recall.load(self.home, "d-2")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_a_row_without_a_stored_key_is_accepted_on_unique_evidence(self):
        self.queue_row("d-3", key=None)
        result = fleet_recall.dismiss_untracked(self.home, "d-3", "crew-a")
        self.assertEqual(result["outcome"], "recalled")

    def test_ambiguous_ownership_is_not_found(self):
        self.write_roster({"crew-a": {"backend": "tmux", "session": "pane-a"},
                           "crew-b": {"backend": "tmux", "session": "pane-a"}})
        self.queue_row("d-4", key=None)
        result = fleet_recall.dismiss_untracked(self.home, "d-4", "crew-a")
        self.assertEqual(result["outcome"], "not_found")
        self.assertEqual(fleet_recall.load(self.home, "d-4")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_double_click_settles_once(self):
        self.queue_row("d-5")
        first = fleet_recall.dismiss_untracked(self.home, "d-5", "crew-a")
        second = fleet_recall.dismiss_untracked(self.home, "d-5", "crew-a")
        self.assertEqual(first["outcome"], "recalled")
        self.assertEqual(second["outcome"], "not_untracked")
        self.assertEqual(second["status"], "recalled")
        self.assertEqual(len(self.events()), 1)

    def test_concurrent_calls_settle_once(self):
        self.queue_row("d-6")
        results = []

        def work():
            results.append(fleet_recall.dismiss_untracked(self.home, "d-6", "crew-a"))

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        outcomes = sorted(item["outcome"] for item in results)
        self.assertEqual(outcomes, ["not_untracked", "not_untracked", "not_untracked", "recalled"])
        self.assertEqual(len(self.events()), 1)

    def test_the_same_text_for_two_members_stays_apart(self):
        self.queue_row("d-7", target="pane-a", key="crew-a")
        self.queue_row("d-8", target="pane-b", key="crew-b")
        result = fleet_recall.dismiss_untracked(self.home, "d-7", "crew-a")
        self.assertEqual(result["outcome"], "recalled")
        other = fleet_recall.load(self.home, "d-8")
        self.assertEqual(other["status"], "untracked")
        self.assertEqual(other["text"], TEXT)
        self.assertEqual(len(self.events()), 1)

    def test_a_busy_lock_is_reported_and_nothing_is_written(self):
        self.queue_row("d-10")
        with patch.object(fleet_recall, "sender_lock", side_effect=TimeoutError):
            result = fleet_recall.dismiss_untracked(self.home, "d-10", "crew-a")
        self.assertEqual(result["outcome"], "busy")
        self.assertEqual(fleet_recall.load(self.home, "d-10")["status"], "untracked")
        self.assertEqual(self.events(), [])

    def test_the_other_terminal_is_never_touched(self):
        self.queue_row("d-9")
        with patch.object(fleet_recall.subprocess, "run",
                          side_effect=AssertionError("touched the member's terminal")):
            result = fleet_recall.dismiss_untracked(self.home, "d-9", "crew-a")
        self.assertEqual(result["outcome"], "recalled")


class WithdrawSettlement(DismissCase):
    def test_a_later_take_does_not_land_a_withdrawn_row(self):
        self.queue_row("d-1")
        self.queue_row("d-2", text="另一句普通撤回", status="recalled")
        fleet_recall.dismiss_untracked(self.home, "d-1", "crew-a")
        changed = fleet_recall.deliver_taken(
            self.home, [(time.time(), TEXT), (time.time(), "另一句普通撤回")], target="pane-a")
        self.assertNotIn("d-1", changed)
        self.assertEqual(fleet_recall.load(self.home, "d-1")["status"], "recalled")
        self.assertIn("d-2", changed)
        self.assertEqual(fleet_recall.load(self.home, "d-2")["status"], "delivered")

    def test_a_withdrawn_row_is_never_written_as_delivered(self):
        row = self.queue_row("d-3")
        fleet_recall.dismiss_untracked(self.home, "d-3", "crew-a")
        stored = fleet_recall.load(self.home, "d-3")
        written = fleet_recall._note_status(self.home, stored, "delivered", [None])
        self.assertFalse(written)
        self.assertEqual(fleet_recall.load(self.home, "d-3")["status"], "recalled")

    def test_an_old_session_reread_does_not_land_a_withdrawn_row(self):
        from sessions.terminal_receipts import settle_member
        log = self.home / "session.jsonl"
        log.write_text("", encoding="utf-8")       # 这个会话比两条投递都早
        time.sleep(0.01)
        queued_at = time.time_ns()
        self.queue_row("d-4", at=queued_at)
        self.queue_row("d-5", text="另一句普通撤回", status="recalled", at=queued_at)
        taken_at = time.time_ns()
        def read(text):
            return [
                {"type": "queue-operation", "operation": "dequeue", "timestamp": taken_at},
                {"type": "user", "timestamp": taken_at,
                 "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
            ]
        log.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in [
            *read(TEXT), *read("另一句普通撤回"),
        ]), encoding="utf-8")
        fleet_recall.dismiss_untracked(self.home, "d-4", "crew-a")
        terminal = {"backend": "tmux", "target": "pane-a", "cli": "claude", "socket": ""}
        settle_member(self.home, terminal, "crew-a", [log], lambda: None)
        self.assertEqual(fleet_recall.load(self.home, "d-4")["status"], "recalled")
        self.assertEqual(fleet_recall.load(self.home, "d-5")["status"], "delivered")


class WithdrawProjection(DismissCase):
    def test_pending_and_recalled_follow_the_withdrawal(self):
        self.queue_row("d-1")
        pending = fleet_recall.pending_for(self.home, "pane-a", recipient="crew-a")
        self.assertEqual([item["id"] for item in pending], ["d-1"])
        self.assertEqual(pending[0]["status"], "untracked")
        fleet_recall.dismiss_untracked(self.home, "d-1", "crew-a")
        self.assertEqual(fleet_recall.pending_for(self.home, "pane-a", recipient="crew-a"), [])
        recalled = fleet_recall.recalled_rows(self.home, "pane-a")
        self.assertEqual([item["id"] for item in recalled], ["d-1"])
        self.assertEqual(recalled[0]["text"], TEXT)

    def test_the_owner_chat_row_reports_the_withdrawal(self):
        chat = self.owner_chat("d-2")
        self.queue_row("d-2", local=True)
        before = board.load_chat(str(chat), root=str(self.home), roster=self.roster)
        self.assertEqual(before[0]["text"], TEXT)
        self.assertNotIn("deliveryStatus", before[0])
        fleet_recall.dismiss_untracked(self.home, "d-2", "crew-a")
        after = board.load_chat(str(chat), root=str(self.home), roster=self.roster)
        self.assertEqual(after[0]["deliveryStatus"], "recalled")
        self.assertEqual(after[0]["text"], TEXT)

    def test_refusals_write_no_chat_and_no_event(self):
        chat = self.owner_chat("d-3")
        before = chat.read_bytes()
        self.queue_row("d-3", status="queued")
        fleet_recall.dismiss_untracked(self.home, "d-3", "crew-a")
        fleet_recall.dismiss_untracked(self.home, "missing", "crew-a")
        fleet_recall.dismiss_untracked(self.home, "d-3", "crew-b")
        self.assertEqual(chat.read_bytes(), before)
        self.assertEqual(self.events(), [])


if __name__ == "__main__":
    unittest.main()
