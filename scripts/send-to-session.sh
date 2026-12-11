#!/bin/bash
# send-to-session.sh —— 向另一个 iTerm2 会话两步式投递消息，并做折行容忍读回。
#
# 为什么要两步：iTerm2 的 `write text ... newline NO` 只填入输入行，不提交；
# 补回车才算真正发送。发送后必须读回确认，避免输入区仍停留未提交文本时误判成功。
#
# 状态识别用 CLI 数据表：名称 <TAB> 识别特征 <TAB> 空占位正则。
# 读回前压平 ANSI/框线/空白，因此关键词跨终端折行也能确认。
# 幂等只按“整条消息 + 近期尾巴”判断；历史里有同关键词不会封死新消息复投。
#
# 前置条件：
#   1) macOS + iTerm2 正在运行，且目标会话仍存在；
#   2) iTerm2 已开启 Python/AppleScript API；
#   3) 调用方进程有「自动化」权限；
#   4) 会话 ID 必须现查，不要手抄旧 ID。
#
# 用法：
#   send-to-session.sh <session_id> <message> <keyword>
#   send-to-session.sh --dry-run <session_id> <message> <keyword>
#   send-to-session.sh --self-test
#
# 测试投递保护：消息含“投递自测：”或“TEST:”时视为测试投递。
# 默认只能投 tab 标题带 [TEST] 的窗口；对生产窗口放行必须显式 --allow-live。
#
# 退出码：0=已送达/已排队/已确认重复/自测通过；3=参数或目标不合法；2=目标忙/草稿/限流；
#         1=读回未确认；4=测试消息命中生产窗口且未 --allow-live，或测试实例拒投 iTerm（TEST_ISOLATION_BLOCKED）。

SEND_NOW=0
DRY=0
ALLOW_LIVE=0
VERBATIM=0
QUEUE_OK=0
CODEX_TARGET=0
while [ "$#" -gt 0 ]; do
  case "${1:-}" in
    --send-now) SEND_NOW=1; QUEUE_OK=1; shift;;
    --dry-run) DRY=1; shift;;
    --verbatim) VERBATIM=1; shift;;
    --codex) CODEX_TARGET=1; QUEUE_OK=1; shift;;
    --queue-ok) QUEUE_OK=1; shift;;
    --allow-live) ALLOW_LIVE=1; shift;;
    --self-test) SELF_TEST_REQUESTED=1; shift;;
    *) break;;
  esac
done

SID="${1:-}"
MSG="${2:-}"
KW="${3:-}"

source "$(cd "$(dirname "$0")" && pwd)/lib/composer.sh"
source "$(cd "$(dirname "$0")" && pwd)/lib/own-draft.sh"
source "$(cd "$(dirname "$0")" && pwd)/lib/isolation_guard.sh"
# The one osascript this script runs; the test-instance gate judges this same path.
OSASCRIPT="$(command -v osascript || true)"

# Bind once to the target. Only the original sender owns the FIFO, and
# closing fd 7 signals EOF even if the sender is interrupted.
CHANNEL=0
channel_request() {
  local response
  printf '%s\n' "$1" >&7 || return 1
  if [ "$#" -eq 2 ]; then printf '%s' "$2" >&7 || return 1; fi
  IFS= read -r -d '' -t 10 response <&8 || return 1
  printf '%s' "$response"
}

start_channel() {
  local dir ready
  dir="$(mktemp -d)" || return 1
  mkfifo "$dir/in" || { rmdir "$dir"; return 1; }
  exec 8< <(python3 -B "$COMPOSER_DIR/iterm_channel.py" "${SID##*:}" <"$dir/in" 2>/dev/null)
  exec 7>"$dir/in"
  rm -f "$dir/in"
  rmdir "$dir"
  if IFS= read -r -d '' -t 10 ready <&8 && [ "$ready" = READY ]; then
    CHANNEL=1
    return 0
  fi
  exec 7>&- 8<&-
  return 1
}

read_tail() {
  if [ "$CHANNEL" = 1 ]; then
    if [ "${FLEET_TARGET_VENDOR:-}" = Cursor ]; then channel_request logical-tail; else channel_request tail; fi
    return
  fi
  "$OSASCRIPT" - "$SID" <<'AS'
on run argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is (item 1 of argv) then return (contents of s)
        end repeat
      end repeat
    end repeat
  end tell
end run
AS
}

read_opencode_cursor_frame() {
  [ "$CHANNEL" = 1 ] && channel_request cursor-frame
}

read_codex_composer() {
  if [ "$CHANNEL" = 1 ]; then channel_request codex; return; fi
  python3 -B "$COMPOSER_DIR/codex_composer.py" iterm "${SID##*:}"
}

read_claude_composer() {
  if [ "$CHANNEL" = 1 ]; then channel_request claude; return; fi
  python3 -B "$COMPOSER_DIR/claude_composer.py" iterm "${SID##*:}" 2>/dev/null ||
    python3 -B "$COMPOSER_DIR/claude_composer.py" plain <<< "$TAIL"
}

