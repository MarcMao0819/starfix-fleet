"""Exercise the repair command only against receipts in a private test directory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

import fleet_recall as ledger
from fleet_env import child_env
import send_feed
from sessions import codex_queue, send_confirmation as confirmation


class CodexRepairTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        env = child_env(self.home, HOME=str(self.home), FLEET_TMUX_SOCKET=str(self.home / "sock"))
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.path = self.home / "example.jsonl"
        self.header()
        self.feed = self.home / send_feed.NAME
        self.command = [sys.executable, "-B", str(SCRIPTS / "fleet-repair-claude-queue.py"),
                        "--fleet-home", str(self.home)]

    def repair(self, *args):
        return subprocess.run([*self.command, "--cli", "codex", *args], check=True,
                              capture_output=True, text=True).stdout

    def header(self, sid=None):
        meta = {"type": "session_meta", "payload": {"id": sid or self.path.stem}}
        self.path.write_text(json.dumps(meta) + "\n")

    def receipt(self, ident, body, outcome="unconfirmed", **changes):
        saved = codex_queue.bookmark(self.path)
        binding = {k: saved[k] for k in ("path", "dev", "ino")}
        binding["member"] = "seat"
        mark = confirmation.position(self.home, binding, self.path.stem)
        at = confirmation.SECOND
        row = dict(id=ident, backend="tmux", target="pane", socket=str(self.home / "sock"),
                   recipientKey="seat", cli="codex", text=body, source="client", evidence="transcript",
                   status="unconfirmed", stage="unconfirmed", confirmStopped=True, at=at,
                   attempts=[dict(id="try-" + ident, at=at, result=outcome)], unconfirmedAt=2 * at,
                   sessionBinding=binding, position=mark, codexMark=saved)
        row.update(changes)
        ledger.save(self.home, row)
        return row

    def append(self, kind, **payload):
        item = dict(type=kind, payload=payload, timestamp=4 * confirmation.WATCH_SECONDS * confirmation.SECOND)
        with self.path.open("a") as handle:
            handle.write(json.dumps(item) + "\n")

    def turn(self, ident):
        self.append("event_msg", type="task_started", turn_id=ident)

    def user(self, body):
        self.append("event_msg", type="user_message", message=body)

    def mirror(self, body):
        self.append("response_item", type="message", role="user",
                    content=[dict(type="input_text", text=body)])

    def test_rewind_at_eof_mirrors_late_take_and_default_cli(self):
        self.user("late example")
        first = self.receipt("late", "late example")
        self.turn("new-turn")
        self.mirror("late\n  example")
        self.user("late example")
        second = self.receipt("early", "second example", "delivered")
        self.turn("next-turn")
        self.user(second["text"])
        first["position"].update(next=self.path.stat().st_size, turn="stale")
        ledger.save(self.home, first)
        before = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        self.assertEqual(subprocess.check_output(self.command, text=True), "")
        expected = {"late unconfirmed -> delivered", "early unconfirmed -> delivered"}
        self.assertEqual(set(self.repair().splitlines()), expected)
        self.assertEqual(set(self.repair("--dry-run").splitlines()), expected)
        self.assertEqual(before, {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()})
        self.assertEqual(set(self.repair("--apply").splitlines()), expected)
        self.assertEqual(self.repair("--apply"), "")
        self.assertEqual(self.repair("--dry-run"), "")
        for row, turn in ((first, "new-turn"), (second, "next-turn")):
            landed = ledger.load(self.home, row["id"])
            self.assertEqual(landed["attempts"], row["attempts"])
            self.assertEqual(landed["confirmTake"][2], turn)
            self.assertEqual(landed["stage"], "delivered")
        self.assertCountEqual([(e["id"], e["status"]) for e in map(json.loads, self.feed.read_text().splitlines())],
                              [("late", "delivered"), ("early", "delivered")])

    def test_ineligible_rows_are_never_repaired(self):
        cases = [dict(outcome="queued"), dict(outcome="interrupted"), dict(outcome="transport-error:enter:1"),
                 dict(status="queued", stage="queued", queue="cli"), dict(confirmStopped=False),
                 dict(dismissed=True), dict(local=True), dict(position=None), dict(evidence="screen"),
                 dict(attempts=[{"result": "delivered"}] * 2), dict(sessionBinding={}),
                 dict(recipientKey="new-owner"), dict(status="recalled"), dict(status="failed")]
        for number, change in enumerate(cases):
            ident = f"skip-{number}"
            self.receipt(ident, f"sample {number} end", **change)
            self.user(f"sample {number} end")
        self.receipt("control", "/status")
        self.user("/status")
        self.assertEqual(self.repair("--apply"), "")
        self.assertFalse(self.feed.exists())

    def test_preexisting_partial_combined_and_ambiguous_takes_are_excluded(self):
        self.user("earlier")
        self.receipt("previous", "earlier")
        self.receipt("left", "entire left sentence")
        self.receipt("right", "entire right sentence")
        self.user("entire left sentence\nentire right sentence")
        self.receipt("repeat", "repeat example")
        for turn in ("first", "second"):
            self.turn(turn)
            self.user("repeat example")
        self.receipt("visible", "visible")
        self.append("response_item", type="message", role="assistant", content=[dict(type="text", text="visible")])
        self.user("<subagent_notification>visible</subagent_notification>")
        self.assertEqual(self.repair("--apply"), "")
        self.assertFalse(self.feed.exists())

    def test_no_turn_marker_uses_first_offset_and_ignores_subagent_notices(self):
        row = self.receipt("plain", "short example")
        self.user("<subagent_notification>short example</subagent_notification>")
        offset = self.path.stat().st_size
        self.user(row["text"])
        self.mirror(row["text"])
        self.assertEqual(self.repair("--apply"), "plain unconfirmed -> delivered\n")
        self.assertEqual(ledger.load(self.home, "plain")["confirmTake"][2], offset)
        self.assertEqual(self.repair("--apply"), "")

    def test_both_native_forms_must_be_exclusive_even_for_a_short_line(self):
        self.receipt("full", "intro end")
        self.receipt("line", "end", target="other", confirmStopped=False)
        self.turn("split")
        self.user("intro end")
        self.mirror("intro\nend")
        self.assertEqual(self.repair("--apply"), "")

    def test_receipt_cannot_authorize_an_outside_rollout(self):
        row = self.receipt("outside", "outside input")
        with tempfile.TemporaryDirectory() as outside:
            self.path = Path(outside).resolve() / "outside.jsonl"
            self.path.touch()
            saved = codex_queue.bookmark(self.path)
            for field in ("position", "sessionBinding"):
                row[field].update({key: saved[key] for key in ("path", "dev", "ino")})
            row["codexMark"] = saved
            ledger.save(self.home, row)
            self.user(row["text"])
            self.assertEqual(self.repair("--apply"), "")
            self.assertFalse(self.feed.exists())

    def test_two_contenders_including_live_queue_block_both(self):
        self.receipt("one", "one take")
        self.receipt("two", "one   take", target="other")
        self.user("one take")
        self.receipt("waiting", "still pending", confirmStopped=False)
        self.receipt("stopped", "still pending")
        self.user("still pending")
        self.assertEqual(self.repair("--apply"), "")
        self.assertFalse(self.feed.exists())

    def test_later_withdrawn_retry_with_binding_does_not_veto_earlier_take(self):
        row = self.receipt("cand1", "check ping")
        self.user(row["text"])
        later = self.receipt("later1", row["text"], status="failed", dismissed=True)
        self.assertNotIn("offset", later["sessionBinding"])
        for key in ("position", "codexMark"):
            self.assertGreater(later[key]["offset"], row["position"]["offset"])
        self.assertEqual(self.repair("--dry-run"), "cand1 unconfirmed -> delivered\n")
        for key in ("position", "codexMark"):
            ledger.save(self.home, {**later, key: row[key]})
            self.assertEqual(self.repair("--dry-run"), "")
        # 别的文件的晚书签不能替本文件无偏移的会话绑定排除竞争。
        other = dict(later["position"], ino=later["position"]["ino"] + 1)
        ledger.save(self.home, dict(later, position=other, codexMark=None))
        self.assertEqual(self.repair("--dry-run"), "")

    def test_screen_binding_and_unbound_contenders(self):
        row = self.receipt("cand1", "check deploy")
        self.user(row["text"])
        binding = row["sessionBinding"]
        for status in ("delivered", "unconfirmed"):
            self.receipt("screen2", row["text"], position=None, codexMark=None,
                         target="other", recipientKey="other", sessionBinding=binding,
                         evidence="screen", status=status, stage=status)
            self.assertEqual(self.repair("--dry-run"), "")
        for changes in (dict(target="other", status="deferred", local=True),
                        dict(recipientKey=None, outcome="transport-error:queue-wait:1")):
            self.receipt("screen2", row["text"], position=None, codexMark=None,
                         sessionBinding=None, evidence="screen", **changes)
            self.assertEqual(self.repair("--dry-run"), "")
        self.receipt("screen2", row["text"], position=None, codexMark=None,
                     sessionBinding=None, evidence="screen", at=10**15)
        self.assertEqual(self.repair("--dry-run"), "cand1 unconfirmed -> delivered\n")

    def test_repair_rejects_rewritten_headers_and_missing_prefix_proof(self):
        self.path = self.home / "sess-A.jsonl"
        self.header()
        row = self.receipt("nocm1", "rewritten msg")
        row.pop("codexMark")
        ledger.save(self.home, row)
        self.user(row["text"])
        self.assertEqual(self.repair("--dry-run"), "")
        self.header("sess-B")
        self.user(row["text"])
        self.assertEqual(self.repair("--dry-run"), "")
        self.path.write_bytes(b"")
        zero = self.receipt("off0", "first msg")
        self.header("other-session")
        self.user(zero["text"])
        self.assertEqual(self.repair("--dry-run"), "")
        self.header("sess-B")
        wrong = self.receipt("mismatch", "another input")
        self.user(wrong["text"])
        self.assertEqual(self.repair("--dry-run"), "")

    def test_filename_and_registered_session_must_agree_with_header(self):
        sid = str(uuid.uuid4())
        self.path = self.home / f"rollout-test-{sid}.jsonl"
        self.header("other")
        row = self.receipt("named", "wrong file")
        row["position"]["registered"] = "other"
        ledger.save(self.home, row)
        self.user(row["text"])
        self.assertEqual(self.repair("--dry-run"), "")

    def test_repair_feed_uses_bound_member_when_recipient_missing(self):
        self.receipt("nr1", "feed target", recipientKey=None)
        self.user("feed target")
        self.assertEqual(self.repair("--apply"), "nr1 unconfirmed -> delivered\n")
        self.assertEqual(json.loads(self.feed.read_text())["to"], "seat")
        self.assertEqual(ledger.load(self.home, "nr1")["recipientKey"], "seat")

    def test_turn_claim_before_submit_bookmark_still_blocks_repair(self):
        self.turn("T1")
        row = self.receipt("after_turn", "same input")
        self.user(row["text"])
        mark = row["position"]
        taken = confirmation.input_take(mark, "T1", mark["offset"], row["text"])
        ledger.save(self.home, dict(row, id="other", target="different", status="delivered",
                                    position=None, codexMark=None, sessionBinding=None,
                                    text="different", confirmTake=taken))
        self.assertEqual(self.repair("--dry-run"), "")

    def test_existing_claim_in_other_terminal_blocks_mirror_and_offset(self):
        row = self.receipt("old", "same body")
        self.turn("one")
        self.user(row["text"])
        offset = self.path.stat().st_size
        self.mirror(row["text"])
        proof = codex_queue.repair_matches(self.home, [row])[row["id"]]
        for key in ("one", offset):
            claim = list(proof.taken)
            claim[2] = key
            ledger.save(self.home, dict(row, id="other", target="different", status="delivered",
                                        position=None, codexMark=None, confirmTake=claim))
            self.assertEqual(self.repair("--apply"), "")
        self.assertFalse(self.feed.exists())

    def test_replacement_regrowth_bad_boundary_partial_tail_and_corruption(self):
        for case in ("inode", "fingerprint", "boundary", "tail", "corrupt"):
            self.path = self.home / (case + ".jsonl")
            self.header()
            self.append("event_msg", type="before")
            row = self.receipt(case, "test " + case)
            self.user(row["text"])
            data = self.path.read_bytes()
            if case == "inode":
                other = self.path.with_suffix(".replacement")
                other.write_bytes(data)
                other.replace(self.path)
            elif case == "fingerprint":
                self.path.write_bytes(data.replace(b"before", b"edited"))
            elif case == "boundary":
                row["position"]["offset"] -= 1
                ledger.save(self.home, row)
            else:
                self.path.write_bytes(data + (b"{" if case == "tail" else b"broken\n"))
        self.assertEqual(self.repair("--apply"), "")
        self.assertFalse(self.feed.exists())

    def test_recheck_rejects_withdrawal_file_growth_or_conflict_after_scan(self):
        for case in ("withdraw", "append", "compete"):
            self.path = self.home / (case + ".jsonl")
            self.header()
            row = self.receipt(case, "post scan " + case)
            self.user(row["text"])
            proof = codex_queue.repair_matches(self.home, [row])[case]
            if case == "withdraw":
                ledger.save(self.home, dict(row, dismissed=True))
            elif case == "append":
                self.user(row["text"])
            else:
                ledger.save(self.home, dict(row, id="rival", target="another"))
            self.assertFalse(confirmation.record_take(self.home, row, proof.position, proof.taken, {}, repair=proof))
        self.assertFalse(self.feed.exists())

    def test_parallel_repair_writes_one_event_and_obeys_the_live_lock(self):
        row = self.receipt("parallel", "exact take")
        self.user(row["text"])
        mark = row["position"]
        command = [*self.command, "--cli", "codex", "--apply"]
        for lock in (ledger.terminal_lock_name(row, home=self.home), f"codex-take:{mark['dev']}:{mark['ino']}"):
            with ledger.sender_lock(self.home, lock, wait=0):
                blocked = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(blocked.returncode, 1)
                self.assertIn("lock busy", blocked.stderr)
                self.assertEqual(ledger.load(self.home, row["id"]), row)
        workers = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for _ in range(2)]
        results = [process.communicate(timeout=20) for process in workers]
        for process, (_, error) in zip(workers, results):
            if process.returncode:
                self.assertIn("lock busy", error)
        self.assertEqual("".join(out for out, _ in results), "parallel unconfirmed -> delivered\n")
        self.assertEqual(len(self.feed.read_text().splitlines()), 1)
        self.assertEqual(self.repair("--apply"), "")
