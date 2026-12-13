#!/bin/bash
# send-to-tmux.sh —— 向 tmux 会话两步式投递消息（带括号粘贴 + 读回确认关键词后再回车）。
#
# 用法：
#   send-to-tmux.sh [--queue-ok] <会话键> <正文> <关键词>
#   send-to-tmux.sh --dry-run <会话键> <正文> <关键词>
#
# --queue-ok：对方正在干活也可以回车送进去（Claude Code 会把这句话排进当前回合之后）。
# 自己上次打进去还没回车的字记在 $FLEET_HOME/.send-drafts，下次不把它当成「有人在打字」。
#
# 退出码：
#   0 = DELIVERED（送达）
#   2 = COMPOSER_BUSY_ABORT / TARGET_STATE_UNKNOWN / KW_MISMATCH_ABORT（对方忙或输入行读回不含关键词，
#       未按回车；Codex 取不到回执上下文时也是 2：自己的草稿已撤、从未按键，调用方等就绪再投）
#   3 = KW_NOT_IN_MSG_ABORT / NO_SESSION / 参数不合法
#   1 = UNCONFIRMED（已按回车但读回未确认，不重发）
#   4 = TEST_ISOLATION_BLOCKED（测试实例的 tmux socket 不在本测试私有目录下，没连 tmux）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TAIL=""
CLI=""
SEND_NOW=0
DRY=0
QUEUE_OK=0
CODEX_TARGET=0
source "$SCRIPT_DIR/lib/composer.sh"
source "$SCRIPT_DIR/lib/own-draft.sh"
source "$SCRIPT_DIR/tmux/lib.sh"
source "$SCRIPT_DIR/lib/isolation_guard.sh"

# cursor-crew leaves the submitted line on the prompt until the turn ends.
# A live cursor-agent under this pane means that line was already taken.
cursor_agent_running() {
  local pane_pid
  pane_pid="$(fleet_tmux display-message -p -t "=$KEY:" '#{pane_pid}' 2>/dev/null || true)"
  [ -n "$pane_pid" ] || return 1
  python3 - "$pane_pid" <<'PY'
import subprocess, sys
root = sys.argv[1]
rows = subprocess.run(["ps", "-ax", "-o", "pid=,ppid=,command="],
                      capture_output=True, text=True).stdout.splitlines()
children, commands = {}, {}
for line in rows:
    parts = line.strip().split(None, 2)
    if len(parts) < 2:
        continue
    children.setdefault(parts[1], []).append(parts[0])
    commands[parts[0]] = parts[2] if len(parts) > 2 else ""
stack, seen = [root], set()
while stack:
    pid = stack.pop()
    if pid in seen:
        continue
    seen.add(pid)
    if "cursor-agent" in commands.get(pid, ""):
        raise SystemExit(0)
    stack.extend(children.get(pid, ()))
raise SystemExit(1)
PY
}

while [ "$#" -gt 0 ]; do
  case "${1:-}" in
    --send-now) SEND_NOW=1; QUEUE_OK=1; shift;;
    --dry-run) DRY=1; shift ;;
    --codex) CODEX_TARGET=1; QUEUE_OK=1; shift;;
    --queue-ok) QUEUE_OK=1; shift ;;
    --) shift; break ;;
    *) break ;;
  esac
done

KEY="${1:-}"
MSG="${2:-}"
KW="${3:-}"

source "$COMPOSER_DIR/dispatch.sh"
if [ "$DRY" = 0 ]; then
  begin_dispatch "$KEY" "${FLEET_DISPATCH_SOURCE:-tmux}"
  dispatch_backend=tmux
fi

if [ -z "$KEY" ] || [ -z "$MSG" ] || [ -z "$KW" ]; then
  finish_send 3 invalid-arguments "USAGE: $0 [--dry-run] <会话键> <正文> <关键词>"
fi
attribute_room_header
# 测试实例把闸核准的同一路径交给所有 tmux 客户端，包括读屏连接。
if [ "$DRY" = 0 ]; then
  # 最后的点防止命令替换吞掉路径末尾的换行。
  if ! checked_socket="$(fleet_tmux_guard send-to-tmux.sh "$KEY" && printf '.')"; then
    finish_send 4 test-isolation-blocked "TEST_ISOLATION_BLOCKED exit=send-to-tmux.sh target=$KEY"
  fi
  if [ "$checked_socket" != "." ]; then
    export FLEET_TMUX_SOCKET="${checked_socket%.}"
  fi
fi

if [ "$DRY" = "1" ]; then
  echo "[dry-run] 目标会话 : $KEY"
  echo "[dry-run] 关键词   : $KW"
  case "$MSG" in
    *"$KW"*)
      echo "[dry-run] 关键词是消息子串 : 是"
      ;;
    *)
      echo "[dry-run] 关键词是消息子串 : 否 → KW_NOT_IN_MSG_ABORT"
      exit 3
      ;;
  esac
  echo "[dry-run] 写入方式 : load-buffer + paste-buffer -p（带括号粘贴，换行不提前提交）"
  echo "[dry-run] 读回确认 : 压平输入行区域后字面匹配关键词，命中才发送回车"
  exit 0
fi

# 1) 关键词必须是正文字面子串
case "$MSG" in
  *"$KW"*) ;;
  *)
    finish_send 3 kw-not-in-msg "KW_NOT_IN_MSG_ABORT"
    ;;
esac

dispatch_phase=connect
lock_terminal_sender "tmux:${FLEET_TMUX_SOCKET:-fleet}:$KEY" || finish_send 2 sender-lock COMPOSER_BUSY_ABORT
check_delivery_prior

# 2) 会话必须存在
if ! fleet_tmux has-session -t "=$KEY" 2>/dev/null; then
  finish_send 3 session-not-found "SESSION_GONE"
fi