check_claude_clear_picker() {
  if [ "$CHANNEL" = 1 ]; then
    [ "$(channel_request claude-clear-picker)" = OK ]
    return $?
  fi
  python3 -B "$COMPOSER_DIR/claude_composer.py" clear-picker "$MSG" <<< "$TAIL"
}

verify_steward_pane() {
  [ -z "${FLEET_HANDOFF_TTY:-}" ] && return 0
  local tty
  tty="$(read_tty)" || return 1
  [ "${tty##*/}" = "${FLEET_HANDOFF_TTY##*/}" ]
}

read_agy_composer() {
  if [ "$CHANNEL" = 1 ]; then channel_request agy; return; fi
  python3 -B "$COMPOSER_DIR/agy_composer.py" iterm "${SID##*:}" 2>/dev/null ||
    python3 -B "$COMPOSER_DIR/agy_composer.py" plain <<< "$TAIL"
}

RECENT_LINES=30

recent_tail_text() {
  printf '%s\n' "$1" | tail -n "$RECENT_LINES"
}

message_in_recent_tail() {
  local recent message
  recent="$(printf '%s\n' "$1" | normalize_text)"
  message="$(printf '%s\n' "$2" | normalize_text)"
  [ -n "$message" ] && [[ "$recent" == *"$message"* ]]
}

is_test_message() {
  case "$1" in *'投递自测：'*|*'TEST:'*) return 0;; *) return 1;; esac
}

is_test_window_title() {
  case "$1" in *'[TEST]'*|*'[test]'*) return 0;; *) return 1;; esac
}

read_tty() {
  if [ "$CHANNEL" = 1 ]; then channel_request tty; return; fi
  "$OSASCRIPT" - "$SID" <<'AS'
on run argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is (item 1 of argv) then return (tty of s)
        end repeat
      end repeat
    end repeat
  end tell
end run
AS
}

read_title() {
  "$OSASCRIPT" - "$SID" <<'AS'
on run argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is (item 1 of argv) then return (title of t)
        end repeat
      end repeat
    end repeat
  end tell
end run
AS
}

guard_live_test_delivery() {
  is_test_message "$MSG" || return 0
  [ "$ALLOW_LIVE" = "1" ] && return 0
  local title
  title="$(read_title)"
  if is_test_window_title "$title"; then return 0; fi
  echo "LIVE_TEST_DELIVERY_BLOCKED sid=$SID title=$title"
  echo "use --allow-live only after confirming this is not a real crew window"
  return 4
}

