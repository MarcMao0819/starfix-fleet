"""A disposable Codex-shaped terminal, real tmux transport and the board's transcript reader."""
import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tty
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import fleet_recall as recall
from fleet_env import child_env, module_fixture
from sessions import codex_queue

setUpModule, tearDownModule = module_fixture()


def event(body, mirror=False):
    when = datetime.now(timezone.utc).isoformat()
    if mirror:
        return dict(type="response_item", timestamp=when,
                    payload=dict(type="message", role="user", content=[dict(type="input_text", text=body)]))
    return dict(type="event_msg", timestamp=when, payload=dict(type="user_message", message=body))


def emit(handle, record):
    handle.write(json.dumps(record) + "\n")
    handle.flush()


def terminal(root, path):
    """A Codex-shaped pane. root/mode picks the shape; the default is a working turn under "tab to queue".
    startup: no turn; once Enter is pressed the footer turns to "Waiting for startup · esc cancel" and the
    Enter is held with the draft in the box, submitting once when root/startup goes away (the real order:
    the paste lands under the normal footer, the startup footer follows the key). idle: no turn,
    "tab to queue message" shows under any draft until root/hint-seconds after ready, then the normal
    footer; Enter submits at once."""
    draft, queued, submitted, held = "", [], 0, False
    if (root / "draft").exists():
        draft = (root / "draft").read_text()
    mode = (root / "mode").read_text().strip() if (root / "mode").exists() else "working"
    counts = dict(enters=0, submits=0, queued=0, backspaces=0)
    hint_until, hint_over = float("inf"), False
    tty.setraw(0)
    def count(name):
        counts[name] += 1
        (root / name).write_text(str(counts[name]))
    def footer():
        if mode == "startup":
            return "  Waiting for startup  · esc cancel" if held and (root / "startup").exists() else "  ← for agents · ? for shortcuts"
        if mode == "idle":
            return "  tab to queue message" if draft and not hint_over else "  ← for agents · ? for shortcuts"
        return "  tab to queue message"
    def draw():
        rows = ["• Working (2s • esc to interrupt)", ""] if mode == "working" else []
        if queued:
            rows += ["• Queued follow-up inputs", *["  ↳ " + body for body in queued], "    ⇧← edit last queued message", ""]
        rows += ["› " + (draft or "\x1b[2mAsk Codex to do anything\x1b[0m"), "", footer()]     # the example is dim, as in Codex
        sys.stdout.write("\x1b[?2004h\x1b[2J\x1b[H" + "\r\n".join(rows))
        sys.stdout.flush()
    def submit(log, body, mirror):
        emit(log, event(body))
        if mirror:
            emit(log, event(body, mirror=True))
    with path.open("a") as log:
        if mode == "startup":
            (root / "startup").touch()                      # Codex is still starting; Enter will be held
        draw()
        (root / "ready").touch()
        hint_until = (time.time() + float((root / "hint-seconds").read_text()) if (root / "hint-seconds").exists()
                      else float("inf"))                       # idle without hint-seconds: the hint never leaves
        data = b""
        while True:
            if not hint_over and time.time() >= hint_until:
                hint_over = True                                   # the hint left on its own; redraw once
                draw()
            if held and not (root / "startup").exists():
                submit(log, draft, True)                  # Codex finished starting: the held Enter lands once
                count("submits")
                draft, held = "", False
                draw()
            action = root / "drain"
            if action.is_file():
                for body in queued[1:]:
                    submit(log, body, True)
                queued.clear()
                draw()
                action.unlink()
            if not select.select([0], [], [], 0.05)[0]:
                continue
            chunk = os.read(0, 65536)
            if not chunk:
                return
            data += chunk
            while data:
                if data.startswith(b"\t"):
                    submitted += 1
                    (root / "submits").write_text(str(submitted))
                    if (root / "take-now").exists():
                        submit(log, draft, False)
                    else:
                        queued.append(draft)
                        count("queued")
                    draft, data = "", data[1:]
                elif data.startswith(b"\r"):
                    count("enters")
                    if mode == "startup" and (root / "startup").exists():
                        held = True                           # buffered under the startup footer
                    elif draft:
                        submit(log, draft, True)
                        count("submits")
                        draft = ""
                    data = data[1:]
                elif data.startswith(b"\x7f"):
                    draft = draft[:-1]
                    count("backspaces")
                    data = data[1:]
                elif b"\x1b[201~" in data:
                    pasted, data = data.split(b"\x1b[201~", 1)
                    draft += pasted.removeprefix(b"\x1b[200~").decode()
                else:
                    break
                draw()


