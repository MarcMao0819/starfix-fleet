import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from agy_composer import can_send_now, inspect, queue_entries, shown_queue, tmux_rows
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()

RULE = "─" * 80


def idle_screen(draft="", extra_history=(), bg_mode=None, footer=None):
    lines = list(extra_history) or [
        "  • Check 1: all tests passed",
        "  • Check 2: clean archive ready",
    ]
    lines.append(RULE)
    draft_lines = draft.split("\n") if draft else [""]
    lines.append("> " + draft_lines[0] if draft_lines[0] else ">")
    for extra in draft_lines[1:]:
        lines.append("  " + extra if extra else "")
    lines.append(RULE)
    status = footer if footer is not None else "? for shortcutsauto · Gemini 4 Neon · xhigh"
    if bg_mode == "attached":
        lines.extend(["  1 background task · npm test (running)", RULE, status])
    elif bg_mode == "separate":
        lines.extend([status, RULE, "  1 background task · npm test (running)", RULE])
    else:
        lines.append(status)
    return "\n".join(lines)


def working_screen(draft="", queued=(), spinner="⣽", tip=True, bg_mode=None):
    lines = []
    if spinner:
        lines.append(f"{spinner}  Analyzing layout tokens and updating the component tree...")
    if tip and not queued:
        lines.append("└ Tip: Use /btw to ask a question without breaking context.")
    for item in queued:
        lines.append(f"▸ {item}")
    lines.append(RULE)
    draft_lines = draft.split("\n") if draft else [""]
    lines.append("> " + draft_lines[0] if draft_lines[0] else ">")
    for extra in draft_lines[1:]:
        lines.append("  " + extra if extra else "")
    lines.append(RULE)
    footer = ("  Press up to edit queued messagesauto · Gemini 4 Neon · xhigh"
              if queued else "esc to cancelauto · Gemini 4 Neon · xhigh")
    if bg_mode == "attached":
        lines.extend(["  2 background tasks · watch (running)", RULE, footer])
    elif bg_mode == "separate":
        lines.extend([footer, RULE, "  2 background tasks · watch (running)", RULE])
    else:
        lines.append(footer)
    return "\n".join(lines)


def fake_tmux(args):
    path = Path(os.environ["FLEET_HOME"]) / "terminal.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    cmd = args[0]
    if cmd == "has-session":
        return
    if cmd == "display-message":
        if "#{pane_id}" in args:
            print("%1")
        elif "#{session_created}:#{pane_id}:#{pane_pid}" in args:
            print("1:%1:99")
        return
    if cmd == "capture-pane":
        if state["working"]:
            if state.get("fullwidth_no_hint"):
                queued = [f"{item}（alt+m to send immediately）" for item in state["queue"]]
                lines = ["⡿ Working..."]
                for item in queued:
                    lines.append(f"▸ {item}")
                lines.extend([RULE, f"> {state['draft']}" if state["draft"] else ">", RULE,
                              "esc to cancel · accept-edits · Gemini 4 Neon · xhigh"])
                print("\n".join(lines))
            else:
                queued = [f"{item[:24]}... (alt+m to send immediately)" if len(item) > 28
                          else f"{item} (alt+m to send immediately)" for item in state["queue"]]
                print(working_screen(draft=state["draft"], queued=queued, bg_mode=state.get("bg_mode")))
        else:
            shown = state.get("display_after_paste", state["draft"]) if state["draft"] else ""
            history = state.get("extra_history") or ["> earlier user line", "  done."]
            print(idle_screen(draft=shown, extra_history=history, bg_mode=state.get("bg_mode")))
        return
    if cmd == "load-buffer":
        state["paste"] = sys.stdin.read()
    elif cmd == "paste-buffer":
        state["paste_flags"] = args[1:]
        state["draft"] += state.pop("paste")
    elif cmd == "send-keys":
        key = args[-1]
        state.setdefault("keys", []).append(key)
        if key == "Enter":
            text = state["draft"]
            state["draft"] = ""
            if state.get("turn_busy_on_enter"):
                state["working"] = True
                state["queue"].append(text)
            elif state["working"]:
                state["queue"].append(text)
            else:
                state["delivered"].append(text)
        elif key == "\x1bm":
            if state["queue"]:
                state["delivered"].extend(state["queue"])
                state["queue"] = []
    path.write_text(json.dumps(state), encoding="utf-8")