self_test() {
  local history_kw recent_msg expected actual
  history_kw='历史：SF-X 回执'
  recent_msg='投递自测：SF-X 回执 R2'
  local full_tail=$'SF-X 回执\n旧状态行\n'"$recent_msg"$'\n状态行'
  if message_in_recent_tail "$full_tail" "$recent_msg"; then
    echo 'GREEN_RECENT_FULL_MESSAGE_IDEMPOTENT_PASS'
  else
    echo 'GREEN_RECENT_FULL_MESSAGE_IDEMPOTENT_FAIL'
    return 1
  fi
  # Old implementation checked the whole transcript for bare KW. The new matcher
  # must not treat this as already-delivered when the full message is absent.
  local old_full_flat="$(printf '%s\n' "$full_tail" | normalize_text)"
  local old_kw_flat="$(printf '%s\n' 'SF-X 回执' | normalize_text)"
  if [[ "$old_full_flat" == *"$old_kw_flat"* ]]; then
    echo 'RED_HISTORY_KEYWORD_ONLY_OLD_RULE_WOULD_BLOCK_PASS'
  else
    echo 'RED_HISTORY_KEYWORD_ONLY_OLD_RULE_WOULD_BLOCK_FAIL'
    return 1
  fi
  if ! message_in_recent_tail "$full_tail" '投递自测：全新消息 SF-X 回执 R2'; then
    echo 'GREEN_HISTORY_ONLY_ALLOWS_NEW_MESSAGE_PASS'
  else
    echo 'GREEN_HISTORY_ONLY_ALLOWS_NEW_MESSAGE_FAIL'
    return 1
  fi
  if is_test_message "$recent_msg" && ! is_test_message 'SF-X 回执'; then
    echo 'GREEN_TEST_MESSAGE_MARKER_DETECTED_PASS'
  else
    echo 'GREEN_TEST_MESSAGE_MARKER_DETECTED_FAIL'
    return 1
  fi
  if is_test_window_title 'timonus测试 [TEST]' && ! is_test_window_title 'timonus二副'; then
    echo 'GREEN_TEST_WINDOW_TITLE_GATE_PASS'
  else
    echo 'GREEN_TEST_WINDOW_TITLE_GATE_FAIL'
    return 1
  fi

# 覆盖三类终端状态的正反测试。
  local codex_idle=$'Ask Codex anything\n❯ '
  local codex_working=$'✢ Working (esc to interrupt)\n❯ '
  local opencode_idle=$'┃ ctrl+p commands\n┃ '
  local opencode_working=$'┃ Working\n┃ '
  local opencode_rate=$'┃ usage limit reached; retrying in 4m32s\n┃ '
  local claude_draft=$'❯ 上一回合审计R2，请复核证据链'
  declare -f composer_region | /usr/bin/grep -E 'OpenCode|┃|❯' >&2

  expected='WORKING';actual="$(classify_composer codex "$codex_working")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_CODEX_WORKING_POSITIVE_PASS' || { echo "STATE_CODEX_WORKING_POSITIVE_FAIL actual=$actual";return 1; }
  expected='IDLE';actual="$(classify_composer codex "$codex_idle")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_CODEX_WORKING_NEGATIVE_IDLE_PASS' || { echo "STATE_CODEX_WORKING_NEGATIVE_IDLE_FAIL actual=$actual";return 1; }

  expected='WORKING';actual="$(classify_composer opencode "$opencode_working")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_OPENCODE_WORKING_POSITIVE_PASS' || { echo "STATE_OPENCODE_WORKING_POSITIVE_FAIL actual=$actual";return 1; }
  expected='IDLE';actual="$(classify_composer opencode "$opencode_idle")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_OPENCODE_WORKING_NEGATIVE_IDLE_PASS' || { echo "STATE_OPENCODE_WORKING_NEGATIVE_IDLE_FAIL actual=$actual";return 1; }

  expected='DRAFT_PRESENT';actual="$(classify_composer shared-prompt "$claude_draft")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_CLAUDE_DRAFT_POSITIVE_PASS' || { echo "STATE_CLAUDE_DRAFT_POSITIVE_FAIL actual=$actual";return 1; }
  expected='IDLE';actual="$(classify_composer shared-prompt "$codex_idle")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_CLAUDE_DRAFT_NEGATIVE_IDLE_PASS' || { echo "STATE_CLAUDE_DRAFT_NEGATIVE_IDLE_FAIL actual=$actual";return 1; }

  expected='TARGET_RATE_LIMITED';actual="$(classify_composer opencode "$opencode_rate")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_OPENCODE_RATE_POSITIVE_PASS' || { echo "STATE_OPENCODE_RATE_POSITIVE_FAIL actual=$actual";return 1; }
  expected='WORKING';actual="$(classify_composer opencode "$opencode_working")"
  [[ "$actual" != 'TARGET_RATE_LIMITED' ]] && echo 'STATE_OPENCODE_RATE_NEGATIVE_WORKING_PASS' || { echo 'STATE_OPENCODE_RATE_NEGATIVE_WORKING_FAIL';return 1; }

  # 实证反例：OpenCode 状态栏不是 Owner 草稿。
  local opencode_status=$'┃ Build auto · DeepSeek V4.1 Flash DeepSeek · max\n┃ '
  expected='IDLE';actual="$(classify_composer opencode "$opencode_status")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_OPENCODE_STATUS_BAR_NOT_DRAFT_PASS' || { echo "STATE_OPENCODE_STATUS_BAR_NOT_DRAFT_FAIL actual=$actual";return 1; }

  # 实证反例：Claude 的「← 1 agent」不是 Working。
  local claude_agent_status=$'❯ \n← 1 agent'
  expected='IDLE';actual="$(classify_composer shared-prompt "$claude_agent_status")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_CLAUDE_AGENT_STATUS_NOT_WORKING_PASS' || { echo "STATE_CLAUDE_AGENT_STATUS_NOT_WORKING_FAIL actual=$actual";return 1; }

  # 实证反例：Codex 正常 Working 不因历史/周边限流文案误判。
  local codex_working_with_rate_history=$'rate limit exceeded\n旧记录\n✢ Working (esc to interrupt)\n❯ '
  expected='WORKING';actual="$(classify_composer codex "$codex_working_with_rate_history")"
  [[ "$actual" == "$expected" ]] && echo 'STATE_CODEX_WORKING_NOT_RATE_LIMITED_PASS' || { echo "STATE_CODEX_WORKING_NOT_RATE_LIMITED_FAIL actual=$actual";return 1; }

  if accepts_queued_while_working opencode && ! accepts_queued_while_working codex; then
    echo 'STATE_QUEUED_POLICY_OPENCODE_ONLY_PASS'
  else
    echo 'STATE_QUEUED_POLICY_OPENCODE_ONLY_FAIL';return 1
  fi
}


accepts_queued_while_working() {
  # --queue-ok: the caller knows the target takes input mid-turn and queues it (Claude Code does).
  [ "$1" = "opencode" ] || [ "$QUEUE_OK" = "1" ]
}

# Claude Code can show a suggested reply in faint text after its prompt. Plain screen text cannot tell it
# from a real draft; iTerm2's Python API can. Only when that says the line is empty do we treat it as idle.
only_suggestion_in_composer() {
  python3 "$(cd "$(dirname "$0")" && pwd)/lib/iterm_draft.py" "$SID" 2>/dev/null | /usr/bin/grep -qx 'EMPTY'
}

