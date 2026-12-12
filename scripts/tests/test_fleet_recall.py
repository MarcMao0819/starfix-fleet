"""Recall of queued messages, driven through the real send script and a scripted terminal."""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()

RULE = "─" * 60
HINT = "Press up to edit queued messages"


def block(mark, text, indent):
    first, *rest = text.split("\n")
    return [mark + first] + [indent + line for line in rest]


def prompt(text, styled, taken):
    """One prompt the way Claude Code 2.1 draws it: a grey mark; the text grey while queued, white once taken."""
    if not styled:
        return block("❯ ", text, "  ")
    grey, ink = "\x1b[38;5;246m", "\x1b[38;5;231m" if taken else ""
    first, *rest = text.split("\n")
    return [grey + "❯ " + ink + first + "\x1b[39m"] + ["  " + (ink or grey) + line + "\x1b[39m" for line in rest]


def claude_screen(state, styled):
    styled = styled and not state.get("mono")
    rows = []
    for i, text in enumerate(state["sent"]):
        # `fresh`: the last few were taken a moment ago and nothing has been printed under them yet.
        rows += prompt(text, styled, True) + ([""] if i >= len(state["sent"]) - state.get("fresh", 0) else ["", "⏺ Noted.", ""])
    for i, text in enumerate(state["queue"]):
        rows += prompt(text, styled, False)
        rows.append("" if i < len(state["queue"]) - 1 else "  ⎿  Queued · ctrl+x ctrl+s to send now")
    rows += ["", "✻ Working… (12s · ↓ 233 tokens)", "", RULE]
    draft = state["draft"]
    if not draft and state["queue"]:
        rows.append("❯\xa0" + ("\x1b[2m" + HINT + "\x1b[0m" if styled else HINT))
    else:
        rows += block("❯\xa0", draft, "  ")
    busy = state["working"] and not draft
    return "\n".join(rows + [RULE, "  ⏵⏵ auto mode on" + (" · esc to interrupt" if busy else " (shift+tab to cycle)")])


def codex_screen(state, styled):
    # header="": a just-started Codex with no turn open. hint_reads / hint_until: its first
    # frames show "tab to queue message" under any draft, then the line leaves on its own.
    header = state.get("header", "• Working (19s • esc to interrupt)")
    rows = ([header, ""] if header else [""]) + []
    if state["queue"]:
        rows.append("• Queued follow-up inputs")
        for text in state["queue"]:
            rows += block("  ↳ ", text, "    ")
        rows += ["    " + state.get("hint", "⇧← edit last queued message"), "", ""]
    draft = state["draft"]
    example = "Ask Codex to do anything"
    rows += block("› ", draft, "  ") if draft else ["› " + ("\x1b[2m" + example + "\x1b[0m" if styled else example)]
    hint = state["working"] or state.get("hint_reads", 0) > 0 or time.time() < state.get("hint_until", 0)
    # startup: Enter landed while Codex was still starting; it is held and the footer says so
    footer = ("  Waiting for startup  · esc cancel" if state.get("startup")
              else "  tab to queue message" if draft and hint else "  ← for agents · ? for shortcuts")
    return "\n".join(rows + ["", "  GPT-6.2-Sol low · /tmp/sample · GPT-6.2-Sol · Context 100% left", footer])


