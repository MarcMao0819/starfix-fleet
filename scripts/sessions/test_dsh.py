import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sessions import dsh_reader, screen_guess
from sessions import member_transcript as members


def event(kind, data):
    return {"type": kind, "seq": 0, "time": 1, "data": data}


class DshTests(unittest.TestCase):
    def write(self, folder, rows):
        folder.mkdir(parents=True)
        path = folder / "session.v3.jsonl"
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        (folder / "session.v4.jsonl.zstd").write_bytes(b"compressed")
        return path

    def test_plain_log_keeps_the_person_and_the_model(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "work" / "session-sample"
            user = {"role": "user", "content": [{"type": "text", "text": "请看这一段"}], "source": {"kind": "user"}}
            injected = {"role": "user", "content": [{"type": "text", "text": "内部提醒"}],
                        "source": {"kind": "skill-invocation"}}
            model = {"role": "assistant", "content": [{"type": "text", "text": "看过了"}],
                     "source": {"kind": "model", "model": "sample-model", "provider": "sample"}}
            rows = [
                {"version": 3, "id": "session-sample"},
                event("turn/start", {"turn": 1}),
                event("user/message", user),
                event("user/message", injected),
                event("assistant/message", {"turn": 1, "step": 1, "message": model}),
                event("turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
            ]
            path = self.write(folder, rows)
            self.assertEqual(dsh_reader.log_file("session-sample", directory), path)
            self.assertEqual([item["text"] for item in dsh_reader.messages_of(path)], ["请看这一段", "看过了"])
            self.assertEqual(dsh_reader.activity_for("session-sample", path)["status"], "idle")
            self.assertEqual(dsh_reader.settings_of(path)["model"], "sample-model")

    def test_an_open_turn_is_busy_and_an_approval_is_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "session-sample"
            path = self.write(folder, [event("turn/start", {"turn": 1})])
            self.assertEqual(dsh_reader.activity_for("session-sample", path)["status"], "busy")
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event("approval/asked", {"id": "ask-sample"})) + "\n")
            self.assertEqual(dsh_reader.activity_for("session-sample", path)["status"], "waiting")
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event("approval/decided", {"id": "ask-sample"})) + "\n")
                handle.write(json.dumps(event("turn/end", {"turn": 1})) + "\n")
            self.assertEqual(dsh_reader.activity_for("session-sample", path)["status"], "idle")

    def test_launcher_names_count_as_dsh(self):
        proc = SimpleNamespace(cmd="dsh-cc --session session-sample", executable="dsh-cc")
        vendor, _, args = members.fleet_import.agent_args(proc)
        self.assertEqual(vendor, "dsh")
        self.assertEqual(members.fleet_import.explicit_session(vendor, args), "session-sample")


    def test_n15_unnamed_approval_and_duplicate_folders_and_tools_resolve_cleanly(self):
        import os as _os
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_dir = root / "session-dup"
            new_dir = root / "work" / "session-dup"
            old_log = self.write(old_dir, [event("turn/start", {"turn": 1})])
            new_log = self.write(new_dir, [
                event("turn/start", {"turn": 1}),
                event("approval/asked", {}),
            ])
            _os.utime(old_log, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
            _os.utime(new_log, ns=(1_000_000_100_000_000_000, 1_000_000_100_000_000_000))
            self.assertEqual(dsh_reader.log_file("session-dup", root), new_log)
            self.assertEqual(dsh_reader.activity_for("session-dup", new_log)["status"], "waiting")

            with new_log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event("approval/decided", {})) + "\n")
                handle.write(json.dumps(event("tool/call", {"id": "tc1", "name": "bash"})) + "\n")
                handle.write(json.dumps(event("tool/result", {"id": "tc1", "output": "done"})) + "\n")
                handle.write(json.dumps(event("turn/end", {"turn": 1})) + "\n")

            self.assertEqual(dsh_reader.activity_for("session-dup", new_log)["status"], "idle")
            msgs = dsh_reader.messages_of(new_log)
            self.assertEqual(msgs[0]["role"], "tool")
            self.assertEqual(msgs[0]["tool"]["status"], "ok")
            self.assertEqual(msgs[0]["tool"]["preview"], "done")


class ScreenRequestTests(unittest.TestCase):
    def test_one_process_serves_tabs_and_a_screen_tail(self):
        cache = members.ITermTabs()
        self.addCleanup(cache.close)
        code = (
            "import json,sys\n"
            "for line in sys.stdin:\n"
            "    if line.startswith('screen '):\n"
            "        print(json.dumps({'lines': ['esc to cancel']}), flush=True)\n"
            "    else:\n"
            "        print('[]', flush=True)\n"
        )
        real = subprocess.Popen
        with patch.object(members.subprocess, "Popen", side_effect=lambda _, **kw:
                          real([sys.executable, "-c", code], **kw)) as start:
            cache.refresh()
            first = cache.screen("abcd1234")
            second = cache.screen("abcd1234")
            start.assert_called_once()
            self.assertEqual(cache.screen_calls, 1)
            self.assertEqual(first, ["esc to cancel"])
            self.assertEqual(second, first)
            self.assertEqual(screen_guess.guess("\n".join(first)), "busy")
            self.assertIsNone(cache.screen("bad id"))

    def test_n04_w0t0p0_prefixed_iterm_ids_accepted_by_screen_and_question(self):
        import uuid
        raw_uuid = str(uuid.UUID(int=42)).upper()
        prefix = "w0" + "t0p0:"
        prefixed_uuid = prefix + raw_uuid.lower()
        prefixed_short = "w1" + "t2p0:abcd1234"
        self.assertEqual(members.full_iterm_id(prefixed_uuid), raw_uuid)
        self.assertIsNone(members.full_iterm_id(prefixed_short))
        self.assertEqual(members.tab_request(f"screen {prefixed_uuid}\n".encode()), ("screen", prefixed_uuid))
        self.assertEqual(members.tab_request(f"screen {prefixed_short}\n".encode()), ("screen", prefixed_short))

        cache = members.ITermTabs()
        self.addCleanup(cache.close)
        code = (
            "import json,sys\n"
            "for line in sys.stdin:\n"
            "    if line.startswith('screen '):\n"
            "        print(json.dumps({'lines': ['ready']}), flush=True)\n"
            "    elif line.startswith('question '):\n"
            "        print(json.dumps({'stem': line.strip()}), flush=True)\n"
            "    else:\n"
            "        print('[]', flush=True)\n"
        )
        real = subprocess.Popen
        with patch.object(members.subprocess, "Popen", side_effect=lambda _, **kw:
                          real([sys.executable, "-c", code], **kw)):
            cache.refresh()
            self.assertEqual(cache.screen(prefixed_uuid), ["ready"])
            self.assertEqual(cache.screen(prefixed_short), ["ready"])
            self.assertEqual(cache.question(prefixed_uuid), {"stem": f"question {raw_uuid}"})


if __name__ == "__main__":
    unittest.main()