if [ "${SELF_TEST_REQUESTED:-0}" = "1" ]; then
  self_test
  exit $?
fi

source "$COMPOSER_DIR/dispatch.sh"
if [ "$DRY" = 0 ]; then
  source_tag="$KW"
  [ "$VERBATIM" = 0 ] || source_tag=client
  begin_dispatch "$SID" "${FLEET_DISPATCH_SOURCE:-$source_tag}"
  dispatch_backend=iterm
fi

if [ -z "$SID" ] || [ -z "$MSG" ] || [ -z "$KW" ]; then
  finish_send 3 invalid-arguments "USAGE: $0 [--dry-run] <session_id> <message> <keyword>"
fi
attribute_room_header
# 测试实例只投本测试私有目录下的替身（osascript 和 python3 解析到的 iterm2）；拒了不回落、不重试。
if [ "$DRY" = 0 ] && ! fleet_isolation_guard iterm send-to-session.sh "$SID" "$OSASCRIPT"; then
  finish_send 4 test-isolation-blocked "TEST_ISOLATION_BLOCKED exit=send-to-session.sh target=$SID"
fi
if [ "$DRY" = "1" ]; then
  hand_long_cursor_message
  hand_long_opencode_message
  echo "[dry-run] 目标会话 : $SID"
  echo "[dry-run] 关键词   : $KW"
  case "$MSG" in *"$KW"*) echo "[dry-run] 关键词是消息子串 : 是";;
                       *) echo "[dry-run] 关键词是消息子串 : 否 → KW_NOT_IN_MSG_ABORT";; esac
  echo "[dry-run] 读回将压平折行/空白/框线后做字面匹配"
  echo "[dry-run] 幂等：目标尾部已含关键词时不再重投"
  exit 0
fi

guard_live_test_delivery || { dispatch_status=live-test-blocked; exit 4; }

# 清单里的 8 位短号跟看板同一套认法：当前窗口里唯一匹配才用全号发。
if [[ "$SID" =~ ^[0-9A-Fa-f]{8}$ ]]; then
  resolved="$(python3 -B "$COMPOSER_DIR/iterm_resolve.py" "$SID" 2>/dev/null || true)"
  case "$resolved" in
    ok\ *) SID="${resolved#ok }" ;;
    mismatch) finish_send 3 session-mismatch "SESSION_MISMATCH" ;;
    keep|"") ;;
    *) finish_send 3 session-not-found "SESSION_GONE" ;;
  esac
fi

dispatch_phase=connect
dispatch_target="$SID"
lock_terminal_sender "iterm:$SID" || finish_send 2 sender-lock COMPOSER_BUSY_ABORT
check_delivery_prior
hand_long_cursor_message
hand_long_opencode_message

if [ "${FLEET_STEWARD_SEND:-}" = 1 ]; then
  start_channel || finish_send 3 session-mismatch SESSION_MISMATCH
  if [ -n "${FLEET_HANDOFF_TTY:-}" ]; then
    tty="$(channel_request tty)" || finish_send 3 session-mismatch SESSION_MISMATCH
    [ "${tty##*/}" = "${FLEET_HANDOFF_TTY##*/}" ] || finish_send 3 session-mismatch SESSION_MISMATCH
  fi
elif [ "$QUEUE_OK" = 1 ]; then
  start_channel || true  # Older iTerm installations may only offer AppleScript.
fi
if [ "$SEND_NOW" = 1 ]; then
  [ "$CHANNEL" = 1 ] || finish_send 2 queue-changed QUEUE_CHANGED
  size="$(LC_ALL=C; printf '%s' "${#MSG}")"
  send_now_cmd="send-now"; send_now_reader="$COMPOSER_DIR/claude_composer.py"
  if [ "$AGY_FRAMED" = 1 ]; then send_now_cmd="send-now-agy"; send_now_reader="$COMPOSER_DIR/agy_composer.py"; CLI=agy; fi
  prepare_dispatch_submit
  result="$(channel_request "$send_now_cmd $size" "$MSG")" || finish_send 1 send-now-unconfirmed UNCONFIRMED
  [ "$result" = SEND_NOW_REQUESTED ] || finish_send 2 queue-changed QUEUE_CHANGED
  # The channel only means the shortcut was sent. Read the queue once more.
  sleep 0.6
  ready="$(channel_request tail | python3 -B "$send_now_reader" can-send-now "$MSG" || true)"
  if [ "$ready" = READY ]; then
    sleep 0.6
    ready="$(channel_request tail | python3 -B "$send_now_reader" can-send-now "$MSG" || true)"
  fi
  if [ "$ready" = READY ]; then
    finish_send 1 send-now-unconfirmed UNCONFIRMED
  fi
  finish_send 0 delivered "DELIVERED cli=$CLI"
fi
TAIL="$(read_tail)"
if [ -z "$TAIL" ]; then
  finish_send 3 session-not-found "SESSION_GONE"
fi

case "$MSG" in *"$KW"*) ;; *) finish_send 3 kw-not-in-msg "KW_NOT_IN_MSG_ABORT";; esac