def log_takes(state, taken):
    with Path(state["log"]).open("a") as handle:
        for text in taken:
            if state["kind"] == "claude":
                stamp = time.time_ns()
                handle.write(json.dumps({"type": "queue-operation", "operation": "dequeue", "timestamp": stamp}) + "\n")
                handle.write(json.dumps({
                    "type": "user", "timestamp": stamp,
                    "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                }, ensure_ascii=False) + "\n")
                continue
            else:
                item = dict(type="event_msg", payload=dict(type="user_message", message=text))
            handle.write(json.dumps(dict(item, timestamp=time.time_ns())) + "\n")


def control(args):
    """`tmux -C`: one resident client. Every command gets exactly one %begin/%end block."""
    number = 0
    if "attach-session" in args:              # the real server answers the attach with one empty block
        number += 1
        sys.stdout.write(f"%begin 0 {number} 0\n%end 0 {number} 0\n")
        sys.stdout.flush()
    for line in sys.stdin:
        words = shlex.split(line)
        if not words:
            continue
        number += 1
        out = ""
        if words[0] == "capture-pane":
            path = Path(os.environ["FLEET_HOME"]) / "terminal.json"
            state = json.loads(path.read_text())
            now = time.time()
            state["control_reads"].append(now)          # a read through the resident client
            out = (codex_screen if state["kind"] == "codex" else claude_screen)(state, "-e" in words)
            if state["kind"] == "codex" and state["draft"] and state.get("hint_reads", 0) > 0:
                state["hint_reads"] -= 1
                if state["hint_reads"] == 0:
                    state["hint_left_at"] = max(time.time(), now + 1e-6)
            path.write_text(json.dumps(state))
        sys.stdout.write(f"%begin 0 {number} 0\n{out}" + ("" if out.endswith("\n") else "\n") + f"%end 0 {number} 0\n")
        sys.stdout.flush()


def fake_tmux(args):
    if "-C" in args:
        return control(args)
    path = Path(os.environ["FLEET_HOME"]) / "terminal.json"
    state = json.loads(path.read_text())
    if state.get("tmux_delay"):
        time.sleep(state["tmux_delay"])
    cmd = args[0]
    if cmd == "display-message" and args[-1] == "#{pane_id}":
        print("%1")
    elif cmd == "display-message" and args[-1] == "#{pane_current_command}":
        print(state.get("foreground", ""))
    elif cmd == "display-message" and "#{FLEET_IMPORT_TOKEN}" in args[-1]:
        print(1 if state.get("import_token", "missing") in args[-1] else 0)
    elif cmd == "if-shell" and args[1] == "-F" and state.get("import_token"):
        if state["import_token"] in args[-3]:
            state["keys"].append("Enter")
            state["sent"].append(state.get("folded_original", state["draft"]))
            state["history"].append(state["draft"])
            state["draft"] = ""
        else:
            print("changed")
    elif cmd == "capture-pane":
        shown = state
        if state["draft"] and "-e" in args and state.get("stale_reads", 0):
            state["stale_reads"] -= 1
            shown = dict(state, draft="transient redraw")
        print((codex_screen if state["kind"] == "codex" else claude_screen)(shown, "-e" in args))
    elif cmd == "load-buffer":
        state["paste"] = sys.stdin.read()
    elif cmd == "paste-buffer":
        paste = state.pop("paste")
        if state.get("folded_original"):
            state["draft"] = f"[Pasted Content {len(paste)} chars]"
        else:
            state["draft"] += paste + state.get("concurrent_edit", "")
        state["pasted_at"] = time.time()
    elif cmd == "send-keys":
        for key in args[args.index("-t") + 2:]:
            state["keys"].append(key)
            state["key_at"].append(time.time())
            if key == "BSpace":
                state["draft"] = state["draft"][:-1]
            elif key in ("Enter", "Tab") and state["draft"]:
                if key == "Enter" and state.get("hold_enter"):
                    state["startup"] = True                         # buffered by Codex until it has started; draft stays
                else:
                    if not state.get("drop_submit"):
                        (state["queue"] if state["working"] else state["sent"]).append(state["draft"])
                    if "switchTo" in state:
                        Path(os.environ["FLEET_TABLE"]).write_text(json.dumps(state.pop("switchTo")))
                    state["history"].append(state["draft"])
                    state["draft"] = ""
            elif key == "Up" and not state["draft"]:
                if state.pop("race", False):       # the turn boundary takes the queue just before the key lands
                    log_takes(state, state["queue"])
                    state["sent"] += state["queue"]
                    state["queue"] = []
                if state["queue"]:
                    state["draft"], state["queue"] = "\n".join(state["queue"]), []
                elif state["history"]:
                    state["draft"] = state["history"][-1]
            elif key == "S-Left" and state["queue"]:
                state["draft"] = state["queue"].pop()
    else:
        assert cmd in ("has-session", "display-message", "list-panes"), args
    path.write_text(json.dumps(state))


class RecallThroughTerminal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        fake = self.home / "tmux"
        fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
        fake.chmod(0o700)
        self.env = child_env(temp.name, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(self.home / "test"),
                             FLEET_SEND_WAIT="0", DISPATCH_LOG=str(self.home / "dispatch.log"),
                             HOME=temp.name, CLAUDE_CONFIG_DIR=str(self.home / ".claude"),
                             CODEX_HOME=str(self.home / ".codex"))
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        self.env.pop("FLEET_DELIVERY_ID", None)
        self.terminal = self.home / "terminal.json"

    def screen(self, kind="claude", **extra):
        sid = str(uuid.uuid4())
        log = (self.home / ".claude/projects/sample" / (sid + ".jsonl") if kind == "claude" else
               self.home / ".codex/sessions" / ("rollout-sample-" + sid + ".jsonl"))
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch()
        table = self.home / "fleet-table.json"
        if not table.exists() or self.env.get("FLEET_TABLE"):
            table.write_text(json.dumps({"test": dict(backend="tmux", agent_session=sid, vendor=kind)}))
        state = {**dict(log=str(log), kind=kind, queue=[], sent=[], history=[], keys=[], key_at=[], control_reads=[],
                        draft="", working=True), **extra}
        self.terminal.write_text(json.dumps(state))

    def state(self):
        return json.loads(self.terminal.read_text())

    def edit(self, **changes):
        state = self.state()
        log_takes(state, [body for body in changes.get("sent", []) if body not in state["sent"]])
        self.terminal.write_text(json.dumps(dict(state, **changes)))

    def send(self, text, keyword=None, flag="--queue-ok", **env):
        done = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", flag, "--", "test", text, keyword or text],
                              env=dict(self.env, **env), text=True, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.split()[0], "QUEUED", done.stdout)
        return re.search(r" id=(\S+)", done.stdout)[1]

    def recall(self, ident):
        done = subprocess.run([sys.executable, "-B", SCRIPTS / "fleet-member.py", "recall", ident],
                              env=self.env, text=True, capture_output=True, timeout=30)
        first, _, rest = done.stdout.partition("\n")
        return done.returncode, first, rest.rstrip("\n")

    def test_claude_middle_message_is_withdrawn_and_the_others_keep_their_order(self):
        self.screen()
        one = self.send("第一句 alpha")
        two = self.send("第二句 第一行\n第二句 第二行", keyword="第二行", FLEET_DELIVERY_ID="say-1700000000000-7")
        three = self.send("第三句 gamma")
        self.assertEqual(two, "say-1700000000000-7")       # the client's own message id is the delivery id
        self.assertEqual(len({one, two, three}), 3)
        self.assertEqual(self.state()["queue"], ["第一句 alpha", "第二句 第一行\n第二句 第二行", "第三句 gamma"])

        self.assertEqual(self.recall(two), (0, "RECALLED " + two, "第二句 第一行\n第二句 第二行"))
        after = self.state()
        self.assertEqual(after["queue"], ["第一句 alpha", "第三句 gamma"])
        self.assertEqual((after["draft"], after["sent"]), ("", []))

        code, line, _ = self.recall(two)                     # a second attempt changes nothing
        self.assertEqual((code, line), (1, f"FAILED {two} 这句已经撤回过了"))
        self.assertEqual(self.state()["queue"], ["第一句 alpha", "第三句 gamma"])

        self.assertEqual(self.recall(three), (0, "RECALLED " + three, "第三句 gamma"))
        self.assertEqual(self.recall(one), (0, "RECALLED " + one, "第一句 alpha"))
        self.assertEqual((self.state()["queue"], self.state()["draft"]), ([], ""))

    def test_claude_already_taken_cannot_be_withdrawn_and_nothing_is_typed(self):
        self.screen()
        ident = self.send("早就送到的那句")
        state = self.state()
        self.edit(queue=[], sent=state["queue"], keys=[])    # the member took it at the end of its step
        self.assertEqual(self.recall(ident), (2, f"DELIVERED {ident} 已经送到，撤不回了", ""))
        self.assertEqual(self.state()["keys"], [])
        self.assertEqual(self.recall(ident)[0], 2)

    def test_claude_taken_earlier_while_newer_messages_wait(self):
        self.screen()
        old = self.send("先发的，已经被收走")
        new = self.send("后发的，还排着")
        self.edit(queue=["后发的，还排着"], sent=["先发的，已经被收走"], keys=[])
        self.assertEqual(self.recall(old), (2, f"DELIVERED {old} 已经送到，撤不回了", ""))
        self.assertEqual(self.state()["keys"], [])
        # 屏上认不出来的（比如折叠成一行的粘贴）：不猜，不动
        self.edit(queue=["[Pasted text #1 +40 lines]"])
        code, line, _ = self.recall(new)
        self.assertEqual((code, line), (1, f"FAILED {new} 对方那里排着话，但屏上认不出这句还在不在里面，没敢动"))
        self.assertEqual(self.state()["keys"], [])

    def test_claude_taken_while_the_key_is_on_its_way(self):
        self.screen()
        ident = self.send("刚好被收走的那句")
        self.edit(race=True, keys=[])
        self.assertEqual(self.recall(ident), (2, f"DELIVERED {ident} 已经送到，撤不回了", ""))
        after = self.state()
        self.assertEqual((after["sent"], after["queue"], after["draft"]), (["刚好被收走的那句"], [], ""))
        self.assertNotIn("Enter", after["keys"])             # the recalled history line is never sent again

    def test_claude_box_in_use_is_left_alone(self):
        self.screen()
        ident = self.send("排着的那句")
        self.edit(draft="有人正在这里打字", keys=[])
        code, line, _ = self.recall(ident)
        self.assertEqual((code, line), (1, f"FAILED {ident} 对方输入框里有字，或者正在确认、选择，没敢动"))
        after = self.state()
        self.assertEqual((after["queue"], after["draft"], after["keys"]), (["排着的那句"], "有人正在这里打字", []))

    def test_claude_queue_with_someone_elses_message_is_not_touched(self):
        theirs = "有人在终端里自己排的"
        for mono in (False, True):
            with self.subTest(mono=mono):
                self.screen(mono=mono)
                one, two = self.send("从这边发的 第一句"), self.send("从这边发的 第二句")
                self.edit(sent=["更早的一句，早就收走了"])
                mixed = [["从这边发的 第一句", theirs, "从这边发的 第二句"], ["从这边发的 第一句", "从这边发的 第二句", theirs]]
                if not mono:    # 屏上有收走的话作对照，颜色就分得出哪几句在排，排在最前的也认得出
                    mixed.append([theirs, "从这边发的 第一句", "从这边发的 第二句"])
                for queue in mixed:
                    self.edit(queue=queue, keys=[])
                    code, line, _ = self.recall(one)
                    self.assertEqual((code, line), (1, f"FAILED {one} 排队里有别人打的话，这句先不撤"))
                    after = self.state()
                    self.assertEqual((after["queue"], after["draft"], after["keys"]), (queue, "", []))
                # 别人那句被收走以后（紧挨在上面，还没有输出），照常能撤
                self.edit(queue=["从这边发的 第一句", "从这边发的 第二句"], sent=[theirs], fresh=1, keys=[])
                self.assertEqual(self.recall(one), (0, "RECALLED " + one, "从这边发的 第一句"))
                self.assertEqual((self.state()["queue"], self.state()["draft"]), (["从这边发的 第二句"], ""))
                self.assertEqual(self.recall(two), (0, "RECALLED " + two, "从这边发的 第二句"))

    def test_claude_unreadable_queue_is_put_back_whole(self):
        # 没有颜色的终端里，别人那句排在最前时屏上分不出它是在排还是刚被收走：取回后对不上，原样放回
        self.screen(mono=True)
        ident = self.send("从这边发的")
        self.edit(queue=["有人在终端里自己排的", "从这边发的"], keys=[])
        code, line, _ = self.recall(ident)
        self.assertEqual(code, 1)
        self.assertIn("不是从这边发的话", line)
        after = self.state()
        self.assertEqual((after["queue"], after["draft"]), (["有人在终端里自己排的\n从这边发的"], ""))

    def test_claude_prompt_just_taken_is_not_part_of_the_queue(self):
        # 对方刚收走两句、还没输出：它们紧挨着排队的那句，只有颜色不一样
        for mono, keys in ((False, []), (True, ["Up", "Enter"])):
            with self.subTest(mono=mono):
                self.screen(mono=mono)
                old, new = self.send("先发的，刚被收走"), self.send("后发的，还排着")
                self.edit(queue=["后发的，还排着"], sent=["有人手打的，也刚被收走", "先发的，刚被收走"], fresh=2, keys=[])
                self.assertEqual(self.recall(old), (2, f"DELIVERED {old} 已经送到，撤不回了", ""))
                after = self.state()     # 后面那句一个字不少，还在排
                self.assertEqual((after["queue"], after["draft"], after["keys"]), (["后发的，还排着"], "", keys))
                self.assertEqual(self.recall(new), (0, "RECALLED " + new, "后发的，还排着"))
                self.assertEqual((self.state()["queue"], self.state()["draft"]), ([], ""))

    def test_script_sends_are_journalled_for_starfix(self):
        # 书记在自己的 iTerm 标签里用脚本给成员发话：送到的、排上队的、追回的各记一笔
        tab = str(uuid.uuid4())
        (self.home / "fleet-table.json").write_text(json.dumps({
            "test": {"backend": "tmux", "name": "测试成员"}, "sec": {"backend": "iterm", "iterm": tab, "role": "secretary"}}))
        self.env.update(ITERM_SESSION_ID="w0t0p0:" + tab)
        for name in ("TMUX", "TMUX_PANE", "FLEET_TABLE"):
            self.env.pop(name, None)
        feed = lambda: [json.loads(line) for line in (self.home / ".send-feed.jsonl").read_text().splitlines()]
        self.screen()
        self.edit(working=False)
        done = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--", "test", "对方闲着，直接送到", "直接送到"],
                              env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(done.stdout.split()[0], "DELIVERED", done.stdout + done.stderr)
        self.assertNotIn(" id=", done.stdout)
        direct_id = "say-direct"
        done = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--", "test", "App 直达正文", "直达正文"],
                              env=dict(self.env, FLEET_DISPATCH_SOURCE="client", FLEET_DELIVERY_ID=direct_id),
                              text=True, capture_output=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout.split()[0]), (0, "DELIVERED"), done.stdout + done.stderr)
        direct, = [row for row in feed() if row["id"] == direct_id]
        self.assertEqual((direct["status"], direct["source"], direct["to"]), ("delivered", "client", "test"))
        self.assertNotIn("text", direct)
        receipt = json.loads((self.home / ".send-queue" / (direct_id + ".json")).read_text())
        self.assertEqual((receipt["status"], receipt["stage"], receipt["evidence"]), ("delivered", "delivered", "screen"))
        self.assertEqual(self.recall(direct_id), (1, f"FAILED {direct_id} 没有这个投递号的排队记录", ""))
        self.edit(working=True)
        ident = self.send("对方在忙，排上队")
        client_queued = self.send("App 排队正文", FLEET_DISPATCH_SOURCE="client")
        self.assertEqual(self.recall(ident)[0], 0)
        rows = feed()
        self.assertEqual([(r["status"], r.get("to"), r["from"], r.get("text")) for r in rows], [
            ("delivered", "test", "sec", None), ("delivered", "test", "sec", None),
            ("queued", "test", "sec", "对方在忙，排上队"), ("queued", "test", "sec", "App 排队正文"),
            ("recalled", None, "sec", None)])
        self.assertEqual([r["id"] for r in rows[1:]], [direct_id, ident, client_queued, ident])
        self.assertEqual(oct((self.home / ".send-feed.jsonl").stat().st_mode & 0o777), "0o600")

    def test_codex_old_queue_cannot_ack_a_dropped_submit(self):
        self.screen("codex", drop_submit=True)
        self.edit(queue=["already queued", "duplicate"])
        for body in ("new line", "duplicate"):
            with self.subTest(body=body):
                done = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--codex", "test", body, body],
                                      env=self.env, text=True, capture_output=True, timeout=30)
                self.assertEqual((done.returncode, done.stdout.split()[0]), (1, "UNCONFIRMED"))
                self.assertEqual(self.state()["queue"], ["already queued", "duplicate"])
        self.assertEqual(self.state()["keys"], ["Tab", "Tab"])
        rows = [json.loads(path.read_text()) for path in (self.home / ".send-queue").glob("*.json")]
        self.assertCountEqual([row["text"] for row in rows], ["new line", "duplicate"])
        for row in rows:
            self.assertEqual((row["status"], row["stage"]), ("unconfirmed", "unconfirmed"))
            self.assertNotIn("queue", row)

    def test_codex_late_full_read_submits_once_and_edits_stay_in_the_box(self):
        self.screen("codex", stale_reads=6)
        ident = self.send("late full paste", flag="--codex")
        self.assertTrue(ident)
        self.assertEqual((self.state()["draft"], self.state()["keys"], self.state()["queue"]),
                         ("", ["Tab"], ["late full paste"]))
        self.screen("codex", concurrent_edit=" + editor")
        done = subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", "--codex", "test", "ours", "ours"],
                              env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout.split()[0]), (2, "COMPOSER_BUSY_ABORT"))
        self.assertEqual((self.state()["draft"], self.state()["keys"], self.state()["queue"]),
                         ("ours + editor", [], []))

    def test_codex_only_the_newest_message_comes_back(self):
        self.screen("codex")
        first = self.send("codex 第一句", flag="--codex")
        last = self.send("codex 第二句 l1\ncodex 第二句 l2", keyword="l2", flag="--codex")
        self.assertEqual(self.state()["queue"], ["codex 第一句", "codex 第二句 l1\ncodex 第二句 l2"])
        self.edit(keys=[])

        code, line, _ = self.recall(first)
        self.assertEqual((code, line), (3, f"UNSUPPORTED {first} Codex 只能撤回最后排进去的那条，这句后面还排着 1 条，先撤后面的"))
        self.assertEqual(self.state()["keys"], [])

        self.edit(draft="有人正在这里打字")
        self.assertEqual(self.recall(last)[:2], (1, f"FAILED {last} 对方输入框里有字，没敢动"))
        self.edit(draft="", hint="⌥ + ↑ edit last queued message")
        self.assertEqual(self.recall(last)[0], 3)             # an unknown key binding is not guessed
        self.assertEqual(self.state()["keys"], [])

        self.edit(hint="⇧← edit last queued message")
        self.assertEqual(self.recall(last), (0, "RECALLED " + last, "codex 第二句 l1\ncodex 第二句 l2"))
        self.assertEqual((self.state()["queue"], self.state()["draft"]), (["codex 第一句"], ""))
        self.assertEqual(self.recall(first), (0, "RECALLED " + first, "codex 第一句"))
        self.assertEqual((self.state()["queue"], self.state()["draft"]), ([], ""))

    # ---- no receipt-context must never mean "possibly sent" ----
    def unbound(self, key="test", **fields):
        """The roster names the terminal but no session, like a crew before its first sentence."""
        table = self.home / "fleet-table.json"
        table.write_text(json.dumps({key: dict(backend="tmux", vendor="codex", **fields)}))

    def run_send(self, text, flag="--codex", **env):
        options = [flag] if flag else []
        return subprocess.run(["bash", SCRIPTS / "send-to-tmux.sh", *options, "--", "test", text, text],
                              env=dict(self.env, **env), text=True, capture_output=True, timeout=60)

    def assert_codex_startup_hint_delivered(self, done, state, text="新起首句", *, check_receipt=True):
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "DELIVERED cli=codex"), done.stdout + done.stderr)
        self.assertEqual((state["draft"], state["keys"], state["sent"], state["queue"]), ("", ["Enter"], [text], []))
        until = state.get("hint_left_at")
        self.assertIsNotNone(until, state)
        self.assertEqual(state.get("hint_reads", 0), 0, state)
        self.assertGreaterEqual(state["key_at"][-1], until)      # Enter only after the hint left
        # the resident reader really watched the hint while it showed and saw it leave before Enter
        self.assertTrue(any(state["pasted_at"] < seen < until for seen in state["control_reads"]), state)
        self.assertTrue(any(until <= seen <= state["key_at"][-1] for seen in state["control_reads"]), state)
        self.assertFalse(any(k < until for k in state["key_at"]))  # and no key at all while it showed
        if check_receipt:
            path, = (self.home / ".send-queue").glob("*.json")
            receipt = json.loads(path.read_text())
            self.assertEqual((receipt["stage"], receipt["evidence"]), ("delivered", "screen"))
            self.assertNotIn("codexMark", receipt)
        self.assertEqual((self.home / "dispatch.log").read_text().splitlines()[-1].split("\t")[-1], "delivered")

    def test_codex_startup_hint_without_bookmark_waits_for_it_to_leave_then_submits_once(self):
        # ① a just-started Codex, not bound yet: the draft sits under "tab to queue message"
        # until the resident reader has actually observed it on screen, then the hint leaves.
        self.screen("codex", working=False, header="", hint_reads=2)
        self.unbound()
        self.env.update(FLEET_CODEX_MARK_WAIT="0.3", FLEET_CODEX_WAIT="10")
        done = self.run_send("新起首句")
        self.assert_codex_startup_hint_delivered(done, self.state())

    def test_codex_startup_hint_without_bookmark_survives_slow_terminal_startup(self):
        # Slowing the private terminal fixture past the old 4s wall-clock window must still let
        # the real sender observe the hint through the resident reader and submit once after it leaves.
        self.screen("codex", working=False, header="", hint_reads=2, tmux_delay=0.3)
        self.unbound()
        self.env.update(FLEET_CODEX_MARK_WAIT="0.3", FLEET_CODEX_WAIT="10")
        started = time.time()
        done = self.run_send("新起首句")
        state = self.state()
        self.assertGreater(state["control_reads"][0] - started, 4.0, state)
        self.assert_codex_startup_hint_delivered(done, state)

    def test_codex_startup_hint_assertions_reject_early_duplicate_and_unobserved_sends(self):
        (self.home / "dispatch.log").write_text("stub\ttest\ttmux\tdelivered\n")
        ok_done = subprocess.CompletedProcess([], 0, "DELIVERED cli=codex\n", "")
        valid = dict(
            draft="", keys=["Enter"], sent=["新起首句"], queue=[],
            pasted_at=10.0, control_reads=[11.0, 11.5, 12.0],
            hint_reads=0, hint_left_at=11.6, key_at=[12.5],
        )
        self.assert_codex_startup_hint_delivered(ok_done, valid, check_receipt=False)
        bad_cases = {
            "early-before-hint-left": dict(valid, key_at=[11.2]),
            "early-hint-still-active": dict(valid, hint_reads=1, hint_left_at=None, control_reads=[11.0]),
            "no-control-read-after-hint-left": dict(valid, control_reads=[11.0, 11.5]),
            "unobserved-no-control-reads": dict(valid, control_reads=[]),
            "duplicate-enter": dict(valid, keys=["Enter", "Enter"], key_at=[12.5, 12.6]),
        }
        for name, broken in bad_cases.items():
            with self.subTest(case=name):
                with self.assertRaises(AssertionError):
                    self.assert_codex_startup_hint_delivered(ok_done, broken, check_receipt=False)

    def test_codex_startup_hint_that_stays_takes_our_draft_back_and_reports_busy(self):
        self.screen("codex", working=False, header="")
        self.unbound()
        self.edit(hint_until=time.time() + 60)
        self.env.update(FLEET_CODEX_MARK_WAIT="0.3", FLEET_CODEX_WAIT="1")
        done = self.run_send("新起首句")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(done.stdout.split()[0], "TARGET_STATE_UNKNOWN", done.stdout)
        self.assertIn("reason=tab-hint-without-bookmark", done.stdout)
        state = self.state()
        self.assertEqual((state["draft"], state["sent"], state["queue"]), ("", [], []))
        self.assertEqual(state["keys"], ["BSpace"] * len("新起首句"))    # our draft deleted, no submit key
        self.assertFalse(list((self.home / ".send-queue").glob("*.json")))
        rows = (self.home / "dispatch.log").read_text().splitlines()
        self.assertEqual([row.split("\t")[-1] for row in rows], ["busy:IDLE"])

    def test_new_codex_welcome_submits_once_with_an_idle_queue_hint(self):
        token = "a" * 32
        for case in ("owned", "wrong-owner", "tool-approval", "working", "foreign-draft"):
            with self.subTest(case=case):
                draft = "其他人的原草稿" if case == "foreign-draft" else ""
                header = {"working": "• Working (19s • esc to interrupt)",
                          "tool-approval": "Do you want to proceed?"}.get(case, "")
                self.screen("codex", working=case == "working", foreground="codex", import_token=token,
                            header=header, draft=draft, hint_until=time.time() + 30)
                self.unbound()
                welcome_token = "b" * 32 if case == "wrong-owner" else token
                done = self.run_send("新建专属首句", flag="", FLEET_CODEX_WELCOME_TOKEN=welcome_token,
                                     FLEET_CODEX_MARK_WAIT="0.1", FLEET_CODEX_WAIT="0.1")
                state = self.state()
                if case != "owned":
                    self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertEqual((state["keys"], state["sent"], state["queue"]), ([], [], []))
                    self.assertEqual(state["draft"], draft)
                else:
                    self.assertEqual((done.returncode, done.stdout.strip()), (0, "DELIVERED cli=codex"),
                                     done.stdout + done.stderr)
                    self.assertEqual((state["keys"], state["sent"], state["queue"]), (["Enter"], ["新建专属首句"], []))

    def test_new_codex_welcome_refuses_an_unverified_fold(self):
        token = "a" * 32
        self.screen("codex", working=False, foreground="codex", import_token=token,
                    header="", folded_original="FOREIGN_FOLD_SECRET")
        self.unbound()
        done = self.run_send("DROPPROBE", flag="", FLEET_CODEX_WELCOME_TOKEN=token)
        state = self.state()
        self.assertEqual((done.returncode, done.stdout.split()[0], state["draft"], state["keys"], state["sent"]),
                         (2, "KW_MISMATCH_ABORT", "[Pasted Content 9 chars]", [], []))

    def test_codex_enter_held_under_startup_footer_that_stays_stays_unconfirmed_with_one_enter(self):
        # Enter was already pressed when Codex's own startup footer took the box: it may go out, so the
        # sender neither withdraws nor types again. After the bound it answers UNCONFIRMED (rc1).
        self.screen("codex", working=False, header="", hold_enter=True)
        self.env["FLEET_CODEX_WAIT"] = "1"
        done = self.run_send("新起首句")
        self.assertEqual((done.returncode, done.stdout.strip()), (1, "UNCONFIRMED cli=codex"), done.stdout + done.stderr)
        state = self.state()
        self.assertEqual((state["keys"], state["draft"], state["startup"]), (["Enter"], "新起首句", True))
        self.assertEqual((state["sent"], state["queue"]), ([], []))
        self.assertEqual((self.home / "dispatch.log").read_text().splitlines()[-1].split("\t")[-1], "unconfirmed")

    def test_codex_enter_held_under_startup_footer_waits_through_one_reader_until_it_lands_once(self):
        # The same, but Codex finishes starting 4.2 s after the Enter landed (past the sender's own read
        # loop, nominally 2.1 s but each read spawns a process): the held Enter lands once and the sender
        # sees the box empty through the resident reader (no second key), so DELIVERED, not UNCONFIRMED.
        self.screen("codex", working=False, header="", hold_enter=True)
        self.env["FLEET_CODEX_WAIT"] = "10"
        outcome = []
        def sender():
            outcome.append(self.run_send("新起首句"))
        worker = threading.Thread(target=sender)
        worker.start()
        self.addCleanup(worker.join, 60)
        deadline = time.time() + 30
        while "Enter" not in self.state()["keys"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertIn("Enter", self.state()["keys"])
        time.sleep(4.2)
        state = self.state()
        tmp = self.terminal.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(state, startup=False, hold_enter=False, draft="", sent=state["sent"] + [state["draft"]])))
        os.replace(tmp, self.terminal)                           # the resident reader may be mid-read
        worker.join(60)
        done = outcome[0]
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "DELIVERED cli=codex"), done.stdout + done.stderr)
        state = self.state()
        self.assertEqual((state["keys"], state["sent"], state["queue"]), (["Enter"], ["新起首句"], []))
        self.assertEqual((self.home / "dispatch.log").read_text().splitlines()[-1].split("\t")[-1], "delivered")

    def test_unlisted_codex_reports_retryable_busy_and_delivers_once_idle(self):
        # ③ a Codex session that is in no roster: no member, no path, nothing to wait for
        self.screen("codex")
        (self.home / "fleet-table.json").write_text(json.dumps({"other": dict(backend="tmux", vendor="codex")}))
        done = self.run_send("没登在清单里")
        self.assertEqual((done.returncode, done.stdout.split()[0]), (2, "COMPOSER_BUSY_ABORT"), done.stdout + done.stderr)
        self.assertIn("reason=no-receipt-context", done.stdout)
        state = self.state()
        self.assertEqual((state["draft"], state["keys"], state["queue"]), ("", [], []))
        self.assertFalse(list((self.home / ".send-queue").glob("*.json")))
        self.assertEqual((self.home / "dispatch.log").read_text().splitlines()[-1].split("\t")[-1], "busy:WORKING")
        self.edit(working=False, header="", keys=[], key_at=[])
        done = self.run_send("没登在清单里")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "DELIVERED cli=codex"), done.stdout + done.stderr)
        self.assertEqual((self.state()["keys"], self.state()["sent"]), (["Enter"], ["没登在清单里"]))

    def test_bound_busy_codex_whose_bookmark_is_a_half_line_queues_with_the_mark(self):
        # ② bound and working; the rollout ends mid-line when the send starts, and the line completes a second later
        self.screen("codex")
        path = Path(self.state()["log"])
        path.write_text('{"type":"session_meta","payload":{}}\n{"type":"event_msg","payload":{"type":"token_count"')
        self.assertFalse(path.read_bytes().endswith(b"\n"))
        timer = threading.Timer(2.5, lambda: path.write_text(path.read_text() + ',"info":null}}\n'))
        timer.start()
        self.addCleanup(timer.join)
        self.env["FLEET_CODEX_MARK_WAIT"] = "8"
        done = self.run_send("忙时排一句")
        self.assertEqual((done.returncode, done.stdout.split()[0]), (0, "QUEUED"), done.stdout + done.stderr)
        ident = re.search(r" id=(\S+)", done.stdout)[1]
        row = json.loads((self.home / ".send-queue" / (ident + ".json")).read_text())
        self.assertEqual((row["status"], row["codexMark"]["offset"]), ("queued", path.stat().st_size))
        self.assertEqual((self.state()["keys"], self.state()["queue"]), (["Tab"], ["忙时排一句"]))

    def test_bound_busy_codex_without_any_bookmark_reports_busy_without_typing(self):
        self.screen("codex")
        Path(self.state()["log"]).write_text('{"type":"session_meta","payload":{}}\n{"type":"event_msg","payload":{"type":"tok')
        self.env["FLEET_CODEX_MARK_WAIT"] = "0.5"
        done = self.run_send("忙时排一句")
        self.assertEqual((done.returncode, done.stdout.split()[0]), (2, "COMPOSER_BUSY_ABORT"), done.stdout + done.stderr)
        self.assertIn("reason=no-receipt-context", done.stdout)
        self.assertEqual((self.state()["draft"], self.state()["keys"], self.state()["queue"]), ("", [], []))
        self.assertFalse(list((self.home / ".send-queue").glob("*.json")))

    def test_unknown_id_and_other_programs(self):
        self.assertEqual(self.recall("say-0-0"), (1, "FAILED say-0-0 没有这个投递号的排队记录", ""))
        self.assertEqual(self.recall("../../etc")[0], 1)
        import fleet_recall
        ident = fleet_recall.record(self.home, "tmux", "test", "opencode", "排在别家的话")
        self.assertEqual(self.recall(ident), (3, f"UNSUPPORTED {ident} 这家的排队撤不回", ""))


