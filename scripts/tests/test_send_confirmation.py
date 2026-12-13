from datetime import datetime, timedelta, timezone
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from subprocess import CompletedProcess, run
from types import SimpleNamespace
from unittest.mock import Mock, patch
import uuid

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

import fleet_recall
import send_feed
from fleet_env import child_env
from sessions import confirmation_files, member_transcript, send_confirmation, terminal_receipts, transcript
from steward import delivery_retry


class PrivateTargetRecordTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.addCleanup(outside.cleanup)
        self.home = Path(private.name).resolve()
        self.outside = Path(outside.name).resolve()
        self.projects = self.outside / "projects"
        self.path = self.projects / "project" / "own.jsonl"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("")
        self.peer = self.path.with_name("peer.jsonl")
        self.peer.write_text("unrelated session\n")
        self.socket = self.home / "sock"
        self.tty = "/dev/ttys999"
        self.env = child_env(self.home, FLEET_TMUX_SOCKET=str(self.socket),
                             CLAUDE_CONFIG_DIR=str(self.outside))
        Path(self.env["FLEET_TABLE"]).write_text(json.dumps(
            {"seat": {"backend": "tmux", "session": "seat", "vendor": "claude", "agent_session": "peer"}}))
        self.start(patch.dict(os.environ, self.env, clear=True))
        pid = os.getpid()
        proc = member_transcript.fleet_import.Process(pid, pid, pid, self.tty, "started",
                                                      "/bin/claude", "claude")
        self.start(patch.object(member_transcript.fleet_import.Processes, "list", return_value=[proc]))
        self.tmux = self.start(patch.object(fleet_recall.Tmux, "call", autospec=True,
                                          side_effect=self.panes))
        self.opened = self.start(patch.object(confirmation_files, "descriptors",
                                            wraps=confirmation_files.descriptors))
        self.reads = self.start(patch.object(confirmation_files.os, "open", wraps=os.open))
        self.catalog = self.start(patch.object(member_transcript, "catalog_files"))
        self.assertIsNone(confirmation_files.private_path(self.home, self.path))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def panes(self, tmux, *args):
        self.assertEqual(Path(tmux.socket), self.socket)
        self.assertEqual(args[:3], ("list-panes", "-t", "=seat:"))
        return CompletedProcess(args, 0, "1|" + self.tty, "")

    def context(self):
        return fleet_recall.receipt_context(self.home, "tmux", "seat", "claude", self.tty)

    def record_reads(self):
        return [Path(call.args[0]) for call in self.reads.call_args_list
                if not isinstance(call.args[0], int) and Path(call.args[0]).is_relative_to(self.outside)]

    def test_private_pane_reads_its_open_record_and_confirms(self):
        body = "only the target receives this"
        project = self.directory_fixture("claude")
        project.mkdir(parents=True)
        self.path = project / "own.jsonl"
        with self.path.open("a", encoding="utf-8") as writer:
            context = self.context()
            self.assertEqual(context["binding"]["path"], str(self.path))
            prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", "claude",
                                                            body, "client", "private", context)
            with patch.dict(os.environ, {"FLEET_SEND_PREPARED": json.dumps(prepared)}):
                fleet_recall.record(self.home, "tmux", "seat", "claude", body, "client", "private",
                                    status="delivered", outcome="delivered")
            writer.write(json.dumps({"type": "user", "message": {"role": "user", "content": body}}) + "\n")
            writer.flush()
            self.assertEqual(fleet_recall.confirm("private", home=self.home), "delivered")
        row = fleet_recall.load(self.home, "private")
        self.assertEqual((row["stage"], row["evidence"]), ("delivered", "transcript"))
        paths = self.record_reads()
        self.assertGreaterEqual(paths.count(self.path), 2)
        self.assertNotIn(self.peer, paths)
        self.catalog.assert_not_called()

    def test_other_socket_is_refused_before_looking_at_any_file(self):
        with self.path.open("ab"), patch.dict(os.environ, {"FLEET_TMUX_SOCKET": str(self.outside / "sock")}):
            self.assertNotIn("path", self.context()["binding"])
        self.tmux.assert_not_called()
        self.opened.assert_not_called()
        self.assertEqual(self.record_reads(), [])
        self.catalog.assert_not_called()

    def test_target_without_an_open_record_cannot_fall_back_to_roster(self):
        self.assertNotIn("path", self.context()["binding"])
        self.opened.assert_called_once_with(os.getpid())
        self.assertEqual(self.record_reads(), [])
        self.catalog.assert_not_called()

    def directory_fixture(self, vendor):
        self.work = self.home / "work"
        self.work.mkdir()
        self.now = datetime.now().replace(microsecond=0)
        self.started = self.now - timedelta(seconds=10)
        self.start(patch.dict(os.environ, {"HOME": str(self.outside), "CLAUDE_CONFIG_DIR":
                                           str(self.outside / ".claude"), "CODEX_HOME": str(self.outside / ".codex")}))
        self.start(patch("sessions.iterm_process.process_codex_home", return_value=None))
        self.proc = member_transcript.fleet_import.Process(
            os.getpid(), os.getpid(), os.getpid(), self.tty, self.started.strftime("%a %b %d %H:%M:%S %Y"),
            "/bin/" + vendor, vendor)
        member_transcript.fleet_import.Processes.list.return_value = [self.proc]
        self.start(patch.object(member_transcript.fleet_import.Processes, "files",
                                return_value=(str(self.work), [])))
        Path(self.env["FLEET_TABLE"]).write_text(json.dumps(
            {"seat": {"backend": "tmux", "session": "seat", "vendor": vendor}}))
        if vendor == "claude":
            root = self.outside / ".claude" / "projects"
            slug = re.sub(r"[^A-Za-z0-9-]", "-", str(self.work))
            return root / slug
        self.rollouts = self.outside / ".codex" / "sessions"
        return self.rollouts

    def rollout(self, when, cwd, *, fat=False):
        sid = str(uuid.uuid4())
        folder = self.rollouts / when.strftime("%Y/%m/%d")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("rollout-" + when.strftime("%Y-%m-%dT%H-%M-%S") + "-" + sid + ".jsonl")
        payload = {"id": sid, "cwd": str(cwd), "instructions": "x" * (confirmation_files.HEAD_BYTES if fat else 8)}
        header = json.dumps({"type": "session_meta", "payload": payload}).encode() + b"\n"
        path.write_bytes(header + b'{"type":"irrelevant","payload":{}}\n')
        return path, len(header)

    def codex_context(self):
        return fleet_recall.receipt_context(self.home, "tmux", "seat", "codex", self.tty)

    def watch_header_reads(self):
        opened = os.fdopen
        counts = []

        @contextmanager
        def watch(*args, **kwargs):
            with opened(*args, **kwargs) as stream:
                yield stream
                if kwargs.get("buffering") == 0:
                    counts.append(stream.tell())

        self.start(patch.object(confirmation_files.os, "fdopen", side_effect=watch))
        return counts

    def test_claude_lists_only_the_new_private_project(self):
        project = self.directory_fixture("claude")
        peer = project.with_name("another-project")
        peer.mkdir(parents=True)
        (peer / "foreign.jsonl").write_text("unrelated")
        project.mkdir()
        own = project / "private.jsonl"
        own.touch()
        self.reads.reset_mock()
        with patch.object(confirmation_files, "directory", wraps=confirmation_files.directory) as dirs:
            bound = self.context()["binding"]
        self.assertEqual(bound["path"], str(own))
        dirs.assert_called_once_with(project)
        self.assertEqual(self.record_reads(), [project])
        self.catalog.assert_not_called()

    def test_claude_refuses_project_that_predates_target(self):
        project = self.directory_fixture("claude")
        project.mkdir(parents=True)
        (project / "old.jsonl").touch()
        later = self.now + timedelta(minutes=1)
        member_transcript.fleet_import.Processes.list.return_value = [
            type(self.proc)(**{**vars(self.proc), "started": later.strftime("%a %b %d %H:%M:%S %Y")})]
        with (project / "old.jsonl").open("a"), \
             patch.object(confirmation_files.os, "scandir", wraps=os.scandir) as scan:
            self.assertNotIn("path", self.context()["binding"])
        scan.assert_not_called()

    def test_codex_busy_polls_increment_the_match_without_reopening_candidates(self):
        self.directory_fixture("codex")
        old, _ = self.rollout(self.started - timedelta(seconds=1), self.work)
        _, peer_bytes = self.rollout(self.now - timedelta(seconds=1), self.outside)
        _, other_bytes = self.rollout(self.now - timedelta(seconds=2), self.projects)
        own, own_bytes = self.rollout(self.now - timedelta(seconds=3), self.work)
        counts = self.watch_header_reads()
        with patch.dict(os.environ, {"FLEET_DELIVERY_ID": "codex-native"}):
            context = self.codex_context()
        proof = context["recordProof"]
        self.assertEqual((context["mark"]["path"], proof["file"], proof["headersRead"]),
                         (str(own), own.name, 3))
        self.assertEqual(counts, [peer_bytes, other_bytes, own_bytes])
        self.assertNotIn(old.name, [call.args[0] for call in self.reads.call_args_list])
        self.assertNotIn("instructions", json.dumps(context))
        with patch.object(confirmation_files, "rollout_names", wraps=confirmation_files.rollout_names) as scan:
            prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", "codex",
                                                            "one input", "client", "codex-native", context)
            before = fleet_recall.receipt_context(self.home, "tmux", "seat", "codex", self.tty,
                                                  before=json.dumps(context))
            self.assertEqual(before["mark"], context["mark"])
            with patch.dict(os.environ, {"FLEET_SEND_PREPARED": json.dumps(prepared),
                                         "FLEET_RECEIPT_CONTEXT": json.dumps(context)}):
                fleet_recall.record(self.home, "tmux", "seat", "codex", "one input", "client",
                                    "codex-native", status="queued", outcome="queued")
            for seconds in (1, 4, 7, 30):
                self.assertEqual(fleet_recall.confirm("codex-native", home=self.home,
                                                     now=prepared["at"] + seconds * send_confirmation.SECOND), "queued")
            with own.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": "event_msg", "payload": {"type": "user_message",
                                                                         "message": "one input"}}) + "\n")
            self.assertEqual(fleet_recall.confirm("codex-native", home=self.home), "delivered")
        scan.assert_not_called()
        row = fleet_recall.load(self.home, "codex-native")
        self.assertEqual(row["evidence"], "transcript")
        self.assertEqual(row["recordProof"]["file"], own.name)
        self.assertEqual(row["recordProof"]["headersRead"], 3)
        self.assertEqual(counts, [peer_bytes, other_bytes, own_bytes])

    def test_codex_unmatched_names_stay_charged_across_attempts(self):
        self.directory_fixture("codex")
        peer, size = self.rollout(self.now - timedelta(seconds=1), self.outside)
        counts = self.watch_header_reads()
        with patch.dict(os.environ, {"FLEET_DELIVERY_ID": "same-delivery"}):
            first = self.codex_context()
            self.assertEqual(first["recordProof"]["readNames"], [peer.name])
            self.assertNotIn("mark", self.codex_context())
            self.assertEqual(counts, [size])
            own, own_size = self.rollout(self.now - timedelta(seconds=2), self.work)
            final = self.codex_context()
        self.assertEqual(counts, [size, own_size])
        self.assertEqual(final["recordProof"]["readNames"], [peer.name, own.name])
        self.assertEqual((final["recordProof"]["headersRead"], final["recordProof"]["file"]), (2, own.name))

    def test_codex_header_budget_spans_unmatched_attempts(self):
        self.directory_fixture("codex")
        for _ in range(19):
            self.rollout(self.now - timedelta(seconds=1), self.outside)
        counts = self.watch_header_reads()
        with patch.dict(os.environ, {"FLEET_DELIVERY_ID": "bounded"}):
            self.assertNotIn("mark", self.codex_context())
            self.rollout(self.now - timedelta(seconds=2), self.work)
            self.rollout(self.now - timedelta(seconds=3), self.work)
            final = self.codex_context()
        self.assertNotIn("mark", final)
        self.assertEqual((final["recordProof"]["result"], final["recordProof"]["headersRead"]),
                         ("candidate-limit", 19))
        self.assertEqual(len(counts), 19)

    def test_codex_deleted_match_settles_unconfirmed_without_a_search(self):
        self.directory_fixture("codex")
        own, _ = self.rollout(self.now - timedelta(seconds=1), self.work)
        context = self.codex_context()
        prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", "codex",
                                                        "one input", "client", "gone", context)
        with patch.dict(os.environ, {"FLEET_SEND_PREPARED": json.dumps(prepared),
                                     "FLEET_RECEIPT_CONTEXT": json.dumps(context)}):
            fleet_recall.record(self.home, "tmux", "seat", "codex", "one input", "client",
                                "gone", status="queued", outcome="queued")
        own.unlink()
        with patch.object(confirmation_files, "rollout_names") as scan, \
             patch.object(confirmation_files, "codex_header") as header:
            self.assertEqual(fleet_recall.confirm("gone", home=self.home), "unconfirmed")
        self.assertTrue(fleet_recall.load(self.home, "gone")["confirmStopped"])
        scan.assert_not_called()
        header.assert_not_called()

    def test_codex_cached_binding_surfaces_unexpected_type_error(self):
        self.directory_fixture("codex")
        own, _ = self.rollout(self.now - timedelta(seconds=1), self.work)
        context = self.codex_context()
        self.assertEqual(context["mark"]["path"], str(own))
        with patch.object(confirmation_files, "cached_rollout", side_effect=TypeError("incompatible call")), \
             self.assertRaisesRegex(TypeError, "incompatible call"):
            fleet_recall.receipt_context(self.home, "tmux", "seat", "codex", self.tty,
                                         before=json.dumps(context))

    def test_codex_invalid_cached_path_stops_without_a_search(self):
        self.directory_fixture("codex")
        own, _ = self.rollout(self.now - timedelta(seconds=1), self.work)
        context = self.codex_context()
        self.assertEqual(context["mark"]["path"], str(own))
        ledger = self.home / ".send-queue" / (context["lookupId"] + ".rollout")
        proof = json.loads(ledger.read_text())
        proof["match"]["path"] = []
        ledger.write_text(json.dumps(proof))
        with patch.object(confirmation_files, "rollout_names") as scan, \
             patch.object(confirmation_files, "codex_header") as header:
            rebound = fleet_recall.receipt_context(self.home, "tmux", "seat", "codex", self.tty,
                                                  before=json.dumps(context))
        self.assertNotIn("mark", rebound)
        self.assertNotIn("path", rebound["binding"])
        scan.assert_not_called()
        header.assert_not_called()

    def test_codex_candidate_overflow_falls_back_to_screen(self):
        self.directory_fixture("codex")
        for _ in range(21):
            self.rollout(self.now - timedelta(seconds=1), self.work)
        counts = self.watch_header_reads()
        context = self.codex_context()
        self.assertNotIn("mark", context)
        self.assertEqual(context["recordProof"]["result"], "candidate-limit")
        self.assertEqual(counts, [])
        prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", "codex",
                                                        "one input", "client", "overflow", context)
        self.assertIsNone(prepared["position"])
        self.assertEqual(fleet_recall.load(self.home, "overflow")["evidence"], "screen")

    def test_codex_oversized_head_is_never_read_past_limit(self):
        self.directory_fixture("codex")
        self.rollout(self.now - timedelta(seconds=1), self.work, fat=True)
        counts = self.watch_header_reads()
        context = self.codex_context()
        self.assertNotIn("mark", context)
        self.assertEqual(context["recordProof"]["headersRead"], 1)
        self.assertEqual(counts, [confirmation_files.HEAD_BYTES])

    def test_production_binding_skips_the_private_lookup(self):
        self.directory_fixture("codex")
        self.rollout(self.now - timedelta(seconds=1), self.work)
        with patch.object(confirmation_files.isolation_guard, "is_test_instance", return_value=False), \
             patch.object(member_transcript, "active_record", return_value=None) as normal, \
             patch.object(confirmation_files, "target_record") as private:
            self.assertNotIn("recordProof", self.codex_context())
        normal.assert_called_once()
        private.assert_not_called()

    def test_iterm_tty_is_resolved_by_exact_id_without_sdk(self):
        sid = str(uuid.uuid4())
        response = CompletedProcess([], 0, self.tty + "\n", "")
        with patch.object(confirmation_files.importlib.util, "find_spec", return_value=None), \
             patch.object(confirmation_files.subprocess, "run", return_value=response) as script:
            self.assertEqual(confirmation_files.iterm_tty(sid), self.tty)
        args, kwargs = script.call_args
        self.assertEqual(args[0], ["/usr/bin/osascript", "-", sid])
        self.assertIn("if (id of s) is item 1 of argv then return tty of s", kwargs["input"])


class SendConfirmationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.path = self.home / "current.jsonl"
        self.path.touch()
        self.session = "current"
        self.vendor = "claude"
        self.at = 5 * send_confirmation.SECOND
        env = child_env(self.home, FLEET_TMUX_SOCKET=str(self.home / "sock"))
        self.table = Path(env["FLEET_TABLE"])
        self.table.write_text(json.dumps({"seat": {"backend": "tmux", "session": "seat",
                                                  "agent_session": self.session}}))
        environment = patch.dict(os.environ, env)
        environment.start()
        self.addCleanup(environment.stop)
        probe = patch.object(member_transcript, "active_record", side_effect=lambda *a, **kw: (self.vendor, self.path))
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def append(self, row):
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    def user(self, text):
        if self.vendor == "codex":
            return {"type": "event_msg", "payload": {"type": "user_message", "message": text}}
        return {"type": "user", "message": {"role": "user", "content": text}}

    def submit(self, ident, text, result="delivered"):
        context = fleet_recall.receipt_context(self.home, "tmux", "seat", self.vendor, None)
        with patch.object(fleet_recall.time, "time_ns", return_value=self.at):
            prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", self.vendor,
                                                        text, "client", ident, context)
            row = fleet_recall.load(self.home, ident)
            self.assertEqual(row["position"]["offset"], self.path.stat().st_size)
            self.assertNotIn("stage", row)
            env = {"FLEET_RECEIPT_CONTEXT": json.dumps(context), "FLEET_SEND_PREPARED": json.dumps(prepared)}
            with patch.dict(os.environ, env):
                fleet_recall.record(self.home, "tmux", "seat", self.vendor, text, "client",
                                    ident, status=result, outcome=result)
        return fleet_recall.load(self.home, ident)

    def confirm(self, ident, elapsed):
        return fleet_recall.confirm(ident, home=self.home, now=self.at + elapsed * send_confirmation.SECOND)

    def pasted_sample(self):
        fixtures = Path(__file__).resolve().parent / "fixtures"
        text = (fixtures / "claude-pasted-text.txt").read_text()
        enqueue, card, remove, user = map(json.loads, (fixtures / "claude-pasted-wrapper.jsonl").read_text().splitlines())
        for event in (enqueue, card, card["attachment"], remove, user):
            event["timestamp"] = datetime.fromtimestamp(event.pop("timestamp_ms") / 1000, timezone.utc).isoformat()
        self.at = transcript.iso_ns(card["timestamp"]) - 1
        return text, enqueue, card, remove, user

    def test_pasted_user_turn_confirms_direct_submission(self):
        text, _, _, _, user = self.pasted_sample()
        self.at = transcript.iso_ns(user["timestamp"]) - 1
        self.append(user)
        row = self.submit("pasted-direct", text)
        self.assertEqual(self.confirm(row["id"], 2), "written")
        self.append(user)
        self.assertEqual(self.confirm(row["id"], 3), "delivered")

    def test_claude_user_turn_ignores_injected_blocks_before_matching(self):
        text, _, _, _, user = self.pasted_sample()
        for label, body in (("plain", text), ("pasted", user["message"]["content"])):
            with self.subTest(label=label):
                row = self.submit(f"injected-{label}", text)
                self.append(self.user("<system-reminder>before</system-reminder>\n" + body
                                      + "\n<environment_context>after</environment_context>"))
                self.assertEqual(self.confirm(row["id"], 2), "delivered")

    def test_claude_confirms_one_missing_final_lf_and_literal_wrapper_text(self):
        text, _, _, _, user = self.pasted_sample()
        self.submit("pasted-final-lf", text + "\n")
        self.append(user)
        self.assertEqual(self.confirm("pasted-final-lf", 2), "delivered")
        self.submit("plain-final-lf", text + "\n")
        self.append(self.user(text))
        self.assertEqual(self.confirm("plain-final-lf", 2), "delivered")
        self.submit("literal-tags", user["message"]["content"])
        self.append(user)
        self.assertEqual(self.confirm("literal-tags", 2), "delivered")

    def test_pasted_queue_cue_and_card_before_remove_across_polls(self):
        text, enqueue, card, remove, _ = self.pasted_sample()
        row = self.submit("pasted-cue", text)
        repeat = self.submit("pasted-repeat", text, "queued")
        self.append(enqueue)
        self.assertEqual(self.confirm(row["id"], 1), "written")
        offset = self.path.stat().st_size
        self.append(card)
        self.assertEqual(self.confirm(row["id"], 2), "queued")
        self.assertEqual(self.confirm(row["id"], 60), "queued")
        self.append({**remove, "commandUuid": "another-command"})
        self.append({**remove, "deliveryId": "another-delivery"})
        self.assertEqual(self.confirm(row["id"], 61), "queued")
        self.append(remove)
        self.assertEqual(self.confirm(row["id"], 62), "delivered")
        landed = fleet_recall.load(self.home, row["id"])
        self.assertEqual(landed["confirmTake"][2], offset)
        self.assertNotIn("claudeCards", landed["position"])
        self.assertEqual(self.confirm(repeat["id"], 62), "queued")

    def test_pasted_remove_then_card_confirms_timed_out_queue(self):
        text, enqueue, card, remove, _ = self.pasted_sample()
        row = self.submit("pasted-late", text, "queued")
        self.append(enqueue)
        self.append(remove)
        watch = send_confirmation.WATCH_SECONDS
        self.assertEqual(self.confirm(row["id"], watch), "unconfirmed")
        self.assertTrue(fleet_recall.load(self.home, row["id"])["queueTimedOut"])
        attachment = card["attachment"]
        older = datetime.fromisoformat(attachment["timestamp"]) - timedelta(seconds=1)
        self.append({**card, "attachment": {**attachment, "timestamp": older.isoformat()}})
        self.assertEqual(self.confirm(row["id"], watch + 30), "unconfirmed")
        self.append(card)
        self.assertEqual(self.confirm(row["id"], watch + 60), "delivered")

    def test_pasted_repair_previews_existing_receipt_at_eof(self):
        text, enqueue, card, remove, _ = self.pasted_sample()
        row = self.submit("pasted-repair", text, "queued")
        for item in enqueue, card, remove:
            self.append(item)
        row["position"].update(next=self.path.stat().st_size, claudeRemoves={})
        fleet_recall.save(self.home, row)
        self.assertEqual(self.repair("--dry-run").splitlines(), ["pasted-repair queued -> delivered"])
        self.assertEqual(fleet_recall.load(self.home, row["id"]), row)
        self.assertEqual(self.confirm(row["id"], 4), "delivered")

    def test_legacy_receipt_needs_the_exact_pasted_body(self):
        text, enqueue, _, _, user = self.pasted_sample()
        self.at = transcript.iso_ns(user["timestamp"]) - 1
        short = self.submit("legacy-pasted-short", text.splitlines()[0], "queued")
        exact = self.submit("legacy-pasted-exact", text, "queued")
        for row in short, exact:
            fleet_recall.save(self.home, dict(row, position=None))
        self.append(enqueue)
        self.append({**enqueue, "operation": "dequeue"})
        self.append(user)
        self.append({**enqueue, "operation": "popAll", "content": ""})
        self.assertEqual(transcript.queue_lifted(self.path), [])
        terminal_receipts.settle_member(self.home, exact, "seat", [self.path], lambda: None)
        self.assertEqual(fleet_recall.load(self.home, exact["id"])["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.home, short["id"])["status"], "queued")

    def test_invalid_pasted_inputs_do_not_queue_or_confirm(self):
        text, _, card, remove, user = self.pasted_sample()
        wrapped = user["message"]["content"]
        invalid = {
            "nested": wrapped.replace(text, wrapped),
            "mismatched": wrapped.replace('</pasted_content id="ae1a">', '</pasted_content id="a91a">'),
            "nonhex": wrapped.replace("ae1a", "zzzz"),
            "short-id": wrapped.replace("ae1a", "ae1"),
            "long-id": wrapped.replace("ae1a", "ae1aa"),
            "uppercase-id": wrapped.replace("ae1a", "AE1A"),
            "crlf": wrapped.replace("\n", "\r\n"),
            "extra-outside": wrapped + "\nextra",
            "injected-and-extra-outside": "<system-reminder>hidden</system-reminder>\nextra\n" + wrapped,
            "whitespace-outside": "\n" + wrapped,
            "trailing-whitespace-outside": wrapped + "\n",
            "extra-inside": wrapped.replace(text, text + " extra"),
            "prefix-inside": wrapped.replace(text, text.splitlines()[0]),
            "changed-whitespace": wrapped.replace(text, text.replace("\n", " ")),
        }
        for label, bad in invalid.items():
            with self.subTest(label=label):
                row = self.submit(f"pasted-{label}", text)
                self.append(self.user(bad))
                self.append({**card, "attachment": {**card["attachment"], "prompt": bad}})
                self.append(remove)
                self.assertEqual(self.confirm(row["id"], 2), "written")
                queued = self.submit(f"pasted-remove-{label}", text, "queued")
                self.append({**remove, "content": bad})
                self.append(card)
                self.assertEqual(self.confirm(queued["id"], 3), "queued")

    def test_written_delivered_and_feed_keep_legacy_status(self):
        self.append(self.user("previous user line"))
        row = self.submit("first", "first real message")
        self.assertEqual((row["status"], row["stage"], row["evidence"]), ("delivered", "written", "transcript"))
        self.assertEqual(len(row["attempts"]), 1)
        self.assertEqual(row["attempts"][0]["result"], "delivered")
        self.assertEqual(self.confirm("first", 2), "written")
        self.append(self.user("first real message"))
        self.assertEqual(self.confirm("first", 4), "delivered")
        feed = send_feed.feed(self.home, "0")["events"]
        self.assertEqual([(event["status"], event["stage"]) for event in feed],
                         [("delivered", "written"), ("delivered", "delivered")])

    def test_private_socket_alias_waits_for_the_sender_lock(self):
        alias = self.home / "alias"
        alias.symlink_to(self.home.resolve(), target_is_directory=True)
        text = "input from the sender holding the lock"
        with patch.dict(os.environ, {"FLEET_TMUX_SOCKET": str(alias / "sock")}):
            row = self.submit("private-alias", text)
        self.assertEqual(row["socket"], str(alias / "sock"))
        self.append(self.user(text))
        canonical = self.home.resolve() / "sock"
        with fleet_recall.sender_lock(self.home, f"tmux:{canonical}:seat", wait=0):
            self.assertEqual(self.confirm("private-alias", 2), "written")
        self.assertEqual(self.confirm("private-alias", 4), "delivered")

    def test_60_seconds_then_late_record_can_deliver(self):
        self.submit("late", "user text that lands late")
        self.assertEqual(self.confirm("late", 59), "written")
        self.assertEqual(self.confirm("late", 60), "unconfirmed")
        self.append(self.user("unrelated input"))
        self.assertEqual(self.confirm("late", 90), "unconfirmed")
        self.assertEqual(fleet_recall.load(self.home, "late")["position"]["next"], self.path.stat().st_size)
        self.append(self.user("user text that lands late"))
        self.assertEqual(self.confirm("late", 120), "delivered")

    def test_late_confirmation_stops_after_two_hours(self):
        self.submit("expired", "this should expire")
        self.assertEqual(self.confirm("expired", 60), "unconfirmed")
        self.append(self.user("this should expire"))
        self.assertEqual(self.confirm("expired", 60 + send_confirmation.WATCH_SECONDS), "unconfirmed")
        self.assertTrue(fleet_recall.load(self.home, "expired")["confirmStopped"])

    def test_claude_human_attachment_queues_and_outlasts_60_seconds(self):
        text = "claude waiting input"
        self.submit("cli", text)
        self.append({"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt",
                                                            "origin": {"kind": "tool"}, "prompt": text}})
        self.assertEqual(self.confirm("cli", 2), "written")
        prompt = "<system-reminder>queued metadata</system-reminder>\n  claude waiting\ninput  "
        self.append({"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt",
                                                            "origin": {"kind": "human"}, "prompt": prompt}})
        self.assertEqual(self.confirm("cli", 3), "queued")
        self.assertEqual(fleet_recall.load(self.home, "cli")["queue"], "cli")
        self.assertEqual(self.confirm("cli", 90), "queued")
        self.append(self.user(text))
        self.assertEqual(self.confirm("cli", 91), "delivered")

    def append_claude_queue(self, text, *, reason="absorbed_mid_turn", attachment=True):
        # The card is appended after remove, but carries the pre-enqueue clock.
        command, delivery = f"{text}-command", f"{text}-delivery"
        self.append({"type": "queue-operation", "operation": "enqueue", "content": text,
                     "timestamp": "1970-01-01T00:00:05.045Z"})
        remove = {"type": "queue-operation", "operation": "remove", "content": text,
                  "timestamp": "1970-01-01T00:00:12.329Z", "commandUuid": command,
                  "deliveryId": delivery}
        if reason is not None:
            remove["reason"] = reason
        self.append(remove)
        card = {"type": "attachment", "timestamp": "1970-01-01T00:00:05.008Z", "isSidechain": False,
                "attachment": {"type": "queued_command", "source_uuid": command,
                               "delivery_id": delivery, "commandMode": "prompt",
                               "timestamp": "1970-01-01T00:00:05.008Z", "humanTurn": True,
                               "origin": {"kind": "human"}, "prompt": text}}
        if attachment:
            self.append(card)
        return card

    def test_absorbed_queue_delivers_after_consumer_reaches_eof(self):
        text = "占位句09"
        self.append(self.user("占位旧句"))
        row = self.submit("absorbed-eof", text, "queued")
        self.append_claude_queue(text)
        row["bodyHash"] = "opaque-sender-hash"
        row["position"]["next"] = self.path.stat().st_size
        fleet_recall.save(self.home, row)

        self.assertEqual(self.confirm(row["id"], 20), "delivered")
        landed = fleet_recall.load(self.home, row["id"])
        self.assertEqual((landed["status"], landed["stage"], landed["evidence"]),
                         ("delivered", "delivered", "transcript"))
        self.assertNotIn("queue", landed)
        self.assertEqual(landed["position"]["next"], row["position"]["next"])
        self.assertEqual(landed["confirmTake"][:2], [row["position"]["dev"], row["position"]["ino"]])
        self.assertEqual([event["stage"] for event in send_feed.feed(self.home, "0")["events"]],
                         ["queued", "delivered"])

    def test_absorbed_queue_card_can_arrive_on_a_later_poll(self):
        text = "占位句07"
        first = self.submit("absorbed-first", text, "queued")
        second = self.submit("absorbed-second", text, "queued")
        card = self.append_claude_queue(text, attachment=False)
        self.assertEqual(self.confirm(first["id"], 8), "queued")
        self.assertEqual(fleet_recall.load(self.home, first["id"])["position"]["next"], self.path.stat().st_size)
        wrong = {**card, "attachment": {**card["attachment"], "delivery_id": "different-delivery"}}
        self.append(wrong)
        self.assertEqual(self.confirm(first["id"], 9), "queued")
        self.append(card)
        self.assertEqual(self.confirm(first["id"], 10), "delivered")
        self.assertEqual(self.confirm(second["id"], 10), "queued")

    def test_remove_without_delivery_reason_is_recalled(self):
        text = "占位撤回句"
        row = self.submit("removed", text, "queued")
        # Check both readers: the position-based poll cannot report a take,
        # and the existing recall reader still recalls a legacy receipt.
        legacy = dict(row, id="legacy-removed", position=None)
        fleet_recall.save(self.home, legacy)
        self.append_claude_queue(text, reason=None)
        self.assertEqual(self.confirm(row["id"], 20), "queued")
        terminal_receipts.settle_member(self.home, row, "seat", [self.path], lambda: None)
        recalled = fleet_recall.load(self.home, legacy["id"])
        self.assertEqual((recalled["status"], recalled["reason"]), ("recalled", "removed-from-queue"))
        self.assertNotIn("confirmTake", recalled)

    def repair(self, *mode):
        command = [sys.executable, str(SCRIPTS / "fleet-repair-claude-queue.py"), "--fleet-home", str(self.home)]
        return run([*command, *mode], capture_output=True, text=True, check=True).stdout

    def repair_sample(self, ident, text, attempt, events):
        self.path = self.home / f"{ident}.jsonl"
        self.path.touch()
        row = self.submit(ident, text, "queued" if attempt == "queued" else "delivered")
        for event in events:
            self.append(event)
        row.update(status="unconfirmed", stage="unconfirmed", confirmStopped=True)
        row.pop("queue", None)
        row["attempts"][0]["result"] = attempt
        row["position"]["next"] = self.path.stat().st_size
        fleet_recall.save(self.home, row)
        return row

    def test_repair_matches_a_b_c_d_after_the_poll_has_stopped(self):
        text, enqueue, card, remove, _ = self.pasted_sample()
        wrapped = card["attachment"]["prompt"]
        before = {}
        examples = (
            ("repair-a", "delivered", text, wrapped),
            ("repair-b-one-lf", "queued", text + "\n", wrapped),
            ("repair-b-two-lf", "delivered", text + "\n\n", wrapped.replace(text, text + "\n")),
            ("repair-c", "delivered", text + "\n", text),
            ("repair-c-folded", "delivered", text, "  " + text.replace("\n", " ") + "  "),
            ("repair-d", "interrupted", text, text),
            ("repair-user-literal-tags", "delivered", wrapped, wrapped),
        )
        for ident, attempt, receipt, body in examples:
            events = ({**enqueue, "content": body}, {**remove, "content": body},
                      {**card, "attachment": {**card["attachment"], "prompt": body}})
            before[ident] = self.repair_sample(ident, receipt, attempt, events)
        feed = send_feed.feed(self.home, "0")
        expected = [f"{ident} unconfirmed -> delivered" for ident in before]
        self.assertEqual(self.repair("--dry-run").splitlines(), expected)
        self.assertEqual({ident: fleet_recall.load(self.home, ident) for ident in before}, before)
        self.assertEqual(send_feed.feed(self.home, "0"), feed)
        self.assertEqual(self.repair("--apply").splitlines(), expected)
        for ident, row in before.items():
            landed = fleet_recall.load(self.home, ident)
            self.assertEqual(landed["status"], "delivered")
            self.assertEqual(landed["attempts"], row["attempts"])
        self.assertEqual(self.repair("--apply"), "")

    def test_repair_rejects_incomplete_ambiguous_or_claimed_evidence(self):
        text, enqueue, card, remove, _ = self.pasted_sample()
        ordered = (enqueue, remove, card)
        wrapped = card["attachment"]["prompt"]
        prefix = text.splitlines()[0]
        before = {}
        cases = (
            ("two-extra-lf", text + "\n\n", ordered),
            ("space", text + " ", ordered),
            ("plain-prefix", prefix, ({**enqueue, "content": prefix}, {**remove, "content": prefix},
             {**card, "attachment": {**card["attachment"], "prompt": text}})),
            ("mismatched", text, (enqueue, {**remove, "content": wrapped.replace('id="ae1a">\n', 'id="ae2a">\n')}, card)),
            ("nested", text, (enqueue, {**remove, "content": wrapped.replace(text, wrapped)}, card)),
            ("outside", text, (enqueue, remove, {**card, "attachment": {**card["attachment"], "prompt": wrapped + "外"}})),
            ("command", text, (enqueue, {**remove, "commandUuid": "different-command"}, card)),
            ("delivery", text, (enqueue, {**remove, "deliveryId": "different-delivery"}, card)),
            ("tool", text, (enqueue, remove, {**card, "attachment": {**card["attachment"], "origin": {"kind": "tool"}}})),
            ("wrong-order", text, (enqueue, card, remove)),
            ("missing-enqueue", text, (remove, card)),
            ("wrong-enqueue", text, ({**enqueue, "content": "unrelated"}, remove, card)),
            ("ambiguous", text, (*ordered, card)),
            ("bookmark", text, ordered),
            ("time", text, ordered),
            ("changed-file", text, ordered),
            ("claimed", text, ordered),
        )
        for label, receipt, events in cases:
            ident = f"repair-no-{label}"
            row = self.repair_sample(ident, receipt, "delivered", events)
            mark = row["position"]
            if label == "bookmark":
                mark["offset"] = mark["next"]
            elif label == "time":
                row["at"] += 2
            elif label == "changed-file":
                changed = self.path.with_suffix(".new")
                changed.write_bytes(self.path.read_bytes())
                changed.replace(self.path)
                self.assertNotEqual(self.path.stat().st_ino, mark["ino"])
            elif label == "claimed":
                card_offset = sum(map(len, self.path.read_bytes().splitlines(keepends=True)[:2]))
                fleet_recall.save(self.home, dict(row, id="other-receipt", status="delivered", stage="delivered",
                                                target="old-seat", confirmTake=[mark["dev"], mark["ino"],
                                                                               card_offset, "old-paste-hash"]))
            fleet_recall.save(self.home, row)
            before[ident] = row
        self.assertEqual(self.repair("--dry-run"), "")
        self.assertEqual(self.repair("--apply"), "")
        self.assertEqual({ident: fleet_recall.load(self.home, ident) for ident in before}, before)

    def test_repair_previews_then_applies_one_take_and_is_idempotent(self):
        first = self.submit("repair-first", "占位句09", "queued")
        second = self.submit("repair-second", first["text"], "queued")
        self.append_claude_queue(first["text"])
        first["position"]["next"] = self.path.stat().st_size
        fleet_recall.save(self.home, first)
        before_feed = send_feed.feed(self.home, "0")
        expected = "repair-first queued -> delivered\n"
        self.assertEqual(self.repair(), expected)
        self.assertEqual(self.repair("--dry-run"), expected)
        self.assertEqual(fleet_recall.load(self.home, first["id"]), first)
        self.assertEqual(send_feed.feed(self.home, "0"), before_feed)
        self.assertEqual(self.repair("--apply"), expected)
        self.assertEqual(fleet_recall.load(self.home, first["id"])["stage"], "delivered")
        self.assertEqual(fleet_recall.load(self.home, second["id"])["stage"], "queued")
        self.assertEqual(self.repair("--apply"), "")
        self.assertEqual([event["stage"] for event in send_feed.feed(self.home, "0")["events"]],
                         ["queued", "queued", "delivered"])

    def test_repair_recovers_timed_out_native_queue_receipts(self):
        watch = send_confirmation.WATCH_SECONDS
        expired = self.submit("repair-expired", "占位句U1", "queued")
        legacy = self.submit("repair-legacy-late", "占位句U2", "queued")
        copy = self.submit("repair-queued-copy", expired["text"], "queued")
        for row in (expired, legacy):
            self.assertEqual(self.confirm(row["id"], watch), "unconfirmed")
        self.assertEqual(self.confirm(expired["id"], 2 * watch), "unconfirmed")
        for row in (expired, legacy):
            self.append_claude_queue(row["text"])
        stopped = fleet_recall.load(self.home, expired["id"])
        self.assertTrue(stopped["confirmStopped"])
        self.assertNotIn("queue", stopped)
        old = fleet_recall.load(self.home, legacy["id"])
        old.pop("queueTimedOut", None)
        fleet_recall.save(self.home, old)
        stopped["position"]["next"] = self.path.stat().st_size
        fleet_recall.save(self.home, stopped)

        expected = "repair-expired unconfirmed -> delivered\nrepair-legacy-late unconfirmed -> delivered\n"
        self.assertEqual(self.repair("--dry-run"), expected)
        self.assertEqual(fleet_recall.load(self.home, expired["id"]), stopped)
        self.assertEqual(fleet_recall.load(self.home, legacy["id"]), old)
        self.assertEqual(self.repair("--apply"), expected)
        for row in (expired, legacy):
            landed = fleet_recall.load(self.home, row["id"])
            self.assertEqual((landed["status"], landed["stage"]), ("delivered", "delivered"))
            self.assertIn("confirmTake", landed)
        self.assertEqual(fleet_recall.load(self.home, copy["id"])["status"], "queued")
        self.assertEqual(self.repair("--apply"), "")

    def test_repair_skips_idle_timeouts_and_unproved_stops(self):
        watch = send_confirmation.WATCH_SECONDS
        idle = self.submit("repair-idle", "占位空闲句")
        early = self.submit("repair-moved-early", "占位提前换会话", "queued")
        moved = self.submit("repair-moved-late", "占位稍晚换会话", "queued")
        self.assertEqual(self.confirm(idle["id"], send_confirmation.IDLE_SECONDS), "unconfirmed")
        original = self.path
        self.path = self.home / "other.jsonl"
        self.path.touch()
        self.assertEqual(self.confirm(early["id"], 5212), "unconfirmed")
        self.assertEqual(self.confirm(moved["id"], watch + 1), "unconfirmed")
        self.path = original
        # An unconfirmed idle user turn alone cannot prove an absorbed queue take.
        self.append(self.user(idle["text"]))
        self.append(self.user(early["text"]))
        self.append(self.user(moved["text"]))
        before = {row["id"]: fleet_recall.load(self.home, row["id"]) for row in (idle, early, moved)}
        self.assertTrue(before[early["id"]]["confirmStopped"])
        self.assertTrue(before[moved["id"]]["confirmStopped"])
        self.assertEqual(self.repair("--dry-run"), "")
        self.assertEqual(self.repair("--apply"), "")
        self.assertEqual({ident: fleet_recall.load(self.home, ident) for ident in before}, before)

    def test_repair_checks_bound_proof_after_early_confirmation_stop(self):
        other = self.home / "other.jsonl"
        other.touch()
        cases = (
            ("repair-absorbed", "absorbed_mid_turn", False),
            ("repair-removed", "cancelled", False),
            ("repair-replaced", "absorbed_mid_turn", True),
        )
        before = {}
        for ident, reason, replaced in cases:
            log = self.home / f"{ident}.jsonl"
            log.touch()
            self.path = log
            text = f"占位句 {ident}"
            self.submit(ident, text, "queued")
            self.path = other
            self.assertEqual(self.confirm(ident, 5212), "unconfirmed")
            stopped = fleet_recall.load(self.home, ident)
            self.assertTrue(stopped["confirmStopped"])
            self.assertNotIn("queueTimedOut", stopped)
            before[ident] = stopped

            if replaced:
                replacement = log.with_suffix(".tmp")
                replacement.touch()
                replacement.replace(log)
                self.assertNotEqual(log.stat().st_ino, stopped["position"]["ino"])
            self.path = log
            self.append_claude_queue(text, reason=reason)

        expected = "repair-absorbed unconfirmed -> delivered\n"
        self.assertEqual(self.repair("--dry-run"), expected)
        self.assertEqual({ident: fleet_recall.load(self.home, ident) for ident in before}, before)
        self.assertEqual(self.repair("--apply"), expected)
        landed = fleet_recall.load(self.home, "repair-absorbed")
        self.assertEqual((landed["status"], landed["stage"]), ("delivered", "delivered"))
        self.assertIn("confirmTake", landed)
        for ident in ("repair-removed", "repair-replaced"):
            self.assertEqual(fleet_recall.load(self.home, ident), before[ident])

    def test_absorbed_queue_can_deliver_in_the_late_window(self):
        watch = send_confirmation.WATCH_SECONDS
        row = self.submit("absorbed-in-late-window", "占位迟到句", "queued")
        card = self.append_claude_queue(row["text"], attachment=False)
        self.assertEqual(self.confirm(row["id"], watch), "unconfirmed")
        self.assertNotIn("queue", fleet_recall.load(self.home, row["id"]))
        self.append(card)
        self.assertEqual(self.confirm(row["id"], watch + send_confirmation.LATE_POLL_SECONDS), "delivered")

    def test_queue_expiry_and_session_change_stop_late_confirmation(self):
        self.submit("busy", "busy user input", "queued")
        self.assertEqual(self.confirm("busy", 120), "queued")
        self.assertEqual(self.confirm("busy", send_confirmation.WATCH_SECONDS), "unconfirmed")
        self.submit("moved", "must not read old session", "queued")
        self.append(self.user("must not read old session"))
        self.path = self.home / "new.jsonl"
        self.path.touch()
        self.assertEqual(self.confirm("moved", 2), "unconfirmed")
        self.assertTrue(fleet_recall.load(self.home, "moved")["confirmStopped"])

    def test_half_lines_and_soft_wrap_are_checked_from_send_position(self):
        text = "complete user message"
        raw = json.dumps(self.user(text))
        self.path.write_text(raw[:15], encoding="utf-8")
        self.submit("line", text)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(raw[15:] + "\n")
            handle.write(json.dumps(self.user("  complete\nuser message  ")))
        self.assertEqual(self.confirm("line", 1), "written")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("\n")
        self.assertEqual(self.confirm("line", 2), "delivered")

    def test_only_the_literal_file_reference_and_a_user_turn_count(self):
        self.vendor = "codex"
        full = "long original " * 100
        reference = "完整读 /fixture/handoff.txt 照做。"
        with patch.object(fleet_recall, "verified_send_mark", return_value=True):
            self.submit("pointer", reference)
        self.append(self.user(full))
        self.append({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                          "content": [{"type": "text", "text": reference}]}})
        self.assertEqual(self.confirm("pointer", 1), "written")
        self.append(self.user(reference))
        self.assertEqual(self.confirm("pointer", 2), "delivered")

    def test_one_user_event_does_not_confirm_two_identical_receipts(self):
        self.submit("earlier", "same user text")
        self.submit("later", "same user text")
        self.append(self.user("same user text"))
        self.assertEqual(self.confirm("earlier", 2), "delivered")
        self.assertEqual(self.confirm("later", 2), "written")
        self.append(self.user("same user text"))
        self.assertEqual(self.confirm("later", 3), "delivered")

    def codex_send(self, ident, text="same input"):
        self.vendor = "codex"
        with patch.object(fleet_recall, "verified_send_mark", return_value=True):
            row = self.submit(ident, text)
        row["target"] = "pane-" + ident
        fleet_recall.save(self.home, row)
        return row

    def confirm_codex(self, row, elapsed=1):
        with patch.object(terminal_receipts, "binding", return_value=row["sessionBinding"]):
            return self.confirm(row["id"], elapsed)

    def codex_mirror(self, text):
        return {"type": "response_item", "payload": {"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": text}]}}

    def codex_submitted(self, row):
        with patch.object(terminal_receipts, "binding", return_value=row["sessionBinding"]):
            return send_confirmation.submitted_input(self.home, {"id": row["id"], "position": row["position"]})

    def test_codex_same_text_followup_and_input_before_next_start(self):
        for boundary in ("agent_message", "task_complete", "turn_complete"):
            with self.subTest(boundary=boundary):
                self.path = self.home / (boundary + ".jsonl")
                self.append({"type": "session_meta", "payload": {"id": "sess-A"}})
                self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "T1"}})
                first = self.codex_send(boundary + "-first", "继续")
                self.append(self.user("继续"))
                if boundary == "agent_message":
                    self.append(self.codex_mirror("继续"))
                self.assertEqual(self.confirm_codex(first), "delivered")
                self.append({"type": "event_msg", "payload": {"type": boundary, "turn_id": "T1"}})
                if boundary != "agent_message":
                    self.append({"type": "turn_context", "payload": {}})
                second = self.codex_send(boundary + "-second", "继续")
                if boundary == "agent_message":
                    self.append(self.user("继续"))
                self.append(self.codex_mirror("继续"))
                self.assertEqual((self.codex_submitted(second), self.confirm_codex(second),
                                  self.confirm_codex(second, 65)), (True, "delivered", "delivered"))
                mark = fleet_recall.load(self.home, second["id"])["position"]
                self.assertIsNone(mark["turn"])
                self.assertEqual(mark["codexOffsets"][0], second["position"]["offset"])

    def test_codex_new_offsets_with_same_turn_and_digest_allow_two_occurrences(self):
        first = self.codex_send("two-first")
        second = self.codex_send("two-second")
        self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "T1"}})
        self.append(self.user("same input"))
        self.append(self.codex_mirror("same input"))
        self.assertEqual(self.confirm_codex(first), "delivered")
        self.assertEqual(self.confirm_codex(second), "written")
        self.append(self.user("same input"))
        self.append(self.codex_mirror("same input"))
        self.assertEqual(self.confirm_codex(second), "delivered")
        a, b = (fleet_recall.load(self.home, r["id"]) for r in (first, second))
        self.assertEqual(a["confirmTake"], b["confirmTake"])
        self.assertTrue(set(a["position"]["codexOffsets"]).isdisjoint(b["position"]["codexOffsets"]))

    def test_codex_no_turn_interleaved_mirror_is_only_one_input(self):
        for split, gap in ((False, 1), (True, 8)):
            with self.subTest(split=split, gap=gap):
                self.path = self.home / f"interleaved-{gap}.jsonl"
                self.append({"type": "session_meta", "payload": {"id": "sess-A"}})
                first = self.codex_send(f"i1-{gap}")
                second = self.codex_send(f"i2-{gap}")
                a, b = self.user("same input"), self.codex_mirror("same input")
                self.append(b if split else a)
                if split:
                    self.assertEqual(self.confirm_codex(first), "delivered")
                    self.assertEqual(self.confirm_codex(second), "written")
                self.append({"type": "turn_context", "payload": {}})
                for _ in range(gap - 1):
                    self.append({"type": "event_msg", "payload": {"type": "token_count"}})
                self.append(a if split else b)
                self.assertEqual(self.confirm_codex(first), "delivered")
                self.assertEqual(self.confirm_codex(second), "written")
                self.append(b if split else a)
                self.append({"type": "turn_context", "payload": {}})
                self.append(a if split else b)
                self.assertEqual(self.confirm_codex(second), "delivered")

    def test_codex_mirrors_stop_at_user_turn_or_gap_limit(self):
        for boundary in ("task_started", "turn_started", "task_complete", "turn_complete", "user", "gap"):
            with self.subTest(boundary=boundary):
                self.path = self.home / f"separate-{boundary}.jsonl"
                self.path.touch()
                first = self.codex_send("left-" + boundary)
                second = self.codex_send("right-" + boundary)
                self.append(self.user("same input"))
                if boundary == "user":
                    self.append(self.user("other input"))
                elif boundary == "gap":
                    for _ in range(9):
                        self.append({"type": "turn_context", "payload": {}})
                else:
                    self.append({"type": "event_msg", "payload": {"type": boundary, "turn_id": "T2"}})
                start = self.path.stat().st_size
                self.append(self.codex_mirror("same input"))
                self.assertEqual(self.confirm_codex(first), "delivered")
                self.assertEqual(self.confirm_codex(second), "delivered")
                self.assertEqual(fleet_recall.load(self.home, second["id"])["position"]["codexOffsets"], [start])

    def test_codex_legacy_claim_guards_current_mirror_but_not_next_input(self):
        self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "T1"}})
        first = self.codex_send("legacy-first")
        self.append(self.user("same input"))
        self.assertEqual(self.confirm_codex(first), "delivered")
        saved = fleet_recall.load(self.home, first["id"])
        saved["position"].pop("codexOffsets")
        fleet_recall.save(self.home, saved)
        second = self.codex_send("legacy-second")
        self.append({"type": "turn_context", "payload": {}})
        self.append(self.codex_mirror("same input"))
        self.assertFalse(self.codex_submitted(second))
        self.assertEqual(self.confirm_codex(second), "written")
        self.append({"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "T1"}})
        self.append(self.user("same input"))
        self.assertEqual(self.confirm_codex(second), "delivered")
        self.assertIsNone(fleet_recall.load(self.home, second["id"])["position"]["turn"])

    def test_codex_bookmarks_straddle_turn_start_in_either_claim_order(self):
        for order in (0, 1):
            self.path = self.home / f"turn-{order}.jsonl"
            self.path.touch()
            before = self.codex_send(f"r1-{order}")
            self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "T1"}})
            self.assertEqual(self.confirm_codex(before), "written")
            after = self.codex_send(f"r2-{order}")
            self.append(self.user("same input"))
            winner, other = (before, after) if not order else (after, before)
            self.assertEqual(self.confirm_codex(winner), "delivered")
            self.assertEqual(self.confirm_codex(other), "written")
            self.assertEqual(fleet_recall.load(self.home, winner["id"])["confirmTake"][2], "T1")
            self.append({"type": "event_msg", "payload": {"type": "turn_started", "turn_id": "T2"}})
            self.append(self.user("same input"))
            self.assertEqual(self.confirm_codex(other), "delivered")

    def test_codex_no_turn_mirrors_in_one_or_two_polls_only_count_once(self):
        event = {"type": "event_msg", "payload": {"type": "user_message", "message": "same input"}}
        mirror = self.codex_mirror("same\ninput")
        for split in (False, True):
            self.path = self.home / f"mirror-{split}.jsonl"
            self.path.touch()
            first = self.codex_send(f"m1-{split}")
            second = self.codex_send(f"m2-{split}")
            a, b = (mirror, event) if split else (event, mirror)
            self.append(a)
            if split:
                self.assertEqual(self.confirm_codex(first), "delivered")
                self.assertEqual(self.confirm_codex(second), "written")
            self.append(b)
            self.assertEqual(self.confirm_codex(first), "delivered")
            self.assertEqual(self.confirm_codex(second), "written")
            self.append(a)
            self.append(b)
            self.assertEqual(self.confirm_codex(second), "delivered")

    def test_codex_live_take_rechecks_another_terminal_under_the_file_lock(self):
        self.vendor = "codex"
        body = "one input on a moved terminal"
        with patch.object(fleet_recall, "verified_send_mark", return_value=True):
            row = self.submit("current", body)
        self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-one"}})
        self.append(self.user(body))
        mark = row["position"]
        lock = f"codex-take:{mark['dev']}:{mark['ino']}"
        with fleet_recall.sender_lock(self.home, lock, wait=0):
            self.assertEqual(self.confirm("current", 1), "written")
        position, _, taken = send_confirmation.observe(self.home, row, [])
        other = dict(row, id="previous", target="other", stage="delivered", status="delivered",
                     position=position, confirmTake=taken)
        fleet_recall.save(self.home, other)
        self.assertFalse(send_confirmation.record_take(self.home, row, position, taken))
        self.assertEqual(fleet_recall.load(self.home, "current"), row)
        self.append({"type": "event_msg", "payload": {"type": "turn_started", "turn_id": "turn-two"}})
        self.append(self.user(body))
        self.assertEqual(self.confirm("current", 2), "delivered")
        self.assertEqual(fleet_recall.load(self.home, "current")["confirmTake"][2], "turn-two")

    def test_codex_locked_recheck_sees_offset_claim_for_turn_and_reverse(self):
        for saved_turn in (False, True):
            self.path = self.home / f"claims-{saved_turn}.jsonl"
            self.path.touch()
            row = self.codex_send(f"live-{saved_turn}")
            self.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "one"}})
            offset = self.path.stat().st_size
            self.append(self.user(row["text"]))
            mark, _, take = send_confirmation.observe(self.home, row, [])
            self.assertEqual(mark["codexOffsets"], [offset])
            old = dict(row, id=f"taken-{saved_turn}", target="previous", stage="delivered", status="delivered",
                       position=mark, confirmTake=list(take))
            if saved_turn:
                take[2] = offset
            else:
                old["confirmTake"][2] = offset
                old["position"] = None
            fleet_recall.save(self.home, old)
            self.assertFalse(send_confirmation.record_take(self.home, row, mark, take))
            with patch.object(terminal_receipts, "binding", return_value=row["sessionBinding"]):
                prepared = {"id": row["id"], "position": row["position"]}
                self.assertFalse(send_confirmation.submitted_input(self.home, prepared))
            self.assertEqual(fleet_recall.load(self.home, row["id"]), row)

    def test_supplementary_enter_check_only_accepts_input_after_the_position(self):
        self.append(self.user("message still drawn in composer"))
        row = self.submit("check-before-enter", "message still drawn in composer")
        prepared = {"id": row["id"], "position": row["position"]}
        self.assertFalse(send_confirmation.submitted_input(self.home, prepared))
        self.append(self.user("message still drawn in composer"))
        self.assertTrue(send_confirmation.submitted_input(self.home, prepared))

    def test_steward_retries_require_fresh_proof_and_stop_after_two_retries(self):
        self.vendor = "codex"
        endpoint = delivery_retry.target("seat", {"backend": "tmux"}, self.vendor)
        attempts = []
        with patch.object(delivery_retry.composer_state, "read_retry_frame",
                          side_effect=["› typed draft\n", "› \n", "› \n"]) as frame:
            first = delivery_retry.begin(self.home, endpoint, attempts, "[CTX#000001]", 0)
            first.update(result="BUSY", finishedAt=5)
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 34)[0], "WAIT")
            frame.assert_not_called()
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 35)[0], "HOLD")
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 36)[0], "RETRY")
            second = delivery_retry.begin(self.home, endpoint, attempts, "[CTX#000002]", 36)
            second["result"] = "DRAFT"
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 66)[0], "RETRY")
            third = delivery_retry.begin(self.home, endpoint, attempts, "[CTX#000003]", 66)
            third["result"] = "BUSY"
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 96)[0], "HOLD")
            self.assertEqual(frame.call_count, 3)
            self.append(self.user("[CTX#000001] landed after all"))
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 100),
                             ("DELIVERED", first["marker"]))

    def test_steward_never_retries_unconfirmed_or_a_partial_record(self):
        endpoint = delivery_retry.target("seat", {"backend": "tmux"}, self.vendor)
        attempts = []
        first = delivery_retry.begin(self.home, endpoint, attempts, "[CTX2#abcdef]", 0)
        with patch.object(delivery_retry.composer_state, "read_retry_frame") as frame:
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 60)[0], "HOLD")
            first["result"] = "REFUSED"
            self.path.write_text('{"type": "user"')
            self.assertEqual(delivery_retry.decision(self.home, endpoint, attempts, 60)[0], "HOLD")
            frame.assert_not_called()

    def test_unguarded_roster_and_transcript_are_never_opened(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "external.jsonl"
            outside.write_text(json.dumps(self.user("outside message")) + "\n")
            with patch.dict(os.environ, {"FLEET_TABLE": str(outside)}):
                self.assertEqual(send_feed.roster(self.home), {})
                before = self.probe.call_count
                self.assertNotIn("live", fleet_recall.receipt_context(self.home, "tmux", "seat", self.vendor, None))
                self.assertEqual(self.probe.call_count, before)
            self.path = self.home / "link.jsonl"
            self.path.symlink_to(outside)
            context = fleet_recall.receipt_context(self.home, "tmux", "seat", self.vendor, None)
            self.assertNotIn("live", context)
            self.assertNotIn("path", context["binding"])

    def test_screen_outcomes_and_room_mark_without_a_record(self):
        env = {"FLEET_ROOM": "1", "FLEET_DISPATCH_SOURCE": "client",
               "FLEET_RECEIPT_CONTEXT": "{}", "FLEET_SEND_PREPARED": "{}"}
        with patch.dict(os.environ, env):
            for status in ("delivered", "unconfirmed"):
                for valid in (True, False):
                    ident = status if valid else status + "-other"
                    text = f"【负责人·聊天室】\n正文\n回话：local-say.py --room --from sample - --re {status}"
                    with self.subTest(ident=ident), patch.dict(os.environ, FLEET_DELIVERY_ID=ident):
                        fleet_recall.record(self.home, "tmux", "seat", "kimi", text, "client",
                                            ident, status=status, outcome=status)
                        row = fleet_recall.load(self.home, ident)
                        self.assertEqual((row["stage"], row["evidence"], row["room"]), (status, "screen", valid))
                        self.assertEqual(self.confirm(ident, 180), status)
                with self.subTest(case="预提交", status=status), patch.dict(os.environ, FLEET_DELIVERY_ID="pre-" + status):
                    prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", "kimi", text,
                                                                     "client", "pre-" + status, {})
                    self.assertIs(fleet_recall.load(self.home, prepared["id"])["room"], False)

    def test_definite_refusal_discards_the_pre_submit_receipt(self):
        context = fleet_recall.receipt_context(self.home, "tmux", "seat", self.vendor, None)
        prepared = send_confirmation.prepare_submission(self.home, "tmux", "seat", self.vendor,
                                                        "refused message", "client", "refused", context)
        send_confirmation.cancel_submission(self.home, dict(prepared, attempt="other"))
        self.assertIsNotNone(fleet_recall.load(self.home, "refused"))
        send_confirmation.cancel_submission(self.home, prepared)
        self.assertIsNone(fleet_recall.load(self.home, "refused"))
        self.assertFalse(send_feed.feed(self.home, "0")["events"])

    def test_board_tick_checks_waiting_rows_and_slows_down_late_rows(self):
        self.submit("pending", "pending text")
        service = SimpleNamespace(paths={"root": self.home}, settle_confirmations=Mock())
        poll = send_confirmation.BoardPoll(service)
        self.addCleanup(poll.close)
        with patch.object(poll.executor, "submit", return_value=Mock(done=lambda: True)) as submit, \
                patch.object(send_confirmation, "monotonic", side_effect=[0, 1, 1.5, 3, 31.5, 32]):
            poll.tick()
            poll.tick()
            poll.tick()
            self.assertEqual(submit.call_count, 2)
            self.assertEqual(self.confirm("pending", 60), "unconfirmed")
            poll.tick()
            self.assertEqual(submit.call_count, 2)
            poll.tick()
            self.assertEqual(submit.call_count, 3)
            self.append(self.user("pending text"))
            self.assertEqual(self.confirm("pending", 90), "delivered")
            poll.tick()
            self.assertEqual(submit.call_count, 3)