class AgyComposerUnitTests(unittest.TestCase):
    def test_reset_requires_the_selected_native_command_beneath_our_draft(self):
        from agy_composer import reset_picker
        rule = "─" * 60
        screen = "\n".join((rule, "> /clear", rule, "> /clear  Clear conversation and start a new one",
                            "↑/↓ Navigate · enter Select · tab Complete"))
        self.assertTrue(reset_picker(screen, "/clear"))
        for changed in (screen.replace("> /clear  Clear", "> /help  Clear"),
                        screen.replace("> /clear\n", "> /clear extra\n"),
                        screen + "\nDo you want to proceed?\n > 1. Yes\n   2. No"):
            self.assertFalse(reset_picker(changed, "/clear"))
        self.assertFalse(reset_picker(screen, "/path/to/card.md"))

    def test_agy_counts_logical_lines_and_unicode_code_points(self):
        from agy_composer import folded_paste

        table = "\n".join(["| a | b |"] * 31)
        self.assertTrue(folded_paste("[Pasted text #1 +31 lines]", table))
        self.assertFalse(folded_paste("[Pasted text #1 +30 lines]", table))
        mixed = ("字🌱" * 500) + "e\u0301"
        self.assertTrue(folded_paste("[Pasted text #7 1002 chars]", mixed))
        self.assertFalse(folded_paste("[Pasted text #7 1502 chars]", mixed))
        self.assertFalse(folded_paste("[Pasted Content 1002 chars]", mixed))

    def test_idle_working_and_queued_samples(self):
        idle = idle_screen(extra_history=["> old user prompt in history", "  reply line"])
        self.assertEqual(inspect(tmux_rows(idle)), ("IDLE", ""))

        busy = working_screen()
        self.assertEqual(inspect(tmux_rows(busy)), ("WORKING", ""))

        # Working detected from spinner even when status line omits `esc to cancel`.
        spinner_only = idle_screen(
            extra_history=["⣷  Running tests in workspace..."],
            footer="auto · Gemini 4 Neon · xhigh",
        )
        self.assertEqual(inspect(tmux_rows(spinner_only)), ("WORKING", ""))

        # Working detected from `esc to cancel` even without a top spinner.
        cancel_only = working_screen(spinner="", tip=False)
        self.assertEqual(inspect(tmux_rows(cancel_only)), ("WORKING", ""))

        long_msg = "请把这一项加进第一批范围：检查输入框和状态栏的对齐情况并补单测"
        queued_line = "请把这一项加进第一批范围：检查输入框和... (alt+m to send immediately)"
        queued = working_screen(queued=[queued_line], spinner="⣷")
        rows = tmux_rows(queued)
        lines = queued.splitlines()
        self.assertEqual(inspect(rows), ("WORKING", ""))
        self.assertEqual(queue_entries(lines), [queued_line])
        self.assertTrue(shown_queue(lines, long_msg))
        self.assertFalse(shown_queue(lines, "完全无关的另一条消息"))
        self.assertTrue(can_send_now(rows, long_msg, monochrome=True))
        self.assertFalse(can_send_now(rows, "完全无关的另一条消息", monochrome=True))

    def test_background_task_bar_and_history_prompts_do_not_confuse_frame(self):
        for bg_mode in ("attached", "separate"):
            with self.subTest(bg_mode=bg_mode):
                self.assertEqual(inspect(tmux_rows(idle_screen(bg_mode=bg_mode))), ("IDLE", ""))
                self.assertEqual(inspect(tmux_rows(working_screen(bg_mode=bg_mode))), ("WORKING", ""))
                self.assertEqual(
                    inspect(tmux_rows(idle_screen(draft="未发出的草稿", bg_mode=bg_mode))),
                    ("DRAFT_PRESENT", "未发出的草稿"),
                )
        # Bare `>` in scrollback history without a bottom ruled composer must stay BUSY.
        self.assertEqual(inspect(tmux_rows("> historical prompt\nassistant reply\n")), ("BUSY", ""))
        # Unrecognized overlay below the composer must stay BUSY.
        self.assertEqual(inspect(tmux_rows(idle_screen() + "\nUnknown overlay")), ("BUSY", ""))
        # A rule box without `>` inside (only a task bar visible) must stay BUSY.
        self.assertEqual(inspect(tmux_rows(f"{RULE}\n  1 background task\n{RULE}\nesc to cancel")), ("BUSY", ""))

    def test_draft_multiline_and_faint_placeholder(self):
        screen = idle_screen(draft="第一行\n\n> 引用一句")
        self.assertEqual(inspect(tmux_rows(screen)), ("DRAFT_PRESENT", "第一行\n\n> 引用一句"))
        # Faint placeholder text after `>` is stripped, leaving IDLE.
        faint_placeholder = f"{RULE}\n> \x1b[2mAsk anything...\x1b[0m\n{RULE}\n? for shortcutsauto · Gemini 4 Neon · xhigh"
        self.assertEqual(inspect(tmux_rows(faint_placeholder)), ("IDLE", ""))
        # Startup mode placeholder is treated as an empty composer (plain and styled).
        mode_hint = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"
        self.assertEqual(inspect(tmux_rows(working_screen(draft=mode_hint, spinner="⡿", tip=False)), monochrome=True), ("WORKING", ""))
        self.assertEqual(inspect(tmux_rows(idle_screen(draft=mode_hint)), monochrome=False), ("IDLE", ""))
        self.assertEqual(inspect(tmux_rows(idle_screen(draft=mode_hint + " extra")), monochrome=True)[0], "DRAFT_PRESENT")
        # Typed text with trailing faint suggestion keeps only the typed text.
        mixed = f"{RULE}\n> hello\x00world\x1b[2m suggestion\x1b[0m\n{RULE}\n? for shortcutsauto · Gemini 4 Neon · xhigh"
        self.assertEqual(inspect(tmux_rows(mixed)), ("DRAFT_PRESENT", "hello world"))

    def test_dialog_menu_and_rate_limit(self):
        dialog = "\n".join([
            RULE,
            " Run command: rm -rf build",
            " Do you want to proceed?",
            " > 1. Yes",
            "   2. No",
            " Esc to cancel · Enter to confirm",
        ])
        self.assertEqual(inspect(tmux_rows(dialog)), ("DIALOG", ""))

        dialog_below = idle_screen() + "\nDo you want to proceed?\n > 1. Yes\n   2. No\nEsc to cancel"
        self.assertEqual(inspect(tmux_rows(dialog_below)), ("DIALOG", ""))
        self.assertFalse(can_send_now(tmux_rows(working_screen(queued=["hello (alt+m to send immediately)"]) + "\n" + dialog), "hello", True))

        menu = "\n".join([
            RULE,
            "> /",
            RULE,
            "  > /clear     Clear conversation",
            "    /compact   Compact context",
            "    /help      Show commands",
        ])
        self.assertEqual(inspect(tmux_rows(menu)), ("MENU", ""))

        rate = idle_screen(extra_history=["API Error: Request rejected (429) · rate limit exceeded"])
        self.assertEqual(inspect(tmux_rows(rate)), ("TARGET_RATE_LIMITED", ""))

    def test_subcommands_and_composer_draft_text(self):
        screen = idle_screen(draft="手打半句", extra_history=["> 历史里的旧话"], bg_mode="attached")
        proc = subprocess.run(
            [sys.executable, SCRIPTS / "lib/agy_composer.py", "draft"],
            input=screen, text=True, capture_output=True, check=True,
        )
        self.assertEqual(proc.stdout, "手打半句")
        shell = subprocess.run(
            ["bash", "-c", 'source "$1"; composer_draft_text agy "$2"', "_", SCRIPTS / "lib/composer.sh", screen],
            text=True, capture_output=True, check=True,
        )
        self.assertEqual(shell.stdout, "手打半句")

    def test_accept_edits_placeholder_is_idle(self):
        placeholder = "Accept-edits mode: file edits auto-approved (shift+tab to cycle)"
        startup_screen = "\n".join([
            RULE,
            f"> {placeholder}",
            RULE,
            "? for shortcutsaccept-edits · Gemini 4 Neon · high",
        ])
        self.assertEqual(inspect(tmux_rows(startup_screen), monochrome=True), ("IDLE", ""))
        self.assertEqual(inspect(tmux_rows(startup_screen), monochrome=False), ("IDLE", ""))
        self.assertEqual(
            inspect(tmux_rows(startup_screen.replace(placeholder, placeholder + " extra")), monochrome=True)[0],
            "DRAFT_PRESENT",
        )
        # Non-mode sentences ending with the same hint must not be treated as placeholders.
        non_mode = "\n".join([
            RULE,
            "> 123 mode: something (shift+tab to cycle)",
            RULE,
            "? for shortcutsaccept-edits · Gemini 4 Neon · high",
        ])
        self.assertEqual(inspect(tmux_rows(non_mode), monochrome=True)[0], "DRAFT_PRESENT")

    def test_accept_edits_footer_and_bg_task_bar_draft_is_draft_present(self):
        # Draft with hyphenated mode footer (`accept-edits · Gemini 4 Neon · high`) must be DRAFT_PRESENT, not BUSY.
        draft_screen = "\n".join([
            "  收到空闲测试",
            RULE,
            "> 草稿不要动",
            RULE,
            "accept-edits · Gemini 4 Neon · high",
        ])
        self.assertEqual(inspect(tmux_rows(draft_screen), monochrome=True), ("DRAFT_PRESENT", "草稿不要动"))
        self.assertEqual(inspect(tmux_rows(draft_screen), monochrome=False), ("DRAFT_PRESENT", "草稿不要动"))

        # Default model hides `? for shortcuts` on draft and leaves a bare mode badge (`accept-edits`).
        bare_mode_draft = "\n".join([
            "  Antigravity CLI",
            RULE,
            "> 欢迎语草稿",
            RULE,
            "                                                                accept-edits",
        ])
        self.assertEqual(inspect(tmux_rows(bare_mode_draft), monochrome=True), ("DRAFT_PRESENT", "欢迎语草稿"))
        self.assertEqual(inspect(tmux_rows(bare_mode_draft), monochrome=False), ("DRAFT_PRESENT", "欢迎语草稿"))
        # Unexpected trailing text after a bare mode word without `·` must stay BUSY.
        bad_bare_mode = "\n".join([
            "  Antigravity CLI",
            RULE,
            "> 欢迎语草稿",
            RULE,
            "accept-edits unexpected prompt",
        ])
        self.assertEqual(inspect(tmux_rows(bad_bare_mode), monochrome=True), ("BUSY", ""))

        # Background task bar (`● [02:15:06] ... running`) + `1 task(s)` + `accept-edits` footer.
        bg_idle = "\n".join([
            "  后台任务已启动",
            RULE,
            ">",
            RULE,
            "● [02:15:06] sleep 50 && echo bgdone running",
            RULE,
            "1 task(s)   accept-edits · Gemini 4 Neon · high",
        ])
        self.assertEqual(inspect(tmux_rows(bg_idle), monochrome=True), ("IDLE", ""))

        bg_draft_attached = "\n".join([
            "  栏还在",
            RULE,
            "> 草稿不要动",
            RULE,
            "● [02:15:06] sleep 50 && echo bgdone running",
            RULE,
            "1 task(s)   accept-edits · Gemini 4 Neon · high",
        ])
        self.assertEqual(inspect(tmux_rows(bg_draft_attached), monochrome=True), ("DRAFT_PRESENT", "草稿不要动"))

        bg_draft_separate = "\n".join([
            "  栏还在",
            RULE,
            "> 草稿不要动",
            RULE,
            "accept-edits · Gemini 4 Neon · high",
            RULE,
            "● [02:15:06] sleep 50 && echo bgdone running",
            RULE,
            "1 task(s)",
        ])
        self.assertEqual(inspect(tmux_rows(bg_draft_separate), monochrome=True), ("DRAFT_PRESENT", "草稿不要动"))

    def test_queue_entries_accepts_hint_without_spinner_or_ascii_suffix(self):
        # Streaming agy output can drop the top spinner, and non-ASCII suffix variants must still report queued.
        variant = "\n".join([
            "▸ 排队测试消息（alt+m to send immediately）",
            RULE,
            ">",
            RULE,
            "  Press up to edit queued messages · accept-edits · Gemini 4 Neon · xhigh",
        ])
        rows = tmux_rows(variant)
        lines = variant.splitlines()
        self.assertEqual(inspect(rows, monochrome=True), ("WORKING", ""))
        self.assertEqual(queue_entries(lines), ["排队测试消息（alt+m to send immediately）"])
        self.assertTrue(shown_queue(lines, "排队测试消息"))
        # Send-now shortcut still requires the exact ASCII alt+m cue.
        self.assertFalse(can_send_now(rows, "排队测试消息", monochrome=True))

        # Idle screen with a collapsed Thought summary line (`▸ Thought for ...`) and no queue hint stays empty.
        idle_thought = "\n".join([
            "▸ Thought for 42s, 2.7k tokens",
            RULE,
            ">",
            RULE,
            "  ? for shortcuts · accept-edits · Gemini 4 Neon · xhigh",
        ])
        self.assertEqual(inspect(tmux_rows(idle_thought), monochrome=True), ("IDLE", ""))
        self.assertEqual(queue_entries(idle_thought.splitlines()), [])


class AgyDeliveryFlowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        # Block any real iTerm2 Python API import during offline tests.
        self.stub_py = self.home / "py"
        self.stub_py.mkdir()
        (self.stub_py / "iterm2.py").write_text("raise ImportError('offline test')\n", encoding="utf-8")
        self.env = child_env(
            self.home,
            DISPATCH_LOG=str(self.home / "dispatch.log"),
            FLEET_TARGET_VENDOR="agy",
            FLEET_SEND_WAIT="0",
            PYTHONPATH=str(self.stub_py),
        )

    def test_iterm_send_idle_draft_and_queued_flow(self):
        screen_file = self.home / "screen"
        writes_file = self.home / "writes"
        fake_osa = self.home / "osascript"
        fake_osa.write_text(
            r'''#!/bin/sh
script="$(cat)"
case "$script" in
  *"contents of s"*)
    cat "$FLEET_HOME/screen"
    ;;
  *"tty of s"*)
    echo "/dev/ttys000"
    ;;
  *"STEP1_OK"*)
    msg="$3"
    printf 'PASTE:%s\n' "$msg" >> "$FLEET_HOME/writes"
    python3 - "$FLEET_HOME/screen" "$msg" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text(encoding="utf-8")
if "\n>\n" in text:
    text = text.replace("\n>\n", f"\n> {sys.argv[2]}\n", 1)
else:
    text = re.sub(r"\n> [^\n]+\(shift\+tab to cycle\)\n", f"\n> {sys.argv[2]}\n", text, count=1)
p.write_text(text, encoding="utf-8")
PY
    echo STEP1_OK
    ;;
  *"STEP2_OK"*)
    printf 'ENTER\n' >> "$FLEET_HOME/writes"
    python3 - "$FLEET_HOME/screen" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
lines = p.read_text(encoding="utf-8").splitlines()
out = []
sent = ""
working = any("esc to cancel" in ln or "Press up to edit queued messages" in ln for ln in lines)
for i, ln in enumerate(lines):
    if i > 0 and lines[i - 1].startswith("────") and ln.startswith("> ") and not sent:
        sent = ln[2:]
        out.append(">")
    else:
        out.append(ln)
if working and sent:
    idx = next(i for i, ln in enumerate(out) if ln.startswith("────"))
    out.insert(idx, f"▸ {sent} (alt+m to send immediately)")
    out[-1] = "  Press up to edit queued messagesauto · Gemini 4 Neon · xhigh"
p.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
    echo STEP2_OK
    ;;
esac
''',
            encoding="utf-8",
        )
        fake_osa.chmod(0o700)
        env = dict(self.env, PATH=str(self.home) + os.pathsep + os.environ["PATH"])

        # 1. Idle send succeeds cleanly (including accept-edits startup placeholder).
        screen_file.write_text(
            "\n".join([
                RULE,
                "> Accept-edits mode: file edits auto-approved (shift+tab to cycle)",
                RULE,
                "? for shortcutsaccept-edits · Gemini 4 Neon · high",
            ]) + "\n",
            encoding="utf-8",
        )
        res = subprocess.run(
            ["bash", SCRIPTS / "send-to-session.sh", "--verbatim", "probe-sid", "收到空闲测试", "收到空闲测试"],
            env=env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(res.stdout.startswith("DELIVERED cli=agy"), res.stdout)

        screen_file.write_text(idle_screen(extra_history=["> 历史旧消息", "  回复"], bg_mode="attached") + "\n", encoding="utf-8")
        res = subprocess.run(
            ["bash", SCRIPTS / "send-to-session.sh", "--verbatim", "probe-sid", "空闲发一句", "空闲发一句"],
            env=env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(res.stdout.startswith("DELIVERED cli=agy"), res.stdout)

        # 2. Foreign draft is never overwritten (with accept-edits footer and with bg task bar).
        for label, draft_view in [
            ("accept-edits-draft", "\n".join([
                "  收到空闲测试",
                RULE,
                "> 草稿不要动",
                RULE,
                "accept-edits · Gemini 4 Neon · high",
            ])),
            ("bg-task-draft", "\n".join([
                "  栏还在",
                RULE,
                "> 草稿不要动",
                RULE,
                "● [02:15:06] sleep 50 && echo bgdone running",
                RULE,
                "1 task(s)   accept-edits · Gemini 4 Neon · high",
            ])),
        ]:
            with self.subTest(label=label):
                writes_file.unlink(missing_ok=True)
                screen_file.write_text(draft_view + "\n", encoding="utf-8")
                res = subprocess.run(
                    ["bash", SCRIPTS / "send-to-session.sh", "--verbatim", "probe-sid", "新消息", "新消息"],
                    env=env, text=True, capture_output=True, timeout=15,
                )
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertTrue(res.stdout.startswith("DRAFT_PRESENT cli=agy"), res.stdout)
                self.assertFalse(writes_file.exists())

        # 3. Working send queues into agy's own queue and reports QUEUED.
        screen_file.write_text(working_screen() + "\n", encoding="utf-8")
        res = subprocess.run(
            ["bash", SCRIPTS / "send-to-session.sh", "--verbatim", "probe-sid", "干活时排一句", "干活时排一句"],
            env=env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(res.stdout.startswith("QUEUED cli=agy"), res.stdout)
        receipts = [json.loads(path.read_text(encoding="utf-8")) for path in (self.home / ".send-queue").glob("*.json")]
        queued = [row for row in receipts if row["status"] == "queued"]
        self.assertEqual(len(queued), 1)
        row = queued[0]
        self.assertEqual((row["cli"], row["status"], row["text"]), ("agy", "queued", "干活时排一句"))
        self.assertCountEqual([(row["text"], row["stage"], row["evidence"]) for row in receipts], [
            ("收到空闲测试", "delivered", "screen"), ("空闲发一句", "delivered", "screen"),
            ("干活时排一句", "queued", "screen"),
        ])

        # Unreadable iTerm frames stay local. Only an idle frame permits the first paste.
        writes_file.unlink(missing_ok=True)
        screen_file.write_text("redrawing an unreadable frame")
        message = "本地等候" * 43 + "。"
        result = subprocess.run(
            ["bash", SCRIPTS / "send-to-session.sh", "--verbatim", "--queue-ok", "probe-sid", message, message[-48:]],
            env=dict(env, FLEET_DELIVERY_ID="waiting"), text=True, capture_output=True, check=True,
        )
        self.assertEqual(result.stdout.strip(), "QUEUED local id=waiting")
        self.assertFalse(writes_file.exists())
        screen_file.write_text(idle_screen(draft="手写草稿"))
        time.sleep(3.5)
        self.assertFalse(writes_file.exists())
        screen_file.write_text(idle_screen())
        # The resident board has now observed this session idle; the worker only reads its snapshot.
        sys.path.insert(0, str(SCRIPTS))
        from deferred_send import BoardIdleSnapshot
        BoardIdleSnapshot().publish(self.home, {"pilot": {"backend": "iterm", "iterm": "probe-sid"}},
                                   {"pilot": {"status": "idle"}}, time.time_ns())
        local = self.home / ".send-queue/waiting.json"
        deadline = time.monotonic() + 15
        while json.loads(local.read_text())["status"] != "delivered" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(json.loads(local.read_text())["status"], "delivered")
        self.assertEqual(writes_file.read_text().splitlines(), ["PASTE:" + message, "ENTER"])

    def test_tmux_verifies_fresh_agy_paste_before_enter(self):
        terminal = self.home / "terminal.json"
        fake = self.home / "tmux"
        fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n')
        fake.chmod(0o700)
        env = dict(self.env, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(self.home / "test"))
        table = "\r\n".join(["| col | code |"] * 16) + "\r\n"
        code = "🌱" * 1001
        # At 80 columns the composer wraps ASCII at 77 cells.
        clipped = "↑ 1 more lines\n" + "\n".join(["x" * 77] * 11 + ["x" * 76])
        for message, shown, deliver in [
            (table.rstrip("\r\n"), "[Pasted text #1 +16 lines]", True),
            (table, "[Pasted text #7 +16 lines]", True),
            (code, "[Pasted text #8 1001 chars]", True),
            ("x" * 1000, clipped, True),
            ("item\tvalue\n    next", "item    value\n    next", True),
            (table, "[Pasted text #7 +15 lines]", False),
            (code, "[Pasted text #8 2002 chars]", False),
            (code, "[Pasted text #8 1001 chars] extra", False),
            ("x" * 1000, clipped.replace("↑ 1", "↑ 2"), False),
            ("x" * 1000, clipped[:-1] + "z", False),
            (code, code[:32], False),
            (code, code[:32] + "…", False),
            (code, "", False),
        ]:
            with self.subTest(display=shown[:40], deliver=deliver):
                terminal.write_text(json.dumps(dict(working=False, draft="", queue=[], delivered=[],
                                                    display_after_paste=shown)))
                result = subprocess.run(
                    ["bash", SCRIPTS / "send-to-tmux.sh", "agy-pane", message, message[:1]],
                    env=env, text=True, capture_output=True, timeout=15,
                )
                state = json.loads(terminal.read_text())
                self.assertEqual(result.returncode, 0 if deliver else 2, result.stdout + result.stderr)
                self.assertEqual(state.get("keys", []), ["Enter"] if deliver else [])
                self.assertEqual(state["draft"], "" if deliver else message)
                if "\r\n" in message:
                    self.assertIn("-r", state["paste_flags"])
                if not deliver:
                    self.assertEqual(result.stdout.strip(), "PASTE_NOT_VERIFIED")
                if shown.endswith("…"):
                    retry = subprocess.run(result.args, env=env, text=True, capture_output=True, timeout=15)
                    self.assertEqual(retry.returncode, 2, retry.stdout + retry.stderr)
                    self.assertEqual(json.loads(terminal.read_text()).get("keys", []), [])

    def test_tmux_agy_queue_and_send_now_uses_alt_m(self):
        terminal = self.home / "terminal.json"
        terminal.write_text(json.dumps({
            "working": True, "draft": "", "queue": [], "delivered": [], "bg_mode": "attached",
        }), encoding="utf-8")
        fake = self.home / "tmux"
        fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n', encoding="utf-8")
        fake.chmod(0o700)
        env = dict(self.env, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(self.home / "test"))

        long_msg = "这是一条会在排队提示里被截断的长消息内容用于验证马上插话功能"
        res = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--queue-ok", "--", "agy-pane", long_msg, "马上插话功能"],
            env=env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(res.stdout.startswith("QUEUED cli=agy"), res.stdout)
        state = json.loads(terminal.read_text(encoding="utf-8"))
        self.assertEqual(state["queue"], [long_msg])

        # Wrong message is refused before pressing alt+m.
        wrong = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--send-now", "--", "agy-pane", "不是排队那句", "不是排队那句"],
            env=env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(wrong.returncode, 2, wrong.stdout + wrong.stderr)
        self.assertTrue(wrong.stdout.startswith("QUEUE_CHANGED"), wrong.stdout)

        # Matching message sends alt+m (\x1bm) and confirms delivery.
        now = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--send-now", "--", "agy-pane", long_msg, "马上插话功能"],
            env=env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(now.returncode, 0, now.stdout + now.stderr)
        self.assertTrue(now.stdout.startswith("DELIVERED cli=agy"), now.stdout)
        state = json.loads(terminal.read_text(encoding="utf-8"))
        self.assertIn("\x1bm", state["keys"])
        self.assertEqual(state["queue"], [])
        self.assertEqual(state["delivered"], [long_msg])

    def test_tmux_agy_queues_three_messages_with_capitalized_vendor_and_guards(self):
        terminal = self.home / "terminal.json"
        terminal.write_text(json.dumps({
            "working": True, "draft": "", "queue": [], "delivered": [],
        }), encoding="utf-8")
        fake = self.home / "tmux"
        fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n', encoding="utf-8")
        fake.chmod(0o700)
        base_env = dict(self.env, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(self.home / "test"), FLEET_TARGET_VENDOR="Agy")

        # 1. Three consecutive sends without --queue-ok (as native Agy calls send-to-tmux.sh) all queue once each.
        sent = [("aq-1", "队列测试第一句"), ("aq-2", "队列测试第二句"), ("aq-3", "队列测试第三句")]
        for ident, msg in sent:
            before_ns = time.time_ns()
            res = subprocess.run(
                ["bash", SCRIPTS / "send-to-tmux.sh", "--", "agy-pane", msg, msg],
                env=dict(base_env, FLEET_DELIVERY_ID=ident),
                text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(res.stdout.strip(), f"QUEUED cli=agy id={ident}", res.stdout)
            saved = json.loads((self.home / ".send-queue" / f"{ident}.json").read_text(encoding="utf-8"))
            self.assertEqual((saved["cli"], saved["status"], saved["text"]), ("agy", "queued", msg))
            self.assertGreaterEqual(saved["at"], before_ns - 1_000_000_000)
        state = json.loads(terminal.read_text(encoding="utf-8"))
        self.assertEqual(state["queue"], [msg for _, msg in sent])

        # 2. Deferred retry still refuses WORKING without typing any key.
        before_keys = list(state["keys"])
        deferred = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--", "agy-pane", "延后重投", "延后重投"],
            env=dict(base_env, FLEET_DEFERRED_RETRY="1", FLEET_DEFERRED_BINDING="1:%1:99", FLEET_DELIVERY_ID="aq-def"),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(deferred.returncode, 2, deferred.stdout + deferred.stderr)
        self.assertTrue(deferred.stdout.startswith("DEFERRED_WAIT"), deferred.stdout)
        self.assertEqual(json.loads(terminal.read_text(encoding="utf-8"))["keys"], before_keys)

        # 3. Human draft while working is never overwritten or submitted.
        state["draft"] = "人工手打草稿"
        terminal.write_text(json.dumps(state), encoding="utf-8")
        drafted = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--", "agy-pane", "别动草稿", "别动草稿"],
            env=dict(base_env, FLEET_DELIVERY_ID="aq-draft"),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(drafted.returncode, 2, drafted.stdout + drafted.stderr)
        self.assertIn("reason=unsubmitted-text", drafted.stdout)
        after = json.loads(terminal.read_text(encoding="utf-8"))
        self.assertEqual(after["draft"], "人工手打草稿")
        self.assertEqual(after["keys"], before_keys)

    def test_tmux_agy_fullwidth_without_footer_and_idle_to_busy_race_both_report_queued(self):
        terminal = self.home / "terminal.json"
        fake = self.home / "tmux"
        fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, __file__]) + ' "$@"\n', encoding="utf-8")
        fake.chmod(0o700)
        base_env = dict(self.env, FLEET_TMUX=str(fake), FLEET_TMUX_SOCKET=str(self.home / "test"), FLEET_TARGET_VENDOR="Agy")

        # 1. Busy agy renders fullwidth parens with esc-to-cancel footer (no Press up hint): must report QUEUED.
        terminal.write_text(json.dumps({
            "working": True, "fullwidth_no_hint": True, "draft": "", "queue": [], "delivered": [],
        }), encoding="utf-8")
        res_fw = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--", "agy-pane", "区分测试句", "区分测试句"],
            env=dict(base_env, FLEET_DELIVERY_ID="aq-fw-nohint"),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res_fw.returncode, 0, res_fw.stdout + res_fw.stderr)
        self.assertEqual(res_fw.stdout.strip(), "QUEUED cli=agy id=aq-fw-nohint", res_fw.stdout)
        saved_fw = json.loads((self.home / ".send-queue" / "aq-fw-nohint.json").read_text(encoding="utf-8"))
        self.assertEqual((saved_fw["cli"], saved_fw["status"], saved_fw["text"]), ("agy", "queued", "区分测试句"))
        fw_screen = "\n".join([
            "⡿ Working...",
            "▸ 区分测试句（alt+m to send immediately）",
            RULE, ">", RULE,
            "esc to cancel · accept-edits · Gemini 4 Neon · xhigh",
        ])
        self.assertFalse(can_send_now(tmux_rows(fw_screen), "区分测试句", monochrome=True))

        # 2. Idle agy transitions to WORKING and enqueues right as Enter lands: must report QUEUED, not DELIVERED.
        terminal.write_text(json.dumps({
            "working": False, "turn_busy_on_enter": True, "draft": "", "queue": [], "delivered": [],
        }), encoding="utf-8")
        res_race = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--", "agy-pane", "竞态入队测试句", "竞态入队测试句"],
            env=dict(base_env, FLEET_DELIVERY_ID="aq-idle-race"),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res_race.returncode, 0, res_race.stdout + res_race.stderr)
        self.assertEqual(res_race.stdout.strip(), "QUEUED cli=agy id=aq-idle-race", res_race.stdout)
        saved_race = json.loads((self.home / ".send-queue" / "aq-idle-race.json").read_text(encoding="utf-8"))
        self.assertEqual((saved_race["cli"], saved_race["status"], saved_race["text"]), ("agy", "queued", "竞态入队测试句"))

        # 3. Control: idle agy with folded Thought line delivers directly without false QUEUED.
        terminal.write_text(json.dumps({
            "working": False, "draft": "", "queue": [], "delivered": [],
            "extra_history": ["> earlier user line", "▸ Thought for 42s, 2.7k tokens"],
        }), encoding="utf-8")
        res_idle = subprocess.run(
            ["bash", SCRIPTS / "send-to-tmux.sh", "--", "agy-pane", "空闲直投一句", "空闲直投一句"],
            env=dict(base_env, FLEET_DELIVERY_ID="aq-idle-ok"),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(res_idle.returncode, 0, res_idle.stdout + res_idle.stderr)
        self.assertEqual(res_idle.stdout.strip(), "DELIVERED cli=agy", res_idle.stdout)
        idle_row = json.loads((self.home / ".send-queue" / "aq-idle-ok.json").read_text(encoding="utf-8"))
        self.assertEqual((idle_row["status"], idle_row["stage"], idle_row["evidence"]),
                         ("delivered", "delivered", "screen"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["-S"]:
        fake_tmux(sys.argv[3:])
    else:
        unittest.main()