class RecallFromDesktop(unittest.TestCase):
    def test_delete_is_confirmed_before_the_text_is_returned(self):
        import fleet_recall
        from sessions import codex_desktop as desk
        sid, queue_id = str(uuid.uuid4()), str(uuid.uuid4())
        calls = []

        class Api:
            deleted = True

            def call(self, method, **params):
                calls.append((method, params))
                if method == "thread/queue/list":
                    return {"data": [{"id": queue_id, "clientUserMessageId": "c", "input": [{"type": "text", "text": "桌面版排着的话"}]}]}
                if method == "thread/queue/delete":
                    return {"deleted": self.deleted}
                raise ValueError("桌面版没有接受连接")

        @contextmanager
        def control():
            yield Api()

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, child_env(temp)):
            folder = Path(temp) / ".codex-desktop-receipts"
            folder.mkdir()
            ledger = folder / (sid + ".json")

            def seed():
                ledger.write_text(json.dumps([dict(id="say-9", queue=queue_id, status="queued", source=None, mark=None, hash="x")]))

            seed()
            with patch.object(desk, "control", control):
                self.assertEqual(fleet_recall.recall(temp, "say-9"), (fleet_recall.RECALLED, "桌面版排着的话"))
                self.assertEqual(calls[-1], ("thread/queue/delete", {"threadId": sid, "queuedSubmissionId": queue_id}))
                self.assertEqual(json.loads(ledger.read_text()), [])
                self.assertEqual(fleet_recall.recall(temp, "say-9")[0], fleet_recall.FAILED)   # no such record any more

                seed()
                Api.deleted = False
                self.assertEqual(fleet_recall.recall(temp, "say-9")[0], fleet_recall.FAILED)
                self.assertEqual(json.loads(ledger.read_text())[0]["status"], "queued")

                from sessions import codex_receipts
                def race(rows, session):
                    if calls and calls[-1][0] == "thread/queue/delete":
                        rows[0]["status"] = "delivered"
                calls.clear()
                with patch.object(codex_receipts, "reconcile", race):
                    self.assertEqual(fleet_recall.recall(temp, "say-9"), (fleet_recall.DELIVERED, fleet_recall.GONE))
                self.assertEqual(json.loads(ledger.read_text())[0]["status"], "delivered")
                seed()

            @contextmanager
            def refused():
                raise OSError("no socket")
                yield

            with patch.object(desk, "control", refused):
                status, reason = fleet_recall.recall(temp, "say-9")
                self.assertEqual(status, fleet_recall.FAILED)
                self.assertIn("连不上 Codex 桌面版", reason)