# Bind a live agy to one pane and foreground process before consulting historical labels.
agy_pane_format='#{session_created}:#{pane_id}:#{pane_pid}|#{pane_tty}|#{pane_current_command}|#{pane_dead}|#{synchronize-panes}'
agy_pane=""
verify_agy_target() {
  [ -n "$agy_pane" ] || return 0
  local now
  now="$(fleet_tmux list-panes -s -t "=$KEY:" -F "$agy_pane_format")" &&
    [ "$now" = "$agy_pane" ] &&
    [ "$(python3 -B "$SCRIPT_DIR/deferred_send.py" agy-owner "$agy_tty")" = "$FLEET_AGY_OWNER" ] || return 1
  [ -z "${FLEET_AGY_SESSION:-}" ] || python3 -B "$SCRIPT_DIR/deferred_send.py" agy-session "$FLEET_AGY_SESSION"
}
active_command="$(fleet_tmux display-message -p -t "=$KEY:" '#{pane_current_command}')" ||
  finish_send 2 target-unknown TARGET_STATE_UNKNOWN
arm_claude() {
  if [ -n "${FLEET_AGY_OWNER:-}" ] || { [ "$AGY_FRAMED" = 1 ] && [ -n "${FLEET_HANDOFF_PID:-}" ]; }; then
    finish_send 3 session-mismatch SESSION_MISMATCH
  fi
  if [ "${FLEET_STEWARD_SEND:-}" != 1 ]; then
    export FLEET_TARGET_VENDOR=Claude
    CLAUDE_FRAMED=1; CODEX_TARGET=0; AGY_FRAMED=0; QUEUE_OK=1; FOREGROUND_VERIFIED=1
  fi
}
# Version-shaped names are Claude only when deferred_send proves the tty executable. Same rule as the queue.
native_claude() {
  [[ "$1" =~ ^[0-9]+(\.[0-9]+)+$ ]] || return 1
  local tty
  tty="$(fleet_tmux display-message -p -t "=$KEY:" '#{pane_tty}' 2>/dev/null || true)"
  [ -n "$tty" ] || return 1
  python3 -B "$SCRIPT_DIR/deferred_send.py" claude-native "$1" "$tty"
}
case "$active_command" in
  opencode)
    python3 -B "$SCRIPT_DIR/lib/opencode_profiles.py" "$KEY" || finish_send 2 target-rate-limited TARGET_RATE_LIMITED
    ;;
  agy|antigravity)
    agy_pane="$(fleet_tmux list-panes -s -t "=$KEY:" -F "$agy_pane_format")" ||
      finish_send 3 session-mismatch SESSION_MISMATCH
    [[ "$agy_pane" != *$'\n'* ]] || finish_send 3 session-mismatch SESSION_MISMATCH
    IFS='|' read -r agy_binding agy_tty agy_command dead sync <<< "$agy_pane"
    [[ "$agy_binding" =~ ^[0-9]+:(%[0-9]+):[0-9]+$ ]] || finish_send 3 session-mismatch SESSION_MISMATCH
    agy_target="${BASH_REMATCH[1]}"
    [ "$dead:$sync:$agy_command" = "0:0:$active_command" ] || finish_send 3 session-mismatch SESSION_MISMATCH
    owner="$(python3 -B "$SCRIPT_DIR/deferred_send.py" agy-owner "$agy_tty")" || finish_send 3 session-mismatch SESSION_MISMATCH
    [ -z "${FLEET_AGY_OWNER:-}" ] || [ "$FLEET_AGY_OWNER" = "$owner" ] || finish_send 3 session-mismatch SESSION_MISMATCH
    export FLEET_AGY_OWNER="$owner" FLEET_TARGET_VENDOR=agy
    if [ "${FLEET_STEWARD_SEND:-}" = 1 ] && [ -n "${FLEET_HANDOFF_OLD:-}" ] && [[ "$MSG" = /clear || "$MSG" = /new ]]; then
      export FLEET_AGY_SESSION="$FLEET_HANDOFF_OLD"
    fi
    AGY_FRAMED=1; CLAUDE_FRAMED=0; CODEX_TARGET=0; FOREGROUND_VERIFIED=1
    if [ "${FLEET_STEWARD_SEND:-}" != 1 ] && [ "$SEND_NOW" = 0 ]; then QUEUE_OK=1; fi
    ;;
  codex|codex-*)
    if [ -n "${FLEET_AGY_OWNER:-}" ] || { [ "$AGY_FRAMED" = 1 ] && [ -n "${FLEET_HANDOFF_PID:-}" ]; }; then
      finish_send 3 session-mismatch SESSION_MISMATCH
    fi
    if [ "${FLEET_STEWARD_SEND:-}" != 1 ]; then
      export FLEET_TARGET_VENDOR=Codex
      CODEX_TARGET=1; CLAUDE_FRAMED=0; AGY_FRAMED=0; FOREGROUND_VERIFIED=1
      [ "$SEND_NOW" = 1 ] || QUEUE_OK=1
    fi
    ;;
  claude|claude-*)
    arm_claude
    ;;
  *)
    if native_claude "$active_command"; then
      arm_claude
    elif [ -n "${FLEET_AGY_OWNER:-}" ] || { [ "$AGY_FRAMED" = 1 ] && [ -n "${FLEET_HANDOFF_PID:-}" ]; }; then
      finish_send 3 session-mismatch SESSION_MISMATCH
    fi ;;
esac
welcome_token="${FLEET_CODEX_WELCOME_TOKEN:-}"
if [ -n "$welcome_token" ] && [ "$CODEX_TARGET:${FOREGROUND_VERIFIED:-0}:$SEND_NOW" = 1:1:0 ] &&
   [[ "$active_command" =~ ^codex(-[A-Za-z0-9._-]+)?$ ]]; then
  [[ "$welcome_token" =~ ^[a-f0-9]{32}$ ]] || finish_send 3 session-mismatch SESSION_MISMATCH
  QUEUE_OK=0
