#!/bin/bash
# own-draft.sh —— 记下本程序自己打进输入框、还没回车的那段。
# 下次投递把「还是自己留下的」当成自己的：逐字相同，或者只是终端折行。
# 折叠标记要这次亲眼看到空框变成它，才算自己的。
# 相同就接着送或换掉。明显是别人的字就忘掉记录，绝不回车、也绝不删掉框里现在的字。
# 只露出自己这句话的开头时先留着记录，等框里画完再认。

if [ -z "${COMPOSER_DIR:-}" ]; then
  COMPOSER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
export COMPOSER_DIR

texts_equal() {
  python3 -c 'import sys; raise SystemExit(0 if sys.argv[1] == sys.argv[2] else 1)' "$1" "$2"
}

# draft_store save|clear|action <会话> [正文] [新正文]
# action 打印 submit / replace / human / idle。
# submit：框里就是上次留下的、而且和这次要发的是同一句，直接回车。
# replace：框里是上次留下的，但这次要发另一句，先删掉自己的再发。
# partial：框里只画出自己这句话的开头，记录留着，先不回车。
# human：框里是别的字。若记录对不上，顺手丢掉记录。
# idle：框是空的，过期记录一并丢掉。
# draft_store typed-length <会话>：记录里自己打进去的原文有几个字（删自己的字时用，框可能少画末尾换行）。
draft_store() {
  python3 - "$@" <<'PY'
import hashlib
import json
import re
import os
import pathlib
import sys

cmd, ident = sys.argv[1], sys.argv[2]
home = os.environ.get("FLEET_HOME", "")
if home:
    base = pathlib.Path(home) / ".send-drafts"
else:
    base = pathlib.Path(os.environ.get("TMPDIR", "/tmp")) / "fleet-send-drafts"
base.mkdir(parents=True, exist_ok=True)
path = base / hashlib.sha256(ident.encode("utf-8")).hexdigest()
welcome_token = os.environ.get("FLEET_WELCOME_DRAFT_TOKEN")
if welcome_token and cmd in ("save", "clear", "action", "typed-length"):
    sys.path.insert(0, os.environ["COMPOSER_DIR"])
    from member_rules import welcome_draft_path
    path = welcome_draft_path(base, ident, welcome_token)

def input_stamp():
    # Darwin ptys update the slave's access time on input. Require an
    # observed change on this paste before trusting it for later retries.
    tty = os.environ.get("FLEET_DRAFT_TTY", "")
    if sys.platform != "darwin" or not re.fullmatch(r"/dev/ttys[0-9]+", tty):
        return ""
    try:
        stat = os.stat(tty)
    except OSError:
        return ""
    return f"{tty}:{stat.st_ino}:{stat.st_birthtime}:{stat.st_atime_ns}"

def read():
    if not path.exists():
        return ""
    return path.read_bytes().decode("utf-8")

if cmd == "lock-path":
    print(path.with_suffix(".lock"))
elif cmd == "stamp":
    print(input_stamp())
elif cmd == "save":
    # Old records contain raw text. NUL cannot occur in a shell argument.
    raw = sys.argv[3]
    if len(sys.argv) == 6:
        raw = "\0" + json.dumps([raw, sys.argv[4], sys.argv[5]], ensure_ascii=False)
    tmp = path.with_suffix("." + str(os.getpid()))
    tmp.write_bytes(raw.encode())
    tmp.replace(path)
elif cmd == "clear":
    path.unlink(missing_ok=True)
elif cmd == "marker":
    cli, current = sys.argv[3:5]
    msg = sys.argv[5].replace("\r\n", "\n").replace("\r", "\n") if len(sys.argv) > 5 else None
    if cli == "claude":
        match = re.fullmatch(r"\[Pasted text #[1-9]\d*(?: \+(\d+) lines?)?\]", current)
        ok = match and (msg is None or int(match[1] or 0) == msg.count("\n"))
    elif cli == "codex":
        match = re.fullmatch(r"\[Pasted Content ([1-9]\d*) chars\]", current)
        ok = match and (msg is None or int(match[1]) == len(msg))
    elif cli == "agy":
        sys.path.insert(0, os.environ["COMPOSER_DIR"])
        from agy_composer import folded_paste
        ok = folded_paste(current, msg)
    elif cli == "opencode":
        match = re.fullmatch(r"\[Pasted ~([1-9]\d*) lines?\]", current)
        if match and msg is not None:
            ok = int(match[1]) == msg.count("\n") + 1
        else:
            ok = bool(match)
    else:
        ok = False
    sys.exit(0 if ok else 1)
elif cmd == "typed-length":
    # Everything we typed is in the input buffer, though a box does not draw a trailing newline.
    saved = read()
    if saved.startswith("\0"):
        saved = json.loads(saved[1:])[0]
    print(len(saved))
elif cmd == "action":
    sys.path.insert(0, os.environ["COMPOSER_DIR"])
    from claude_composer import matches
    current, new = sys.argv[3], sys.argv[4]
    saved = read()
    visible = saved
    if saved.startswith("\0"):
        saved, visible, stamp = json.loads(saved[1:])
        if not stamp or stamp != input_stamp():
            visible = None

    def squeezed(text):
        # What every drawing of the text keeps: soft wraps, indents, and the spaces and newlines a box does
        # not draw at the end of a line only move or drop whitespace.
        return "".join(text.split())

    def partial_own(shown, original):
        # A redraw may paint only the start of our paste. Extra characters are someone else.
        left = shown.replace("\r\n", "\n").replace("\r", "\n")
        right = original.replace("\r\n", "\n").replace("\r", "\n")
        if len(left) < 8 or len(right) < 8 or left == right:
            return False
        return right.startswith(left) or (len(squeezed(left)) >= 8 and squeezed(right).startswith(squeezed(left)))

    def truncated_own(shown, original):
        # A narrow composer keeps our line and draws an ellipsis in place of the tail.
        if os.environ.get("FLEET_TARGET_VENDOR", "").lower() == "agy":
            return False
        left = shown.replace("\r\n", "\n").replace("\r", "\n").strip()
        right = original.replace("\r\n", "\n").replace("\r", "\n").strip()
        for mark in ("…", "..."):
            if not left.endswith(mark):
                continue
            head = left[:-len(mark)].rstrip()
            if len(head) >= 4 and right.startswith(head):
                return True
        return False

    # A folded marker is ours only when this record stored that exact marker.
    # The same character count from someone else must not be submitted.
    ours = bool(current and saved and (current == saved or matches(current, saved) or (visible and current == visible)
                                       or squeezed(current) and squeezed(current) == squeezed(saved)))
    if ours:
        print("submit" if new == saved else "replace")
    elif current and saved and (partial_own(current, saved) or truncated_own(current, saved)):
        print("partial" if partial_own(current, saved) else "replace" if new != saved else "submit")
    else:
        path.unlink(missing_ok=True)
        print("human" if current else "idle")
else:
    raise SystemExit("unknown draft_store command")
PY
}

# Paste, verify, and submit form one operation per terminal. The shell
# holds fd 9 across all three steps. The OS releases the lock even on exit.
lock_terminal_sender() {
  lock_sender 9 "$1"
}

lock_delivery_id() {
  lock_sender 6 "delivery-id:$1"
}

lock_sender() {
  local lock_path
  lock_path="$(draft_store lock-path "$2")" || return 1
  case "$1" in
    6) exec 6>>"$lock_path" || return 1 ;;
    9) exec 9>>"$lock_path" || return 1 ;;
  esac
  python3 -c '
import fcntl, os, sys, time
try:
    wait = max(0.0, float(os.environ.get("FLEET_SEND_LOCK_WAIT", "45")))
except ValueError:
    wait = 45.0
deadline = time.monotonic() + wait
while True:
    try:
        fcntl.flock(int(sys.argv[1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except BlockingIOError:
        if time.monotonic() >= deadline:
            sys.exit(1)
        time.sleep(min(0.05, max(0.005, deadline - time.monotonic())))
' "$1"
}
