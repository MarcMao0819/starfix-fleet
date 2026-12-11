import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from claude_composer import inspect, matches, same_paste, tmux_rows
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()

RULE = "─" * 60
HINT = "Press up to edit queued messages"


def screen(state, styled=True):
    prompt = state["draft"]
    if not prompt and state["queue"]:
        prompt = "\x1b[2m" + HINT + "\x1b[0m" if styled else HINT
    history = ["❯ " + text for text in state["queue"]]
    if history:
        history.append("  ⎿  Queued · ctrl+x ctrl+s to send now")
    # Editing removes the interrupt shortcut. A typed hint is then a draft.
    footer = "  esc to interrupt" if state["working"] and not state["draft"] else "  ? for shortcuts"
    return "\n".join([*history, RULE, "❯\xa0" + prompt, RULE, footer])


def wrapped(state):
    lines = state["wrap_lines"]
    frame = [RULE, "❯\xa0" + lines[0]]
    frame += ["  " + line for line in lines[1:]]
    footer = "  esc to interrupt" if state["working"] else "  ? for shortcuts"
    return "\n".join([*frame, RULE, footer])


def fake_tmux(args):
    path = Path(os.environ["FLEET_HOME"]) / "terminal.json"
    state = json.loads(path.read_text())
    cmd = args[0]
    if cmd == "list-panes":
        print("fixture-pane|%1|/dev/ttys000|claude|0|0")
        return
    if cmd == "display-message":  # This fixture has no real pty.
        if "pane_id" in args[-1]:
            print("fixture-pane")
        return
    if cmd == "capture-pane":
        if state.get("busy_left", 0) > 0:
            state["busy_left"] -= 1
            path.write_text(json.dumps(state))
            print("redrawing\n❯ still working")
            return
        if state.get("wrap") and state.get("draft") and state.get("wrap_lines"):
            print(wrapped(state))
        else:
            print(screen(state, "-e" in args))
    elif cmd == "load-buffer":
        state["paste"] = sys.stdin.read()
    elif cmd == "paste-buffer":
        paste = state.pop("paste")
        if state.get("fold"):
            state["body"] = paste
            paste = "[Pasted text #1 +%d lines]" % paste.count("\n")
        state["draft"] += paste + state.pop("concurrent_typing", "")
        if state.get("busy_reads"):
            state["busy_left"] = int(state.pop("busy_reads"))
    elif cmd == "send-keys":
        assert args[-1] == "Enter", args
        if not state.get("ignore_enter"):
            state["queue"].append(state.pop("body", state["draft"]))
            state["draft"] = ""
    else:
        assert cmd == "has-session", args
    path.write_text(json.dumps(state))