if [ "$VERBATIM" = "0" ] && message_in_recent_tail "$TAIL" "$MSG"; then
  finish_send 0 already-delivered "ALREADY_DELIVERED sid=$SID keyword=$KW"
fi

CLI="$(detect_cli)"
CLI_FIXED=1
TARGET_STATE=""
QUEUED_WHILE_WORKING=0
SKIP_PASTE=0
PASTE_SEEN=0

withdraw_iterm_draft() {
  local sid="$1" text="$2" now n
  refresh_composer || return 1
  now="$DRAFT_TEXT"
  texts_equal "$now" "$text" || return 1
  [ "$(draft_store action "$SID" "$now" "$MSG")" = "${3:-replace}" ] || return 1
  if draft_store marker "$SID" "$CLI" "$text"; then
    n=1
  else
    # The record is what we typed; the box may draw fewer characters than it holds (a trailing newline).
    n="$(python3 -c 'import sys; print(max(len(sys.argv[1]), int(sys.argv[2])))' "$text" "$(draft_store typed-length "$SID")")"
  fi
  if [ "$CHANNEL" = 1 ]; then
    channel_request "erase $n" >/dev/null || return 1
  else
  "$OSASCRIPT" - "$sid" "$n" <<'AS' >/dev/null
on run argv
  set targetId to item 1 of argv
  set n to (item 2 of argv) as integer
  set dels to ""
  repeat n times
    set dels to dels & (character id 127)
  end repeat
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is targetId then
            tell s to write text dels newline NO
            return
          end if
        end repeat
      end repeat
    end repeat
  end tell
end run
AS
  fi
  sleep 0.2
  refresh_composer || return 1
  if [ -n "$DRAFT_TEXT" ] && { [ "${CODEX_TARGET:-0}" = 1 ] || [ "$CLI" = codex ]; }; then
    interrupt_composer || return 1
    sleep 0.4
    refresh_composer || return 1
  fi
  now="$DRAFT_TEXT"
  [ -z "$now" ] && [ "$TARGET_STATE" != BUSY ]
}

interrupt_composer() {
  if [ "$CHANNEL" = 1 ]; then
    channel_request interrupt >/dev/null
    return
  fi
  "$OSASCRIPT" - "$SID" <<'AS' >/dev/null
on run argv
  set targetId to item 1 of argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is targetId then
            tell s to write text (character id 3) newline NO
            return
          end if
        end repeat
      end repeat
    end repeat
  end tell
end run
AS
}

refuse_draft() {
  if draft_store marker "$SID" "$CLI" "$DRAFT_TEXT"; then
    finish_send 2 folded-draft-present FOLDED_DRAFT_PRESENT
  elif [ "$VERBATIM" = "1" ]; then
    finish_send 2 draft-present "DRAFT_PRESENT cli=$CLI"
  else
    finish_send 2 draft-present "DRAFT_PRESENT cli=$CLI draft60=$(draft_preview "$CLI" "$TAIL")"
  fi
}

dispatch_phase=read
FLEET_DRAFT_TTY="$(read_tty)"
export FLEET_DRAFT_TTY

