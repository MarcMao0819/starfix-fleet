import json
import os
import subprocess
import tempfile
import time
import unittest
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from sessions import member_activity as activity
from sessions import member_transcript


def event(kind, turn="sample-turn", since=0):
    return {
        "timestamp": datetime.fromtimestamp(since, timezone.utc).isoformat(),
        "type": "event_msg",
        "payload": {"type": kind, "turn_id": turn},
    }


def append(path, *rows):
    with path.open("ab") as handle:
        for row in rows:
            handle.write(row if isinstance(row, bytes) else json.dumps(row).encode() + b"\n")


class MemberActivityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        inherited = {name: value for name, value in os.environ.items() if name.startswith(("TMUX", "FLEET_"))}
        for name in inherited:
            os.environ.pop(name)
        self.addCleanup(os.environ.update, inherited)
        self.root = Path(directory.name).resolve()
        self.codex = self.root / "sessions"
        self.codex.mkdir()
        self.since = int(time.time()) - 30
        self.started = time.strftime(activity.catalog.LSTART, time.localtime(self.since - 5))
        self.probe = activity.MemberActivity()
        self.iTerm = {}
        self.processes = Mock()
        self.processes.open_files.return_value = {}
        roots = patch.object(activity.catalog, "roots",
                             return_value={"claude": self.root / "projects", "codex": self.codex})
        terminal = patch.object(member_transcript, "process_iterm_session", side_effect=self.iTerm.get)
        screen = patch.object(activity._iterm_tabs, "screen", return_value=None)
        for mocked in (roots, terminal, screen):
            mocked.start()
            self.addCleanup(mocked.stop)

    def process(self, pid, tty, cmd, *, ppid=1, pgid=None, foreground=None, iterm=None):
        self.iTerm[pid] = iterm or f"{pid:08x}-full"
        pgid = pid if pgid is None else pgid
        return activity.fleet_import.Process(pid, pgid, pgid if foreground is None else foreground,
                                             tty, self.started, cmd.split()[0], cmd, ppid)

    def member(self, pid, cmd, **fields):
        return {"backend": "iterm", "iterm": f"{pid:08x}", "cmd": cmd, **fields}

    def record(self, tag):
        return self.codex / f"rollout-sample-{tag:08x}-1111-2222-3333-444444444444.jsonl"

    def test_codex_busy_idle_and_missing_share_one_process_and_file_lookup(self):
        current, finished, empty = (self.record(tag) for tag in (1, 2, 3))
        append(current, event("task_started", since=self.since), event("task_complete", "old", self.since + 1))
        append(finished, event("task_started", since=self.since), event("task_complete", since=self.since + 5))
        append(empty, event("token_count", since=self.since))
        table = {
            "active": self.member(1, "codex", agent_session="stale"),
            "idle": self.member(2, "codex"),
            "no-event": self.member(3, "codex"),
            "closed": self.member(4, "codex", agent_session=activity.fleet_import.file_session("codex", [str(current)])),
        }
        self.processes.list.return_value = [
            self.process(1, "tty-a", "codex -p sample-profile"), self.process(2, "tty-b", "codex resume session"),
            self.process(3, "tty-c", "codex"), self.process(4, "tty-d", "codex", foreground=99),
        ]
        self.processes.open_files.return_value = {pid: (None, [str(path)])
                                                  for pid, path in enumerate((current, finished, empty), 1)}
        status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status, {"active": {"status": "busy", "since": self.since},
                                  "idle": {"status": "idle", "since": self.since + 5}})
        self.processes.list.assert_called_once_with()
        self.processes.open_files.assert_called_once_with(pids=[1, 2, 3], timeout=activity.CODEX_FILES_TIMEOUT)

    def test_direct_and_migrated_tmux_members_follow_the_foreground_records(self):
        table = {}
        procs, files, panes = [], {}, {}
        sessions = self.root / "sessions"
        for pid, (vendor, migrated) in enumerate(
                [("claude", True), ("codex", False), ("claude", False), ("codex", True)], 1):
            key, tty, sid = f"member-{pid}", f"tty-{pid}", f"session-{pid}"
            table[key] = {"backend": "tmux", "cmd": f"unset NO_COLOR; exec {vendor}"}
            if migrated:
                table[key].update(vendor=vendor, agent_session=sid, session="import-" + key)
            panes[table[key].get("session", key)] = (f"%{pid}", tty)
            procs.append(self.process(pid, tty, vendor))
            if vendor == "codex":
                files[pid] = (None, [str(self.record(pid))])
        self.processes.list.return_value = procs
        self.processes.open_files.return_value = files
        screens = Mock(side_effect=AssertionError("structured records need no capture"))
        tmux = Mock()
        tmux.sample.side_effect = lambda _: nullcontext((panes, screens))
        for status, kind in [("busy", "task_started"), ("idle", "task_complete")]:
            for proc in procs:
                if proc.cmd == "claude":
                    record = {"pid": proc.pid, "sessionId": f"session-{proc.pid}", "status": status,
                              "procStart": time.strftime(activity.catalog.LSTART, time.gmtime(self.since - 5))}
                    (sessions / f"{proc.pid}.json").write_text(json.dumps(record))
                else:
                    append(self.record(proc.pid), event(kind, since=self.since))
            found, _ = self.probe.read(table, self.processes, tmux)
            self.assertEqual({k: v["status"] for k, v in found.items()}, dict.fromkeys(table, status))
        record["status"] = "waiting"
        (sessions / f"{record['pid']}.json").write_text(json.dumps(record))
        self.assertEqual(self.probe.read(table, self.processes, tmux)[0]["member-3"]["status"], "waiting")
        panes.pop("import-member-1")
        self.assertEqual(self.probe.read(table, self.processes, tmux)[0]["member-1"]["status"], "exited")

    def test_tmux_codex_current_tool_call_can_wait_for_confirmation(self):
        table = {"direct": {"backend": "tmux", "cmd": "unset NO_COLOR; exec codex"}}
        proc, path = self.process(2, "tty-2", "codex"), self.record(2)
        self.processes.list.return_value = [proc]
        self.processes.open_files.return_value = {2: (None, [str(path)])}
        screens = Mock(return_value={"%2": "waiting"})
        tmux = Mock()
        tmux.sample.side_effect = lambda _: nullcontext(({"direct": ("%2", "tty-2")}, screens))
        append(path, event("task_started", since=self.since))
        def live():
            return self.probe.read(table, self.processes, tmux)[0]["direct"]

        self.assertEqual(live()["status"], "busy")
        screens.assert_not_called()
        append(path, {"type": "response_item", "payload": {"type": "function_call",
                                                           "name": "exec_command", "call_id": "active"}})
        self.assertEqual(live(), {"status": "waiting", "basis": "screen"})
        screens.assert_called_once_with({"%2"})
        screens.return_value = {"%2": "idle"}  # A visible prompt alone cannot complete a recorded turn.
        self.assertEqual(live()["status"], "busy")
        append(path, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "active"}})
        screens.reset_mock()
        self.assertEqual(live()["status"], "busy")
        screens.assert_not_called()
        append(path, event("task_complete", since=self.since + 1))
        self.assertEqual(live()["status"], "idle")

    def test_codex_without_a_session_on_the_command_reads_the_roster_rollout(self):
        sid = str(uuid.uuid4())
        path = self.codex / ("rollout-sample-" + sid + ".jsonl")
        table = {"glm": self.member(
            1, "codex", agent_session=sid,
            resume_argv=["codex", "resume", sid, "-p", "glm", "--no-daemon"],
        )}
        self.processes.list.return_value = [
            self.process(1, "tty-a", "codex -C /work --no-daemon -p glm"),
        ]
        self.processes.open_files.return_value = {1: ("/work", [])}
        append(path, event("task_started", since=self.since))
        status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status["glm"], {"status": "busy", "since": self.since})
        append(path, event("task_complete", since=self.since + 5))
        self.probe.codex_tails.clear()
        self.probe.codex_rollouts.clear()
        status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status["glm"], {"status": "idle", "since": self.since + 5})
        table["glm"].pop("agent_session")
        self.probe.codex_tails.clear()
        self.probe.codex_rollouts.clear()
        status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status["glm"], {"status": "idle", "since": self.since + 5})

    def test_codex_does_not_inherit_a_dead_process_start_or_guess_between_two_records(self):
        old, ambiguous = self.record(1), self.record(2)
        append(old, event("task_started", since=self.since - 60))
        append(ambiguous, event("task_started", since=self.since))
        table = {"lead": self.member(1, "codex")}
        self.processes.list.return_value = [self.process(1, "tty-a", "codex")]
        for files in ([old], [old, ambiguous]):
            with self.subTest(files=files):
                self.processes.open_files.return_value = {1: (None, [str(path) for path in files])}
                status, _ = self.probe.read(table, self.processes)
                self.assertEqual(status, {})
        self.processes.open_files.side_effect = subprocess.TimeoutExpired("lsof", 0.1)
        self.assertEqual(self.probe.read(table, self.processes)[0], {})

    def test_codex_tail_handles_partial_abort_and_does_not_search_older_bytes(self):
        path = self.record(1)
        begin = event("task_started", since=self.since)
        abort = event("turn_aborted", since=self.since + 5)
        abort_line = json.dumps(abort).encode()
        with patch.object(activity, "CODEX_TAIL_BYTES", 512):
            append(path, begin, b"x" * 600 + b"\n", event("token_count", since=self.since))
            cold = activity.codex_tail(path, None)
            self.assertIsNone(cold[2])
            append(path, begin, abort_line[:-3])
            warm = activity.codex_tail(path, cold)
            self.assertEqual(warm[2], ("sample-turn", "busy", self.since))
            append(path, abort_line[-3:] + b"\n")
            done = activity.codex_tail(path, warm)
            self.assertEqual(done[2], ("sample-turn", "idle", self.since + 5))
            path.unlink()
            append(path, begin)
            self.assertEqual(activity.codex_tail(path, done)[2], ("sample-turn", "busy", self.since))

    def test_codex_remembers_start_across_bounded_consecutive_appends(self):
        path = self.record(1)
        append(path, event("task_started", since=self.since))
        with patch.object(activity, "CODEX_TAIL_BYTES", 512):
            known = activity.codex_tail(path, None)
            for _ in range(3):
                append(path, b"x" * 300 + b"\n")
                known = activity.codex_tail(path, known)
                self.assertEqual(known[2], ("sample-turn", "busy", self.since))
            self.assertIsNone(activity.codex_tail(path, None)[2])
            append(path, event("task_complete", since=self.since + 5))
            self.assertEqual(activity.codex_tail(path, known)[2], ("sample-turn", "idle", self.since + 5))

    def test_cursor_busy_requires_a_print_child_of_the_bound_wrapper(self):
        table = {name: self.member(pid, cmd) for name, pid, cmd in [
            ("working", 1, "cursor-agent"),
            ("waiting", 2, "cursor-crew"),
            ("closed", 3, "cursor-agent"),
            ("interactive", 4, "cursor-agent"),
        ]}
        procs = [
            self.process(1, "tty-a", "/usr/bin/Python /example/bin/cursor-crew /workspace"),
            self.process(2, "tty-b", "cursor-crew /workspace"),
            self.process(4, "tty-d", "cursor-agent --resume chat"),
            self.process(5, "tty-a", "cursor-agent -p --resume chat", ppid=1, pgid=1),
            self.process(6, "tty-b", "cursor-agent -p --resume unrelated", ppid=99, pgid=2),
            self.process(7, "tty-b", "cursor-agent --resume unrelated", ppid=2, pgid=2),
        ]
        self.processes.list.return_value = procs
        stamp = int(time.mktime(time.strptime(self.started, activity.catalog.LSTART)))
        status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status, {"working": {"status": "busy", "since": stamp}, "waiting": {"status": "idle", "since": stamp}})
        procs.remove(procs[3])
        status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status["working"], {"status": "idle", "since": stamp})
        self.processes.open_files.assert_not_called()

    def test_unsupported_agents_keep_unknown_even_with_a_running_process(self):
        table = {"antigravity": self.member(1, "agy"), "opencode": self.member(2, "opencode"),
                 "untyped": self.member(3, "")}
        self.processes.list.return_value = [
            self.process(1, "tty-a", "agy"), self.process(2, "tty-b", "opencode"),
            self.process(3, "tty-c", "antigravity"),
        ]
        self.assertEqual(self.probe.read(table, self.processes)[0], {})
        calls = [call.kwargs["pids"] for call in self.processes.open_files.call_args_list]
        self.assertEqual(calls, [[1], [2]])
        self.processes.list.return_value = []
        self.assertEqual(self.probe.read(table, self.processes)[0], {})

    def test_cursor_between_turns_is_idle_and_the_newest_record_follows_the_directory(self):
        work = self.root / "workspace"
        work.mkdir()
        slug = activity.catalog.sources.cursor_slug(work)
        folder = self.root / "cursor" / slug / "agent-transcripts"
        older = folder / "chat-old" / "chat-old.jsonl"
        newer = folder / "chat-new" / "chat-new.jsonl"
        for path, modified in ((older, 10), (newer, 20)):
            path.parent.mkdir(parents=True)
            path.write_text("{}\n", encoding="utf-8")
            os.utime(path, (modified, modified))
        table = {"gap": self.member(1, "cursor-agent", cwd=str(work))}
        self.processes.list.return_value = [
            self.process(8, "tty-gap", "/Applications/iTerm.app/Contents/MacOS/iTerm2"),
        ]
        with patch.object(activity.catalog.sources, "cursor_root", return_value=self.root / "cursor"), \
             patch.object(member_transcript._iterm_tabs, "peek",
                           return_value=([("00000001-full", "tty-gap")], False)):
            status, unavailable = self.probe.read(table, self.processes)
            found = activity.catalog.sources.cursor_latest(str(work))
        self.assertFalse(unavailable)
        self.assertEqual(status["gap"], {"status": "idle"})
        self.assertEqual(found, newer.resolve())
        row = {"vendor": "cursor-agent", "cwd": str(work), "backend": "iterm", "iterm": "00000001"}
        reader = member_transcript.MemberTranscript({"root": self.root}, lambda *_args, **_kwargs: None)
        with patch.object(activity.catalog.sources, "cursor_root", return_value=self.root / "cursor"):
            self.assertEqual(reader.record("gap", row, self.processes), ("cursor-agent", newer.resolve()))

    def test_an_unrecognized_member_is_judged_from_the_screen_only(self):
        table = {"mystery": self.member(1, "mystery-tool"), "known": self.member(2, "codex")}
        self.processes.list.return_value = [self.process(2, "tty-b", "codex")]
        with patch.object(activity._iterm_tabs, "screen", return_value=["做完了", "❯ "]) as screen:
            status, _ = self.probe.read(table, self.processes)
        self.assertEqual(status, {"mystery": {"status": "idle", "basis": "screen"}})
        screen.assert_called_once_with("00000001")

    def test_live_vendor_follows_only_each_bound_foreground(self):
        roster = {"vendor_live": "", "model_live": "", "vendor_basis": "roster"}
        table = {"swap": {"backend": "tmux", "cmd": "claude"},
                 "next": {"backend": "tmux", "cmd": "claude"}}
        panes = {"swap": ("%1", "tty-a"), "next": ("%2", "tty-b")}
        tmux = Mock()
        tmux.sample.side_effect = lambda _: nullcontext((panes, Mock(return_value={})))

        def run(command, *extra):
            self.processes.list.return_value = [self.process(1, "tty-a", command),
                                                self.process(2, "tty-b", "claude"), *extra]
            live = {}
            self.probe.read(table, self.processes, tmux, live_vendors=live)
            return live

        self.assertEqual(run("claude"), {
            "swap": {"vendor_live": "Claude", "model_live": "", "vendor_basis": "live"},
            "next": {"vendor_live": "Claude", "model_live": "", "vendor_basis": "live"}})
        self.assertEqual(run("codex -p glm")["swap"],
                         {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})
        self.assertEqual(run("node /usr/local/bin/codex --model glm-4.6 -p glm")["swap"],
                         {"vendor_live": "GLM", "model_live": "glm-4.6", "vendor_basis": "live"})
        self.assertEqual(run("claude")["swap"]["vendor_live"], "Claude")
        self.assertEqual(run("-zsh")["swap"], roster)
        # A background job on the same tty is not what the member is running in front.
        self.assertEqual(run("-zsh", self.process(9, "tty-a", "codex -p glm", foreground=99))["swap"], roster)
        # A second agent in the same foreground group without a leader makes the target ambiguous.
        self.assertEqual(run("/bin/sh launch", self.process(8, "tty-a", "claude", ppid=1, pgid=1),
                             self.process(9, "tty-a", "codex", ppid=1, pgid=1))["swap"], roster)
        # Two codex clients of one wrapper, one GLM and one MiniMax, cannot name one agent either.
        for first, second in (("codex -p glm", "codex -p minimax"), ("codex -p minimax", "codex -p glm")):
            self.assertEqual(run("/bin/sh launch", self.process(8, "tty-a", first, ppid=1, pgid=1),
                                 self.process(9, "tty-a", second, ppid=1, pgid=1))["swap"], roster)
        # One family launched twice keeps the family and drops a model the two do not share.
        self.assertEqual(run("/bin/sh launch", self.process(8, "tty-a", "codex -p glm -m glm-4.6", ppid=1, pgid=1),
                             self.process(9, "tty-a", "codex -p glm -m glm-4.7", ppid=1, pgid=1))["swap"],
                         {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})
        # Only a model shaped like that vendor's model is shown.
        self.assertEqual(run("codex -p glm -m 'sk-ant-api03-abcdef'")["swap"],
                         {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})
        self.assertEqual(run("claude --model sonnet")["swap"],
                         {"vendor_live": "Claude", "model_live": "sonnet", "vendor_basis": "live"})
        self.assertEqual(run("claude")["next"], {"vendor_live": "Claude", "model_live": "", "vendor_basis": "live"})
        # The roster row is only read; its cmd guess is what the board shows when nothing is live.
        self.assertEqual(table["swap"], {"backend": "tmux", "cmd": "claude"})
        # Without the out-parameter nothing is computed and the read keeps its shape.
        self.processes.list.return_value = [self.process(1, "tty-a", "codex -p glm")]
        self.assertEqual(self.probe.read(table, self.processes, tmux), ({}, False))


if __name__ == "__main__":
    unittest.main()