class ClaudeQueueTests(unittest.TestCase):
    def test_three_sends_mixed_draft_and_idle_through_sender(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            terminal = root / "terminal.json"
            terminal.write_text(json.dumps({"queue": [], "draft": "", "working": True}))
            fake = root / "tmux"
            fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
            fake.chmod(0o700)
            env = child_env(temp, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(root / "test"),
                            FLEET_SEND_WAIT="0")

            def send(text, rc=0):
                p = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--queue-ok", "--", "test", text, text],
                                   env=env, text=True, capture_output=True, timeout=15)
                self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
                return json.loads(terminal.read_text())

            queue = []
            for word in ("one", "two", "three"):
                queue.append(word)
                state = send(word)
                self.assertEqual(state["queue"], queue)
            for draft in ("my unfinished sentence", HINT, "\n  written after an empty first line"):
                state["draft"] = draft
                terminal.write_text(json.dumps(state))
                self.assertEqual(send("do not paste", 2), state)
            state.update(queue=[], draft="", working=False)
            terminal.write_text(json.dumps(state))
            state = send("idle again")
            self.assertEqual(state["queue"], ["idle again"])
            state["concurrent_typing"] = " human suffix"
            terminal.write_text(json.dumps(state))
            state = send("my message", 2)
            self.assertEqual(state["queue"], ["idle again"])
            self.assertEqual(state["draft"], "my message human suffix")

    def test_busy_redraw_then_wrapped_own_paste_is_queued(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            message = "排队这句话要进队"
            (root / "terminal.json").write_text(json.dumps({
                "queue": [], "draft": "", "working": True, "busy_reads": 5, "wrap": True,
                "wrap_lines": ["排队这句", "话要进队"],
            }))
            fake = root / "tmux"
            fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
            fake.chmod(0o700)
            env = child_env(temp, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(root / "test"),
                            FLEET_SEND_WAIT="0", FLEET_TARGET_VENDOR="Claude")
            result = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--queue-ok", "--", "test", message, message],
                                    env=env, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.stdout.split()[0], "QUEUED", result.stdout + result.stderr)
            state = json.loads((root / "terminal.json").read_text())
            self.assertEqual(state["queue"], [message])
            self.assertEqual(state["draft"], "")

    def test_prefix_redraw_of_own_paste_is_entered(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            message = "排队这句话要进队，再说一句"
            (root / "terminal.json").write_text(json.dumps({
                "queue": [], "draft": "", "working": True, "wrap": True,
                "wrap_lines": ["排队这句话要进队"],
            }))
            fake = root / "tmux"
            fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
            fake.chmod(0o700)
            env = child_env(temp, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(root / "test"),
                            FLEET_SEND_WAIT="0", FLEET_TARGET_VENDOR="Claude")
            result = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--queue-ok", "--", "test", message, "再说一句"],
                                    env=env, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.stdout.split()[0], "QUEUED", result.stdout + result.stderr)
            state = json.loads((root / "terminal.json").read_text())
            self.assertEqual(state["queue"], [message])
            self.assertEqual(state["draft"], "")

    def test_fold_must_be_new_alone_and_clear_after_enter(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / "tmux"
            fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
            fake.chmod(0o700)
            env = child_env(temp, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(Path(temp) / "test"), FLEET_SEND_WAIT="0")
            terminal = Path(temp) / "terminal.json"
            msg = "first\n" * 40 + "last"
            for extra, expected in [
                ({}, "QUEUED"),
                ({"draft": "[Pasted text #1 +40 lines]"}, "FOLDED_DRAFT_PRESENT"),
                ({"concurrent_typing": " extra"}, "PASTE_NOT_VERIFIED"),
                ({"ignore_enter": True}, "UNCONFIRMED"),
            ]:
                with self.subTest(expected):
                    terminal.write_text(json.dumps(dict({"working": True, "fold": True, "draft": "", "queue": []}, **extra)))
                    result = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--queue-ok", "--",
                                             "test", msg, "last"], env=env, capture_output=True, text=True)
                    self.assertEqual(result.stdout.split()[0], expected)
                    self.assertEqual(json.loads(terminal.read_text())["queue"], [msg] if expected == "QUEUED" else [])

    def test_restart_resumes_fifo_and_does_not_repeat_an_interrupted_submit(self):
        import deferred_send
        import fleet_recall

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            terminal = root / "terminal.json"
            terminal.write_text(json.dumps({"queue": [], "draft": "", "working": False}))
            fake = root / "tmux"
            fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
            fake.chmod(0o700)
            env = child_env(temp, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(root / "test"))
            with patch.dict(os.environ, env):
                # Seed a stopped worker and two untouched messages as if the machine had restarted.
                with patch.object(deferred_send, "start"):
                    for ident in ("interrupted", "first", "second"):
                        with patch.dict(os.environ, FLEET_DELIVERY_ID=ident):
                            deferred_send.enqueue(root, "tmux", "pilot", "pilot", "claude", "Claude",
                                                  "fixture-pane", ident, "client", ident)
                row = fleet_recall.load(root, "interrupted")
                fleet_recall.save(root, dict(row, status="submitting"))
                deferred_send.resume(root)
                deferred_send.resume(root)
                deadline = time.monotonic() + 15
                while fleet_recall.load(root, "second")["status"] != "delivered" and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertEqual(fleet_recall.load(root, "interrupted")["status"], "unconfirmed")
                self.assertEqual(fleet_recall.load(root, "first")["status"], "delivered")
                self.assertEqual(fleet_recall.load(root, "second")["status"], "delivered")
                self.assertEqual(json.loads(terminal.read_text())["queue"], ["first", "second"])

    def test_monochrome_queue_and_identically_typed_text(self):
        rows = ["❯ one", "  ⎿  Queued · ctrl+x ctrl+s to send now", RULE, "❯\xa0" + HINT, RULE]
        mode = "  ⏵⏵ auto mode on (shift+tab to cycle)"
        hint = tmux_rows("\n".join(rows + [mode + " · esc to interrupt"]))
        self.assertEqual(inspect(hint, monochrome=True), ("WORKING", ""))
        typed = tmux_rows("\n".join(rows + [mode]))
        self.assertEqual(inspect(typed, monochrome=True), ("DRAFT_PRESENT", HINT))
        self.assertEqual(inspect(hint, monochrome=False), ("WORKING", ""))
        bypass = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"
        self.assertEqual(inspect(tmux_rows("\n".join(rows + [bypass]))), ("WORKING", ""))
        suggestion = "\n".join([RULE, "❯\xa0Try \"refactor <filepath>\"", RULE, "  ? for shortcuts"])
        self.assertEqual(inspect(tmux_rows(suggestion)), ("IDLE", ""))
        typed_suggestion = suggestion.replace("filepath>\"", "filepath>\" now")
        self.assertEqual(inspect(tmux_rows(typed_suggestion))[0], "DRAFT_PRESENT")

    def test_named_frame_with_max_effort_and_multiline_status(self):
        head = ["✻ Thinking… (deep in thought with max effort)", RULE + " Review ─"]
        footer = [RULE, "\0\0[Model] │ Review", "\0\0Context usage", "\0\0⏵⏵ auto mode on · esc to interrupt"]
        for prompt in ["❯", "❯\xa0 "]:
            self.assertEqual(inspect(tmux_rows("\n".join(head + [prompt] + footer))), ("WORKING", ""))
        rows = tmux_rows("\n".join(head + ["❯\xa0unfinished words"] + footer))
        self.assertEqual(inspect(rows), ("DRAFT_PRESENT", "unfinished words"))

    def test_prompt_markers_and_blank_lines_inside_draft(self):
        frame = "\n".join([RULE, "❯\xa0first", "", "  ❯ still typing", RULE, "  esc to interrupt"])
        self.assertEqual(inspect(tmux_rows(frame)), ("DRAFT_PRESENT", "first\n\n❯ still typing"))
        self.assertEqual(inspect(tmux_rows(frame + "\n❯ another prompt")), ("BUSY", ""))

    def test_dim_hint_beside_user_text_and_word_wrap(self):
        frame = "\n".join([RULE, "❯\xa0hello\x00world\x1b[2m suggestion\x1b[0m", RULE, "  ? for shortcuts"])
        state, body = inspect(tmux_rows(frame))
        self.assertEqual(state, "DRAFT_PRESENT")
        self.assertEqual(body, "hello world")
        self.assertFalse(matches(body, "hello world suggestion"))
        self.assertTrue(matches("first row\nsecond", "first row second"))
        self.assertFalse(matches("first human row\nsecond", "first row second"))
        self.assertTrue(same_paste("排队这句\n话要进队", "排队这句话要进队"))
        self.assertFalse(same_paste("排队这句话要进队 human suffix", "排队这句话要进队"))
        self.assertTrue(same_paste("[Pasted text #1 +40 lines]", "first\n" * 40 + "last"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["-S"]:
        fake_tmux(sys.argv[3:])
    else:
        unittest.main()
