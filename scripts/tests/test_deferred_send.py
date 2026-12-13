"""Offline probes, deadlines and worker election for a local delivery queue."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import deferred_send as sender
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()


class DeferredWorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        self.now = 0
        self.sleeps = []
        self.epoch = 10**18
        self.cache = sender.BoardIdleSnapshot()
        self.table = {"pilot": {"backend": "iterm", "iterm": "session"}}

    def clock(self):
        return self.epoch + round(self.now * 10**9)

    def sleep(self, seconds):
        self.assertGreater(seconds, 0)
        self.assertLessEqual(seconds, 60)
        self.sleeps.append(seconds)
        self.now += seconds
        self.assertLessEqual(self.now, 7200)

    def seed(self, backend, ident="sample"):
        row = dict(id=ident, local=True, at=self.clock(), status="deferred", text=ident, target="session",
                   backend=backend, socket="", endpoint="session", cli="claude", source="client")
        sender.queue.save(self.home, row)
        return row

    def drain(self, row, sleep):
        owner = Mock()
        with patch.object(sender.time, "time_ns", self.clock), patch.object(sender.time, "sleep", sleep), \
                patch.object(sender.time, "monotonic", lambda: self.now):
            sender.work(self.home, sender.target_key(row), owner)
        owner.close.assert_called_once_with()

    def test_tmux_wait_only_captures_once_per_probe_then_expires(self):
        row = self.seed("tmux")
        later = self.seed("tmux", "second")
        for receipt in (row, later):
            receipt["binding"] = "1:%1:99"
            sender.queue.save(self.home, receipt)
        row["at"] -= 10 * 10**9  # Stagger deadlines within the last probe interval.
        sender.queue.save(self.home, row)
        probes = []

        def capture(args, **kwargs):
            if "list-panes" in args:
                return subprocess.CompletedProcess(args, 0, stdout="1:%1:99|%1|/dev/ttys000|claude|0|0")
            self.assertIn("capture-pane", args)
            self.assertNotIn("/bin/bash", args)
            probes.append(self.now)
            return subprocess.CompletedProcess(args, 0, stdout="redrawing")

        with patch.object(subprocess, "run", side_effect=capture), patch.object(sender, "attempt") as attempt:
            self.drain(row, self.sleep)
        attempt.assert_not_called()
        self.assertEqual(probes[:7], [0, 3, 9, 21, 45, 93, 153])
        self.assertEqual([sum(t < 3600 for t in probes), sum(t >= 3600 for t in probes)], [64, 60])
        self.assertEqual(self.now, 7200)
        for ident in (row["id"], later["id"]):
            receipt = sender.queue.load(self.home, ident)
            self.assertEqual((receipt["status"], receipt["reason"]), ("failed", "wait-timeout"))
        events = [json.loads(line) for line in (self.home / ".send-feed.jsonl").read_text().splitlines()]
        self.assertEqual([(e["id"], e["status"]) for e in events], [("sample", "failed"), ("second", "failed")])

    def test_tmux_refusals_use_four_attempts_and_consult_the_receipt_each_time(self):
        row = self.seed("tmux")
        calls = []

        def refuse(home, current, _lock):
            calls.append(self.now)
            saved = sender.queue.load(home, current["id"])
            self.assertEqual(saved["idleAttempts"], len(calls))
            self.assertGreater(confirm.call_count, len(calls) - 1)
            return "deferred"

        with patch.object(sender, "tmux_signal", return_value=True), \
                patch.object(sender, "attempt", side_effect=refuse), \
                patch.object(sender.queue, "confirm", wraps=sender.queue.confirm) as confirm:
            self.drain(row, self.sleep)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(b - a >= sender.RETRY_DELAY for a, b in zip(calls, calls[1:])))
        saved = sender.queue.load(self.home, row["id"])
        self.assertEqual((saved["status"], saved["reason"]), ("failed", "idle-retry-exhausted"))

    def test_double_absence_requires_a_readable_roster_and_responding_server(self):
        row = dict(self.seed("tmux"), recipientKey="former")
        table = self.home / "fleet-table.json"
        missing = subprocess.CalledProcessError(1, ["tmux"])
        for roster, server, expected in [
            ("{}", "keeper", "terminal-and-member-gone"),
            ('{"former":{"backend":"tmux","session":"renamed"}}', "keeper", None),
            ('{"neighbor":{"backend":"tmux","session":"session"}}', "keeper", None),
            (None, "keeper", None), ("{", "keeper", None), ("[]", "keeper", None),
            ("{}", missing, None), ("{}", "session", None)
        ]:
            with self.subTest(roster=roster, server=server):
                if roster is not None:
                    table.write_text(roster)
                else:
                    table.unlink(missing_ok=True)
                receipt = row.copy()
                with patch.object(sender.queue.Tmux, "run", side_effect=[missing, server]):
                    self.assertIsNone(sender.idle_signal(self.home, receipt))
                self.assertEqual(receipt.get("reason"), expected)

    def test_legacy_binding_is_checked_before_capture(self):
        row = dict(self.seed("tmux"), binding="1:%1:40", cli="shared-prompt")
        pane = "2:%2:41|%2|/dev/ttys002|antigravity|0|0"
        with patch.object(sender.queue.Tmux, "run", return_value=pane), patch.object(sender, "agy_owner") as owner:
            self.assertIsNone(sender.tmux_signal(self.home, row))
        owner.assert_not_called()
        self.assertEqual(row["reason"], "terminal-binding-changed")

    def test_cycle_controls_require_exact_command_or_steward_marker(self):
        for text in ("/path/to/card.md read this", "/clearance", "[CTX#hello] body", "note"):
            self.assertIsNone(sender.cycle_control(dict(text=text, source="steward")))
        self.assertEqual(sender.cycle_control(dict(text="/clear", source="client")), "reset")
        mark = "[CTX#a123ef]"
        self.assertEqual(sender.cycle_control(dict(text=mark + " write", source="steward")), mark)
        row = dict(at=4*10**9, cycleSession="old")
        cycle = dict(old_session="old", ready_at=2, clear_attempt=3)
        self.assertEqual(sender.cycle_session(row, {"phase": "READY"}, cycle, "reset"), "old")
        for changes in ({"clear_sent_at": 4}, {"new_session": "next"}, {"old_session": "next"}):
            self.assertIsNone(sender.cycle_session(row, {"phase": "READY"}, dict(cycle, **changes), "reset"))

    def test_worker_recovers_marked_steward_rows_only_in_the_current_agy_cycle(self):
        mark = "[CTX#123abc]"
        owner = dict(tty="ttys001", pid=42, started="then")
        member = dict(backend="tmux", session="session", vendor="Claude", auto_handoff=True)
        (self.home / "fleet-table.json").write_text(json.dumps({"pilot": member}))
        data = self.home / "steward/data"
        data.mkdir(parents=True)
        path = data / "state-pilot.json"
        cycle = dict(terminal=["tmux", None, "session", None], vendor="agy", owner=owner)
        db = self.home / "current.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE steps(step_type INTEGER, step_payload BLOB)")
        conn.close()
        for cli, phase, fields in [
            ("shared-prompt", "CLEARED", dict(old_session="old", new_session="current",
                                              kick_attempt=1, kick_marker=mark)),
            ("claude", "IDLE", dict(old_session="current", notify_marker=mark)),
        ]:
            with self.subTest(cli=cli):
                row = dict(self.seed("tmux"), binding="1:%1:42", cli=cli, source="steward",
                           text=mark + " task", recipientKey="pilot", vendor="Claude" if cli == "claude" else "")
                path.write_text(json.dumps(dict(key="pilot", phase=phase, session_id="current", cycle=dict(cycle, **fields))))
                term = Mock()
                term.run.return_value = "1:%1:42|%1|/dev/ttys001|antigravity|0|0"
                term.capture_rows.return_value = ([], False)
                sender.queue.save(self.home, row)
                with patch.object(sender.queue, "Tmux", return_value=term), \
                        patch.object(sender, "agy_owner", return_value="ttys001|42|then"), \
                        patch.object(sender, "prompt_state", return_value="IDLE") as composer, \
                        patch.object(sender.fleet_features, "steward_scope", return_value="all"), \
                        patch.object(sender, "agy_database", return_value=db), \
                        patch.object(sender, "attempt", return_value="delivered") as send:
                    self.drain(row, self.sleep)
                    self.drain(row, self.sleep)
                    send.assert_called_once()
                    composer.assert_called_once_with("agy", [], False)
                    row = sender.queue.load(self.home, row["id"])
                    self.assertEqual((row["status"], row["vendor"], row["cycleSession"]), ("delivered", "agy", "current"))
                    row.update(id="stale", status="deferred", text="/clear", cycleSession="old")
                    sender.queue.save(self.home, row)
                    self.drain(row, self.sleep)
                    send.assert_called_once()
                    self.assertEqual(sender.queue.load(self.home, "stale")["reason"], "cycle-action-stale")

    def publish(self, status):
        self.cache.publish(self.home, self.table, {"pilot": {"status": status}}, self.clock())

    def test_iterm_busy_missing_and_stale_samples_never_start_a_process(self):
        row = self.seed("iterm")

        def wait(seconds):
            self.sleep(seconds)
            if self.now < 3600:
                self.publish("busy")

        iterm = Mock()
        with patch.dict(sys.modules, {"iterm2": iterm}), patch.object(subprocess, "Popen") as popen:
            self.drain(row, wait)
        popen.assert_not_called()
        self.assertEqual(iterm.mock_calls, [])
        self.assertEqual(self.sleeps[:5], [3, 6, 12, 24, 48])
        self.assertEqual(self.now, 7200)
        self.assertEqual(sender.queue.load(self.home, "sample")["status"], "failed")

        self.publish("idle")
        self.now += 31
        with patch.object(sender.time, "time_ns", self.clock):
            self.assertIsNone(sender.idle_signal(self.home, row))

    def test_one_fresh_idle_transition_authorizes_one_send(self):
        row = self.seed("iterm")
        calls = []

        def send(*_):
            calls.append(self.now)
            return "deferred" if len(calls) == 1 else "delivered"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("busy" if self.now == 93 else "idle")

        with patch.object(sender, "attempt", side_effect=send), patch.object(subprocess, "Popen") as popen:
            self.drain(row, wait)
        self.assertEqual(calls, [3, 153])
        popen.assert_not_called()
        self.assertEqual(sender.queue.load(self.home, "sample")["status"], "delivered")

    def test_iterm_claude_return_retries_a_pre_submit_refusal_on_fresh_idle_samples(self):
        sid = str(uuid.uuid4())
        row = dict(self.seed("iterm", uuid.uuid4().hex), target=sid, endpoint=sid, binding=sid, vendor="Claude")
        sender.queue.save(self.home, row)
        member = {"backend": "iterm", "iterm": sid, "cmd": "claude"}
        table = {"pilot": member}
        (self.home / "fleet-table.json").write_text(json.dumps(table))
        rule = "─" * 50
        claude = [rule, "❯ ", rule, "  ? for shortcuts"]
        submitted = []
        refused = []

        def wait(seconds):
            self.sleep(seconds)
            self.cache.publish(self.home, table, {"pilot": {"status": "idle"}}, self.clock(), lambda _: claude)

        def terminal(_, receipt, lock):
            self.assertEqual((receipt["endpoint"], receipt["status"]), (sid, "deferred"))
            if not refused:
                refused.append(self.now)
                return "deferred"  # Composer changed after sampling and refused before paste.
            sender.queue.save(self.home, dict(receipt, status="submitting"))
            submitted.append(receipt["id"])
            return "delivered"

        self.cache.publish(self.home, table, {"pilot": {"status": "busy"}}, self.clock(),
                           lambda _: [rule, ">", rule, "auto · Gemini 4 Neon"])
        with patch.object(sender, "attempt", side_effect=terminal):
            self.drain(row, wait)
        self.assertEqual(len(refused), 1)
        self.assertEqual(len(submitted), 1, "fresh Claude samples should allow one submit after refusal")
        self.assertEqual(submitted[0], row["id"])
        self.assertEqual(sender.queue.load(self.home, row["id"])["status"], "delivered")

    def test_same_epoch_retries_wait_sixty_seconds_and_stop_at_the_budget(self):
        row = self.seed("iterm")
        calls = []

        def send(*_):
            calls.append(self.now)
            return "deferred"  # The composer keeps refusing before the paste.

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")

        with patch.object(sender, "attempt", side_effect=send):
            self.drain(row, wait)
        self.assertEqual(calls, [3, 93, 153, 213])
        gaps = [later - earlier for earlier, later in zip(calls, calls[1:])]
        self.assertGreaterEqual(min(gaps), sender.RETRY_DELAY)
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"], final["idleAttempts"]),
                         ("failed", "idle-retry-exhausted", sender.MAX_ATTEMPTS))
        events = [json.loads(line) for line in (self.home / ".send-feed.jsonl").read_text().splitlines()]
        self.assertEqual([(e["id"], e["status"]) for e in events], [("sample", "failed")])

    def test_refusals_across_idle_epochs_share_one_delivery_budget(self):
        # Every probe brings a busy sample and then a fresh idle epoch. The saved replay of
        # this shape tried 121 times over the two hours; the budget belongs to the delivery.
        row = self.seed("iterm")
        calls = []

        def send(*_):
            calls.append(self.now)
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("busy")
            self.now += 1
            self.publish("idle")

        with patch.object(sender, "attempt", side_effect=send):
            self.drain(row, wait)
        gaps = [later - earlier for earlier, later in zip(calls, calls[1:])]
        self.assertEqual(len(calls), 1 + sender.MAX_REFUSAL_RETRIES)
        self.assertGreaterEqual(min(gaps), sender.RETRY_DELAY)
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"], final["idleAttempts"]),
                         ("failed", "idle-retry-exhausted", sender.MAX_ATTEMPTS))

    def test_an_older_receipt_honours_its_not_before_across_a_new_epoch(self):
        # A receipt written before idleAttemptAt existed still carries its not-before stamp.
        row = self.seed("iterm")
        row.update(idleEpoch=self.epoch, idleSample=self.clock(), idleRetries=0,
                   idleRetryAt=self.clock() + sender.RETRY_DELAY * 10**9)
        sender.queue.save(self.home, row)
        calls = []

        def send(*_):
            calls.append(self.now)
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("busy")
            self.now += 1
            self.publish("idle")

        with patch.object(sender, "attempt", side_effect=send):
            self.drain(row, wait)
        self.assertTrue(calls)
        self.assertGreaterEqual(calls[0], sender.RETRY_DELAY)

    def test_a_spent_budget_settles_after_a_worker_dies_before_the_terminal_write(self):
        # The saved crash state: the last refusal is on disk, the terminal row is not. The
        # replay of this shape waited a further 6987 seconds for the two-hour timeout.
        row = self.seed("iterm")
        row.update(idleEpoch=self.clock() + 3 * 10**9, idleSample=self.clock() + 3 * 10**9,
                   idleRetries=sender.MAX_REFUSAL_RETRIES,
                   idleRetryAt=self.clock() + sender.RETRY_DELAY * 10**9)
        sender.queue.save(self.home, row)

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")

        with patch.object(sender, "attempt") as send:
            self.drain(row, wait)
        send.assert_not_called()
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"]), ("failed", "idle-retry-exhausted"))
        self.assertLess(self.now, sender.RETRY_DELAY, "a spent budget must settle at the first probe")
        events = [json.loads(line) for line in (self.home / ".send-feed.jsonl").read_text().splitlines()]
        self.assertEqual([(e["id"], e["status"]) for e in events], [(row["id"], "failed")])

    def test_an_attempt_whose_refusal_never_landed_still_spends_the_budget(self):
        # The last allowed attempt was sent, but its refusal never reached
        # the disk, and the worker died. The replay of this shape sent a fifth attempt.
        row = self.seed("iterm")
        calls = []

        class Crash(Exception):
            pass

        def send(*_):
            calls.append(self.now)
            if len(calls) == sender.MAX_ATTEMPTS:
                raise Crash()
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")

        with patch.object(sender, "attempt", side_effect=send):
            with self.assertRaises(Crash):
                self.drain(row, wait)
        saved = sender.queue.load(self.home, row["id"])
        self.assertEqual((saved["status"], saved["idleAttempts"]), ("deferred", sender.MAX_ATTEMPTS))
        with patch.object(sender, "attempt") as again:
            self.drain(row, wait)
        again.assert_not_called()
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"]), ("failed", "idle-retry-exhausted"))

    def test_a_settlement_that_dies_still_leaves_the_budget_spent(self):
        # The worker exits while recording the last refusal.
        row = self.seed("iterm")
        calls = []

        class Crash(Exception):
            pass

        def send(*_):
            calls.append(self.now)
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")

        real = sender.queue._note_status

        def dying(home, receipt, status, marks):
            if status == "failed" and len(calls) == sender.MAX_ATTEMPTS:
                raise Crash()
            return real(home, receipt, status, marks)

        with patch.object(sender, "attempt", side_effect=send), \
                patch.object(sender.queue, "_note_status", side_effect=dying):
            with self.assertRaises(Crash):
                self.drain(row, wait)
        saved = sender.queue.load(self.home, row["id"])
        self.assertEqual((saved["status"], saved["idleAttempts"]), ("deferred", sender.MAX_ATTEMPTS))
        with patch.object(sender, "attempt") as again:
            self.drain(row, wait)
        again.assert_not_called()
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"]), ("failed", "idle-retry-exhausted"))
        events = [json.loads(line) for line in (self.home / ".send-feed.jsonl").read_text().splitlines()]
        self.assertEqual([(e["id"], e["status"]) for e in events], [(row["id"], "failed")])

    def test_a_crash_mid_attempt_keeps_the_rest_of_the_budget_and_the_interval(self):
        row = self.seed("iterm")
        calls = []

        class Crash(Exception):
            pass

        def send(*_):
            calls.append(self.now)
            if len(calls) == 2:
                raise Crash()
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")

        with patch.object(sender, "attempt", side_effect=send):
            with self.assertRaises(Crash):
                self.drain(row, wait)
        saved = sender.queue.load(self.home, row["id"])
        self.assertEqual(saved["idleAttempts"], 2)
        with patch.object(sender, "attempt", side_effect=send):
            self.drain(row, wait)
        self.assertEqual(len(calls), sender.MAX_ATTEMPTS)
        self.assertGreaterEqual(calls[2] - calls[1], sender.RETRY_DELAY)
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"]), ("failed", "idle-retry-exhausted"))

    def test_draft_seen_by_a_newer_sample_never_retries(self):
        row = self.seed("iterm")
        table = {"pilot": {"backend": "iterm", "iterm": "session", "cmd": "claude"}}
        rule = "─" * 50
        draft = [rule, "❯ unsubmitted", rule, "  ? for shortcuts"]
        calls = []

        def send(*_):
            calls.append(self.now)
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            peek = None if self.now < 9 else (lambda _: draft)
            self.cache.publish(self.home, table, {"pilot": {"status": "idle"}}, self.clock(), peek)

        self.cache.publish(self.home, table, {"pilot": {"status": "busy"}}, self.clock())
        with patch.object(sender, "attempt", side_effect=send):
            self.drain(row, wait)
        self.assertEqual(calls, [3])
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual((final["status"], final["reason"]), ("failed", "wait-timeout"))

    def test_recalled_row_is_not_retried_after_a_refusal(self):
        row = self.seed("iterm")
        calls = []

        def send(*_):
            calls.append(self.now)
            return "deferred"

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")
            if self.now >= 9:
                current = sender.queue.load(self.home, row["id"])
                sender.queue.save(self.home, dict(current, status="recalled"))

        with patch.object(sender, "attempt", side_effect=send):
            self.drain(row, wait)
        self.assertEqual(calls, [3])
        self.assertEqual(sender.queue.load(self.home, row["id"])["status"], "recalled")

    def test_possibly_delivered_submit_is_not_retried(self):
        row = dict(self.seed("iterm"), binding="session", vendor="Claude", keyword="sample")
        sender.queue.save(self.home, row)
        runs = []

        def terminal(cmd, **_):
            runs.append(self.now)
            sender.queue.save(self.home, dict(row, status="submitting"))  # claimed before the paste
            return subprocess.CompletedProcess(cmd, 1, b"UNCONFIRMED_NO_BLIND_CR\n", b"")

        def wait(seconds):
            self.sleep(seconds)
            self.publish("idle")

        with patch.object(sender.subprocess, "run", side_effect=terminal):
            self.drain(row, wait)
        self.assertEqual(runs, [3])
        final = sender.queue.load(self.home, row["id"])
        self.assertEqual(final["status"], "unconfirmed")
        self.assertNotIn("idleEpoch", final)

    def test_retry_interval_and_budget_survive_a_worker_restart(self):
        row = self.seed("iterm")
        calls = []

        class Restart(Exception):
            pass

        def send(*_):
            calls.append(self.now)
            return "deferred"

        def first(seconds):
            self.sleep(seconds)
            self.publish("idle")
            if self.now >= 9:
                raise Restart()

        def second(seconds):
            self.sleep(seconds)
            self.publish("idle")
            if self.now >= 160:
                raise Restart()

        with patch.object(sender, "attempt", side_effect=send):
            with self.assertRaises(Restart):
                self.drain(row, first)
            saved = sender.queue.load(self.home, row["id"])
            self.assertEqual((saved["status"], saved["idleAttempts"]), ("deferred", 1))
            with self.assertRaises(Restart):
                self.drain(row, second)
        self.assertEqual(calls, [3, 102])
        self.assertGreaterEqual(calls[1] - calls[0], sender.RETRY_DELAY)
        saved = sender.queue.load(self.home, row["id"])
        self.assertEqual((saved["status"], saved["idleAttempts"]), ("deferred", 2))

    def test_expired_receipt_cannot_be_claimed_or_probed_after_restart(self):
        row = self.seed("iterm")
        row["at"] = 1
        sender.queue.save(self.home, row)
        result = subprocess.run([sys.executable, "-B", sender.__file__, "claim", row["id"]],
                                env=child_env(self.home))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(sender.queue.load(self.home, row["id"])["status"], "deferred")
        with patch.object(sender, "idle_signal") as probe, patch.object(sender, "attempt") as send:
            self.drain(row, self.sleep)
        probe.assert_not_called()
        send.assert_not_called()
        self.assertEqual(sender.queue.load(self.home, row["id"])["reason"], "wait-timeout")

    def test_client_enqueue_and_take_write_feed_with_text_only_while_queued(self):
        (self.home / "fleet-table.json").write_text(json.dumps(self.table))
        with patch.object(sender, "start"), patch.object(sender.time, "time_ns", self.clock):
            ident = sender.enqueue(self.home, "iterm", "session", "session", "claude", "Claude",
                                   "binding", "body", "client", "body")
        row = sender.queue.load(self.home, ident)
        with patch.object(sender, "idle_sample", return_value=("idle", 1)), \
                patch.object(sender, "attempt", return_value="delivered"):
            self.drain(row, self.sleep)

        self.assertEqual(sender.queue.load(self.home, ident)["status"], "delivered")
        events = sender.send_feed.feed(self.home, "0")["events"]
        self.assertEqual([(e["id"], e["source"], e["to"], e["status"]) for e in events],
                         [(ident, "client", "pilot", "queued"), (ident, "client", "pilot", "delivered")])
        self.assertEqual(events[0]["text"], "body")
        self.assertNotIn("text", events[1])

    def test_cursor_room_receipts_keep_the_verified_message_after_file_handoff(self):
        script = r"""