for attempt in $(seq 1 5); do
  refresh_composer || finish_send 3 session-not-found "SESSION_GONE"
  require_deferred_idle
  handoff_before_paste
  case "$TARGET_STATE" in
    IDLE)
      if [ -z "$DRAFT_TEXT" ]; then
        draft_store clear "$SID"
      fi
      break
      ;;
    WORKING)
      if [ -n "$DRAFT_TEXT" ]; then
        ACTION="$(draft_store action "$SID" "$DRAFT_TEXT" "$MSG")"
        case "$ACTION" in
          human) refuse_draft ;;
          submit)
            if { [ "$VERBATIM" = "0" ] || [ "$QUEUE_OK" = "1" ]; } && accepts_queued_while_working "$CLI"; then
              SKIP_PASTE=1
              PASTE_SEEN=1
              QUEUED_WHILE_WORKING=1
              break
            fi
            finish_send 2 target-working "TARGET_WORKING cli=$CLI"
            ;;
          partial)
            sleep 0.15
            continue
            ;;
          replace)
            if { [ "$VERBATIM" = "0" ] || [ "$QUEUE_OK" = "1" ]; } && accepts_queued_while_working "$CLI"; then
              if ! withdraw_iterm_draft "$SID" "$DRAFT_TEXT"; then
                finish_send 2 draft-present "COMPOSER_BUSY_ABORT cli=$CLI state=DRAFT_PRESENT"
              fi
              draft_store clear "$SID"
              continue
            fi
            finish_send 2 target-working "TARGET_WORKING cli=$CLI"
            ;;
        esac
      fi
      if { [ "$VERBATIM" = "0" ] || [ "$QUEUE_OK" = "1" ]; } && accepts_queued_while_working "$CLI"; then
        QUEUED_WHILE_WORKING=1
        break
      fi
      finish_send 2 target-working "TARGET_WORKING cli=$CLI"
      ;;
    TARGET_RATE_LIMITED)
      finish_send 2 target-rate-limited "TARGET_RATE_LIMITED cli=$CLI"
      ;;
    DRAFT_PRESENT)
      if [ "$CODEX_TARGET" = 0 ] && [ "$CLAUDE_FRAMED" = 0 ] && [ "$AGY_FRAMED" = 0 ] && only_suggestion_in_composer; then
        draft_store clear "$SID"
        TARGET_STATE=IDLE
        break
      fi
      ACTION="$(draft_store action "$SID" "$DRAFT_TEXT" "$MSG")"
      case "$ACTION" in
        submit)
          if [ "$(slash_fate)" = rejected ]; then
            interrupt_composer || finish_send 2 slash-rejected "SLASH_REJECTED cli=$CLI"
            draft_store clear "$SID"
            finish_send 2 slash-rejected "SLASH_REJECTED cli=$CLI"
          fi
          SKIP_PASTE=1
          PASTE_SEEN=1
          break
          ;;
        partial)
          sleep 0.15
          continue
          ;;
        replace)
          if ! withdraw_iterm_draft "$SID" "$DRAFT_TEXT"; then
            finish_send 2 draft-present "COMPOSER_BUSY_ABORT cli=$CLI state=DRAFT_PRESENT"
          fi
          draft_store clear "$SID"
          continue
          ;;
        *)
          refuse_draft
          ;;
      esac
      ;;
    DIALOG|MENU) finish_send 2 "target-${TARGET_STATE}" "TARGET_INTERACTIVE cli=$CLI state=$TARGET_STATE" ;;
    *) break ;;
  esac
done
if [ "$TARGET_STATE" = DRAFT_PRESENT ] && [ -n "$DRAFT_TEXT" ] &&
   [ "$(draft_store action "$SID" "$DRAFT_TEXT" "$MSG")" = partial ]; then
  finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
fi
if [ "$SKIP_PASTE" != "1" ] && { [ -z "$TARGET_STATE" ] || { [ "$TARGET_STATE" != "IDLE" ] && [ "$QUEUED_WHILE_WORKING" != "1" ]; }; }; then
  finish_unknown_target
fi

STARTED_WORKING=$QUEUED_WHILE_WORKING
codex_before=-1
if ! capture_receipt_context && [ "$CLI" = codex ] && [ "$STARTED_WORKING" = 1 ]; then
  finish_send 1 unconfirmed UNCONFIRMED
fi
codex_queue_count() {
  read_tail | python3 -B "$COMPOSER_DIR/codex_composer.py" queue-count "$MSG"
}
if [ "$CODEX_TARGET" = 1 ] && [ "$STARTED_WORKING" = 1 ]; then codex_before="$(codex_queue_count)"; fi
if [ "$SKIP_PASTE" = "1" ]; then
  refresh_composer || finish_send 3 session-not-found "SESSION_GONE"
  case "$(draft_store action "$SID" "$DRAFT_TEXT" "$MSG")" in
    submit) ;;
    partial) finish_send 2 paste-not-verified PASTE_NOT_VERIFIED ;;
    *) finish_send 2 draft-present "COMPOSER_BUSY_ABORT cli=$CLI state=DRAFT_PRESENT" ;;
  esac
  PASTE_RESULT="STEP1_OK"
else
dispatch_phase=paste
BEFORE_DRAFT="$DRAFT_TEXT"
BEFORE_STAMP="$(draft_store stamp "$SID")"
# 先记下自己这句，再粘贴。粘贴没回音时，下次能把框里自己的字认出来：直接回车，或删掉重贴。
draft_store save "$SID" "$MSG" || finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
PASTE_ARGS=("$SID" "$MSG")
if [ "$VERBATIM" = "1" ] || structured_composer; then
  PASTE_ARGS+=(verbatim)
fi
if [ "$CHANNEL" = 1 ]; then
  # Bash counts bytes in the C locale. Send the body over the pipe verbatim.
  paste_size="$(LC_ALL=C; printf '%s' "${#MSG}")"
  paste_mode=paste
  if [ "$CLI" = cursor ]; then paste_mode=literal; fi
  PASTE_RESULT="$(channel_request "$paste_mode $paste_size" "$MSG")"
else
PASTE_RESULT="$("$OSASCRIPT" - "${PASTE_ARGS[@]}" <<'AS'
on run argv
  set targetId to item 1 of argv
  set msg to item 2 of argv
  if (count of argv) > 2 then
    if (length of msg > 256) or (msg contains (character id 10)) or (msg contains (character id 13)) or (msg contains (character id 9)) then
      set escapeKey to character id 27
      set msg to escapeKey & "[200~" & msg & escapeKey & "[201~"
    end if
  end if
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is targetId then
            tell s to write text msg newline NO
            return "STEP1_OK"
          end if
        end repeat
      end repeat
    end repeat
    return "NOT_FOUND"
  end tell
end run
AS
)"
fi
if [ "$PASTE_RESULT" != "STEP1_OK" ]; then
  # 没发回车，这句肯定没提交：报可重试，不报「未确认」。
  finish_send 2 paste-not-verified "PASTE_NOT_VERIFIED cli=$CLI"
