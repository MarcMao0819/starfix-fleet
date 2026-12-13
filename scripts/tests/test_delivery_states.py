import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from claude_composer import can_send_now, queue_marker, inspect, tmux_rows
from codex_composer import inspect as codex
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()

SCREENS = json.loads((Path(__file__).parent / "fixtures/composer-states.json").read_text())


def plain_rows(rows):
    return ["".join(ch for ch, _ in cells) for cells in tmux_rows("\n".join(rows))]


class ComposerSamples(unittest.TestCase):
    def test_disposable_terminal_states(self):
        expected = {
            "idle": "IDLE", "working": "WORKING", "permission": "DIALOG",
            "menu": "MENU", "claude-clear-picker": "MENU", "queue-two": "WORKING", "rate": "TARGET_RATE_LIMITED",
            "resume-notice": "IDLE", "codex-idle": "IDLE", "codex-draft": "DRAFT_PRESENT",
            "codex-working": "WORKING",
        }
        for name, state in expected.items():
            with self.subTest(name):
                screen = "\n".join(SCREENS[name])
                if name.startswith("codex-"):
                    self.assertEqual(codex(tmux_rows(screen))[0], state)
                else:
                    proc = subprocess.run([sys.executable, SCRIPTS / "lib/claude_composer.py", "tmux"],
                                          input=screen, capture_output=True, text=True, check=True)
                    self.assertEqual(proc.stdout.splitlines()[0], state)

    def test_notice_cannot_mask_a_later_dialog_or_an_unrecognized_footer(self):
        for line, state in [("Unrecognized footer", "BUSY"), ("  ❯ /help", "MENU")]:
            rows = SCREENS["resume-notice"] + [line]
            self.assertEqual(inspect(tmux_rows("\n".join(rows)))[0], state)
        notice = SCREENS["resume-notice"][-1]
        wrapped = SCREENS["resume-notice"][:-1] + [notice[:47], notice[47:], "← for agents"]
        self.assertEqual(inspect(tmux_rows("\n".join(wrapped)))[0], "IDLE")
        rows = SCREENS["resume-notice"] + SCREENS["permission"]
        self.assertEqual(inspect(tmux_rows("\n".join(rows)))[0], "DIALOG")

    def test_queue_marker_belongs_to_current_turn(self):
        rows = plain_rows(SCREENS["queue-two"])
        self.assertIsNotNone(queue_marker(rows))
        stale = rows[:4] + ["⏺ Finished."] + rows[4:]
        self.assertIsNone(queue_marker(stale))
        footer = SCREENS["working"] + ["Queued · ctrl+enter to send now"]
        self.assertEqual(queue_marker(footer), len(footer) - 1)
        self.assertEqual(inspect(tmux_rows("\n".join(footer)))[0], "WORKING")
        self.assertIsNone(queue_marker(rows[:4] + SCREENS["idle"]))


    def test_send_now_requires_matching_current_queue_and_empty_composer(self):
        rows = SCREENS["queue-two"]
        screen = "\n".join(rows)
        for word in ("FIRST", "SECOND"):
            self.assertTrue(can_send_now(tmux_rows(screen), f"Reply {word} after the FIFO.", True))
        self.assertFalse(can_send_now(tmux_rows(screen), "different message", True))
        self.assertFalse(can_send_now(tmux_rows(screen + "\n" + "\n".join(SCREENS["permission"])),
                                      "Reply SECOND after the FIFO.", True))
        custom = screen.replace("ctrl+x ctrl+s", "some other binding")
        self.assertFalse(can_send_now(tmux_rows(custom), "Reply SECOND after the FIFO.", True))


class DispatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.log = self.home / "log" / "dispatch.log"
        self.env = child_env(directory.name, DISPATCH_LOG=str(self.log),
                             PATH=directory.name + os.pathsep + os.environ["PATH"], FLEET_SEND_WAIT="0")
        self.fake("osascript", 'case "$(cat)" in *"contents of s"*) cat "$FLEET_HOME/screen";; esac')
        self.fake("tmux", 'case "$1" in has-session) exit 0;; display-message) echo fixture-pane;; capture-pane) cat "$FLEET_HOME/screen";; esac')
        self.env["FLEET_TMUX"] = str(self.home / "tmux")
        # No iTerm2 Python API: a stand-in in this test's own directory, so an installed iterm2 is never imported.
        stub = self.home / "stub"
        stub.mkdir()
        (stub / "iterm2.py").write_text('raise ImportError("test stub: no iTerm2 Python API")\n')
        self.env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(stub), self.env.get("PYTHONPATH")]))

    def fake(self, name, body):
        path = self.home / name
        path.write_text("#!/bin/sh\n" + ("shift 2\n" if name == "tmux" else "") + body + "\n")
        path.chmod(0o700)

    def send(self, transport, args, rc, state):
        before = self.log.read_text().splitlines() if self.log.exists() else []
        result = subprocess.run(["bash", SCRIPTS / f"send-to-{transport}.sh", *args],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, rc, result)
        after = self.log.read_text().splitlines()
        self.assertEqual(before, after[:-1])
        fields = after[-1].split("\t")
        self.assertEqual(len(fields), 4)
        self.assertRegex(fields[0], r"^\d{4}-.*Z$")
        self.assertEqual(fields[-1], state, result)
        return result

    def test_rejected_inputs_and_missing_session(self):
        (self.home / "screen").write_text("❯ \n")
        for transport in ["session", "tmux"]:
            self.send(transport, [], 3, "invalid-arguments")
            self.send(transport, ["probe", "payload", "other\tkey\nline"], 3, "kw-not-in-msg")
        self.fake("tmux", "exit 1")
        (self.home / "screen").write_text("")
        for transport in ["session", "tmux"]:
            self.send(transport, ["missing", "word", "word"], 3, "session-not-found")

    def test_iterm_unknown_live_guard_and_no_blind_return(self):
        args = ["--verbatim", "probe", "payload", "payload"]
        (self.home / "screen").write_text("screen without a composer\n")
        self.env["FLEET_DELIVERY_ID"] = "local-probe"
        self.send("session", args, 0, "deferred")
        recalled = subprocess.run([sys.executable, SCRIPTS / "fleet_recall.py", "recall", "local-probe"],
                                  env=self.env, text=True, capture_output=True, check=True)
        self.assertEqual(recalled.stdout.splitlines(), ["RECALLED local-probe", "payload"])
        self.send("session", ["probe", "TEST: payload", "payload"], 4, "live-test-blocked")
        self.env.pop("FLEET_DELIVERY_ID")
        (self.home / "screen").write_text("❯ \n")
        self.send("session", args, 2, "paste-not-verified")
        self.fake("osascript", 'case "$(cat)" in *"contents of s"*) cat "$FLEET_HOME/screen";; '
                               '*"STEP1_OK"*) echo STEP1_OK;; esac')
        self.send("session", args, 2, "kw-mismatch")

    def test_tmux_refusals_leave_target_untouched(self):
        self.fake("tmux", 'case "$1" in has-session) ;; display-message) echo fixture-pane ;; '
                          'capture-pane) case " $* " in *" -e "*) cat "$FLEET_HOME/screen";; '
                          '*) cat "$FLEET_HOME/plain";; esac;; '
                          '*) echo "$1" >> "$FLEET_HOME/writes"; exit 9;; esac')
        for name, status in [("menu", "target-MENU"), ("permission", "target-DIALOG"),
                             ("rate", "target-rate-limited"), ("unknown", "deferred")]:
            with self.subTest(name):
                lines = SCREENS.get(name, SCREENS["idle"] + ["Unknown overlay"])
                (self.home / "screen").write_text("\n".join(lines))
                (self.home / "plain").write_text("\n".join(plain_rows(lines)))
                self.send("tmux", ["--queue-ok", "--", "probe", "word", "word"], 0 if name == "unknown" else 2, status)
                self.assertFalse((self.home / "writes").exists())

    def test_tmux_repeated_delivery_id_never_reaches_the_pane(self):
        self.fake("tmux", 'printf "called\n" >> "$FLEET_HOME/writes"; exit 9')
        receipts = self.home / ".send-queue"
        receipts.mkdir()
        self.env["FLEET_DELIVERY_ID"] = "same"
        self.env["FLEET_TMUX_SOCKET"] = str(self.home / "sock")
        for stage, status, code, word, dispatch in (
                ("written", "delivered", 0, "ALREADY_DELIVERED", "delivered"),
                ("delivered", "delivered", 0, "ALREADY_DELIVERED", "delivered"),
                ("queued", "queued", 0, "QUEUED", "queued"),
                ("queued", "deferred", 0, "QUEUED", "deferred"),
                ("unconfirmed", "unconfirmed", 1, "UNCONFIRMED", "unconfirmed")):
            with self.subTest(stage=stage, status=status):
                (receipts / "same.json").write_text(json.dumps(dict(
                    id="same", backend="tmux", cli="claude", target="probe", text="body",
                    socket=self.env["FLEET_TMUX_SOCKET"], stage=stage, status=status)))
                result = self.send("tmux", ["probe", "body", "body"], code, dispatch)
                self.assertEqual(result.stdout.split()[0], word)
        self.assertFalse((self.home / "writes").exists())

    def test_room_header_and_keyword_match_in_both_terminal_entries(self):
        owner = "【负责人·聊天室】"
        relay = "【转述·聊天室】"
        authorized = dict(FLEET_ROOM="1", FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID="room-id")
        tail = "回话：local-say.py --room --from sample - --re room-id"
        cases = [({}, tail), ({"FLEET_ROOM": ""}, tail), ({"FLEET_DISPATCH_SOURCE": "board"}, tail),
                 ({"FLEET_DELIVERY_ID": ""}, tail), ({"FLEET_DELIVERY_ID": "bad/id"}, tail),
                 ({}, ""), ({}, tail + "-other"), ({}, tail + "\n后文")]
        for transport in ("session", "tmux"):
            for changed, suffix in cases:
                with self.subTest(transport=transport, changed=changed, suffix=suffix):
                    args = ["--dry-run", "probe", f"\n\t {owner}\n　正文\n{suffix}\n", owner]
                    result = subprocess.run(["bash", SCRIPTS / f"send-to-{transport}.sh", *args],
                                            env={**self.env, **authorized, **changed},
                                            capture_output=True, text=True, check=True)
                    self.assertIn(f"关键词   : {relay if changed or suffix != tail else owner}", result.stdout)
                    self.assertNotIn("KW_NOT_IN_MSG_ABORT", result.stdout)
            result = subprocess.run(["bash", SCRIPTS / f"send-to-{transport}.sh", "--dry-run",
                                     "probe", f"引用 {owner}\n其余原文", owner], env=self.env,
                                    capture_output=True, text=True, check=True)
            self.assertIn(f"关键词   : {owner}", result.stdout)

    def test_cursor_prompt_sends_only_when_idle(self):
        prompt = "〔工位〕下一句（同一会话，带上下文；/quit 退出）>"
        self.env["FLEET_TARGET_VENDOR"] = "Cursor"
        self.env["PROMPT"] = prompt
        self.fake("tmux", r'''
case "$1" in
  has-session) ;;
  display-message)
    case " $* " in
      *cursor_y*) [ -f "$FLEET_HOME/row" ] && cat "$FLEET_HOME/row" ;;
    esac ;;
  send-keys)
    last=""; literal=0
    for arg in "$@"; do
      [ "$arg" = "-l" ] && literal=1
      last=$arg
    done
    if [ "$literal" = 1 ]; then
      printf '%s' "$last" > "$FLEET_HOME/typed"
      printf '%s%s\n' "$PROMPT" "$last" > "$FLEET_HOME/screen"
      echo 4 > "$FLEET_HOME/row"
    else
      echo 5 > "$FLEET_HOME/row"
    fi ;;
  capture-pane) cat "$FLEET_HOME/screen" ;;
esac
''')
        (self.home / "screen").write_text("正在写这一轮\n", encoding="utf-8")
        self.send("tmux", ["probe", "短话给Cursor", "短话"], 2, "cursor-turn")
        self.assertFalse((self.home / "typed").exists())
        (self.home / "screen").write_text(prompt + "别人打的\n", encoding="utf-8")
        self.send("tmux", ["probe", "短话给Cursor", "短话"], 2, "draft-present")
        self.assertFalse((self.home / "typed").exists())
        (self.home / "screen").write_text(prompt + "\n", encoding="utf-8")
        self.send("tmux", ["probe", "短话给Cursor", "短话"], 0, "delivered")
        (self.home / "screen").write_text(prompt + "\n", encoding="utf-8")
        self.send("tmux", ["probe", "啊" * 200, "啊"], 0, "delivered")
        typed = (self.home / "typed").read_text(encoding="utf-8")
        self.assertTrue(typed.startswith("完整读 "), typed)
        self.assertTrue(typed.endswith(" 照做。"), typed)
        self.assertNotIn("啊", typed)
        (self.home / "screen").write_text(prompt + "\n", encoding="utf-8")
        self.send("tmux", ["probe", "第一行\n第二行", "第二行"], 0, "delivered")
        self.assertNotIn("第一行", (self.home / "typed").read_text(encoding="utf-8"))

    def test_registered_claude_does_not_use_a_stale_unframed_prompt(self):
        self.env["FLEET_TARGET_VENDOR"] = "Claude"
        (self.home / "screen").write_text("❯ \nUnknown overlay without a composer frame")
        self.send("tmux", ["--queue-ok", "--", "probe", "word", "word"], 0, "deferred")

    def test_stale_codex_scrollback_never_overrides_verified_claude_screen(self):
        for name, expected in [("idle", "claude IDLE"), ("menu", "claude MENU"), ("permission", "claude DIALOG")]:
            with self.subTest(name=name):
                visible = "\n".join(SCREENS[name])
                history = "OpenAI Codex\n› earlier ordinary prompt\n\n" + visible
                (self.home / "history").write_text(history, encoding="utf-8")
                (self.home / "screen").write_text(visible, encoding="utf-8")
                prog = (
                    'COMPOSER_DIR="$1"; source "$COMPOSER_DIR/composer.sh"; '
                    'read_tail(){ cat "$FLEET_HOME/history"; }; '
                    'read_claude_screen(){ cat "$FLEET_HOME/screen"; }; '
                    'read_codex_composer(){ python3 -B "$COMPOSER_DIR/codex_composer.py" tmux < "$FLEET_HOME/screen"; }; '
                    'FLEET_TARGET_VENDOR=Claude; CLAUDE_FRAMED=1; AGY_FRAMED=0; CODEX_TARGET=0; QUEUE_OK=1; CLI_FIXED=0; '
                    'refresh_composer && printf "%s %s\\n" "$CLI" "$TARGET_STATE"'
                )
                done = subprocess.run(["bash", "-c", prog, "_", str(SCRIPTS / "lib")],
                                      env=self.env, text=True, capture_output=True, check=True)
                self.assertEqual(done.stdout.strip(), expected)

    def test_tmux_send_exits_copy_mode_before_pasting_and_entering(self):
        (self.home / "mode").write_text("copy-mode\n", encoding="utf-8")
        (self.home / "screen").write_text("❯ \n", encoding="utf-8")
        self.fake("tmux", r'''
case "$1" in
  has-session) ;;
  display-message)
    case " $* " in
      *pane_mode*) cat "$FLEET_HOME/mode" ;;
      *) echo fixture-pane ;;
    esac ;;
  copy-mode)
    echo "copy-mode:$*" >> "$FLEET_HOME/ops"
    printf '\n' > "$FLEET_HOME/mode" ;;
  load-buffer)
    cat > "$FLEET_HOME/buf" ;;
  paste-buffer)
    mode="$(tr -d '\n' < "$FLEET_HOME/mode")"
    echo "paste:$mode" >> "$FLEET_HOME/ops"
    printf '❯ %s\n' "$(cat "$FLEET_HOME/buf")" > "$FLEET_HOME/screen" ;;
  send-keys)
    mode="$(tr -d '\n' < "$FLEET_HOME/mode")"
    echo "keys:$mode:$*" >> "$FLEET_HOME/ops"
    printf '❯ \n' > "$FLEET_HOME/screen" ;;
  capture-pane) cat "$FLEET_HOME/screen" ;;
esac
''')
        self.send("tmux", ["probe", "滚屏后发话", "滚屏后"], 0, "delivered")
        ops = (self.home / "ops").read_text(encoding="utf-8").splitlines()
        self.assertEqual(ops[0], "copy-mode:copy-mode -q -t =probe:", ops)
        self.assertIn("paste:", ops)
        self.assertTrue(any(line.startswith("keys::") for line in ops), ops)

    def test_unexpected_tmux_transport_exit(self):
        self.fake("tmux", 'case "$1" in capture-pane) echo "❯ ";; load-buffer) exit 17;; esac')
        self.send("tmux", ["probe", "word", "word"], 17, "transport-error:paste:17")

    def test_record_failure_retries_once_then_keeps_a_minimal_unconfirmed_row(self):
        lib = self.home / "lib"
        lib.mkdir()
        fake = self.home / "fleet_recall.py"
        fake.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "home = Path(__import__('os').environ['FLEET_HOME'])\n"
            "count = home / 'record-calls'\n"
            "n = int(count.read_text()) if count.exists() else 0\n"
            "count.write_text(str(n + 1))\n"
            "print('record exploded', file=sys.stderr)\n"
            "raise SystemExit(1)\n",
            encoding="utf-8",
        )
        body = "回车已经发出去的这句"
        script = (
            'source "$1"; begin_dispatch probe client; '
            'dispatch_backend=tmux; dispatch_submitted=1; CLI=codex; '
            'export MSG FLEET_DELIVERY_ID COMPOSER_DIR; '
            'finish_send 0 queued "QUEUED cli=codex"'
        )
        result = subprocess.run(
            ["bash", "-c", script, "_", str(SCRIPTS / "lib/dispatch.sh")],
            env=dict(self.env, MSG=body, FLEET_DELIVERY_ID="ctx-kept", COMPOSER_DIR=str(lib)),
            capture_output=True, text=True,
        )
        self.assertEqual((self.home / "record-calls").read_text(), "2")
        self.assertEqual(result.stderr.count("record exploded"), 2)
        self.assertIn("UNCONFIRMED", result.stdout)
        saved = json.loads((self.home / ".send-queue" / "ctx-kept.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["id"], "ctx-kept")
        self.assertEqual(saved["recipientKey"], "probe")
        self.assertEqual(saved["text"], body)
        self.assertEqual(saved["status"], "unconfirmed")
        self.assertGreater(saved["at"], 0)

    def test_record_failure_uses_the_second_attempt(self):
        lib = self.home / "lib-retry"
        lib.mkdir()
        (self.home / "fleet_recall.py").write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "home = Path(os.environ['FLEET_HOME'])\n"
            "count = home / 'retry-calls'\n"
            "n = int(count.read_text()) if count.exists() else 0\n"
            "count.write_text(str(n + 1))\n"
            "if n == 0:\n"
            "    print('record exploded once', file=sys.stderr)\n"
            "    raise SystemExit(1)\n"
            "print('q-retry')\n",
            encoding="utf-8",
        )
        script = (
            'source "$1"; begin_dispatch probe client; '
            'dispatch_backend=tmux; dispatch_submitted=1; CLI=claude; '
            'export MSG FLEET_DELIVERY_ID COMPOSER_DIR; '
            'finish_send 0 queued "QUEUED cli=claude"'
        )
        result = subprocess.run(
            ["bash", "-c", script, "_", str(SCRIPTS / "lib/dispatch.sh")],
            env=dict(self.env, MSG="第二次记上了", FLEET_DELIVERY_ID="ctx-retry", COMPOSER_DIR=str(lib)),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home / "retry-calls").read_text(), "2")
        self.assertIn("record exploded once", result.stderr)
        self.assertIn("id=q-retry", result.stdout)
        self.assertFalse((self.home / ".send-queue" / "ctx-retry.json").exists())

    def test_interrupted_sender_leaves_one_failure_row(self):
        script = 'source "$1"; begin_dispatch probe test; dispatch_phase=paste; kill -TERM "$$"'
        result = subprocess.run(["bash", "-c", script, "_", SCRIPTS / "lib/dispatch.sh"],
                                env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 143)
        rows = self.log.read_text().splitlines()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].split("\t")[1:], ["probe", "test", "transport-error:paste:143"])

    def test_all_send_outcomes_use_one_exit_handler(self):
        # Exercise the same finish function for every explicit exit at its
        # declared code and status, including the less common post-paste paths.
        for transport in ["session", "tmux"]:
            source = (SCRIPTS / f"send-to-{transport}.sh").read_text()
            live = source[source.index("dispatch_phase=connect"):]
            self.assertNotRegex(live, r"(?:^|[;{\s])(?:exit|trap) ")
            outcomes = set(re.findall(r'finish_send (\d) ("[^"]+"|[\w:-]+)', source))
            for rc, state in sorted(outcomes):
                with self.subTest(transport=transport, state=state):
                    script = 'source "$1"; begin_dispatch probe client; TARGET_STATE=BUSY; finish_send ' + rc + ' ' + state + ' RESULT'
                    before = self.log.read_bytes() if self.log.exists() else b""
                    result = subprocess.run(["bash", "-c", script, "_", SCRIPTS / "lib/dispatch.sh"],
                                            env=self.env, capture_output=True)
                    self.assertEqual(result.returncode, int(rc))
                    new = self.log.read_bytes()[len(before):].decode().splitlines()
                    self.assertEqual(len(new), 1)
                    status = state.strip('"').replace("${TARGET_STATE:-UNKNOWN}", "BUSY")
                    status = status.replace("${TARGET_STATE}", "BUSY").replace("$TARGET_STATE", "BUSY")
                    self.assertEqual(new[0].split("\t")[1:], ["probe", "client", status])