else
  welcome_token=""
fi
hand_long_cursor_message
hand_long_opencode_message

exit_copy_mode() {
  local target="${1:-$pane_target}" mode
  mode="$(fleet_tmux display-message -p -t "$target" '#{pane_mode}' 2>/dev/null || true)"
  case "$mode" in
    copy-mode|view-mode) fleet_tmux copy-mode -q -t "$target" 2>/dev/null || true ;;
  esac
}

if [ "$SEND_NOW" = 1 ]; then
  if [ "$CODEX_TARGET" = 1 ]; then finish_send 2 queue-changed QUEUE_CHANGED; fi
  # Bind both operations to the same pane even if the active pane changes.
  pane="$(fleet_tmux display-message -p -t "=$KEY:" '#{pane_id}')" || finish_send 2 queue-changed QUEUE_CHANGED
  send_now_reader="$COMPOSER_DIR/claude_composer.py"; send_now_key=$'\033[13;5u'; send_now_cli=claude
  if [ "$AGY_FRAMED" = 1 ]; then send_now_reader="$COMPOSER_DIR/agy_composer.py"; send_now_key=$'\033m'; send_now_cli=agy; fi
  ready="$(fleet_tmux capture-pane -e -p -J -t "$pane" |
    python3 -B "$send_now_reader" can-send-now "$MSG")" || finish_send 2 queue-changed QUEUE_CHANGED
  [ "$ready" = READY ] || finish_send 2 queue-changed QUEUE_CHANGED
  verify_agy_target || finish_send 3 session-mismatch SESSION_MISMATCH
  [ -z "$agy_pane" ] || [ "$pane" = "$agy_target" ] || finish_send 3 session-mismatch SESSION_MISMATCH
  exit_copy_mode "$pane"
  CLI="$send_now_cli"
  prepare_dispatch_submit
  fleet_tmux send-keys -t "$pane" -l "$send_now_key" || finish_send 1 send-now-unconfirmed UNCONFIRMED
  # The shortcut being accepted is not the same as the line leaving the queue.
  sleep 0.6
  ready="$(fleet_tmux capture-pane -e -p -J -t "$pane" | python3 -B "$send_now_reader" can-send-now "$MSG" || true)"
  if [ "$ready" = READY ]; then
    sleep 0.6
    ready="$(fleet_tmux capture-pane -e -p -J -t "$pane" | python3 -B "$send_now_reader" can-send-now "$MSG" || true)"
  fi
  if [ "$ready" = READY ]; then
    finish_send 1 send-now-unconfirmed UNCONFIRMED
  fi
  finish_send 0 delivered "DELIVERED cli=$send_now_cli"
fi

steward_binding=""
verify_steward_pane() {
  [ -n "$steward_binding" ] || return 0
  local now
  now="$(fleet_tmux list-panes -s -t "=$KEY:" -F '#{session_created}:#{pane_id}:#{pane_pid}|#{pane_tty}|#{pane_dead}|#{synchronize-panes}')" &&
    [ "$now" = "$steward_binding" ]
}

pane_target="${agy_target:-=$KEY:}"
if [ "${FLEET_STEWARD_SEND:-}" = 1 ]; then
  binding="$(fleet_tmux list-panes -s -t "=$KEY:" -F '#{session_created}:#{pane_id}:#{pane_pid}|#{pane_tty}|#{pane_dead}|#{synchronize-panes}')" || finish_send 3 session-mismatch SESSION_MISMATCH
  [[ "$binding" != *$'\n'* ]] || finish_send 3 session-mismatch SESSION_MISMATCH
  IFS='|' read -r steward_ident tty dead sync <<< "$binding"
  [[ "$steward_ident" =~ ^[0-9]+:(%[0-9]+):[0-9]+$ ]] || finish_send 3 session-mismatch SESSION_MISMATCH
  pane_target="${BASH_REMATCH[1]}"
  [ "$dead" = 0 ] && [ "$sync" = 0 ] || finish_send 3 session-mismatch SESSION_MISMATCH
  [ -z "${FLEET_HANDOFF_TTY:-}" ] || [ "${tty##*/}" = "${FLEET_HANDOFF_TTY##*/}" ] || finish_send 3 session-mismatch SESSION_MISMATCH
  steward_binding="$binding"
elif [ "$CODEX_TARGET" = 1 ]; then
  pane_target="$(fleet_tmux display-message -p -t "=$KEY:" '#{pane_id}')" || finish_send 3 session-not-found SESSION_GONE
  [ -n "$pane_target" ] || finish_send 3 session-not-found SESSION_GONE
fi

welcome_guard=""
if [ -n "$welcome_token" ]; then
  welcome_guard="#{&&:#{==:#{FLEET_IMPORT_TOKEN},$welcome_token},#{&&:#{==:#{pane_current_command},$active_command},#{&&:#{==:#{pane_dead},0},#{&&:#{==:#{synchronize-panes},0},#{&&:#{==:#{session_windows},1},#{==:#{window_panes},1}}}}}}"
  [ "$(fleet_tmux display-message -p -t "$pane_target" "$welcome_guard")" = 1 ] ||
    finish_send 3 session-mismatch SESSION_MISMATCH
fi

check_claude_welcome() {
  [ "${FLEET_CLAUDE_WELCOME_CWD+x}" = x ] || return 0
  fleet_tmux capture-pane -e -p -t "$pane_target" |
    python3 -B "$COMPOSER_DIR/member_ready.py" --claude-welcome "$FLEET_CLAUDE_WELCOME_CWD" ||
    finish_send 2 trust-required TRUST_REQUIRED
}