fi
if opencode_handoff; then
  : # The final handoff check reads the fold or visible tail.
elif structured_composer; then
  if verify_paste "$SID" "$BEFORE_DRAFT"; then
    PASTE_SEEN=1
  else
    paste_rc=0
    accept_paste "$SID" "$BEFORE_DRAFT" || paste_rc=$?
    if [ "$paste_rc" = 2 ]; then
      draft_store clear "$SID"
      finish_send 0 delivered "DELIVERED cli=$CLI"
    fi
    [ "$paste_rc" = 0 ] || finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
  fi
elif [ "$SKIP_PASTE" != "1" ] && [ "$VERBATIM" = "1" ]; then
  MSG_FLAT="$(printf '%s' "$MSG" | normalize_text)"
  BEFORE_PASTE="$TAIL"
  readable=0
  for _ in 1 2 3 4 5; do
    sleep 0.1
    TAIL="$(read_tail)"
    # Read from the latest composer prompt through its wrapped continuation.
    if [ "$CLI" = cursor ]; then
      INPUT="$(read_cursor_composer <<< "$TAIL" | tail -n +2)"
    elif [ "$CLI" = "opencode" ]; then
      INPUT="$(printf '%s\n' "$TAIL" | /usr/bin/grep '┃' | tail -15)"
    elif [ "$CLI" = "agy" ]; then
      INPUT="$(python3 -B "$COMPOSER_DIR/agy_composer.py" draft <<< "$TAIL")"
    else
      INPUT="$(printf '%s\n' "$TAIL" | awk '/^[[:space:]│]*[❯›»]/ {seen=1; body=""} seen {body=body $0 "\n"} END {printf "%s", body}')"
    fi
    INPUT_FLAT="$(printf '%s' "$INPUT" | normalize_text)"
    if [ "$TAIL" != "$BEFORE_PASTE" ] && [ -n "$MSG_FLAT" ] &&
       [[ "$INPUT_FLAT" == *"$MSG_FLAT"* && "$INPUT" != *'[200~'* && "$INPUT" != *'[201~'* ]]; then
      readable=1
      break
    fi
  done
  if [ "$readable" = "0" ]; then
    finish_send 2 kw-mismatch "KW_MISMATCH_ABORT"
  fi
fi
fi

dispatch_phase=enter
handoff_before_enter "$SID"
if [ "${FLEET_SEND_HOLD_DRAFT:-}" = 1 ]; then finish_send 2 held-draft COMPOSER_BUSY_ABORT; fi

submit_key=Enter
if [ "$CODEX_TARGET" = 1 ] && [ "$STARTED_WORKING" = 1 ]; then
  if ! capture_receipt_context; then
    if [ "$SKIP_PASTE" = 0 ]; then withdraw_iterm_draft "$SID" "$DRAFT_TEXT" submit || true; fi
    finish_send 1 unconfirmed UNCONFIRMED
  fi
  [ "$(codex_queue_count)" = "$codex_before" ] || codex_before=-1
  refresh_composer && current_paste_matches "$SID" "${BEFORE_DRAFT:-}" || finish_send 2 draft-present DRAFT_PRESENT
  hint="$(read_tail | python3 -B "$COMPOSER_DIR/codex_composer.py" submit-key)"
  [ "$hint" != Tab ] || submit_key=Tab
fi
confirm_opencode_paste_stamp "$SID"
prepare_dispatch_submit
if [ "$CHANNEL" = 1 ]; then
  if [ "$submit_key" = Tab ]; then SUBMIT_RESULT="$(channel_request tab)"; else SUBMIT_RESULT="$(channel_request enter)"; fi
else
SUBMIT_RESULT="$("$OSASCRIPT" - "$SID" "$submit_key" <<'AS'
on run argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is (item 1 of argv) then
            set submitCode to 13
            if (item 2 of argv) is "Tab" then set submitCode to 9
            tell s to write text (character id submitCode) newline NO
            return "STEP2_OK"
          end if
        end repeat
      end repeat
    end repeat
    return "NOT_FOUND"
  end tell
end run
AS
)"
fi
if [ "$SUBMIT_RESULT" != "STEP2_OK" ]; then
  finish_send 1 no-blind-cr "UNCONFIRMED_NO_BLIND_CR"
