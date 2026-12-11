import json
import os
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sessions import member_transcript as members


class CodexCliTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.cwd = str(self.home / "project")
        self.root = self.home / "sessions" / "nested"
        self.root.mkdir(parents=True)
        self.defaults = self.home / "config.toml"
        self.defaults.write_text("model = 'example'\nmodel_reasoning_effort = \"high\"\n[profiles.work]\nmodel = 'other'\n")
        self.enter(patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.start = int(time.time()) - 20
        self.worker = self.proc(71, "codex")
        self.procs = [self.worker]
        self.files = {71: (self.cwd, [])}
        source = SimpleNamespace(list=lambda: self.procs, files=lambda pid: self.files.get(pid, (None, [])))
        self.reader = members.MemberTranscript({"root": self.home})
        self.reader.processes = source
        self.reader.tmux = {"secretary": "pane"}
        self.row = {"vendor": "codex", "backend": "tmux", "cwd": self.cwd}
        self.enter(patch.object(members, "process_codex_home", return_value=None))
        self.enter(patch.object(members, "PROBE_SECONDS", 0))
        self.enter(patch.object(members, "process_iterm_session", return_value="label"))
        self.enter(patch.object(self.reader, "settle_taken"))

    def enter(self, ctx):
        ctx.start()
        self.addCleanup(ctx.stop)

    def proc(self, pid, cmd, parent=0, tty="pane", comm=None):
        return members.fleet_import.Process(pid, 71, 71, tty,
            time.strftime(members.catalog.LSTART, time.localtime(self.start)), comm or cmd.split()[0], cmd, parent)

    def rollout(self, *, cwd=None, offset=5, source="cli", label="hello"):
        sid = str(uuid.uuid4())
        path = self.root / ("rollout-test-" + sid + ".jsonl")
        stamp = datetime.fromtimestamp(self.start + offset, timezone.utc).isoformat()
        rows = [{"type": "session_meta", "timestamp": stamp, "payload": {
                    "id": sid, "cwd": cwd or self.cwd, "source": source, "timestamp": stamp}},
                {"type": "response_item", "payload": {"type": "message", "role": "user",
                    "content": [{"type": "input_text", "text": label}]}}]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return sid, path

    def page(self):
        return self.reader.one({"secretary": self.row}, "secretary", None, None, 20)

    def test_closed_rollout_on_tmux_and_iterm_and_install_shapes(self):
        self.rollout(offset=-5)
        self.rollout(cwd=self.cwd + "-other")
        self.rollout(source="vscode")
        self.rollout()
        for backend in ("tmux", "iterm"):
            for binary in ("/local/bin/codex", "/brew/bin/codex-aarch64-apple-darwin", "/npm/vendor/bin/codex"):
                with self.subTest(backend=backend, binary=binary):
                    self.row.update(backend=backend, iterm="label" if backend == "iterm" else "")
                    self.procs[:] = [self.proc(71, binary, 70)]
                    if binary.startswith("/npm"):
                        self.procs.append(self.proc(70, "node /npm/bin/codex.js"))
                    self.reader.cache.clear()
                    self.assertEqual([m["text"] for m in self.page()["messages"]], ["hello"])

    def test_ambiguous_after_prior_success_is_not_cached_or_guessed(self):
        self.rollout()
        self.assertTrue(self.page()["messages"])
        self.rollout()
        page = self.page()
        self.assertEqual(page["messages"], [])
        self.assertIn("多份", page["reason"])

    def test_concurrent_worker_in_same_directory_cannot_claim_file(self):
        self.rollout()
        self.procs.append(self.proc(72, "codex", tty="other"))
        self.files[72] = (self.cwd, [])
        self.assertFalse(self.page()["messages"])

    def test_lsof_without_cwd_and_terminal_without_binding(self):
        self.rollout()
        self.files.clear()
        self.assertIn("工作目录", self.page()["reason"])
        self.row["backend"] = "terminal"
        self.assertIn("iTerm2", self.page()["reason"])

    def test_defaults_and_record_provenance_per_field(self):
        self.row["backend"] = "terminal"
        page = self.page()
        self.assertEqual(page["settings"]["model"], "example")
        self.assertEqual(page["settings"]["default_fields"], ["model", "effort"])
        sid, path = self.rollout()
        self.row.update(agent_session=sid)
        with path.open("a") as handle:
            handle.write(json.dumps({"type":"turn_context", "payload":{"model":"recorded"}}) + "\n")
        settings = self.page()["settings"]
        self.assertEqual((settings["model"], settings["effort"], settings["default_fields"]),
                         ("recorded", "high", ["effort"]))
        with path.open("a") as handle:
            handle.write(json.dumps({"type":"turn_context", "payload":{"model":"recorded","effort":"low"}}) + "\n")
        settings = self.page()["settings"]
        self.assertEqual(settings["effort"], "low")
        self.assertFalse(settings.get("default_fields"))

    def test_helper_is_not_an_interactive_worker(self):
        for cmd in ("codex-helper", "codex-aarch64-apple-darwin app-server", "codex-code-mode-host"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(members.fleet_import.agent_args(self.proc(71, cmd))[0])

    def test_process_only_home_overrides_board_home_with_open_or_closed_file(self):
        board_home = self.home / "board"
        board_home.mkdir()
        (board_home / "config.toml").write_text("model = 'wrong-home'\n")
        sid, path = self.rollout()
        with patch.dict(os.environ, CODEX_HOME=str(board_home)), \
                patch.object(members, "process_codex_home", return_value=self.home):
            for pin, opened in ((None, [str(path)]), (sid, []), (None, [])):
                with self.subTest(pin=pin, opened=bool(opened)):
                    self.row["agent_session"] = pin
                    self.files[71] = (self.cwd, opened)
                    page = self.page()
                    self.assertEqual(page["messages"][0]["text"], "hello")
                    self.assertEqual(page["settings"]["model"], "example")

    def test_failed_lsof_keeps_verified_pin_but_cannot_guess_from_roster_cwd(self):
        sid, _ = self.rollout()
        with patch.object(self.reader.processes, "files", side_effect=PermissionError):
            self.assertIn("工作目录", self.page()["reason"])
            self.row["agent_session"] = sid
            self.assertEqual(self.page()["messages"][0]["text"], "hello")

    def test_duplicate_pin_and_ambiguous_increment_discard_old_chat(self):
        sid, path = self.rollout()
        self.row["agent_session"] = sid
        for backend in ("tmux", "terminal"):
            with self.subTest(backend=backend):
                self.row["backend"] = backend
                cursor = self.page()["after"]
                duplicate = path.with_name(path.name.replace("test", "copy"))
                duplicate.write_bytes(path.read_bytes())
                page = self.reader.one({"secretary": self.row}, "secretary", cursor, None, 20)
                self.assertTrue(page["switched"])
                self.assertIsNone(page["after"])
                self.assertIn("多份", page["reason"])
                duplicate.unlink()

    def test_lsof_record_beats_directory_guess_and_wrong_cwd_is_rejected(self):
        self.rollout()
        _, path = self.rollout(label="open")
        self.files[71] = (self.cwd, [str(path)])
        self.assertEqual(self.page()["messages"][0]["text"], "open")
        self.files[71] = (self.cwd, [])
        self.row["cwd"] = self.cwd + "-moved"
        self.assertIn("不一致", self.page()["reason"])

    def test_npm_wrapper_and_versioned_process_name_in_comm(self):
        wrapper = self.proc(70, "node /npm/bin/codex.js")
        worker = self.proc(71, "interactive", parent=70, comm="codex-x86_64-apple-darwin")
        self.assertEqual(members.agent_workers([wrapper, worker], members.fleet_import.agent_args), {71: "codex"})

    def test_first_read_keeps_recorded_settings_before_a_long_tool_turn(self):
        sid, path = self.rollout()
        self.row["agent_session"] = sid
        with path.open("a") as handle:
            handle.write(json.dumps({"type": "turn_context", "payload": {"model": "recorded", "effort": "low"}}) + "\n")
            handle.write('{"type":"event_msg","payload":{}}\n' * 4010)
        settings = self.page()["settings"]
        self.assertEqual((settings["model"], settings["effort"]), ("recorded", "low"))
        self.assertFalse(settings.get("default_fields"))

    def test_rollout_index_cache_hits_and_detects_new_subdirs_and_deletions(self):
        sid1, path1 = self.rollout(label="one")
        root = self.home / "sessions"
        self.assertEqual(members.codex_cli.for_session(root, sid1), path1.resolve())
        with patch("os.scandir", side_effect=AssertionError("cached directory tree should not rescan")):
            self.assertEqual(members.codex_cli.for_session(root, sid1), path1.resolve())
        sub = root / "later" / "day"
        sub.mkdir(parents=True)
        sid2 = str(uuid.uuid4())
        path2 = sub / f"rollout-sub-{sid2}.jsonl"
        path2.write_text("{}\n")
        self.assertEqual(members.codex_cli.for_session(root, sid2), path2.resolve())
        path2.unlink()
        self.assertIsNone(members.codex_cli.for_session(root, sid2))