class CodexQueue(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.log = self.root / "rollout.jsonl"
        self.log.write_text('{"type":"session_meta","payload":{}}\n')
        self.mark = codex_queue.bookmark(self.log)
        self.table = self.root / "fleet-table.json"
        self.table.write_text(json.dumps({"pilot": dict(backend="tmux", vendor="codex", session="term")}))
        env = child_env(self.root, HOME=str(self.root), FLEET_TABLE=str(self.table),
                        FLEET_TMUX_SOCKET=str(self.root / "sock"), CODEX_HOME=str(self.root / ".codex"))
        setup = patch.dict(os.environ, env)
        setup.start()
        self.addCleanup(setup.stop)
        for name in ("TMUX", "TMUX_PANE", "STARFIX_FEATURE_DOMAIN"):
            os.environ.pop(name, None)

    def place(self, ident, body, target="term"):
        row = dict(id=ident, backend="tmux", target=target, cli="codex", text=body, source="client",
                   at=time.time_ns(), socket=os.environ["FLEET_TMUX_SOCKET"], status="queued", codexMark=self.mark)
        member = recall.send_feed.member_for(recall.send_feed.roster(self.root), "tmux", target)
        recall.save(self.root, dict(row, recipientKey=member))

    def settle(self, path=None, screen=None):
        return recall.deliver_paths(self.root, "term", "codex", [path or self.log], screen=screen)

    def status(self, ident):
        return recall.load(self.root, ident)["status"]

    def take(self, *bodies):
        with self.log.open("a") as log:
            for body in bodies:
                emit(log, event(body))
                emit(log, event(body, mirror=True))

    def place_three(self):
        for ident in ("old", "second", "third"):
            self.place(ident, ident)

    def test_duplicate_input_and_mirror_only_consume_one_receipt_even_after_restart(self):
        self.place("a", "repeat")
        self.place("b", "repeat")
        self.take("repeat")
        self.assertEqual(self.settle(), ["a"])
        codex_queue.read_interval.cache_clear()
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.status("b"), "queued")
        self.take("repeat")
        self.assertEqual(self.settle(), ["b"])

    def test_retry_of_failed_or_recalled_text_can_be_taken_under_a_new_id(self):
        for ident, status in (("lost", "failed"), ("withdrawn", "recalled")):
            self.place(ident, "repeat")
            recall.save(self.root, dict(recall.load(self.root, ident), status=status))
        self.place("retry", "repeat")
        self.take("repeat")
        self.assertEqual(self.settle(), ["retry"])
        self.assertEqual([self.status(k) for k in ("lost", "withdrawn", "retry")],
                         ["failed", "recalled", "delivered"])

    def test_reassigned_terminal_cannot_supply_witnesses_for_old_member(self):
        self.place("old", "old")
        self.table.write_text(json.dumps({"other": dict(backend="tmux", session="term")}))
        self.place("second", "second")
        self.place("third", "third")
        self.take("second", "third")
        self.settle()
        self.assertEqual(self.status("old"), "queued")
        self.assertEqual(recall.pending_for(self.root, "term", recipient="other"), [])

    def test_complete_input_and_single_witness_allow_delayed_take(self):
        self.place_three()
        self.take("second")
        self.assertEqual(self.settle(), ["second"])
        self.take("old", "third")
        self.assertEqual(self.settle(), ["old", "third"])
        self.assertEqual(self.settle(), [])

    def test_other_target_other_session_and_reversed_takes_do_not_prove_gap(self):
        self.place_three()
        self.place("foreign", "unrelated", "other")
        self.take("unrelated", "third", "second")
        other = self.root / "other.jsonl"
        shutil.copy(self.log, other)
        self.assertEqual(self.settle(other), [])
        self.assertEqual(self.settle(), ["second", "third"])
        self.assertEqual(self.status("old"), "queued")
        self.assertEqual(self.status("foreign"), "queued")

    def test_partial_tail_bad_json_and_replaced_log_cannot_prove_absence(self):
        self.place_three()
        self.take("second", "third")
        complete = self.log.read_bytes()
        for bad in (b'{"type":', b'broken\n'):
            self.log.write_bytes(complete + bad)
            self.assertEqual(self.settle(), [])
            self.assertEqual(self.status("old"), "queued")
        self.log.rename(self.root / "original")
        self.log.write_bytes(complete)
        self.assertEqual(self.settle(), [])

    def test_still_visible_and_recalled_are_never_failed(self):
        self.place_three()
        self.take("second", "third")
        self.settle(screen=lambda: ["• Queued follow-up inputs", "  ↳ old"])
        self.assertEqual(self.status("old"), "queued")
        recall.save(self.root, dict(recall.load(self.root, "old"), status="recalled"))
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.status("old"), "recalled")

    def test_real_terminal_queue_to_member_page_and_owner_chat(self):
        self.check_real_terminal_queue_to_member_page_and_owner_chat()

    def test_socket_comparison_and_locks_preserve_live_spellings(self):
        real = self.root / "real"
        real.mkdir()
        link = self.root / "link"
        link.symlink_to(real.resolve(), target_is_directory=True)
        alias = str(link / "sock")
        canonical = str(real.resolve() / "sock")
        live_home = Path("/starfix-receipt-formal-fixture")
        row = dict(backend="tmux", target="term", socket=alias)
        with patch.dict(os.environ), \
                patch.object(recall, "_tmux_receipt_path", side_effect=AssertionError("formal socket was resolved")):
            os.environ.pop("FLEET_TEST_ISOLATED", None)
            self.assertFalse(recall.same_receipt_socket(live_home, "tmux", alias, canonical))
            self.assertTrue(recall.same_receipt_socket(live_home, "tmux", alias, alias))
            self.assertEqual(recall.terminal_lock_name(row, home=live_home), f"tmux:{alias}:term")
            self.assertEqual(recall.terminal_lock_name(dict(row, socket=""), home=live_home), "tmux:fleet:term")
        with patch.dict(os.environ, FLEET_TEST_ISOLATED="1"):
            self.assertTrue(recall.same_receipt_socket(live_home, "tmux", alias, canonical))
            self.assertEqual(recall.terminal_lock_name(row, home=live_home), f"tmux:{canonical}:term")

    def test_real_terminal_queue_with_socket_directory_symlink(self):
        real = self.root / "real"
        real.mkdir()
        link = self.root / "link"
        link.symlink_to(real.resolve(), target_is_directory=True)
        socket = link / "sock"
        with patch.dict(os.environ, FLEET_TMUX_SOCKET=str(socket)):
            self.check_real_terminal_queue_to_member_page_and_owner_chat()
        self.assertEqual(recall.load(self.root, "second")["socket"], str(socket.resolve()))

    def check_real_terminal_queue_to_member_page_and_owner_chat(self):
        from sessions.member_transcript import MemberTranscript
        from sessions.send_confirmation import WATCH_SECONDS, SECOND
        sys.path.insert(0, str(SCRIPTS / "fleet-board"))
        import board
        sid = str(uuid.uuid4())
        rollout = self.root / ".codex" / "sessions" / ("rollout-test-" + sid + ".jsonl")
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps(dict(type="session_meta", payload=dict(id=sid, cwd=str(self.root)))) + "\n")
        program = self.root / "codex"
        program.symlink_to(Path(__file__).resolve())
        binary = shutil.which("tmux")
        self.assertIsNotNone(binary)
        os.environ.update(FLEET_TMUX=binary, FLEET_DISPATCH_SOURCE="client")
        tmux = [binary, "-S", os.environ["FLEET_TMUX_SOCKET"]]
        subprocess.run([*tmux, "-f", "/dev/null", "new-session", "-d", "-s", "term", "-x", "100", "-y", "30",
                        "exec " + shlex.join([sys.executable, str(program), "--fixture", str(self.root), str(rollout)])],
                       check=True)
        self.addCleanup(subprocess.run, [*tmux, "kill-server"], capture_output=True)
        def wait(predicate):
            deadline = time.monotonic() + 6
            while not predicate() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(predicate())
        wait(lambda: (self.root / "ready").exists())
        def send(ident, body):
            return subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--codex", "term", body, body],
                                  env=dict(os.environ, FLEET_DELIVERY_ID=ident), text=True, capture_output=True,
                                  timeout=40)
        chat = self.root / "owner-chat.jsonl"
        with chat.open("w") as out:
            for ident in ("old", "second", "third"):
                done = send(ident, ident)
                self.assertEqual(done.stdout.strip(), "QUEUED cli=codex id=" + ident, done.stderr)
                self.assertEqual(recall.load(self.root, ident)["codexMark"]["path"], str(rollout.resolve()))
                emit(out, {"from": "负责人", "to": "测试成员", "deliveryId": ident, "recipientKey": "pilot",
                           "text": "（这家不支持插话，做完这一步才看到）" + ident})
        self.assertTrue(send("old", "old").stdout.startswith("QUEUED "))
        self.assertEqual(self.counts(), dict(queued=3, submits=3))
        (self.root / "drain").touch()
        wait(lambda: not (self.root / "drain").exists())
        service = MemberTranscript(dict(root=self.root, fleet_table=self.table))
        service.settle_confirmations(["old", "second", "third"])
        old = recall.load(self.root, "old")
        self.assertEqual((old["status"], old["stage"]), ("queued", "queued"), old)
        pending = [dict(id="old", text="old", status="queued", at=str(old["at"]))]
        page = service.page("member=pilot")
        self.assertEqual(page["pending"], pending, recall.load(self.root, "old"))
        self.assertEqual(recall.confirm("old", home=self.root, now=old["at"] + WATCH_SECONDS * SECOND), "unconfirmed")
        self.assertEqual([r["deliveryStatus"] for r in board.load_chat(chat, root=self.root)],
                         ["unconfirmed", "delivered", "delivered"])
        service.page("member=pilot")
        events = recall.send_feed.feed(self.root, "0")["events"]
        self.assertEqual([(e["id"], e["status"], e["to"], e["source"]) for e in events], [
            ("old", "queued", "pilot", "client"), ("second", "queued", "pilot", "client"),
            ("third", "queued", "pilot", "client"), ("second", "delivered", "pilot", "client"),
            ("third", "delivered", "pilot", "client"), ("old", "unconfirmed", "pilot", "client"),
        ])
        self.assertEqual([e["text"] for e in events[:3]], ["old", "second", "third"])
        self.assertTrue(all("text" not in e for e in events[3:]))
        self.assertEqual((self.root / "submits").read_text(), "3")
        self.assertEqual(recall.recall(self.root, "old")[0], recall.FAILED)
        self.assertEqual(send("old", "old").returncode, 1)
        self.assertEqual(send("second", "second").stdout.strip(), "ALREADY_DELIVERED cli=codex")
        with chat.open("a") as out:
            emit(out, {"from": "负责人", "to": "其他", "deliveryId": "old", "recipientKey": "other", "text": "old"})
        self.assertNotIn("deliveryStatus", board.load_chat(chat, root=self.root)[-1])
        (self.root / "take-now").touch()
        self.assertEqual(send("retry", "old").stdout.strip(), "DELIVERED cli=codex")
        self.assertEqual((self.root / "submits").read_text(), "4")
        self.assertEqual(self.status("old"), "unconfirmed")

    def real_terminal(self, sid=None, **mode):
        rollout = self.root / ".codex" / "sessions" / ("rollout-test-" + (sid or str(uuid.uuid4())) + ".jsonl")
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps(dict(type="session_meta", payload=dict(id=sid or str(uuid.uuid4()), cwd=str(self.root)))) + "\n")
        for name, value in mode.items():
            (self.root / name).write_text(str(value))
        program = self.root / "codex"
        program.symlink_to(Path(__file__).resolve())
        binary = shutil.which("tmux")
        self.assertIsNotNone(binary)
        os.environ.update(FLEET_TMUX=binary, FLEET_DISPATCH_SOURCE="client")
        tmux = [binary, "-S", os.environ["FLEET_TMUX_SOCKET"]]
        subprocess.run([*tmux, "-f", "/dev/null", "new-session", "-d", "-s", "term", "-x", "100", "-y", "30",
                        "exec " + shlex.join([sys.executable, str(program), "--fixture", str(self.root), str(rollout)])],
                       check=True)
        self.addCleanup(subprocess.run, [*tmux, "kill-server"], capture_output=True)
        self.tmux = tmux
        return rollout

    def wait(self, predicate, seconds=6, diag=None):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.05)
        if not predicate():
            screen = subprocess.run([*self.tmux, "capture-pane", "-p", "-t", "term"], capture_output=True, text=True).stdout
            self.fail("not reached in %ss\nscreen: %r\n%s" % (seconds, screen, diag() if diag else ""))

    def counts(self):
        return {name: int((self.root / name).read_text()) for name in ("enters", "submits", "queued", "backspaces")
                if (self.root / name).exists()}

    def send(self, ident, body):
        return subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--codex", "term", body, body],
                              env=dict(os.environ, FLEET_DELIVERY_ID=ident), text=True, capture_output=True, timeout=40)

    def test_real_terminal_idle_enters_once_and_claims_both_records(self):
        path = self.real_terminal(mode="idle", **{"hint-seconds": "0"})
        self.wait(lambda: (self.root / "ready").exists())
        sent = self.send("idle", "空闲直投")
        self.assertEqual((sent.returncode, sent.stdout.strip()), (0, "DELIVERED cli=codex"), sent.stderr)
        self.assertEqual(self.counts(), dict(enters=1, submits=1))
        self.assertEqual(recall.confirm("idle", home=self.root), "delivered")
        mark = recall.load(self.root, "idle")["position"]
        lines = path.read_bytes().splitlines(keepends=True)
        self.assertEqual(mark["codexOffsets"], [len(lines[0]), len(lines[0]) + len(lines[1])])
        self.assertEqual([codex_queue.codex_user_input(json.loads(line)) for line in lines[1:]],
                         ["空闲直投", "空闲直投"])

    def test_real_terminal_keeps_existing_draft(self):
        path = self.real_terminal(mode="idle", draft="还没写完", **{"hint-seconds": "0"})
        self.wait(lambda: (self.root / "ready").exists())
        before = path.read_bytes()
        with patch.dict(os.environ, FLEET_SEND_WAIT="1"):
            sent = self.send("draft", "不能覆盖草稿")
        self.assertEqual(sent.returncode, 2, sent.stdout)
        self.assertIn("COMPOSER_BUSY_ABORT", sent.stdout)
        self.assertEqual(self.counts(), {})
        self.assertEqual(path.read_bytes(), before)
        screen = subprocess.check_output([*self.tmux, "capture-pane", "-p", "-t", "term"], text=True)
        self.assertIn("还没写完", screen)
        self.assertNotIn("不能覆盖草稿", screen)

    def test_real_terminal_enter_under_startup_footer_is_held_and_delivers_once(self):
        # ① a just-started Codex still shows "Waiting for startup · esc cancel" when the first sentence is
        # pasted. Enter is pressed under it and held by Codex; the sender waits through one resident tmux
        # control connection until the box empties once, instead of calling it unconfirmed after 2.1 s.
        # (Here the roster has no agent_session; the live binding still resolves through the fixture process,
        # so the no-bookmark branch itself is covered by the fake-tmux tests.)
        rollout = self.real_terminal(mode="startup")
        self.wait(lambda: (self.root / "ready").exists())
        sender = subprocess.Popen(["bash", SCRIPTS / "send-to-tmux.sh", "--codex", "term", "新起首句", "新起首句"],
                                  env=dict(os.environ, FLEET_DELIVERY_ID="first"), text=True, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        self.wait(lambda: (self.root / "enters").exists(),           # Enter landed while the footer still showed
                 diag=lambda: "sender alive=%s counts=%s" % (sender.poll() is None, self.counts()))
        screen = subprocess.run([*self.tmux, "capture-pane", "-p", "-t", "term"], capture_output=True, text=True).stdout
        self.assertIn("Waiting for startup", screen)
        self.assertIn("新起首句", screen)
        self.assertEqual((self.root / "enters").read_text(), "1")
        time.sleep(2.6)                                              # past the sender's own 2.1 s read loop
        submitting = recall.load(self.root, "first")
        self.assertEqual(submitting["status"], "submitting")
        self.assertNotIn("stage", submitting)                       # nothing settled yet
        self.assertEqual(self.counts(), dict(enters=1))              # no second key of any kind
        (self.root / "startup").unlink()                             # Codex finishes starting
        out, err = sender.communicate(timeout=30)
        self.assertEqual((sender.returncode, out.strip()), (0, "DELIVERED cli=codex"), err)
        self.assertEqual(self.counts(), dict(enters=1, submits=1))
        records = [json.loads(line) for line in rollout.read_text().splitlines()[1:]]   # one input, its two mirrors
        self.assertEqual(sorted(item["type"] for item in records), ["event_msg", "response_item"])
        self.assertEqual([codex_queue.codex_user_input(item) for item in records], ["新起首句"] * 2)
        self.assertEqual(self.settle(rollout), [])                          # nothing else to take from it
        self.assertEqual(self.status("first"), "delivered")
        self.assertEqual(recall.load(self.root, "first")["stage"], "written")
        self.assertEqual(recall.confirm("first", home=self.root), "delivered")
        self.assertEqual([path.stem for path in (self.root / ".send-queue").glob("*.json")], ["first"])   # its receipt, nothing queued
        screen = subprocess.run([*self.tmux, "capture-pane", "-p", "-t", "term"], capture_output=True, text=True).stdout
        self.assertNotIn("新起首句", screen)                           # neither left in the box nor queued
        self.assertNotIn("Queued follow-up inputs", screen)


if __name__ == "__main__" and sys.argv[1:2] == ["--fixture"]:
    terminal(Path(sys.argv[2]), Path(sys.argv[3]))