fi
dispatch_phase=confirm
handoff_after_enter "$SID"
if structured_composer || opencode_handoff; then
  if wait_for_empty_composer; then
    draft_store clear "$SID"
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
      if [ "$CHANNEL" = 1 ]; then
        CONFIRM_RESULT="$(channel_request enter)"
      else
        CONFIRM_RESULT="$("$OSASCRIPT" - "$SID" <<'AS'
on run argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is (item 1 of argv) then
            tell s to write text (character id 13) newline NO
            return "STEP2_OK"
          end if
        end repeat
      end repeat
    end repeat
    return "NOT_FOUND"
  end tell
end run
AS
)"
      fi
      if [ "$CONFIRM_RESULT" = "STEP2_OK" ] && wait_for_empty_composer; then
        draft_store clear "$SID"
        finish_send 0 delivered "DELIVERED cli=$CLI"
      fi
      if [ "$SUBMISSION_STATUS" = rejected ]; then
        interrupt_composer || true
        draft_store clear "$SID"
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
    draft_store clear "$SID"
    finish_send 0 delivered "DELIVERED cli=$CLI"
  fi
  if [ "$SUBMISSION_STATUS" = rejected ]; then
    interrupt_composer || true
    draft_store clear "$SID"
    finish_send 2 slash-rejected "SLASH_REJECTED cli=$CLI"
  fi
  finish_send 1 unconfirmed "UNCONFIRMED cli=$CLI"
fi
if [ "$VERBATIM" = "1" ]; then
  for delay in 0 0.15 0.35 0.6 0.9; do
    [ "$delay" = 0 ] || sleep "$delay"
    refresh_composer || finish_send 1 no-blind-cr UNCONFIRMED_NO_BLIND_CR
    handoff_provider_result
    if [ -z "$DRAFT_TEXT" ] && { [ "$TARGET_STATE" = IDLE ] || [ "$TARGET_STATE" = WORKING ]; }; then break; fi
  done
  FINAL_STATE="$TARGET_STATE"
  FINAL_DRAFT="$DRAFT_TEXT"
  if texts_equal "$FINAL_DRAFT" "$MSG"; then
    finish_send 1 no-blind-cr "UNCONFIRMED_NO_BLIND_CR cli=$CLI"
  fi
  if [ "$FINAL_STATE" = "IDLE" ] || [ "$FINAL_STATE" = "WORKING" ]; then
    draft_store clear "$SID"
    finish_send 0 delivered "DELIVERED attempt=1 cli=$CLI"
  fi
  finish_send 1 no-blind-cr "UNCONFIRMED_NO_BLIND_CR cli=$CLI"
fi
printf '%s\n' "$PASTE_RESULT" "$SUBMIT_RESULT"

confirm_in_tail() {
  local delay
  for delay in "$@"; do
    [ "$delay" = 0 ] || sleep "$delay"
    TAIL="$(read_tail)"
    if message_in_recent_tail "$TAIL" "$MSG" && ! texts_equal "$(composer_draft_text "$CLI" "$TAIL")" "$MSG"; then
      return 0
    fi
  done
  return 1
}

if [ "$QUEUED_WHILE_WORKING" = 1 ]; then
  if confirm_in_tail 0 0.2 0.8 1 2 2 2 2; then
    draft_store clear "$SID"
    finish_send 0 queued "QUEUED attempt=1 cli=$CLI"
  fi
  finish_send 1 queued-unconfirmed "QUEUED_UNCONFIRMED cli=$CLI keyword=$KW"
fi
if confirm_in_tail 0 0.2 0.8 1; then
  draft_store clear "$SID"
  finish_send 0 delivered "DELIVERED attempt=1 cli=$CLI"
fi

MSG_FLAT="$(printf '%s' "$MSG" | normalize_text)"
COMPOSER_FLAT="$(composer_region | normalize_text)"
if [[ "$COMPOSER_FLAT" == *"$MSG_FLAT"* ]]; then
  if [ -n "${FLEET_SEND_PREPARED:-}" ]; then
    record_check="$(python3 -B "$COMPOSER_DIR/../fleet_recall.py" submitted-input 2>/dev/null)" ||
      finish_send 1 no-blind-cr "UNCONFIRMED_NO_BLIND_CR cli=$CLI keyword=$KW"
    if [ "$record_check" = delivered ]; then
      draft_store clear "$SID"
      finish_send 0 delivered "DELIVERED attempt=1 cli=$CLI"
    fi
  fi
  "$OSASCRIPT" - "$SID" <<'AS' >/dev/null
on run argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if (id of s) is (item 1 of argv) then set submitCode to 13
            if (item 2 of argv) is "Tab" then set submitCode to 9
            tell s to write text (character id submitCode) newline NO
        end repeat
      end repeat
    end repeat
  end tell
end run
AS
  if confirm_in_tail 0 0.2 0.8 1; then
    draft_store clear "$SID"
    finish_send 0 delivered "DELIVERED attempt=2 cli=$CLI"
  fi
fi

finish_send 1 no-blind-cr "UNCONFIRMED_NO_BLIND_CR cli=$CLI keyword=$KW"