class QueueTakenTests(unittest.TestCase):
    def test_old_copy_does_not_deliver_and_one_event_takes_one_row(self):
        import fleet_recall
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, child_env(temp)):
            home = Path(temp)
            folder = home / ".send-queue"
            folder.mkdir()
            now = 1_700_000_000_000_000_000

            def write(ident, text, at, target="pilot"):
                (folder / f"{ident}.json").write_text(json.dumps({
                    "id": ident, "backend": "tmux", "target": target, "cli": "claude",
                    "text": text, "source": "client", "at": at, "status": "queued",
                }), encoding="utf-8")

            write("old", "同一句", now)
            write("new", "同一句", now + 5_000_000_000)
            write("other", "另一句", now)
            write("elsewhere", "同一句", now, target="other")
            write("short", "短号那句", now, target="abcdef01-rest")
            self.assertEqual([item["id"] for item in fleet_recall.queued_for(home, "pilot")], ["old", "other", "new"])
            self.assertEqual(fleet_recall.queued_for(home, "abcdef01"), [{"id": "short", "text": "短号那句"}])
            early = now - 5_000_000_000
            self.assertEqual(fleet_recall.deliver_taken(home, [(early, "同一句")]), [])
            self.assertEqual(json.loads((folder / "old.json").read_text())["status"], "queued")
            changed = fleet_recall.deliver_taken(home, [(now + 1_000_000_000, "同一句")], target="pilot")
            self.assertEqual(changed, ["old"])
            self.assertEqual(json.loads((folder / "old.json").read_text())["status"], "delivered")
            self.assertEqual(json.loads((folder / "new.json").read_text())["status"], "queued")
            self.assertEqual(json.loads((folder / "elsewhere.json").read_text())["status"], "queued")
            from datetime import datetime, timezone
            base = 1_763_000_000

            def iso(seconds):
                return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")

            log = home / "session.jsonl"
            log.write_text("\n".join([
                json.dumps({"type": "queue-operation", "operation": "enqueue", "content": "另一句",
                            "timestamp": iso(base)}),
                json.dumps({"type": "queue-operation", "operation": "dequeue", "timestamp": iso(base + 10)}),
                json.dumps({"type": "user", "timestamp": iso(base + 10),
                            "message": {"role": "user", "content": [{"type": "text", "text": "另一句"}]}}),
            ]) + "\n", encoding="utf-8")
            at = fleet_recall.as_ns(iso(base + 1))
            (folder / "other.json").write_text(json.dumps({
                "id": "other", "backend": "tmux", "target": "pilot", "cli": "claude",
                "text": "另一句", "source": "client", "at": at, "status": "queued",
            }), encoding="utf-8")
            self.assertEqual(fleet_recall.deliver_from_log(home, log, "pilot"), ["other"])
            self.assertEqual(json.loads((folder / "other.json").read_text())["status"], "delivered")
            feed = (home / ".send-feed.jsonl").read_text(encoding="utf-8")
            self.assertIn('"status": "delivered"', feed)
            self.assertIn('"id": "other"', feed)

    def test_codex_user_text_delivers_the_matching_queued_row(self):
        import fleet_recall
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, child_env(temp)):
            home = Path(temp)
            folder = home / ".send-queue"
            folder.mkdir()
            base = 1_763_000_000

            def iso(seconds):
                return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")

            at = fleet_recall.as_ns(iso(base + 1))
            (folder / "brief.json").write_text(json.dumps({
                "id": "brief", "backend": "tmux", "target": "pilot", "cli": "codex",
                "text": "核对样例", "source": "tmux", "at": at, "status": "queued",
            }), encoding="utf-8")
            log = home / "rollout.jsonl"
            log.write_text(json.dumps({
                "type": "response_item", "timestamp": iso(base + 5),
                "payload": {"type": "message", "role": "user",
                            "content": [{"type": "input_text", "text": "核对样例"}]},
            }) + "\n", encoding="utf-8")
            self.assertEqual(fleet_recall.deliver_from_codex(home, log, "pilot"), ["brief"])
            self.assertEqual(json.loads((folder / "brief.json").read_text())["status"], "delivered")

    def test_agy_user_input_delivers_the_matching_queued_row(self):
        import sqlite3
        import fleet_recall
        from datetime import datetime, timezone

        def varint(value):
            out = bytearray()
            while True:
                piece = value & 0x7F
                value >>= 7
                if value:
                    out.append(piece | 0x80)
                else:
                    out.append(piece)
                    return bytes(out)

        def proto_varint(field, value):
            return varint((field << 3) | 0) + varint(value)

        def proto_bytes(field, raw):
            raw = raw.encode("utf-8") if isinstance(raw, str) else raw
            return varint((field << 3) | 2) + varint(len(raw)) + raw

        def user_payload(text, seconds):
            stamp = proto_bytes(1, proto_varint(1, seconds) + proto_varint(2, 0))
            body = proto_bytes(19, proto_bytes(2, text))
            return proto_varint(1, 14) + proto_varint(4, 3) + proto_bytes(5, stamp) + body

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, child_env(temp)):
            home = Path(temp)
            folder = home / ".send-queue"
            folder.mkdir()
            base = 1_763_000_000
            iso = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")
            at = fleet_recall.as_ns(iso(base + 1))
            (folder / "agy-q.json").write_text(json.dumps({
                "id": "agy-q", "backend": "iterm", "target": "AGY-WIN-1", "cli": "agy",
                "text": "排队后被取走", "source": "client", "at": at, "status": "queued",
            }), encoding="utf-8")
            db = home / "conv.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE steps (idx integer primary key, step_type integer NOT NULL, status integer NOT NULL, step_payload blob)")
            conn.execute("INSERT INTO steps VALUES (0, 14, 3, ?)", (user_payload("更早的一句", base - 10),))
            conn.commit()
            self.assertEqual(fleet_recall.deliver_from_agy(home, db, "AGY-WIN-1"), [])
            conn.execute("INSERT INTO steps VALUES (1, 14, 3, ?)", (user_payload("排队后被取走", base + 5),))
            conn.commit()
            conn.close()
            self.assertEqual(fleet_recall.deliver_from_agy(home, db, "AGY-WIN-1"), ["agy-q"])
            self.assertEqual(json.loads((folder / "agy-q.json").read_text())["status"], "delivered")
            feed = (home / ".send-feed.jsonl").read_text(encoding="utf-8")
            self.assertIn('"status": "delivered"', feed)
            self.assertIn('"id": "agy-q"', feed)