check_welcome_composer() {
  fleet_tmux capture-pane -e -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/member_ready.py" ||
    finish_send 2 target-interactive "TARGET_INTERACTIVE cli=codex"
}

codex_queue_count() {
  fleet_tmux capture-pane -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/codex_composer.py" queue-count "$MSG"
}

read_tail() {
  fleet_tmux capture-pane -p -J -S -60 -t "$pane_target" 2>/dev/null
}

read_opencode_cursor_frame() {
  local pos screen
  pos="$(fleet_tmux display-message -p -t "$pane_target" '#{cursor_x} #{cursor_y}')" || return 1
  screen="$(fleet_tmux capture-pane -p -t "$pane_target")" || return 1
  [ "$pos" = "$(fleet_tmux display-message -p -t "$pane_target" '#{cursor_x} #{cursor_y}')" ] || return 1
  printf '%s\n%s' "$pos" "$screen"
}

read_codex_composer() {
  fleet_tmux capture-pane -e -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/codex_composer.py" tmux
}

handoff_inline_status() {
  # A short signed-in pane retains the styled fields even when the title is clipped.
  local ident="$1" sid
  sid="$(fleet_tmux capture-pane -e -p -J -S -60 -t "$pane_target" |
    python3 -B "$SCRIPT_DIR/steward/codex_status.py" clipped-inline)" || return 0
  [ -n "$sid" ] || return 0
  verify_steward_pane && handoff_foreground || finish_send 1 foreground-changed UNCONFIRMED
  if [ "$sid" != "$FLEET_HANDOFF_OLD" ] && [[ "$HANDOFF_BEFORE" == *"$sid"* ]]; then
    finish_send 1 unchanged-status UNCONFIRMED
  fi
  draft_store clear "$ident"
  finish_send 0 delivered "STATUS_SESSION $sid"
}

handoff_status_panel() {
  local ident="$1" reader="$SCRIPT_DIR/steward/codex_status.py" tab sid key current
  local -a client
  tab="$(python3 -B "$reader" tab <<< "$2")"
  [ -n "$tab" ] || return 0
  [ -z "$(python3 -B "$reader" tab <<< "${HANDOFF_BEFORE:-}")" ] || finish_send 1 unconfirmed UNCONFIRMED
  verify_steward_pane && handoff_foreground || finish_send 1 foreground-changed UNCONFIRMED
  current="$(fleet_tmux capture-pane -p -t "$pane_target" | python3 -B "$reader" tab)"
  [ "$current" = "$tab" ] || finish_send 1 unconfirmed UNCONFIRMED
  case "$tab" in
    overview|configuration)
      key=Left
      [ "$tab" != configuration ] || key=Right
      fleet_tmux send-keys -t "$pane_target" "$key"
      client=("$(resolve_tmux_bin)")
      if [ -n "${FLEET_TMUX_SOCKET:-}" ]; then client+=(-S "$FLEET_TMUX_SOCKET"); else client+=(-L fleet); fi
      sid="$(python3 -B "$reader" wait-session "$pane_target" "${client[@]}")" || finish_send 1 unconfirmed UNCONFIRMED ;;
    "session "*) sid="${tab#session }" ;;
  esac
  [ -n "$sid" ] || finish_send 1 unconfirmed UNCONFIRMED
  verify_steward_pane && handoff_foreground || finish_send 1 foreground-changed UNCONFIRMED
  current="$(fleet_tmux capture-pane -p -t "$pane_target" | python3 -B "$reader" tab)"
  [ "$current" = "session $sid" ] || finish_send 1 unconfirmed UNCONFIRMED
  fleet_tmux send-keys -t "$pane_target" Escape
  codex_watch wait-composer-empty && refresh_composer && [ "$TARGET_STATE" = IDLE ] &&
    verify_steward_pane && handoff_foreground || finish_send 1 unconfirmed UNCONFIRMED
  draft_store clear "$ident"
  if [ "$sid" != "$FLEET_HANDOFF_OLD" ] && [[ "$HANDOFF_BEFORE" == *"$sid"* ]]; then
    finish_send 1 unchanged-status UNCONFIRMED
  fi
  finish_send 0 delivered "STATUS_SESSION $sid"
}

# 有界的等待只走一条常驻的 tmux 控制连接读屏，不每半秒新起进程。那条连接不收 pane 输出、
# 不影响窗口尺寸、不送键；只看。
codex_watch() {
  local want="$1" rc=0
  dispatch_phase=queue-wait
  TMUX_READER=("$(resolve_tmux_bin)")
  if [ -n "${FLEET_TMUX_SOCKET:-}" ]; then TMUX_READER+=(-S "$FLEET_TMUX_SOCKET"); else TMUX_READER+=(-L fleet); fi
  CODEX_WATCH_OUT="$(printf '%s' "$MSG" | FLEET_MEMBER_KEY="$KEY" python3 -B "$COMPOSER_DIR/codex_composer.py" "$want" \
    "${FLEET_CODEX_WAIT:-10}" 0.5 "$pane_target" "${TMUX_READER[@]}" 2>/dev/null)" || rc=$?
  return "$rc"
}

# 取不到书签又走不了 Enter：只撤自己原封不动的那份草稿，回调用方认的 rc2。人的字不碰。
codex_take_draft_back() {
  local reason="$1"
  if [ "$SKIP_PASTE" = 0 ] && withdraw_tmux_draft "$KEY" "$DRAFT_TEXT" submit; then
    draft_store clear "$KEY"
    if [ "$TARGET_STATE" = WORKING ]; then
      finish_send 2 "busy:$TARGET_STATE" "COMPOSER_BUSY_ABORT session=$KEY cli=codex state=$TARGET_STATE reason=$reason"
    fi
    finish_send 2 "busy:$TARGET_STATE" "TARGET_STATE_UNKNOWN cli=codex state=$TARGET_STATE reason=$reason"
  fi
  finish_send 2 draft-present "COMPOSER_BUSY_ABORT session=$KEY cli=codex state=DRAFT_PRESENT reason=$reason"
}