set -eu
source "$1/lib/composer.sh"
source "$1/lib/dispatch.sh"
MSG="$2"
KW="$3"
CLI=cursor
begin_dispatch probe client
dispatch_backend=tmux
attribute_room_header
hand_long_cursor_message
[[ "$MSG" == "完整读 "*" 照做。" ]]
if [ "$4" = enqueue ]; then
  deferred_binding() { echo binding; }
  finish_unknown_target
fi
export FLEET_SEND_BODY=fixture
prepare_dispatch_submit
cp "$FLEET_HOME/.send-queue/$FLEET_DELIVERY_ID.json" "$FLEET_HOME/prepared"
finish_send 0 delivered DELIVERED
"""
        target = sender.target_key(dict(backend="tmux", socket="", endpoint="probe"))
        # 占住本隔离实例的工作锁，入队不启动实际投递。
        with sender.queue.sender_lock(self.home, "deferred-worker:" + target):
            for action in ("record", "enqueue"):
                for valid in (True, False):
                    ident = "room-cursor-" + action + ("" if valid else "-wrong")
                    token = ident if valid else "other"
                    text = f"【负责人·聊天室】\n请看这个需求\n回话：local-say.py --room --from lead - --re {token}"
                    env = child_env(self.home, FLEET_ROOM="1", FLEET_TARGET_VENDOR="Cursor",
                                    FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID=ident, FLEET_TMUX_SOCKET="")
                    subprocess.run(["bash", "-c", script, "probe", str(sender.HERE), text, token, action],
                                   env=env, check=True, capture_output=True, text=True)
                    row = sender.queue.load(self.home, ident)
                    if action == "record":
                        with self.subTest(stage="prepare", valid=valid):
                            prepared = json.loads((self.home / "prepared").read_text())
                            self.assertIs(prepared["room"], valid)
                    with self.subTest(stage=action, valid=valid):
                        self.assertIs(row["room"], valid)
                        if valid:
                            self.assertEqual(row["text"], text)
                    if action == "enqueue":
                        with self.subTest(stage="replay", valid=valid), patch.object(subprocess, "run",
                                return_value=subprocess.CompletedProcess([], 2, b"DEFERRED_WAIT")) as run:
                            sender.attempt(self.home, row, Mock())
                            self.assertEqual(run.call_args.kwargs["env"].get("FLEET_ROOM"), "1" if valid else None)
                            if valid:
                                self.assertEqual(run.call_args.args[0][-2:], [text, token])

    def test_room_flag_is_scoped_to_the_stored_deferred_delivery(self):
        owner = "【负责人·聊天室】"
        message = f"{owner}\n正文\n回话：local-say.py --room --from sample - --re room"
        with patch.dict(os.environ, FLEET_DELIVERY_ID="room", FLEET_ROOM="1", FLEET_DISPATCH_SOURCE="client"), \
                patch.object(sender, "start"):
            ident = sender.enqueue(self.home, "tmux", "session", "session", "claude", "Claude",
                                   "binding", owner, "client", message)
            with patch.dict(os.environ, FLEET_DELIVERY_ID="different"):
                other = sender.enqueue(self.home, "tmux", "session", "session", "claude", "Claude",
                                       "binding", owner, "client", message)
                with self.subTest(case="错号入队"):
                    self.assertIs(sender.queue.load(self.home, other)["room"], False)
        row = sender.queue.load(self.home, ident)
        self.assertIs(row["room"], True)
        with patch.dict(os.environ, FLEET_ROOM="0"), patch.object(subprocess, "run",
                return_value=subprocess.CompletedProcess([], 2, b"DEFERRED_WAIT")) as run:
            sender.attempt(self.home, row, Mock())
            self.assertEqual(run.call_args.kwargs["env"]["FLEET_ROOM"], "1")
            self.assertEqual(run.call_args.args[0][-2:], [message, owner])
            with self.subTest(case="重放错号"):
                sender.attempt(self.home, dict(row, text=message + "-other"), Mock())
                self.assertNotIn("FLEET_ROOM", run.call_args.kwargs["env"])
        with patch.dict(os.environ, FLEET_ROOM="1"), patch.object(subprocess, "run",
                return_value=subprocess.CompletedProcess([], 2, b"DEFERRED_WAIT")) as run:
            sender.attempt(self.home, dict(row, room=False), Mock())
            self.assertNotIn("FLEET_ROOM", run.call_args.kwargs["env"])

    def test_enqueue_and_recovery_share_one_worker_per_target(self):
        owners = []

        def spawn(args, *, pass_fds, **kwargs):
            inherited, = pass_fds
            owners.append(os.fdopen(os.dup(inherited), "a"))
            self.addCleanup(owners[-1].close)
            return Mock()

        with patch.object(subprocess, "Popen", side_effect=spawn) as popen:
            for endpoint in ("one", "one", "two", "one"):
                sender.enqueue(self.home, "iterm", endpoint, endpoint, "agy", "agy", endpoint, "body", "client", "body")
            sender.resume(self.home)
            self.assertEqual(popen.call_count, 2)
            owners[0].close()
            sender.resume(self.home)
            self.assertEqual(popen.call_count, 3)

    def test_codex_tmux_queued_result_keeps_real_queue_receipt_instead_of_unconfirmed(self):
        row = dict(self.seed("tmux"), binding="1:%1:42", cli="codex", vendor="Codex", keyword="sample")
        sender.queue.save(self.home, row)
        mark = {"path": "/tmp/rollout.jsonl", "dev": 1, "ino": 2, "offset": 128}

        def fake_run(cmd, **_kwargs):
            sender.queue.save(self.home, {
                "id": row["id"], "backend": "tmux", "target": row["endpoint"], "cli": "codex",
                "recipientKey": "deputy", "socket": row["socket"], "text": row["text"],
                "source": row["source"], "at": row["at"], "status": "queued", "codexMark": mark,
            })
            return subprocess.CompletedProcess(cmd, 0, stdout=f"STEP1_OK\nSTEP2_OK\nQUEUED {row['id']}\n".encode(), stderr=b"")

        with patch.object(sender, "idle_sample", return_value=("idle", 1)), \
             patch.object(subprocess, "run", side_effect=fake_run):
            self.drain(row, self.sleep)

        saved = sender.queue.load(self.home, row["id"])
        self.assertEqual(saved["status"], "queued")
        self.assertNotIn("local", saved)
        self.assertEqual(saved["codexMark"], mark)

    def test_three_local_agy_deferred_rows_drain_with_guards_across_modes(self):
        board_dir = str(Path(__file__).resolve().parents[1] / "fleet-board")
        if board_dir not in sys.path:
            sys.path.insert(0, board_dir)
        import board

        rule = "─" * 60
        busy_screen = f"⡿  Working...\n{rule}\n> \n{rule}\n  esc to cancel\n"
        draft_screen = f"{rule}\n> 人工手打草稿\n{rule}\n  ? for shortcuts\n"
        idle_screen = f"{rule}\n> \n{rule}\n  ? for shortcuts\n"

        for mode in ("registered", "unbound", "substituted-legacy"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as td:
                home = Path(td)
                table_path = home / "fleet-table.json"
                if mode == "registered":
                    roster = {"pilot": {"name": "Pilot", "backend": "tmux", "session": "agy-s",
                                        "vendor": "agy", "agent_session": str(uuid.uuid4())}}
                elif mode == "unbound":
                    roster = {"pilot": {"name": "Pilot", "backend": "tmux", "session": "agy-s",
                                        "vendor": "agy", "agent_session": ""}}
                else:
                    roster = {"pilot": {"name": "Pilot", "backend": "tmux", "session": "agy-s",
                                        "vendor": "Claude", "agent_session": str(uuid.uuid4())}}
                table_path.write_text(json.dumps(roster), encoding="utf-8")
                chat_path = home / "owner-chat.jsonl"
                ids = ["def-1", "def-2", "def-3"]
                with chat_path.open("w", encoding="utf-8") as out:
                    for idx, ident in enumerate(ids):
                        row = dict(
                            id=ident, local=True, at=self.clock() + idx * 1000, status="deferred",
                            text=f"延后三句-{idx + 1}", target="agy-s", endpoint="agy-s",
                            backend="tmux", socket="", binding="1:%1:42", keyword=f"延后三句-{idx + 1}",
                            source="client", recipientKey="pilot",
                            cli=("shared-prompt" if (mode == "substituted-legacy" and idx == 1)
                                 else ("claude" if mode == "substituted-legacy" else "agy")),
                            vendor=("" if (mode == "substituted-legacy" and idx == 1)
                                    else ("Claude" if mode == "substituted-legacy" else "agy")),
                        )
                        sender.queue.save(home, row)
                        out.write(json.dumps({
                            "ts": "<日期> 13:00:00", "from": "负责人", "to": "Pilot",
                            "text": f"（已排队，对方这一步做完就看到）延后三句-{idx + 1}",
                            "deliveryId": ident, "recipientKey": "pilot",
                        }, ensure_ascii=False) + "\n")
                # Fourth row is recalled before idle: must never be attempted.
                recalled = dict(sender.queue.load(home, "def-3"), id="def-recalled", status="recalled",
                                at=self.clock() + 4000, text="已撤回")
                sender.queue.save(home, recalled)

                # While busy and while human draft is present, zero attempts happen.
                screens = iter([busy_screen, draft_screen, idle_screen, busy_screen, idle_screen, idle_screen])
                term = Mock()
                term.run.return_value = "1:%1:42|%1|/dev/ttys001|antigravity|0|0"
                term.capture_rows.side_effect = lambda joined=True: (
                    sender.queue.claude.tmux_rows(next(screens, idle_screen)), True
                )
                delivered = []

                def fake_attempt(h, r, _lock):
                    delivered.append((r["id"], r["cli"], r["vendor"], r.get("agyOwner")))
                    return "delivered"

                now_s = [0.0]

                def advance(sec):
                    now_s[0] += sec

                owner = Mock()
                with patch.dict(os.environ, {"FLEET_HOME": str(home), "FLEET_TABLE": str(table_path)}), \
                     patch.object(sender.queue, "Tmux", return_value=term), \
                     patch.object(sender, "agy_owner", return_value="ttys001|42|then"), \
                     patch.object(sender, "attempt", side_effect=fake_attempt), \
                     patch.object(sender.time, "sleep", side_effect=advance), \
                     patch.object(sender.time, "time_ns", self.clock), \
                     patch.object(sender.time, "monotonic", lambda: now_s[0]):
                    sender.work(home, sender.target_key(sender.queue.load(home, "def-1")), owner)

                self.assertEqual([item[0] for item in delivered], ids)
                self.assertTrue(all(cli == "agy" and vendor == "agy" and agy_own
                                    for _, cli, vendor, agy_own in delivered))
                self.assertEqual([sender.queue.load(home, i)["status"] for i in ids], ["delivered"] * 3)
                self.assertEqual(sender.queue.load(home, "def-recalled")["status"], "recalled")
                chat_rows = board.load_chat(str(chat_path), root=str(home), roster=roster)
                self.assertEqual([r.get("deliveryStatus") for r in chat_rows], ["delivered"] * 3)


if __name__ == "__main__":
    unittest.main()