class StaleQueueTests(unittest.TestCase):
    """Merged takes, an earlier session, a still-visible Codex line, and a short phrase."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        self.folder = self.home / ".send-queue"
        self.folder.mkdir()
        self.now = 1_700_000_000_000_000_000

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, ident, text, at=None, target="pilot", cli="claude", status="queued"):
        (self.folder / f"{ident}.json").write_text(json.dumps({
            "id": ident, "backend": "tmux", "target": target, "cli": cli,
            "socket": os.environ.get("FLEET_TMUX_SOCKET", ""),
            "text": text, "source": "client", "at": self.now if at is None else at, "status": status,
        }), encoding="utf-8")

    def status(self, ident):
        return json.loads((self.folder / f"{ident}.json").read_text(encoding="utf-8"))["status"]

    def test_merged_take_delivers_each_queued_line(self):
        import fleet_recall
        self.write("left", "先看左边那张")
        self.write("right", "这版边角能看清", at=self.now + 1_000)
        merged = "先看左边那张\n这版边角能看清"
        changed = fleet_recall.deliver_taken(self.home, [(self.now + 5_000_000_000, merged)], target="pilot")
        self.assertEqual(changed, ["left", "right"])
        self.assertEqual(self.status("left"), "delivered")
        self.assertEqual(self.status("right"), "delivered")

    def test_one_exact_event_still_delivers_only_one_identical_row(self):
        import fleet_recall
        self.write("old", "同一句")
        self.write("also", "同一句", at=self.now + 1_000)
        changed = fleet_recall.deliver_taken(self.home, [(self.now + 2_000_000_000, "同一句")], target="pilot")
        self.assertEqual(changed, ["old"])
        self.assertEqual(self.status("also"), "queued")

    def test_short_phrase_inside_a_longer_line_is_not_delivered(self):
        import fleet_recall
        self.write("short", "可以")
        self.write("ok", "好")
        fleet_recall.deliver_taken(self.home, [(self.now + 5_000_000_000, "可以了这版能看清")], target="pilot")
        self.assertEqual(self.status("short"), "queued")
        self.assertEqual(self.status("ok"), "queued")
        fleet_recall.deliver_taken(self.home, [(self.now + 6_000_000_000, "先看左边那张\n好")], target="pilot")
        self.assertEqual(self.status("ok"), "delivered")
        self.assertEqual(self.status("short"), "queued")

    def test_text_taken_by_the_earlier_session_is_delivered(self):
        import fleet_recall
        from datetime import datetime, timezone
        base = 1_763_000_000

        def iso(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")

        text = "清会话前收走的那句"
        at = fleet_recall.as_ns(iso(base + 1))
        self.write("kept", text, at=at)
        old = self.home / "old.jsonl"
        current = self.home / "current.jsonl"
        old.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in [
            {"type": "queue-operation", "operation": "dequeue", "timestamp": iso(base + 5)},
            {"type": "user", "timestamp": iso(base + 5),
             "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
        ]) + "\n", encoding="utf-8")
        current.write_text("", encoding="utf-8")
        changed, released = fleet_recall.settle_queue(
            self.home, "pilot", "claude", current, earlier=[old], idle=True, screen_lines=[])
        self.assertEqual(changed, ["kept"])
        self.assertEqual(released, [])
        self.assertEqual(self.status("kept"), "delivered")

    def _iso(self, seconds):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")

    def _claude_queue(self, name, text, rows):
        import fleet_recall
        at = fleet_recall.as_ns(self._iso(1_763_000_001))
        self.write(name, text, at=at)
        log = self.home / f"{name}.jsonl"
        log.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
        return log

    def test_popall_without_a_later_send_is_recalled_not_delivered(self):
        import fleet_recall
        text = "拖回输入框还没发出"
        base = 1_763_000_000
        log = self._claude_queue("held", text, [
            {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": self._iso(base)},
            {"type": "queue-operation", "operation": "popAll", "content": text, "timestamp": self._iso(base + 5)},
        ])
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), [])
        self.assertEqual(self.status("held"), "recalled")
        feed = (self.home / ".send-feed.jsonl").read_text(encoding="utf-8")
        self.assertIn('"status": "recalled"', feed)
        self.assertNotIn('"status": "delivered"', feed)
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), [])
        self.assertEqual(self.status("held"), "recalled")

    def test_popall_then_the_same_words_are_delivered(self):
        import fleet_recall
        from sessions.transcript import queue_taken
        text = "拖回去又原样发出"
        base = 1_763_000_000
        sent_at = self._iso(base + 8)
        log = self._claude_queue("sent", text, [
            {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": self._iso(base)},
            {"type": "queue-operation", "operation": "popAll", "content": text, "timestamp": self._iso(base + 5)},
            {"type": "user", "timestamp": sent_at,
             "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
        ])
        self.assertEqual(queue_taken(log), [(fleet_recall.as_ns(sent_at), text)])
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), ["sent"])
        self.assertEqual(self.status("sent"), "delivered")

    def test_popall_pulled_back_then_sent_on_a_later_read_is_delivered(self):
        import fleet_recall
        text = "先拖回过一会儿才发出"
        base = 1_763_000_000
        log = self._claude_queue("later", text, [
            {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": self._iso(base)},
            {"type": "queue-operation", "operation": "popAll", "content": text, "timestamp": self._iso(base + 5)},
        ])
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), [])
        self.assertEqual(self.status("later"), "recalled")
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "user", "timestamp": self._iso(base + 20),
                                     "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
                                    ensure_ascii=False) + "\n")
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), ["later"])
        self.assertEqual(self.status("later"), "delivered")

    def test_remove_is_recalled_not_delivered(self):
        import fleet_recall
        text = "从队列里删掉的这句"
        base = 1_763_000_000
        log = self._claude_queue("pulled", text, [
            {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": self._iso(base)},
            {"type": "queue-operation", "operation": "remove", "content": text, "timestamp": self._iso(base + 5)},
        ])
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), [])
        row = json.loads((self.folder / "pulled.json").read_text(encoding="utf-8"))
        self.assertEqual(row["status"], "recalled")
        self.assertEqual(row["reason"], "removed-from-queue")

    def test_pasted_remove_matches_the_shorter_ledger_text(self):
        import fleet_recall
        ledger = "账上这句被粘贴包住了"
        wrapped = "<pasted_content>\n" + ledger + "\n</pasted_content>"
        base = 1_763_000_000
        at = fleet_recall.as_ns(self._iso(base + 1))
        self.write("wrapped", ledger, at=at)
        log = self.home / "wrapped.jsonl"
        log.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in [
            {"type": "queue-operation", "operation": "enqueue", "content": wrapped, "timestamp": self._iso(base + 2)},
            {"type": "queue-operation", "operation": "remove", "content": wrapped, "timestamp": self._iso(base + 5)},
        ]) + "\n", encoding="utf-8")
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), [])
        row = json.loads((self.folder / "wrapped.json").read_text(encoding="utf-8"))
        self.assertEqual(row["status"], "recalled")
        self.assertEqual(row["reason"], "removed-from-queue")

    def test_dequeue_is_still_delivered(self):
        import fleet_recall
        text = "出队照旧算送到"
        base = 1_763_000_000
        log = self._claude_queue("out", text, [
            {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": self._iso(base)},
            {"type": "queue-operation", "operation": "dequeue", "timestamp": self._iso(base + 5)},
            {"type": "user", "timestamp": self._iso(base + 5),
             "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
        ])
        self.assertEqual(fleet_recall.deliver_from_log(self.home, log, "pilot"), ["out"])
        self.assertEqual(self.status("out"), "delivered")

    def test_popall_settled_from_paths_stays_recalled_until_a_later_send(self):
        import fleet_recall
        text = "结算走缓存时拖回再发出"
        base = 1_763_000_000
        log = self._claude_queue("paths", text, [
            {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": self._iso(base)},
            {"type": "queue-operation", "operation": "popAll", "content": text, "timestamp": self._iso(base + 5)},
        ])
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [log]), [])
        self.assertEqual(self.status("paths"), "recalled")
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [log]), [])
        self.assertEqual(self.status("paths"), "recalled")
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "user", "timestamp": self._iso(base + 20),
                                     "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
                                    ensure_ascii=False) + "\n")
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [log]), ["paths"])
        self.assertEqual(self.status("paths"), "delivered")

    def test_earlier_claude_file_is_the_one_from_before_this_session(self):
        import os
        import time
        import fleet_recall
        folder = self.home / "project"
        folder.mkdir()
        old = folder / "old.jsonl"
        stale = folder / "stale.jsonl"
        current = folder / "current.jsonl"
        old.write_text("{}\n", encoding="utf-8")
        stale.write_text("{}\n", encoding="utf-8")
        current.write_text("{}\n", encoding="utf-8")
        oldest = time.time_ns()
        os.utime(old, ns=(oldest, oldest))
        os.utime(stale, ns=(oldest - 5_000_000_000, oldest - 5_000_000_000))
        born = time.time_ns() + 5_000_000_000
        found = {path.name for path in fleet_recall.earlier_claude_files(current, born, oldest)}
        self.assertEqual(found, {"old.jsonl"})
        self.assertEqual(fleet_recall.earlier_claude_files(current, 1, oldest), [])

    def test_codex_followup_still_on_screen_stays_queued(self):
        import fleet_recall
        text = "盯着这份日志别清掉"
        self.write("live", text, cli="codex")
        self.write("gone", "屏上已经没有的那句", at=self.now + 1_000, cli="codex")
        lines = [
            "• Queued follow-up inputs",
            "  ↳ " + text,
            "    ⇧← edit last queued message",
        ]
        changed, released = fleet_recall.settle_queue(
            self.home, "pilot", "codex", self.home / "missing.jsonl",
            idle=True, screen_lines=lines)
        self.assertEqual(changed, [])
        self.assertEqual(released, ["gone"])
        self.assertEqual(self.status("live"), "queued")
        self.assertEqual(self.status("gone"), "untracked")
        feed = (self.home / ".send-feed.jsonl").read_text(encoding="utf-8")
        self.assertIn('"status": "untracked"', feed)
        self.assertNotIn('"id": "live"', feed)

    def test_busy_or_unseen_screen_is_not_called_delivered_or_untracked(self):
        import fleet_recall
        self.write("busy", "这轮还没收口")
        self.write("blind", "屏还没读到", at=self.now + 1_000)
        changed, released = fleet_recall.settle_queue(
            self.home, "pilot", "codex", self.home / "missing.jsonl",
            idle=False, screen_lines=[])
        self.assertEqual((changed, released), ([], []))
        self.assertEqual(self.status("busy"), "queued")
        changed, released = fleet_recall.settle_queue(
            self.home, "pilot", "codex", self.home / "missing.jsonl",
            idle=True, screen_lines=None)
        self.assertEqual((changed, released, self.status("blind")), ([], [], "queued"))

    def test_earlier_codex_and_agy_files_stay_in_the_same_directory(self):
        import os
        import sqlite3
        import time
        import fleet_recall
        work = self.home / "work"
        work.mkdir()
        root = self.home / "sessions" / "day"
        root.mkdir(parents=True)
        current = root / "rollout-now.jsonl"
        old = root / "rollout-old.jsonl"
        other = root / "rollout-other.jsonl"

        def meta(path, cwd):
            path.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": cwd}}) + "\n", encoding="utf-8")

        meta(old, str(work))
        meta(other, str(self.home / "elsewhere"))
        meta(current, str(work))
        oldest = time.time_ns()
        for path in (old, other, current):
            os.utime(path, ns=(oldest, oldest))
        born = oldest + 5_000_000_000
        found = [path.name for path in fleet_recall.earlier_codex_files(self.home / "sessions", current, str(work), born, oldest)]
        self.assertEqual(found, ["rollout-old.jsonl"])

        folder = self.home / "conversations"
        folder.mkdir()
        summary = self.home / "conversation_summaries.db"
        agy_old = folder / "old-one.db"
        agy_other = folder / "other-one.db"
        agy_current = folder / "current-one.db"
        for path in (agy_old, agy_other, agy_current):
            path.write_bytes(b"")
            os.utime(path, ns=(oldest, oldest))
        connection = sqlite3.connect(summary)
        connection.execute("CREATE TABLE conversation_summaries (conversation_id, workspace_uris)")

        def uris(path):
            return json.dumps(["file://" + str(path)])

        connection.execute("INSERT INTO conversation_summaries VALUES (?, ?)", ("old-one", uris(work)))
        connection.execute("INSERT INTO conversation_summaries VALUES (?, ?)", ("other-one", uris(self.home / "elsewhere")))
        connection.commit()
        connection.close()
        names = [path.name for path in fleet_recall.earlier_agy_files(folder, summary, agy_current, str(work), born, oldest)]
        self.assertEqual(names, ["old-one.db"])

    def test_clear_hands_the_old_log_to_settle(self):
        import fleet_recall
        from datetime import datetime, timezone
        from sessions.member_transcript import MemberTranscript
        base = 1_763_000_000

        def iso(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")

        text = "交接前那句"
        at = fleet_recall.as_ns(iso(base + 1))
        self.write("handed", text, at=at)
        folder = self.home / "project"
        folder.mkdir()
        old = folder / (str(uuid.uuid4()) + ".jsonl")
        links = self.home / ".tmux-sessions"
        links.mkdir()
        (links / "pilot.json").write_text(json.dumps([old.stem]))
        current = folder / "current.jsonl"
        old.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in [
            {"type": "queue-operation", "operation": "dequeue", "timestamp": iso(base + 5)},
            {"type": "user", "timestamp": iso(base + 5),
             "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
        ]) + "\n", encoding="utf-8")
        current.write_text("", encoding="utf-8")
        member = MemberTranscript({"root": str(self.home)})
        member.screen_lines = lambda *_args: []
        member.settle_taken("pilot", {"backend": "tmux", "session": "pilot", "cwd": str(folder)}, current, "claude", {})
        self.assertEqual(self.status("handed"), "delivered")

    def test_delivered_before_this_session_is_placed_at_the_start(self):
        import fleet_recall
        born = self.now + 50_000_000_000
        self.write("old", "昨晚那句", status="delivered")
        self.write("live", "还在排", at=born + 1_000)
        self.write("inside", "先看左边那张", status="delivered")
        page = [{"id": "m1", "role": "user", "type": "text", "text": "先看左边那张\n后一句"}]
        placed = fleet_recall.place_delivered_messages(self.home, "pilot", page, born)
        self.assertEqual([item["text"] for item in placed], ["昨晚那句", "先看左边那张\n后一句"])
        self.assertEqual(placed[0]["delivered"], True)
        self.assertTrue(str(placed[0]["time"]).endswith("Z"))
        self.assertIs(fleet_recall.place_delivered_messages(self.home, "pilot", page, None), page)


class SettleCacheTests(unittest.TestCase):
    """Queue settlement must remember what it already read."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        self.folder = self.home / ".send-queue"
        self.folder.mkdir()
        self.now = 1_700_000_000_000_000_000

    def tearDown(self):
        self.tmp.cleanup()

    def write_queue(self, ident, text, at=None):
        (self.folder / f"{ident}.json").write_text(json.dumps({
            "id": ident, "backend": "tmux", "target": "pilot", "cli": "claude",
            "socket": os.environ.get("FLEET_TMUX_SOCKET", ""),
            "text": text, "source": "client", "at": self.now if at is None else at, "status": "queued",
        }), encoding="utf-8")

    def status(self, ident):
        return json.loads((self.folder / f"{ident}.json").read_text(encoding="utf-8"))["status"]

    def many_logs(self):
        folder = self.home / "project"
        folder.mkdir()
        paths = []
        for index in range(70):
            path = folder / f"old-{index:02d}.jsonl"
            path.write_bytes(b"y" * 8000 + b"\n")
            paths.append(path)
        current = folder / "current.jsonl"
        current.write_bytes(b"")
        return paths, current

    def test_cached_settle_does_not_reread_unchanged_logs(self):
        import fleet_recall
        self.write_queue("kept", "还没被收走")
        paths, current = self.many_logs()
        fleet_recall.deliver_paths(self.home, "pilot", "claude", [*paths, current])
        self.assertEqual(self.status("kept"), "queued")
        real = Path.open

        def boom(self, *args, **kwargs):
            if self.suffix == ".jsonl":
                raise AssertionError("unchanged log reopened")
            return real(self, *args, **kwargs)

        with patch.object(Path, "open", boom):
            self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [*paths, current]), [])

    def test_grown_log_is_read_from_the_new_bytes(self):
        import fleet_recall
        self.write_queue("kept", "这句刚被收走")
        paths, current = self.many_logs()
        fleet_recall.deliver_paths(self.home, "pilot", "claude", [*paths, current])
        target = paths[0]
        taken_at = str(self.now + 5_000_000_000)
        extra = (json.dumps({
            "type": "queue-operation", "operation": "dequeue", "timestamp": taken_at,
        }) + "\n" + json.dumps({
            "type": "user", "timestamp": taken_at,
            "message": {"role": "user", "content": [{"type": "text", "text": "这句刚被收走"}]},
        }) + "\n").encode()
        with target.open("ab") as handle:
            handle.write(extra)
        read = []
        real = Path.open

        def wrap(self, *args, **kwargs):
            handle = real(self, *args, **kwargs)
            mode = args[0] if args else kwargs.get("mode", "r")
            if self != target or "b" not in str(mode) or any(flag in str(mode) for flag in ("a", "w", "+")):
                return handle

            class Count:
                def __init__(self, raw):
                    self.raw = raw
                    self.n = 0

                def read(self, size=-1):
                    data = self.raw.read(size)
                    self.n += len(data)
                    return data

                def readline(self, size=-1):
                    data = self.raw.readline(size)
                    self.n += len(data)
                    return data

                def seek(self, *a, **k):
                    return self.raw.seek(*a, **k)

                def tell(self):
                    return self.raw.tell()

                def fileno(self):
                    return self.raw.fileno()

                def close(self):
                    read.append(self.n)
                    return self.raw.close()

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    self.close()

            return Count(handle)

        with patch.object(Path, "open", wrap):
            changed = fleet_recall.deliver_paths(self.home, "pilot", "claude", [*paths, current])
        self.assertEqual(changed, ["kept"])
        self.assertGreater(sum(read), 0)
        self.assertLess(sum(read), 2000)

    def test_second_settle_skips_taken_events_already_seen(self):
        import fleet_recall
        self.write_queue("kept", "还没被收走")
        path = self.home / "current.jsonl"
        rows = [json.dumps({
            "type": "queue-operation", "operation": "remove", "content": f"other-{index}",
            "timestamp": str(self.now + index),
        }) for index in range(8)]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        fleet_recall.deliver_paths(self.home, "pilot", "claude", [path])
        calls = []
        real = fleet_recall.contained

        def wrapped(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        with patch.object(fleet_recall, "contained", wrapped):
            self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), [])
        self.assertEqual(calls, [])

    def test_a_failed_read_is_tried_again(self):
        import fleet_recall
        self.write_queue("kept", "这句刚被收走")
        path = self.home / "current.jsonl"
        taken_at = str(self.now + 5_000_000_000)
        path.write_text(json.dumps({
            "type": "queue-operation", "operation": "dequeue", "timestamp": taken_at,
        }) + "\n" + json.dumps({
            "type": "user", "timestamp": taken_at,
            "message": {"role": "user", "content": [{"type": "text", "text": "这句刚被收走"}]},
        }) + "\n", encoding="utf-8")
        real = Path.open
        tripped = {"n": 0}

        def boom(self, *args, **kwargs):
            if self == path and tripped["n"] == 0:
                tripped["n"] += 1
                raise OSError("busy")
            return real(self, *args, **kwargs)

        with patch.object(Path, "open", boom):
            self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), [])
        self.assertEqual(tripped["n"], 1)
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), ["kept"])

    def test_a_take_appended_after_the_first_settle_is_delivered(self):
        import fleet_recall
        self.write_queue("kept", "后补的那句")
        path = self.home / "current.jsonl"
        path.write_text(json.dumps({
            "type": "queue-operation", "operation": "enqueue", "content": "后补的那句",
            "timestamp": str(self.now),
        }) + "\n", encoding="utf-8")
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), [])
        taken_at = str(self.now + 5_000_000_000)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "type": "queue-operation", "operation": "dequeue", "timestamp": taken_at,
            }) + "\n")
            handle.write(json.dumps({
                "type": "user", "timestamp": taken_at,
                "message": {"role": "user", "content": [{"type": "text", "text": "后补的那句"}]},
            }) + "\n")
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), ["kept"])

    def test_a_new_queue_row_still_matches_a_recent_take(self):
        import fleet_recall
        path = self.home / "current.jsonl"
        taken_at = str(self.now + 2_000_000_000)
        path.write_text(json.dumps({
            "type": "queue-operation", "operation": "dequeue", "timestamp": taken_at,
        }) + "\n" + json.dumps({
            "type": "user", "timestamp": taken_at,
            "message": {"role": "user", "content": [{"type": "text", "text": "刚收走"}]},
        }) + "\n", encoding="utf-8")
        self.write_queue("other", "另一句")
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), [])
        self.write_queue("kept", "刚收走")
        self.assertEqual(fleet_recall.deliver_paths(self.home, "pilot", "claude", [path]), ["kept"])

    def test_unchanged_codex_rollout_is_not_opened_again(self):
        import time
        import fleet_recall
        root = self.home / "rollouts"
        root.mkdir()
        cwd = str(self.home / "work")
        meta = json.dumps({"type": "session_meta", "payload": {"cwd": cwd}}) + "\n"
        current = root / "rollout-current.jsonl"
        older = root / "rollout-older.jsonl"
        current.write_text(meta, encoding="utf-8")
        older.write_text(meta, encoding="utf-8")
        born = time.time_ns() + 5_000_000_000
        oldest = older.stat().st_mtime_ns
        found = fleet_recall.earlier_codex_files(root, current, cwd, born, oldest)
        self.assertEqual([path.name for path in found], ["rollout-older.jsonl"])
        real = Path.open

        def boom(self, *args, **kwargs):
            if self.suffix == ".jsonl":
                raise AssertionError("unchanged rollout reopened")
            return real(self, *args, **kwargs)

        with patch.object(Path, "open", boom):
            again = fleet_recall.earlier_codex_files(root, current, cwd, born, oldest)
        self.assertEqual([path.name for path in again], ["rollout-older.jsonl"])

    def test_unchanged_agy_summary_is_not_opened_again(self):
        import sqlite3
        import time
        import fleet_recall
        folder = self.home / "conversations"
        folder.mkdir()
        summary = self.home / "conversation_summaries.db"
        cwd = str(self.home / "work")
        (self.home / "work").mkdir()
        older = folder / "old.db"
        current = folder / "current.db"
        older.write_bytes(b"")
        current.write_bytes(b"")
        connection = sqlite3.connect(summary)
        connection.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (older.stem, json.dumps(["file://" + cwd])),
        )
        connection.commit()
        connection.close()
        born = time.time_ns() + 5_000_000_000
        oldest = older.stat().st_mtime_ns
        found = fleet_recall.earlier_agy_files(folder, summary, current, cwd, born, oldest)
        self.assertEqual([path.name for path in found], ["old.db"])

        def boom(*args, **kwargs):
            raise AssertionError("summary reopened")

        with patch("sqlite3.connect", boom):
            again = fleet_recall.earlier_agy_files(folder, summary, current, cwd, born, oldest)
        self.assertEqual([path.name for path in again], ["old.db"])

    def test_agy_wal_append_settles_three_queued_messages_after_read_page_warms_cache(self):
        from datetime import datetime, timezone
        import sqlite3
        import time
        import uuid
        import fleet_recall
        from sessions import agy_reader
        from sessions.member_transcript import MemberTranscript
        from sessions.test_agy import assistant_step, conversation, user_step

        agy_root = self.home / "agy"
        conv_dir = agy_root / "conversations"
        conv_dir.mkdir(parents=True)
        sid = str(uuid.uuid4())
        db = conv_dir / f"{sid}.db"
        summary = agy_root / "conversation_summaries.db"
        now = int(time.time())
        conversation(db, [
            (0, 14, 3, user_step("seed busy task", now - 20)),
            (1, 15, 8, assistant_step("generating", now - 15, status=8)),
        ])
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()

        def write_summary(run_status, not_idle, steps):
            sconn = sqlite3.connect(summary)
            sconn.execute(
                "CREATE TABLE IF NOT EXISTS conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
                "last_modified_time TEXT, step_count INTEGER)"
            )
            sconn.execute("DELETE FROM conversation_summaries")
            stamp = datetime.fromtimestamp(int(time.time()), timezone.utc).isoformat().replace("+00:00", "Z")
            sconn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                (sid, run_status, not_idle, stamp, steps),
            )
            sconn.commit()
            sconn.close()

        write_summary("CASCADE_RUN_STATUS_RUNNING", 1, 2)
        table = self.home / "fleet-table.json"
        table.write_text(json.dumps({
            "pilot": {"name": "Pilot", "backend": "tmux", "session": "pilot", "vendor": "agy", "agent_session": sid}
        }), encoding="utf-8")

        msgs = ["AGY-WAL-ONE", "AGY-WAL-TWO", "AGY-WAL-THREE"]
        ids = ["agy-wal-1", "agy-wal-2", "agy-wal-3"]
        for ident, msg in zip(ids, msgs):
            fleet_recall.record(self.home, "tmux", "pilot", "agy", msg, source="client", ident=ident, status="queued")

        fleet_recall._seen_taken.clear()
        agy_reader._conversation_cache.clear()
        transcript = MemberTranscript(dict(root=str(self.home), fleet_table=str(table)),
                                      probe=lambda *a, **kw: ("agy", db))
        transcript.screen_lines = lambda *a: ["─" * 60, "> ", "─" * 60, "  ? for shortcuts"]
        with patch.object(agy_reader, "summary_file", return_value=summary):
            busy_page = transcript.page("member=pilot")
        self.assertEqual([item["id"] for item in busy_page["pending"]], ids)

        before_stat = db.stat()
        writer = sqlite3.connect(db)
        try:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE steps SET status=3 WHERE idx=1")
            take_sec = int(time.time()) + 1
            for index, msg in enumerate(msgs):
                writer.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                               (2 + index * 2, 14, 3, user_step(msg, take_sec + index)))
                writer.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                               (3 + index * 2, 15, 3, assistant_step("ack " + msg, take_sec + index, status=3)))
            writer.commit()
            write_summary("CASCADE_RUN_STATUS_IDLE", 0, 8)
            after_stat = db.stat()
            self.assertEqual((before_stat.st_ino, before_stat.st_size, before_stat.st_mtime_ns),
                             (after_stat.st_ino, after_stat.st_size, after_stat.st_mtime_ns))
            self.assertGreater(Path(str(db) + "-wal").stat().st_size, 0)

            with patch.object(agy_reader, "summary_file", return_value=summary):
                idle_page = transcript.page("member=pilot")
            self.assertEqual(idle_page["pending"], [])
            self.assertEqual({i: fleet_recall.load(self.home, i)["status"] for i in ids},
                             {i: "delivered" for i in ids})
            events = fleet_recall.send_feed.feed(self.home, "0")["events"]
            self.assertEqual([(e["id"], e["status"], e["source"]) for e in events],
                             [(i, "queued", "client") for i in ids] + [(i, "delivered", "client") for i in ids])
            self.assertEqual([e["text"] for e in events[:len(ids)]], msgs)
            self.assertTrue(all("text" not in e for e in events[len(ids):]))

            # Repeating the poll with unchanged WAL emits no duplicate delivery events.
            with patch.object(agy_reader, "summary_file", return_value=summary):
                again = transcript.page("member=pilot")
            self.assertEqual(again["pending"], [])
            self.assertEqual(fleet_recall.send_feed.feed(self.home, "0")["events"], events)
        finally:
            writer.close()

    def test_agy_queue_idle_uses_resolved_conversation_id_for_unbound_and_substituted(self):
        from datetime import datetime, timezone
        import sqlite3
        import time
        import uuid
        from sessions import agy_reader
        from sessions.member_transcript import MemberTranscript
        from sessions.test_agy import assistant_step, conversation, user_step

        agy_root = self.home / "agy"
        conv_dir = agy_root / "conversations"
        conv_dir.mkdir(parents=True)
        sid = str(uuid.uuid4())
        claude_sid = str(uuid.uuid4())
        db = conv_dir / f"{sid}.db"
        summary = agy_root / "conversation_summaries.db"
        now = int(time.time())
        conversation(db, [
            (0, 14, 3, user_step("earlier", now - 20)),
            (1, 15, 3, assistant_step("done", now - 10, status=3)),
        ])
        sconn = sqlite3.connect(summary)
        sconn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
            "last_modified_time TEXT, step_count INTEGER)"
        )
        sconn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            (sid, "CASCADE_RUN_STATUS_RUNNING", 1,
             datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z"), 2),
        )
        sconn.commit()
        sconn.close()

        transcript = MemberTranscript(dict(root=str(self.home)))
        with patch.object(agy_reader, "summary_file", return_value=summary):
            for label, row in [
                ("registered", {"vendor": "agy", "agent_session": sid}),
                ("unbound-empty", {"vendor": "agy", "agent_session": ""}),
                ("unbound-missing", {"vendor": "agy"}),
                ("substituted-claude", {"vendor": "Claude", "agent_session": claude_sid}),
            ]:
                with self.subTest(label=label):
                    self.assertIs(transcript._queue_idle("agy", db, row, None), False)

    def test_earlier_agy_files_and_summary_cwd_see_wal_updates(self):
        import sqlite3
        import time
        import fleet_recall

        folder = self.home / "conversations"
        folder.mkdir()
        summary = self.home / "conversation_summaries.db"
        cwd = str(self.home / "work")
        (self.home / "work").mkdir()
        older = folder / "old-wal.db"
        current = folder / "current-wal.db"
        older.write_bytes(b"")
        current.write_bytes(b"")

        sconn = sqlite3.connect(summary)
        sconn.execute("PRAGMA journal_mode=WAL")
        sconn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
        sconn.commit()
        sconn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        sconn.execute("PRAGMA wal_autocheckpoint=0")
        sconn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            (older.stem, json.dumps(["file://" + cwd])),
        )
        sconn.commit()
        try:
            fleet_recall._summary_cache.clear()
            born = time.time_ns() + 5_000_000_000
            oldest = older.stat().st_mtime_ns
            found = fleet_recall.earlier_agy_files(folder, summary, current, cwd, born, oldest)
            self.assertEqual([path.name for path in found], ["old-wal.db"])
        finally:
            sconn.close()

    def test_agy_record_uses_pre_submit_timestamp_so_fast_take_still_settles(self):
        import time
        import fleet_recall

        t_submit = time.time_ns() - 2_500_000_000
        t_take = t_submit + 200_000_000
        with patch.dict(os.environ, {"FLEET_SUBMIT_AT_NS": str(t_submit)}):
            fleet_recall.record(self.home, "tmux", "pilot", "agy", "快速取走的一句",
                                source="client", ident="agy-fast", status="queued")
        saved = fleet_recall.load(self.home, "agy-fast")
        self.assertEqual(saved["at"], t_submit)
        changed = fleet_recall.deliver_taken(self.home, [(t_take, "快速取走的一句")], target="pilot")
        self.assertEqual(changed, ["agy-fast"])
        self.assertEqual(fleet_recall.load(self.home, "agy-fast")["status"], "delivered")

    def test_neighbor_registered_session_in_same_cwd_never_settles_this_member(self):
        from datetime import datetime, timezone
        import sqlite3
        import time
        import uuid
        import fleet_recall
        from sessions import agy_reader
        from sessions.member_transcript import MemberTranscript
        from sessions.test_agy import assistant_step, conversation, user_step

        agy_root = self.home / "agy"
        conv_dir = agy_root / "conversations"
        conv_dir.mkdir(parents=True)
        shared = self.home / "shared-cwd"
        shared.mkdir()
        sid_a = str(uuid.uuid4())
        sid_b = str(uuid.uuid4())
        db_b = conv_dir / f"{sid_b}.db"
        summary = agy_root / "conversation_summaries.db"
        now = int(time.time())

        # Neighbor db_b starts earlier with old main mtime and WAL mode enabled.
        conversation(db_b, [(0, 14, 3, user_step("b0", now - 30))])
        conn_b = sqlite3.connect(db_b)
        conn_b.execute("PRAGMA journal_mode=WAL")
        conn_b.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn_b.close()
        old_ns = (now - 30) * 1_000_000_000
        os.utime(db_b, ns=(old_ns, old_ns))

        # Summary DB in WAL mode; neighbor mapping will be written WAL-only.
        sconn = sqlite3.connect(summary)
        sconn.execute("PRAGMA journal_mode=WAL")
        sconn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
            "last_modified_time TEXT, workspace_uris TEXT)"
        )
        sconn.commit()
        sconn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        sconn.execute("PRAGMA wal_autocheckpoint=0")

        table = self.home / "fleet-table.json"
        table.write_text(json.dumps({
            "pilot-a": {"backend": "tmux", "session": "pane-a", "vendor": "agy",
                        "cwd": str(shared), "agent_session": sid_a},
            "pilot-b": {"backend": "tmux", "session": "pane-b", "vendor": "agy",
                        "cwd": str(shared), "agent_session": sid_b},
        }), encoding="utf-8")

        # Queue message for pilot-a BEFORE pilot-a's new db_a is born.
        t_q = time.time_ns()
        fleet_recall.record(self.home, "tmux", "pane-a", "agy", "邻窗WAL同文",
                            source="client", ident="nbr-wal", now=t_q, status="queued")
        time.sleep(0.05)
        db_a = conv_dir / f"{sid_a}.db"
        conversation(db_a, [
            (0, 14, 3, user_step("a0", int(time.time()))),
            (1, 15, 8, assistant_step("working", int(time.time()), status=8)),
        ])

        writer_b = sqlite3.connect(db_b)
        try:
            writer_b.execute("PRAGMA wal_autocheckpoint=0")
            writer_b.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                             (1, 14, 3, user_step("邻窗WAL同文", int(time.time()) + 1)))
            writer_b.commit()
            stamp = datetime.fromtimestamp(int(time.time()), timezone.utc).isoformat().replace("+00:00", "Z")
            sconn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                (sid_b, "CASCADE_RUN_STATUS_IDLE", 0, stamp, json.dumps(["file://" + str(shared)])),
            )
            sconn.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                (sid_a, "CASCADE_RUN_STATUS_RUNNING", 1, stamp, json.dumps(["file://" + str(shared)])),
            )
            sconn.commit()

            fleet_recall._seen_taken.clear()
            fleet_recall._summary_cache.clear()
            agy_reader._conversation_cache.clear()
            tr = MemberTranscript(dict(root=str(self.home), fleet_table=str(table)),
                                  probe=lambda *a, **kw: ("agy", db_a))
            with patch("fleet_session_sources.agy_root", return_value=agy_root), \
                 patch.object(agy_reader, "summary_file", return_value=summary):
                earlier = tr.earlier_logs("pilot-a", json.loads(table.read_text())["pilot-a"], "agy",
                                          db_a, fleet_recall.file_born_ns(db_a), t_q)
                page_a = tr.page("member=pilot-a")
            self.assertEqual(earlier, [])
            self.assertEqual(fleet_recall.load(self.home, "nbr-wal")["status"], "queued")
            self.assertEqual([item["id"] for item in page_a["pending"]], ["nbr-wal"])
            self.assertEqual([m["text"] for m in page_a["messages"] if m["role"] == "user"], ["a0"])
        finally:
            writer_b.close()
            sconn.close()

    def test_single_take_never_settles_duplicate_within_1s_or_after_restart(self):
        from datetime import datetime, timezone
        import sqlite3
        import time
        import uuid
        import fleet_recall
        from sessions import agy_reader
        from sessions.member_transcript import MemberTranscript
        from sessions.test_agy import assistant_step, conversation, user_step

        agy_root = self.home / "agy"
        conv_dir = agy_root / "conversations"
        conv_dir.mkdir(parents=True)
        sid = str(uuid.uuid4())
        db = conv_dir / f"{sid}.db"
        summary = agy_root / "conversation_summaries.db"
        base = int(time.time())
        conversation(db, [
            (0, 14, 3, user_step("seed", base - 10)),
            (1, 15, 8, assistant_step("busy", base - 9, status=8)),
        ])
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()

        sconn = sqlite3.connect(summary)
        sconn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
            "last_modified_time TEXT, step_count INTEGER)"
        )
        sconn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            (sid, "CASCADE_RUN_STATUS_RUNNING", 1,
             datetime.fromtimestamp(base, timezone.utc).isoformat().replace("+00:00", "Z"), 2),
        )
        sconn.commit()
        sconn.close()

        table = self.home / "fleet-table.json"
        table.write_text(json.dumps({
            "pilot": {"backend": "tmux", "session": "pilot", "vendor": "agy", "agent_session": sid},
        }), encoding="utf-8")

        fleet_recall._seen_taken.clear()
        agy_reader._conversation_cache.clear()
        tr = MemberTranscript(dict(root=str(self.home), fleet_table=str(table)),
                              probe=lambda *a, **kw: ("agy", db))

        writer = sqlite3.connect(db)
        try:
            writer.execute("PRAGMA wal_autocheckpoint=0")

            # Case A: within 1s same-text resend must NOT reuse the already-consumed take.
            t_take_a = base + 6
            fleet_recall.record(self.home, "tmux", "pilot", "agy", "继续核对",
                                source="client", ident="same-2-far", now=(base + 5) * 1_000_000_000, status="queued")
            writer.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                           (2, 14, 3, user_step("继续核对", t_take_a)))
            writer.commit()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(fleet_recall.load(self.home, "same-2-far")["status"], "delivered")

            fleet_recall.record(self.home, "tmux", "pilot", "agy", "继续核对",
                                source="client", ident="same-3-within-1s",
                                now=t_take_a * 1_000_000_000 + 400_000_000, status="queued")
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(fleet_recall.load(self.home, "same-3-within-1s")["status"], "queued")

            # Once a real 2nd take lands, same-3-within-1s settles cleanly.
            writer.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                           (3, 14, 3, user_step("继续核对", base + 8)))
            writer.commit()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(fleet_recall.load(self.home, "same-3-within-1s")["status"], "delivered")

            # Case B: two identical queued rows + 1 take + unrelated row within 1s leaves dup-2 queued.
            fleet_recall.record(self.home, "tmux", "pilot", "agy", "重复测试句",
                                source="client", ident="dup-1", now=(base + 10) * 1_000_000_000, status="queued")
            fleet_recall.record(self.home, "tmux", "pilot", "agy", "重复测试句",
                                source="client", ident="dup-2", now=(base + 10) * 1_000_000_000 + 200_000_000, status="queued")
            writer.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                           (4, 14, 3, user_step("重复测试句", base + 12)))
            writer.commit()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(fleet_recall.load(self.home, "dup-1")["status"], "delivered")
            self.assertEqual(fleet_recall.load(self.home, "dup-2")["status"], "queued")

            fleet_recall.record(self.home, "tmux", "pilot", "agy", "完全无关第三句",
                                source="client", ident="dup-other",
                                now=(base + 12) * 1_000_000_000 + 400_000_000, status="queued")
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(
                [fleet_recall.load(self.home, ident)["status"] for ident in ("dup-1", "dup-2", "dup-other")],
                ["delivered", "queued", "queued"],
            )

            # Case C: clearing in-memory cursor (board restart) still never double-settles dup-2.
            fleet_recall._seen_taken.clear()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(fleet_recall.load(self.home, "dup-2")["status"], "queued")

            # Case D: combined 3-line agy USER_INPUT settles 3 distinct rows once, leaves 4th duplicate queued even after restart.
            t_comb = (base + 20) * 1_000_000_000
            for ident, body in [("c-1", "合单第一句"), ("c-2", "合单第二句"), ("c-3", "合单第三句"), ("c-1-dup", "合单第一句")]:
                fleet_recall.record(self.home, "tmux", "pilot", "agy", body,
                                    source="client", ident=ident, now=t_comb, status="queued")
            writer.execute("INSERT INTO steps(idx, step_type, status, step_payload) VALUES (?, ?, ?, ?)",
                           (5, 14, 3, user_step("合单第一句\n合单第二句\n合单第三句", base + 22)))
            writer.commit()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(
                [fleet_recall.load(self.home, i)["status"] for i in ("c-1", "c-2", "c-3", "c-1-dup")],
                ["delivered", "delivered", "delivered", "queued"],
            )
            fleet_recall._seen_taken.clear()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual(fleet_recall.load(self.home, "c-1-dup")["status"], "queued")

            # Receipts carried over from 1175 use settledBy for both exact and batch matches.
            origins = {origin["step"]: origin["key"] for _, _, origin in agy_reader.user_inputs_taken(db)}
            for ident, claim in (("dup-1", origins[4]), ("c-1", f"{origins[5]}~合单第一句")):
                row = fleet_recall.load(self.home, ident)
                row.pop("takenEvent")
                fleet_recall.save(self.home, dict(row, settledBy=claim))
            fleet_recall._seen_taken.clear()
            with patch.object(agy_reader, "summary_file", return_value=summary):
                tr.page("member=pilot")
            self.assertEqual([self.status(i) for i in ("dup-2", "c-1-dup")], ["queued", "queued"])
        finally:
            writer.close()

    def test_settlement_enforces_recipient_key_socket_and_unique_roster_owner(self):
        from datetime import datetime, timezone
        import sqlite3
        import time
        import uuid
        import fleet_recall
        from sessions import agy_reader
        from sessions.member_transcript import MemberTranscript
        from sessions.test_agy import conversation, user_step

        agy_root = self.home / "agy"
        conv_dir = agy_root / "conversations"
        conv_dir.mkdir(parents=True)
        sid2 = str(uuid.uuid4())
        db2 = conv_dir / f"{sid2}.db"
        summary = agy_root / "conversation_summaries.db"
        now = int(time.time())
        conversation(db2, [
            (0, 14, 3, user_step("换号后同文", now + 2)),
            (1, 14, 3, user_step("跨套同文", now + 2)),
            (2, 14, 3, user_step("缺归属旧句", now + 2)),
        ])
        sconn = sqlite3.connect(summary)
        sconn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
            "last_modified_time TEXT, step_count INTEGER)"
        )
        sconn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            (sid2, "CASCADE_RUN_STATUS_RUNNING", 1,
             datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z"), 3),
        )
        sconn.commit()
        sconn.close()

        # Case A: pilot-1 queued on agy-s, then roster reassigned agy-s to pilot-2.
        table = self.home / "fleet-table.json"
        table.write_text(json.dumps({
            "pilot-1": {"backend": "tmux", "session": "agy-s", "vendor": "agy"},
        }), encoding="utf-8")
        fleet_recall.record(self.home, "tmux", "agy-s", "agy", "换号后同文",
                            source="client", ident="reass-1", now=now * 1_000_000_000, status="queued")
        self.assertEqual(fleet_recall.load(self.home, "reass-1")["recipientKey"], "pilot-1")

        # Case B: xsock-1 recorded on sock-a, later settled under sock-b.
        table.write_text(json.dumps({
            "pilot-2": {"backend": "tmux", "session": "agy-s", "vendor": "agy", "agent_session": sid2},
        }), encoding="utf-8")
        with patch.dict(os.environ, {"FLEET_TMUX_SOCKET": "sock-a"}):
            fleet_recall.record(self.home, "tmux", "agy-s", "agy", "跨套同文",
                                source="client", ident="xsock-1", now=now * 1_000_000_000, status="queued")

        fleet_recall._seen_taken.clear()
        agy_reader._conversation_cache.clear()
        tr = MemberTranscript(dict(root=str(self.home), fleet_table=str(table)),
                              probe=lambda *a, **kw: ("agy", db2))
        with patch.dict(os.environ, {"FLEET_TMUX_SOCKET": ""}), \
             patch.object(agy_reader, "summary_file", return_value=summary):
            tr.page("member=pilot-2")
        self.assertEqual(fleet_recall.load(self.home, "reass-1")["status"], "queued")

        with patch.dict(os.environ, {"FLEET_TMUX_SOCKET": "sock-b"}), \
             patch.object(agy_reader, "summary_file", return_value=summary):
            tr.page("member=pilot-2")
        self.assertEqual(fleet_recall.load(self.home, "xsock-1")["status"], "queued")

        # Case C: ambiguous legacy row without recipientKey when two members share one tmux session is refused.
        table.write_text(json.dumps({
            "pilot-a": {"backend": "tmux", "session": "agy-s", "vendor": "agy", "agent_session": sid2},
            "pilot-b": {"backend": "tmux", "session": "agy-s", "vendor": "agy"},
        }), encoding="utf-8")
        fleet_recall.save(self.home, {
            "id": "ambig-1", "backend": "tmux", "target": "agy-s", "cli": "agy",
            "text": "缺归属旧句", "source": "client", "socket": "",
            "at": now * 1_000_000_000, "status": "queued",
        })
        fleet_recall._seen_taken.clear()
        with patch.dict(os.environ, {"FLEET_TMUX_SOCKET": ""}), \
             patch.object(agy_reader, "summary_file", return_value=summary):
            tr.page("member=pilot-a")
        self.assertEqual(fleet_recall.load(self.home, "ambig-1")["status"], "queued")

    def test_presend_cached_screen_and_agy_working_screen_never_mark_untracked(self):
        from datetime import datetime, timezone
        import sqlite3
        import time
        import uuid
        import fleet_recall
        from sessions import agy_reader
        from sessions.member_transcript import MemberTranscript
        from sessions.test_agy import assistant_step, conversation, user_step

        agy_root = self.home / "agy"
        conv_dir = agy_root / "conversations"
        conv_dir.mkdir(parents=True)
        sid = str(uuid.uuid4())
        db = conv_dir / f"{sid}.db"
        summary = agy_root / "conversation_summaries.db"
        now = int(time.time())
        conversation(db, [
            (0, 14, 3, user_step("yesterday", now - 60)),
            (1, 15, 3, assistant_step("done", now - 50, status=3)),
        ])
        sconn = sqlite3.connect(summary)
        sconn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle INTEGER, "
            "last_modified_time TEXT, step_count INTEGER)"
        )
        sconn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            (sid, "CASCADE_RUN_STATUS_IDLE", 0,
             datetime.fromtimestamp(now - 50, timezone.utc).isoformat().replace("+00:00", "Z"), 2),
        )
        sconn.commit()
        sconn.close()

        table = self.home / "fleet-table.json"
        table.write_text(json.dumps({
            "pilot": {"backend": "tmux", "session": "pilot", "vendor": "agy", "agent_session": sid},
        }), encoding="utf-8")

        pre_send_ns = time.time_ns() - 5_000_000_000
        fleet_recall.record(self.home, "tmux", "pilot", "agy", "刚入队的一句",
                            source="client", ident="live-race-1", status="queued")
        idle_screen = ["─" * 60, "> ", "─" * 60, "  ? for shortcuts"]
        working_screen = ["⢿ Thinking...", "─" * 60, "> ", "─" * 60, "esc to cancel · Gemini 4 Neon · xhigh"]

        tr = MemberTranscript(dict(root=str(self.home), fleet_table=str(table)),
                              probe=lambda *a, **kw: ("agy", db))
        # 1. Pre-send cached empty screen (captured before row was written) must NOT mark untracked.
        tr.screen_lines = lambda *a: {"lines": idle_screen, "at": pre_send_ns}
        with patch.object(agy_reader, "summary_file", return_value=summary):
            tr.page("member=pilot")
        self.assertEqual(fleet_recall.load(self.home, "live-race-1")["status"], "queued")

        # 2. Fresh WORKING agy screen overrides stale idle DB and must NOT mark untracked.
        post_send_ns = time.time_ns() + 5_000_000_000
        tr.screen_lines = lambda *a: {"lines": working_screen, "at": post_send_ns}
        with patch.object(agy_reader, "summary_file", return_value=summary):
            tr.page("member=pilot")
        self.assertEqual(fleet_recall.load(self.home, "live-race-1")["status"], "queued")

        # 3. Fresh genuinely IDLE empty screen after send still marks untracked as designed.
        tr.screen_lines = lambda *a: {"lines": idle_screen, "at": post_send_ns}
        with patch.object(agy_reader, "summary_file", return_value=summary):
            tr.page("member=pilot")
        self.assertEqual(fleet_recall.load(self.home, "live-race-1")["status"], "untracked")

        # 4. MemberTranscript.record TTL: a 15s pending_questions probe must not block a 5s page refresh.
        calls = []
        clock = [100.0]
        tr2 = MemberTranscript(dict(root=str(self.home), fleet_table=str(table)),
                               probe=lambda *a, **kw: (calls.append(clock[0]) or ("agy", db)))
        row = {"backend": "tmux", "session": "pilot", "vendor": "agy", "agent_session": sid}
        with patch("sessions.member_transcript.time.monotonic", side_effect=lambda: clock[0]):
            tr2.record("pilot", row, ttl=15)
            clock[0] = 106.0
            tr2.record("pilot", row, ttl=5)
        self.assertEqual(calls, [100.0, 106.0])