# ① 没书签、草稿压在临时的「tab to queue message」下面：刚起的 Codex 头几秒就这样。等这行走掉，
#    框里还是本次这份草稿，才按 Enter 正常提交；到期还在就撤稿回 rc2。草稿自己没了，可能被人
#    回车送出，回 UNCONFIRMED 不重投。
codex_wait_hint() {
  local rc=0
  codex_watch wait-hint || rc=$?
  case "$rc" in
    0) ;;                                                                   # the hint left, the draft is ours: Enter below
    2) codex_take_draft_back "tab-hint-without-bookmark" ;;
    3) finish_send 1 unconfirmed "UNCONFIRMED cli=codex reason=draft-left-without-our-key" ;;
    4) finish_send 2 draft-present "COMPOSER_BUSY_ABORT session=$KEY cli=codex state=DRAFT_PRESENT reason=foreign-draft" ;;
    *) codex_take_draft_back "reader-failed" ;;                            # 5 or a crash: this branch never typed a key
  esac
  submit_key=Enter
  refresh_composer || finish_send 3 session-not-found "SESSION_GONE"
}

# 回车是在 Codex 自己的启动页脚下按的：它把草稿留在框里，起好了才提交一次。只用常驻连接看着，
# 不再送任何键；到期还在就按「可能已送出」回 UNCONFIRMED。
codex_startup_pending() {
  refresh_composer || return 1
  current_paste_matches "$KEY" "${BEFORE_DRAFT:-}" || return 1
  fleet_tmux capture-pane -e -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/codex_composer.py" startup
}

codex_startup_taken() {
  local last_frame="$TAIL"
  if codex_startup_pending; then
    codex_watch wait-composer-empty
    return $?
  fi
  # 启动提示可能在两次读屏之间消失。只认本次提交书签后的原生输入，不再发键。
  [ -n "${FLEET_SEND_PREPARED:-}" ] &&
    python3 -B "$COMPOSER_DIR/codex_composer.py" startup <<< "$last_frame" &&
    [ "$(python3 -B "$COMPOSER_DIR/../fleet_recall.py" submitted-input 2>/dev/null)" = delivered ]
}

# A redraw can briefly show a stale or clipped draft after our bracketed paste.
# Read the same pane again without typing. A changed draft belongs to its editor.
verify_codex_draft() {
  local delay
  for delay in 0 1.5; do
    [ "$delay" = 0 ] || sleep "$delay"
    if [ -n "${FLEET_CODEX_WELCOME_TOKEN:-}" ]; then
      # Read the entire welcome and the active prompt from the same frame.
      if fleet_tmux capture-pane -e -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/member_ready.py" "$MSG"; then
        return 0
      fi
    elif refresh_composer && current_paste_matches "$KEY" "${BEFORE_DRAFT:-}"; then
      return 0
    fi
  done
  if [ -n "${FLEET_CODEX_WELCOME_TOKEN:-}" ]; then
    finish_send 2 kw-mismatch "KW_MISMATCH_ABORT session=$KEY cli=codex"
  fi
  if [ -n "$DRAFT_TEXT" ]; then
    finish_send 2 draft-present "COMPOSER_BUSY_ABORT session=$KEY cli=codex state=DRAFT_PRESENT"
  fi
  finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
}

read_claude_screen() {
  fleet_tmux capture-pane -e -p -J -t "$pane_target"
}

read_claude_composer() {
  read_claude_screen | python3 -B "$COMPOSER_DIR/claude_composer.py" tmux
}

read_agy_composer() {
  fleet_tmux capture-pane -e -p -J -t "$pane_target" | python3 -B "$COMPOSER_DIR/agy_composer.py" tmux
}

composer_input_area() {
  local cli="$1" tail_text="$2"
  python3 - "$cli" "$tail_text" <<'PY'
import re, sys

cli = sys.argv[1]
lines = sys.argv[2].splitlines()[-30:]
if cli == "opencode":
    picked = [ln for ln in lines if "┃" in ln or "OpenCode" in ln]
    sys.stdout.write("\n".join(picked))
    sys.exit(0)
if cli == "cursor":
    idx = next((i for i in range(len(lines) - 1, -1, -1) if "下一句（同一会话" in lines[i]), -1)
    sys.stdout.write("\n".join(lines[idx:] if idx >= 0 else lines[-5:]))
    sys.exit(0)

idx = -1
for i, ln in enumerate(lines):
    if re.search(r"[❯›»]", ln):
        idx = i
if idx >= 0:
    sys.stdout.write("\n".join(lines[idx:]))
else:
    sys.stdout.write("\n".join(lines[-5:]))
PY
}

# 3) 等对方输入行进入可以写入的状态（上限 FLEET_SEND_WAIT 秒，默认 30）。
#    空着、或对方在干活且允许排队：可以写。
#    框里是自己上次留下的：原文再发就直接回车，换成新的就先删掉自己的。
#    框里是别人的字：一直等到空出来；到点仍在就放弃，一个键都不送。
WAIT_MAX="${FLEET_SEND_WAIT:-30}"
case "$WAIT_MAX" in
  ''|*[!0-9]*) WAIT_MAX=30 ;;
esac

withdraw_tmux_draft() {
  local key="$1" text="$2" now n i
  local -a batch
  refresh_composer || return 1
  now="$DRAFT_TEXT"
  texts_equal "$now" "$text" || return 1
  [ "$(draft_store action "$KEY" "$now" "$MSG")" = "${3:-replace}" ] || return 1
  exit_copy_mode "$pane_target"
  # Backspace does not clear a Codex line that a rejected slash command left behind.
  # A normal leftover is still deleted one character at a time; an interrupt would stop the program in the pane.
  if { [ "${CODEX_TARGET:-0}" = 1 ] || [ "$CLI" = codex ]; } && [[ "$text" == /* ]]; then
    fleet_tmux send-keys -t "$pane_target" C-c
    sleep 0.4
    refresh_composer || return 1
    [ -z "$DRAFT_TEXT" ] && [ "$TARGET_STATE" != BUSY ]
    return
  fi
  if draft_store marker "$KEY" "$CLI" "$text"; then
    n=1
  else
    n="$(python3 -c 'import sys; print(len(sys.argv[1]))' "$text")"
  fi
  batch=()
  i=0
  while [ "$i" -lt "$n" ]; do
    batch+=(BSpace)
    i=$((i + 1))
    if [ "${#batch[@]}" -ge 80 ]; then
      fleet_tmux send-keys -t "$pane_target" "${batch[@]}"
      batch=()
    fi
  done
  if [ "${#batch[@]}" -gt 0 ]; then
    fleet_tmux send-keys -t "$pane_target" "${batch[@]}"
  fi
  sleep 0.2
  refresh_composer || return 1
  now="$DRAFT_TEXT"
  [ -z "$now" ] && [ "$TARGET_STATE" != BUSY ]
}

dispatch_phase=read
FLEET_DRAFT_TTY="$(fleet_tmux display-message -p -t "$pane_target" '#{pane_tty}' 2>/dev/null || true)"
export FLEET_DRAFT_TTY

STARTED_WORKING=0
elapsed=0
TARGET_STATE="UNKNOWN"
SKIP_PASTE=0
PASTE_SEEN=0
ACTION=""
while :; do
  check_claude_welcome
  if ! refresh_composer; then
    finish_send 3 session-not-found "SESSION_GONE"
  fi
  require_deferred_idle
  handoff_before_paste
  [ -z "$welcome_guard" ] || check_welcome_composer
  if [ "$CLI" = cursor ] && [ "$TARGET_STATE" = DRAFT_PRESENT ] && cursor_agent_running; then
    TARGET_STATE=BUSY
    DRAFT_TEXT=""
  fi
  case "$TARGET_STATE" in
    DIALOG|MENU) finish_send 2 "target-${TARGET_STATE}" "TARGET_INTERACTIVE cli=$CLI state=$TARGET_STATE" ;;
    TARGET_RATE_LIMITED) finish_send 2 target-rate-limited "TARGET_RATE_LIMITED cli=$CLI" ;;
    IDLE|WORKING|DRAFT_PRESENT) ;;
    *) finish_unknown_target ;;
  esac
  [ "$TARGET_STATE" != WORKING ] || STARTED_WORKING=1
  human=0
  if [ "$TARGET_STATE" = "IDLE" ]; then
    if [ -z "$DRAFT_TEXT" ]; then
      draft_store clear "$KEY"
    fi
    break
  fi
  if [ -n "$DRAFT_TEXT" ]; then
    ACTION="$(draft_store action "$KEY" "$DRAFT_TEXT" "$MSG")"
    own=0
    if [ "$TARGET_STATE" = "DRAFT_PRESENT" ] || { [ "$TARGET_STATE" = "WORKING" ] && [ "$QUEUE_OK" = "1" ]; }; then
      own=1
    fi
    case "$ACTION" in
      human) human=1 ;;
      submit)
        if [ "$own" = "1" ]; then
          if [ "$(slash_fate)" = rejected ]; then
            exit_copy_mode "$pane_target"
            fleet_tmux send-keys -t "$pane_target" C-c
            sleep 0.4
            draft_store clear "$KEY"
            finish_send 2 slash-rejected "SLASH_REJECTED cli=$CLI"
          fi
          SKIP_PASTE=1
          PASTE_SEEN=1
          break
        fi
        ;;
      partial) ;;
      replace)
        if [ "$own" = "1" ]; then
          if ! withdraw_tmux_draft "$KEY" "$DRAFT_TEXT"; then
            finish_send 2 draft-present "COMPOSER_BUSY_ABORT session=$KEY cli=$CLI state=DRAFT_PRESENT"
          fi
          draft_store clear "$KEY"
          continue
        fi
        ;;
    esac
  fi
  if [ "$TARGET_STATE" = "WORKING" ] && [ "$QUEUE_OK" = "1" ] && [ -z "$DRAFT_TEXT" ]; then
    break
  fi
  if [ "$elapsed" -ge "$WAIT_MAX" ]; then
    if [ "$ACTION" = partial ]; then
      finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
    elif [ "$human" = 1 ] && draft_store marker "$KEY" "$CLI" "$DRAFT_TEXT"; then
      finish_send 2 folded-draft-present FOLDED_DRAFT_PRESENT
    elif [ "$human" = 1 ]; then
      finish_send 2 draft-present "COMPOSER_BUSY_ABORT session=$KEY cli=$CLI state=$TARGET_STATE reason=unsubmitted-text"
    else
      finish_send 2 "busy:$TARGET_STATE" "COMPOSER_BUSY_ABORT session=$KEY cli=$CLI state=$TARGET_STATE"
    fi
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done

mark_ready=1
capture_receipt_context || mark_ready=0
if [ "$CODEX_TARGET" = 1 ] && [ "$TARGET_STATE" = WORKING ] && [ "$mark_ready" = 0 ]; then
  # ② ③：在忙的、不在清单里的 Codex，这时一个键都还没送。书签可能只是 rollout 半行，
  # 同一个进程再问几秒；还没有就回可重试的忙，不报「可能已送到」。
  dispatch_phase=queue-wait
  capture_receipt_context --wait "${FLEET_CODEX_MARK_WAIT:-3}" && mark_ready=1 ||
    finish_send 2 "busy:$TARGET_STATE" "COMPOSER_BUSY_ABORT session=$KEY cli=$CLI state=$TARGET_STATE reason=no-receipt-context"
fi
codex_before=-1
if [ "$CODEX_TARGET" = 1 ] && [ "$QUEUE_OK" = 1 ]; then codex_before="$(codex_queue_count)"; fi

# 4) 带括号粘贴写入（正文走标准输入，不进命令行参数，不按回车）。
#    框里已经是这句话时不再粘一遍，免得叠成两份。
if [ "$SKIP_PASTE" != "1" ]; then
  dispatch_phase=paste
  BEFORE_DRAFT="$DRAFT_TEXT"
  BEFORE_STAMP="$(draft_store stamp "$KEY")"
  verify_agy_target || finish_send 3 session-mismatch SESSION_MISMATCH
  exit_copy_mode "$pane_target"
  check_claude_welcome
  if [ "$CLI" = cursor ]; then
    # cursor-crew reads with input(). A bracketed paste never submits on Enter.
    fleet_tmux send-keys -t "$pane_target" -l -- "$MSG"
  else
    dispatch_buffer="fleetsend-$$"
    printf '%s' "$MSG" | fleet_tmux load-buffer -b "$dispatch_buffer" -
    # agy handles LF and CRLF itself. tmux's default LF -> CR would double CRLF.
    paste_flags=(-p -d)
    if [ "$AGY_FRAMED" = 1 ]; then paste_flags+=(-r); fi
    fleet_tmux paste-buffer "${paste_flags[@]}" -b "$dispatch_buffer" -t "$pane_target"
    dispatch_buffer=""
  fi
  draft_store save "$KEY" "$MSG"
fi

# 5) 读回确认后再回车。框里得是自己刚贴的这句（折行也算），免得把别人刚打的字发出去。
if [ "$CODEX_TARGET" = 1 ] && [ -n "${FLEET_CODEX_WELCOME_TOKEN:-}" ]; then
  verify_codex_draft
  PASTE_SEEN=1
elif [ "$SKIP_PASTE" = "1" ]; then
  refresh_composer || finish_send 3 session-not-found "SESSION_GONE"
  case "$(draft_store action "$KEY" "$DRAFT_TEXT" "$MSG")" in
    submit) ;;
    partial) finish_send 2 paste-not-verified PASTE_NOT_VERIFIED ;;
    *) finish_send 2 draft-present "COMPOSER_BUSY_ABORT session=$KEY cli=$CLI state=DRAFT_PRESENT" ;;
  esac
elif opencode_handoff; then
  : # The final handoff check reads the fold or visible tail.
elif structured_composer; then
  if verify_paste "$KEY" "$BEFORE_DRAFT"; then
    PASTE_SEEN=1
  elif [ "$CODEX_TARGET" = 1 ]; then
    verify_codex_draft
    PASTE_SEEN=1
  else
    paste_rc=0
    accept_paste "$KEY" "$BEFORE_DRAFT" || paste_rc=$?
    if [ "$paste_rc" = 2 ]; then
      draft_store clear "$KEY"
      finish_send 0 delivered "DELIVERED cli=$CLI"
    fi
    [ "$paste_rc" = 0 ] || finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
  fi
else
  KW_FLAT="$(printf '%s' "$KW" | normalize_text)"
  matched_kw=0
  for _ in 1 2 3 4 5; do
    sleep 0.1
    TAIL="$(fleet_tmux capture-pane -p -J -S -60 -t "$pane_target" 2>/dev/null || true)"
    CLI="$(detect_cli)"
    if [ "$CLI" = opencode ] && refresh_composer; then
      AREA_FLAT="$(printf '%s' "$DRAFT_TEXT" | normalize_text)"
    else
      AREA_FLAT="$(composer_input_area "$CLI" "$TAIL" | normalize_text)"
    fi
    if [ -n "$KW_FLAT" ] && [[ "$AREA_FLAT" == *"$KW_FLAT"* ]]; then
      matched_kw=1
      break
    fi
  done
  if [ "$matched_kw" -ne 1 ]; then
    draft_store clear "$KEY"
    finish_send 2 kw-mismatch "KW_MISMATCH_ABORT session=$KEY cli=$CLI keyword=$KW"
  fi
fi

dispatch_phase=enter
handoff_before_enter "$KEY"
if [ "${FLEET_SEND_HOLD_DRAFT:-}" = 1 ]; then finish_send 2 held-draft COMPOSER_BUSY_ABORT; fi

# 6) 补回车，1.5 秒后确认输入行清空、进入 WORKING 或正文已上屏。
#    正文还整段留在框里就不算送达，记录留着，下次还能接着送。
submit_key=Enter
if [ "$CODEX_TARGET" = 1 ] && [ "$QUEUE_OK" = 1 ]; then
  submit_key="$(fleet_tmux capture-pane -e -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/codex_composer.py" submit-key)"
  if [ "$submit_key" = Tab ]; then
    # ② 已绑在忙：书签一时取不到，同一个进程再问几秒，拿到才 Tab（排队仍要可核对的书签）。
    if ! capture_receipt_context --wait "${FLEET_CODEX_MARK_WAIT:-3}"; then
      codex_wait_hint
    fi
    before_key="$(codex_queue_count)"
    [ "$before_key" = "$codex_before" ] || codex_before=-1
  fi
  verify_codex_draft
  final_key="$(fleet_tmux capture-pane -e -p -t "$pane_target" | python3 -B "$COMPOSER_DIR/codex_composer.py" submit-key)"
  [ "$final_key" = "$submit_key" ] || finish_send 2 queue-changed QUEUE_CHANGED
  case "$submit_key" in
    Enter|Tab) ;;
    *) finish_send 2 queue-changed QUEUE_CHANGED ;;
  esac
fi
cursor_row=""
cursor_col=""
if [ "$CLI" = cursor ] || [ "${FLEET_TARGET_VENDOR:-}" = Cursor ]; then
  # input() keeps the submitted line on screen. The cursor dropping to the
  # next row, or back to column zero when the pane scrolls, shows the newline
  # was accepted.
  cursor_pos="$(fleet_tmux display-message -p -t "$pane_target" '#{cursor_y} #{cursor_x}' 2>/dev/null || true)"
  cursor_row="${cursor_pos%% *}"
  cursor_col="${cursor_pos##* }"
fi
verify_agy_target || finish_send 1 foreground-changed UNCONFIRMED
verify_steward_pane || finish_send 1 foreground-changed UNCONFIRMED
exit_copy_mode "$pane_target"
if [ "$CODEX_TARGET" = 1 ] && [ -n "${FLEET_CODEX_WELCOME_TOKEN:-}" ]; then
  verify_codex_draft
fi
confirm_opencode_paste_stamp "$KEY"
prepare_dispatch_submit
if [ -n "$welcome_guard" ]; then
  welcome_result="$(fleet_tmux if-shell -F -t "$pane_target" "$welcome_guard" \
    "send-keys -t '$pane_target' Enter" 'display-message -p changed')" && [ -z "$welcome_result" ] ||
    finish_send 2 session-mismatch SESSION_MISMATCH
else
  fleet_tmux send-keys -t "$pane_target" "$submit_key"
fi
dispatch_phase=confirm
handoff_after_enter "$KEY"
if structured_composer || opencode_handoff; then
  if wait_for_empty_composer; then
    draft_store clear "$KEY"
    if [ "$SUBMISSION_STATUS" = queued ]; then
      finish_send 0 queued "QUEUED cli=$CLI"
    fi
    finish_send 0 delivered "DELIVERED cli=$CLI"
  fi
  if claude_steward_clear && [ "$SKIP_PASTE" = 0 ] && [ -z "${BEFORE_DRAFT:-}" ] &&
     [ "$SUBMISSION_STATUS" != rejected ]; then
    confirm_rc=0
    claude_confirm_clear_ready || confirm_rc=$?
    if [ "$confirm_rc" = 0 ]; then
      fleet_tmux send-keys -t "$pane_target" Enter
      if wait_for_empty_composer; then
        draft_store clear "$KEY"
        finish_send 0 delivered "DELIVERED cli=$CLI"
      fi
      if [ "$SUBMISSION_STATUS" = rejected ]; then
        fleet_tmux send-keys -t "$pane_target" C-c
        sleep 0.4
        draft_store clear "$KEY"
        finish_send 2 slash-rejected "SLASH_REJECTED cli=$CLI"
      fi
    elif [ "$confirm_rc" = 2 ]; then
      finish_send 1 foreground-changed "UNCONFIRMED cli=$CLI"
    elif [ "$confirm_rc" = 3 ]; then
      finish_send 1 session-unconfirmed "UNCONFIRMED cli=$CLI"
    fi
    finish_send 1 unconfirmed "UNCONFIRMED cli=$CLI"
  fi
  if [ "$SUBMISSION_STATUS" = menu ]; then
    draft_store clear "$KEY"
    finish_send 0 delivered "DELIVERED cli=$CLI"
  fi
  if [ "$SUBMISSION_STATUS" = rejected ]; then
    exit_copy_mode "$pane_target"
    fleet_tmux send-keys -t "$pane_target" C-c
    sleep 0.4
    draft_store clear "$KEY"
    finish_send 2 slash-rejected "SLASH_REJECTED cli=$CLI"
  fi
  if [ "$CODEX_TARGET" = 1 ] && [ "$submit_key" = Enter ] && codex_startup_taken; then
    draft_store clear "$KEY"
    finish_send 0 delivered "DELIVERED cli=$CLI"
  fi
  finish_send 1 unconfirmed "UNCONFIRMED cli=$CLI"
fi
sleep 1.5

refresh_composer || finish_send 1 unconfirmed UNCONFIRMED
handoff_provider_result
AFTER_STATE="$TARGET_STATE"
AFTER_DRAFT="$DRAFT_TEXT"
MSG_FLAT="$(printf '%s' "$MSG" | normalize_text)"
TAIL_FLAT="$(printf '%s\n' "$TAIL" | normalize_text)"

if texts_equal "$AFTER_DRAFT" "$MSG"; then
  if [ -n "$cursor_row" ]; then
    now_pos="$(fleet_tmux display-message -p -t "$pane_target" '#{cursor_y} #{cursor_x}' 2>/dev/null || true)"
    now_row="${now_pos%% *}"
    now_col="${now_pos##* }"
    moved=0
    if [ -n "$now_row" ] && [ "$now_row" -gt "$cursor_row" ] 2>/dev/null; then
      moved=1
    elif [ -n "$now_col" ] && [ -n "$cursor_col" ] && [ "$now_col" -lt "$cursor_col" ] 2>/dev/null; then
      moved=1
    fi
    if [ "$moved" = 1 ]; then
      draft_store clear "$KEY"
      finish_send 0 delivered "DELIVERED cli=$CLI"
    fi
  fi
  finish_send 1 unconfirmed "UNCONFIRMED session=$KEY cli=$CLI state=$AFTER_STATE"
fi

if [ "$AFTER_STATE" = "IDLE" ] || [ "$AFTER_STATE" = "WORKING" ] || { [ "$AFTER_STATE" != "DRAFT_PRESENT" ] && [ -n "$MSG_FLAT" ] && [[ "$TAIL_FLAT" == *"$MSG_FLAT"* ]]; }; then
  draft_store clear "$KEY"
  finish_send 0 delivered "DELIVERED session=$KEY cli=$CLI"
fi

finish_send 1 unconfirmed "UNCONFIRMED session=$KEY cli=$CLI state=$AFTER_STATE"