class QueueStatCacheTests(unittest.TestCase):
    """Cached .send-queue reads must avoid reopening unchanged files while staying coherent."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.private_socket = "test-stat-socket"
        environ = patch.dict(os.environ, child_env(self.home, FLEET_TMUX_SOCKET=self.private_socket))
        environ.start()
        self.addCleanup(environ.stop)
        self.folder = self.home / ".send-queue"
        self.folder.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_member_pending_projection_keeps_nanoseconds_and_legacy_rows(self):
        import fleet_recall
        from sessions.member_transcript import MemberTranscript

        target = {"backend": "tmux", "session": "pilot"}
        row = {"id": "legacy", "backend": "tmux", "target": "pilot", "cli": "claude",
               "socket": self.private_socket, "text": "旧消息", "status": "queued"}
        fleet_recall.save(self.home, row)
        fleet_recall.save(self.home, dict(row, id="dated", text="带时间的消息", at=1_700_000_000_123_456_789))

        service = MemberTranscript({"root": self.home})
        self.assertEqual(service.pending_lines("pilot", target), [
            {"id": "legacy", "text": "旧消息", "status": "queued"},
            {"id": "dated", "text": "带时间的消息", "status": "queued", "at": "1700000000123456789"},
        ])

    def test_unchanged_queue_files_are_not_reopened_and_caller_mutations_stay_isolated(self):
        import builtins
        import fleet_recall
        stamp = 1_700_000_000_123_456_789
        fleet_recall.save(self.home, {
            "id": "q-1", "backend": "tmux", "target": "pilot", "cli": "claude",
            "socket": self.private_socket, "text": "排队第一句", "at": stamp, "status": "queued",
        })
        fleet_recall.save(self.home, {
            "id": "d-1", "backend": "iterm", "target": "ABCDEF01-rest",
            "cli": "codex", "socket": "", "text": "已送到那句", "at": 90, "status": "delivered",
        })
        rows = fleet_recall.queued_rows(self.home, "pilot")
        self.assertEqual([r["id"] for r in rows], ["q-1"])
        rows[0]["status"] = "corrupted"
        loaded = fleet_recall.load(self.home, "q-1")
        self.assertEqual(loaded["status"], "queued")
        loaded["status"] = "corrupted"

        real_open = builtins.open

        def forbid_queue_open(file, *args, **kwargs):
            if ".send-queue" in os.fspath(file):
                raise AssertionError("unchanged queue file reopened")
            return real_open(file, *args, **kwargs)

        with patch("builtins.open", forbid_queue_open):
            with fleet_recall.batch_pin(self.home):
                self.assertEqual([r["id"] for r in fleet_recall.queued_rows(self.home, "pilot")], ["q-1"])
                self.assertEqual([r["id"] for r in fleet_recall.delivered_rows(self.home, "abcdef01")], ["d-1"])
                self.assertEqual(fleet_recall.pending_for(self.home, "pilot", backend="tmux"),
                                 [{"id": "q-1", "text": "排队第一句", "status": "queued", "at": str(stamp)}])
                self.assertEqual(fleet_recall.load(self.home, "q-1")["status"], "queued")

        # In-place external overwrite and deletion are immediately reflected without stale cache.
        (self.folder / "q-1.json").write_text(json.dumps({
            "id": "q-1", "backend": "tmux", "target": "pilot", "cli": "claude",
            "socket": self.private_socket, "text": "外部覆盖后已送到", "at": 200, "status": "delivered",
        }, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(fleet_recall.queued_rows(self.home, "pilot"), [])
        self.assertEqual([r["id"] for r in fleet_recall.delivered_rows(self.home, "pilot")], ["q-1"])
        (self.folder / "q-1.json").unlink()
        self.assertIsNone(fleet_recall.load(self.home, "q-1"))
        self.assertEqual(fleet_recall.delivered_rows(self.home, "pilot"), [])

    def test_concurrent_save_from_second_process_never_leaves_stale_row_cached(self):
        import fleet_recall
        path = self.folder / "queue-row.json"
        row = {"id": "queue-row", "status": "queued", "backend": "tmux", "target": "pilot", "text": "ordinary"}
        other = dict(row, status="delivered")
        original = Path.replace

        def crossed(self_path, dest):
            result = original(self_path, dest)
            if dest == path:
                subprocess.run(
                    [
                        sys.executable, "-B", "-c",
                        "import fleet_recall as q, os, json, sys; q.save(os.environ['FLEET_HOME'], json.loads(sys.argv[1]))",
                        json.dumps(other),
                    ],
                    env={**os.environ, "PYTHONPATH": str(SCRIPTS), "FLEET_HOME": str(self.home)},
                    check=True,
                )
            return result

        with patch.object(Path, "replace", crossed):
            fleet_recall.save(self.home, row)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.home, "queue-row")["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.home, "queue-row")["status"], "delivered")


if __name__ == "__main__":
    if sys.argv[1:2] == ["-S"]:      # called as the scripted tmux (socket inside the test directory)
        fake_tmux(sys.argv[3:])
    else:
        unittest.main()
