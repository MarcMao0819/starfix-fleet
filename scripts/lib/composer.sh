#!/bin/bash
# composer.sh —— 识别终端 CLI 类型与输入行状态（IDLE / WORKING / DRAFT_PRESENT / TARGET_RATE_LIMITED / BUSY）。
# Readers below parse UTF-8 screens. The caller's locale is not part of that.
export PYTHONIOENCODING=utf-8

cli_rules() {
  cat <<'RULES'
opencode	esc interrupt · (Build|Plan) · |• OpenCode [0-9]+\.|^[[:space:]]*(┃[[:space:]]+)?(Build|Plan)( auto)? · |┃[[:space:]]*(Build ·|Build auto ·|Build anything|ctrl\+p commands|Ask anything)?[[:space:]]*│?[[:space:]]*$|ctrl\+p commands
deepseek	DeepSeek V4|│[[:space:]]*❯	(❯[[:space:]]*Build[[:space:]]+anything[[:space:]]*│?[[:space:]]*$)|(❯[[:space:]]*│?[[:space:]]*$)
codex	❯[[:space:]]*|›|»	(^|[[:space:]])(Ask Codex to do anything|Implement \{feature\}|Find and fix a bug in @filename|Write tests for @filename|Run /review on my current changes|Summarize recent commits|Explain this codebase|Use /skills to list available skills)([[:space:]]|$)|Find and fix a bug in @filename|Write tests for @filename|Run /review on my current changes|Summarize recent commits|Explain this codebase|Use /skills to list available skills|(❯|›|»)[[:space:]]*│?[[:space:]]*$
cursor	下一句（同一会话	下一句（同一会话，带上下文；/quit 退出）>[[:space:]]*$
shared-prompt	❯|›|»	(❯|›|»)[[:space:]]*│?[[:space:]]*$
RULES
}

working_regex_for() {
  case "$1" in
    opencode) printf '%s\n' '(^|[[:space:]│┃])(Working|Thinking|Generating)([[:space:]]*(·|\(|…|$))|(⠋|⠙|⠹|⠸|⠼|⠴|⠦|⠧|⠇|⠏)[[:space:]]+(Working|Thinking|Generating)';;
    codex) printf '%s\n' '(^|[[:space:]])(Working|Thinking)([[:space:]]*(·|\(|…|$))|[Ee]sc to interrupt|(⠋|⠙|⠹|⠸|⠼|⠴|⠦|⠧|⠇|⠏)[[:space:]]+(Working|Thinking)';;
    *) printf '%s\n' '(^|[[:space:]])(Working|Thinking)([[:space:]]*(·|\(|…|$))|[Ee]sc to interrupt|(⠋|⠙|⠹|⠸|⠼|⠴|⠦|⠧|⠇|⠏)[[:space:]]+(Working|Thinking)';;
  esac
}

rate_limit_regex_for() {
  case "$1" in
    opencode) printf '%s\n' '([Uu]sage limit|[Rr]ate limit exceeded|credit balance too low).*|retrying in ([0-9]+m)?[0-9]+s';;
    codex) printf '%s\n' '([Uu]sage limit|[Rr]ate limit exceeded).*|retrying in ([0-9]+m)?[0-9]+s';;
    *) printf '%s\n' '([Uu]sage limit|[Rr]ate limit exceeded).*|retrying in ([0-9]+m)?[0-9]+s';;
  esac
}

state_region_for() {
  printf '%s\n' "$2" | tail -n 15
}

normalize_text() {
  python3 -c '
import re, sys
text = sys.stdin.read()
text = re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)?", "", text)
text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
text = "".join(ch for ch in text if ch == "\n" or ord(ch) >= 32)
text = re.sub(r"[│┃┏┓└┘─━]+", "", text)
sys.stdout.write("".join(text.split()))
'
}

detect_cli() {
  local rule_name recognizer unused
  while IFS=$'\t' read -r rule_name recognizer unused; do
    [ -n "$recognizer" ] || continue
    printf '%s\n' "$TAIL" | /usr/bin/grep -v '^[[:space:]]*$' | tail -5 | /usr/bin/grep -qE "$recognizer" && { printf '%s\n' "$rule_name"; return 0; }
  done < <(cli_rules)
  printf '%s\n' "shared-prompt"
}

idle_regex_for() {
  local rule_name recognizer idle
  while IFS=$'\t' read -r rule_name recognizer idle; do
    [ "$rule_name" = "$1" ] || continue
    printf '%s\n' "$idle"
    return 0
  done < <(cli_rules)
  printf '%s\n' '(❯|›|»)[[:space:]]*│?[[:space:]]*$'
}

composer_region() {
  case "$CLI" in
    codex)
      printf '%s\n' "$TAIL" | tail -30 | /usr/bin/grep -E '❯|›|»|Ask Codex to do anything|Implement \{feature\}|Find and fix a bug in @filename|Write tests for @filename|Run /review on my current changes|Summarize recent commits|Explain this codebase|Use /skills to list available skills' | tail -1
      ;;
    deepseek)
      printf '%s\n' "$TAIL" | tail -30 | /usr/bin/grep -E '❯' | tail -1
      ;;
    opencode)
      printf '%s\n' "$TAIL" | tail -30 | /usr/bin/grep -E '┃|• OpenCode [0-9]+\.' | tail -1
      ;;
    cursor)
      printf '%s\n' "$TAIL" | tail -30 | /usr/bin/grep -E '下一句（同一会话' | tail -1
      ;;
    *)
      printf '%s\n' "$TAIL" | tail -30 | /usr/bin/grep -E '❯|›|»' | tail -1
      ;;
  esac
}

composer_line_for() {
  local cli="$1" tail="$2" saved_tail="$TAIL" saved_cli="$CLI"
  CLI="$cli"
  TAIL="$tail"
  composer_region
  local status=$?
  TAIL="$saved_tail"
  CLI="$saved_cli"
  return "$status"
}

strip_composer_marker() {
  python3 - "$1" "$2" <<'PY'
import re,sys
line=sys.argv[1]
cli=sys.argv[2]
patterns={
 'opencode':[r'^[│┃]\s*',r'^(?:❯|›|»)?\s*',r'^(?:Build anything|Build ·|ctrl\+p commands)\s*'],
 'codex':[r'^(?:❯|›|»)\s*'],
 'deepseek':[r'^(?:❯|›|»)\s*'],
 'cursor':[r'^〔[^〕]+〕下一句（同一会话，带上下文；/quit 退出）>\s*'],
}
for pattern in patterns.get(cli,[r'^(?:❯|›|»)\s*']):
    line=re.sub(pattern,'',line)
print(line.replace('\xa0',' ').strip())
PY
}

classify_composer() {
  local cli="$1" tail="$2" line text state_region
  if [ "$cli" = cursor ] || [ "$cli" = cursor-agent ]; then
    printf '%s\n' "$tail" | read_cursor_composer | head -n 1
    return 0
  fi
  state_region="$(state_region_for "$cli" "$tail")"
  if printf '%s\n' "$state_region" | /usr/bin/grep -Eq "$(working_regex_for "$cli")"; then
    printf '%s\n' 'WORKING'
    return 0
  fi
  if printf '%s\n' "$state_region" | /usr/bin/grep -Eq "$(rate_limit_regex_for "$cli")"; then
    printf '%s\n' 'TARGET_RATE_LIMITED'
    return 0
  fi
  line="$(composer_line_for "$cli" "$tail")"
  if [ -z "$line" ]; then
    printf '%s\n' 'BUSY'
    return 0
  fi
  # Dim suggestion text is not someone typing. Bright characters still are.
  local raw="$line"
  line="$(printf '%s' "$line" | python3 -B "$COMPOSER_DIR/claude_composer.py" without-faint)"
  if printf '%s' "$line" | /usr/bin/grep -qE "$(idle_regex_for "$cli")"; then
    printf '%s\n' 'IDLE'
    return 0
  fi
  text="$(strip_composer_marker "$line" "$cli")"
  if [ -n "$text" ]; then
    printf '%s\n' 'DRAFT_PRESENT'
    return 0
  fi
  if [ "$line" != "$raw" ] && printf '%s' "$line" | /usr/bin/grep -qE '❯|›|»'; then
    printf '%s\n' 'IDLE'
    return 0
  fi
  printf '%s\n' 'BUSY'
}

draft_preview() {
  local cli="$1" tail="$2" line text
  line="$(composer_line_for "$cli" "$tail")"
  text="$(strip_composer_marker "$line" "$cli")"
  printf '%s' "$text" | head -c 60
}

# 从最后一条提示符接到屏尾，去掉提示符和屏底空行，得到输入框里还没提交的字。
composer_draft_text() {
  if [ "$1" = "agy" ]; then
    python3 -B "$COMPOSER_DIR/agy_composer.py" draft <<< "$2"
    return $?
  fi
  python3 - "$1" "$2" "$COMPOSER_DIR" <<'PY'
import re
import sys

sys.path.insert(0, sys.argv[3])
from claude_composer import without_faint

cli, tail = sys.argv[1], without_faint(sys.argv[2])
lines = tail.splitlines()[-30:]

def strip_marker(line, which):
    patterns = {
        "opencode": [r"^[│┃]\s*", r"^(?:❯|›|»)?\s*", r"^(?:Build anything|Build ·|ctrl\+p commands)\s*"],
        "codex": [r"^(?:❯|›|»)\s*"],
        "deepseek": [r"^(?:❯|›|»)\s*"],
    }
    for pattern in patterns.get(which, [r"^(?:❯|›|»)\s*"]):
        line = re.sub(pattern, "", line, count=1)
    return line.replace("\xa0", " ").strip()

if cli == "opencode":
    picked = [ln for ln in lines if "┃" in ln or "│" in ln]
    sys.stdout.write(strip_marker(picked[-1], cli) if picked else "")
    sys.exit(0)

idx = -1
for i, ln in enumerate(lines):
    if re.search(r"[❯›»]", ln):
        idx = i
if idx < 0:
    sys.exit(0)
rest = lines[idx + 1 :]
while rest and rest[-1].strip() == "":
    rest.pop()
parts = [strip_marker(lines[idx], cli)]
parts.extend(ln.rstrip() for ln in rest)
text = "\n".join(parts).strip()
sys.stdout.write("" if text == "" else text)
PY
}

# U+2500 is three UTF-8 bytes. A C locale counts the brace repeat on the last byte only,
# so the caller's LANG is not consulted: the rule is matched as those bytes.
screen_has_claude_rule() {
  python3 -c 'import sys,re; t=sys.stdin.buffer.read(); sys.exit(0 if re.search(br"(?m)^(?:\xe2\x94\x80){4,}[ \t]*$", t) else 1)'
}

# --queue-ok is supplied by the client for a known Claude Code session.
# Once its bordered composer appears, a missing/obscured frame must stay busy.
CLAUDE_FRAMED=0
CLAUDE_SCREEN=""
CLAUDE_SESSION_TRACKED=0
# A registered Claude terminal stays on the structured reader even when its
# frame is hidden. A prompt left in scrollback cannot authorize a paste.
[ "${FLEET_TARGET_VENDOR:-}" != Claude ] || CLAUDE_FRAMED=1
AGY_FRAMED=0
case "${FLEET_TARGET_VENDOR:-}" in agy|AGY|Agy) AGY_FRAMED=1; QUEUE_OK=1 ;; esac
CLI_FIXED=0
COMPOSER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

claude_steward_clear() {
  [ "$CLAUDE_FRAMED" = 1 ] && [ "${FLEET_STEWARD_SEND:-}" = 1 ] && [ "${MSG:-}" = "/clear" ]
}

claude_clear_picker() {
  if declare -F check_claude_clear_picker >/dev/null 2>&1; then
    check_claude_clear_picker
    return $?
  fi
  python3 -B "$COMPOSER_DIR/claude_composer.py" clear-picker "$MSG" <<< "${CLAUDE_SCREEN:-$TAIL}"
}

claude_handoff_confirmed_old() {
  [ -n "${FLEET_HANDOFF_OLD:-}" ] && [ -n "${FLEET_HANDOFF_PID:-}" ] &&
    [ -n "${FLEET_HANDOFF_TTY:-}" ] && [ -n "${FLEET_HANDOFF_STARTED:-}" ] || return 1
  python3 -B "$COMPOSER_DIR/claude_composer.py" session-unchanged \
    "$FLEET_HANDOFF_PID" "$FLEET_HANDOFF_STARTED" "$FLEET_HANDOFF_OLD" --require
}

claude_handoff_still_old() {
  [ -n "${FLEET_HANDOFF_OLD:-}" ] && [ -n "${FLEET_HANDOFF_PID:-}" ] || return 0
  if [ "${CLAUDE_SESSION_TRACKED:-0}" = 1 ]; then
    claude_handoff_confirmed_old
  else
    python3 -B "$COMPOSER_DIR/claude_composer.py" session-unchanged \
      "$FLEET_HANDOFF_PID" "${FLEET_HANDOFF_STARTED:-}" "$FLEET_HANDOFF_OLD"
  fi
}

claude_confirm_clear_ready() {
  claude_steward_clear && [ "${SKIP_PASTE:-0}" = 0 ] && [ -z "${BEFORE_DRAFT:-}" ] &&
    [ "${SUBMISSION_STATUS:-}" != rejected ] || return 1
  refresh_composer && [ "$TARGET_STATE" = MENU ] && claude_clear_picker || return 1
  [ -n "${FLEET_HANDOFF_PID:-}" ] && [ -n "${FLEET_HANDOFF_TTY:-}" ] &&
    [ -n "${FLEET_HANDOFF_STARTED:-}" ] && [ -n "${FLEET_HANDOFF_OLD:-}" ] || return 3
  verify_steward_pane && handoff_foreground || return 2
  [ "${CLAUDE_SESSION_TRACKED:-0}" = 1 ] && claude_handoff_confirmed_old || return 3
}
read_cursor_composer() {
  python3 -B "$COMPOSER_DIR/composer_state.py" cursor
}

refresh_composer() {
  local snapshot cursor_state
  TAIL="$(read_tail)" || return 1
  if [ "${FLEET_STEWARD_SEND:-}" = 1 ]; then
    case "${FLEET_TARGET_VENDOR:-}" in
      Codex) CODEX_TARGET=1 ;;
      OpenCode)
        CLI=opencode
        snapshot="$(printf '%s' "$TAIL" | python3 -B "$COMPOSER_DIR/../steward/handoff_terminal.py" composer)" || return 1
        TARGET_STATE="${snapshot%%$'\n'*}"
        DRAFT_TEXT=""
        if [[ "$snapshot" == *$'\n'* ]]; then DRAFT_TEXT="${snapshot#*$'\n'}"; fi
        return 0 ;;
    esac
  fi
  # cursor-crew waits on one prompt and does not read during a turn. A missing
  # prompt is busy. Claude and Codex keep their own readers.
  if [ "${FLEET_TARGET_VENDOR:-}" = Cursor ] || { [ "${FLEET_TARGET_VENDOR:-}" != Claude ] && [ "${CODEX_TARGET:-0}" != 1 ] && [ "$AGY_FRAMED" != 1 ]; }; then
    snapshot="$(printf '%s\n' "$TAIL" | read_cursor_composer)"
    cursor_state="${snapshot%%$'\n'*}"
    if [ "${FLEET_TARGET_VENDOR:-}" = Cursor ] || [ "$cursor_state" = IDLE ] || [ "$cursor_state" = DRAFT_PRESENT ]; then
      CLI=cursor
      TARGET_STATE="$cursor_state"
      DRAFT_TEXT=""
      if [[ "$snapshot" == *$'\n'* ]]; then DRAFT_TEXT="${snapshot#*$'\n'}"; fi
      return 0
    fi
  fi
  # Command-line senders may have no roster metadata. Verified foreground
  # target vendors take precedence; screen fallback inspects only the current
  # visible composer and footer, never scrollback history.
  if [ "${FLEET_STEWARD_SEND:-}" != 1 ] && [ "${FOREGROUND_VERIFIED:-0}" != 1 ] &&
     [ "$AGY_FRAMED" = 0 ] && [ "${CLAUDE_FRAMED:-0}" = 0 ] && [ "${CODEX_TARGET:-0}" = 0 ] &&
     [ -z "${FLEET_TARGET_VENDOR:-}" ] && [ "${QUEUE_OK:-0}" = 0 ]; then
    local visible_box
    if declare -F read_claude_screen >/dev/null 2>&1; then
      visible_box="$(read_claude_screen 2>/dev/null | /usr/bin/grep -v '^[[:space:]]*$' | tail -n 6)" || visible_box=""
    else
      visible_box="$(printf '%s\n' "$TAIL" | /usr/bin/grep -v '^[[:space:]]*$' | tail -n 6)"
    fi
    if ! screen_has_claude_rule <<< "$visible_box" &&
       grep -q '^›' <<< "$visible_box" &&
       grep -Eq '^  [[:alnum:]. -]+ · [/~]|^  tab to queue message|^  ⇧← edit last queued message|^  Waiting for startup|^  ← for agents' <<< "$visible_box"; then
      CODEX_TARGET=1
    fi
  fi
  if [ "$AGY_FRAMED" = 1 ]; then
    CLI=agy
    snapshot="$(read_agy_composer)" || snapshot=BUSY
  elif [ "${CODEX_TARGET:-0}" = 1 ]; then
    CLI=codex
    snapshot="$(read_codex_composer)" || snapshot=BUSY
  elif [ "$CLAUDE_FRAMED" = 1 ] || { screen_has_claude_rule <<< "$TAIL" && { [ "${QUEUE_OK:-0}" = 1 ] || grep -q '^❯' <<< "$TAIL"; }; }; then
    CLAUDE_FRAMED=1
    CLI=claude
    if declare -F read_claude_screen >/dev/null 2>&1; then
      if CLAUDE_SCREEN="$(read_claude_screen)"; then
        snapshot="$(python3 -B "$COMPOSER_DIR/claude_composer.py" tmux <<< "$CLAUDE_SCREEN")" || snapshot=BUSY
      else
        CLAUDE_SCREEN=""
        snapshot=BUSY
      fi
    else
      CLAUDE_SCREEN="$TAIL"
      snapshot="$(read_claude_composer)" || snapshot=BUSY
    fi
  fi
  if [ "$AGY_FRAMED" = 1 ] || [ "${CODEX_TARGET:-0}" = 1 ] || [ "$CLAUDE_FRAMED" = 1 ]; then
    TARGET_STATE="${snapshot%%$'\n'*}"
    DRAFT_TEXT=""
    if [[ "$snapshot" == *$'\n'* ]]; then DRAFT_TEXT="${snapshot#*$'\n'}"; fi
  else
    # iTerm detects the program once at entry. tmux re-detects at each capture.
    if [ "$CLI_FIXED" = 0 ]; then CLI="$(detect_cli)"; fi
    if [ "$CLI" = opencode ] && snapshot="$(printf '%s' "$TAIL" | python3 -B "$COMPOSER_DIR/../steward/handoff_terminal.py" composer 2>/dev/null)"; then
      local oc_state="${snapshot%%$'\n'*}"
      if [ "$oc_state" != BUSY ] || printf '%s\n' "$TAIL" | /usr/bin/grep -Eq '^[[:space:]]*(┃[[:space:]]+)?(Build|Plan)( auto)? · '; then
        TARGET_STATE="$oc_state"
        DRAFT_TEXT=""
        if [[ "$snapshot" == *$'\n'* ]]; then DRAFT_TEXT="${snapshot#*$'\n'}"; fi
        return 0
      fi
    fi
    TARGET_STATE="$(classify_composer "$CLI" "$TAIL")"
    DRAFT_TEXT="$(composer_draft_text "$CLI" "$TAIL")"
  fi
}

claude_message_in_box() {
  [ "$TARGET_STATE" = DRAFT_PRESENT ] &&
    python3 -B "$COMPOSER_DIR/claude_composer.py" matches "$DRAFT_TEXT" "$MSG"
}

current_paste_matches() {
  local ident="$1" previous="$2" stamp
  if [ "$AGY_FRAMED" = 1 ] && [ "$TARGET_STATE" = MENU ] && [ -z "$previous" ] && [ "${SKIP_PASTE:-0}" = 0 ]; then
    python3 -B "$COMPOSER_DIR/agy_composer.py" reset-picker "$MSG" <<< "$TAIL"
    return $?
  fi
  if claude_steward_clear && [ "$TARGET_STATE" = MENU ] && [ -z "$previous" ] && [ "${SKIP_PASTE:-0}" = 0 ]; then
    claude_clear_picker
    return $?
  fi
  [ "$TARGET_STATE" = DRAFT_PRESENT ] || return 1
  if [ -z "$previous" ] && draft_store marker "$ident" "$CLI" "$DRAFT_TEXT" "$MSG"; then
    stamp="$(draft_store stamp "$ident")"
    if [ -n "${BEFORE_STAMP:-}" ] && [ "$stamp" != "$BEFORE_STAMP" ] && [ -n "$stamp" ]; then
      draft_store save "$ident" "$MSG" "$DRAFT_TEXT" "$stamp" || return 1
    fi
    return 0
  fi
  if [ "$AGY_FRAMED" = 1 ]; then
    python3 -B "$COMPOSER_DIR/agy_composer.py" visible-paste "$DRAFT_TEXT" "$MSG" <<< "$TAIL"
  else
    claude_message_in_box
  fi
}

# A folded paste can be attributed only across an observed empty -> single
# matching marker transition. Save that exact representation for a retry.
verify_paste() {
  local ident="$1" previous="$2" i
  for i in 1 2 3 4 5; do
    [ "$i" = 1 ] || sleep 0.12
    refresh_composer || continue
    current_paste_matches "$ident" "$previous" && return 0
  done
  return 1
}

# verify_paste gave up while the screen was still redrawing. Look a little longer.
# submit: the box shows our paste, press Enter. partial: keep waiting.
# human: someone else's text, leave it. If the box was empty before we pasted
# and we never see a foreign draft, press Enter anyway so our paste is not abandoned.
# Still only the start of our own paste when the wait ends: press Enter.
# Leaving that prefix in the box is the stuck draft.
accept_paste() {
  local ident="$1" previous="$2" i action last
  last=busy
  for i in 1 2 3 4 5 6; do
    sleep 0.15
    refresh_composer || continue
    case "$TARGET_STATE" in
      DIALOG|MENU)
        # The slash command already opened a menu. Another Enter would pick an item.
        if [ "$AGY_FRAMED" = 1 ] || claude_steward_clear; then
          current_paste_matches "$ident" "$previous" || return 1
          PASTE_SEEN=1
          return 0
        fi
        if [[ "$MSG" == /* ]]; then return 2; fi
        return 1 ;;
      TARGET_RATE_LIMITED) return 1 ;;
    esac
    if [ "$TARGET_STATE" != DRAFT_PRESENT ] || [ -z "$DRAFT_TEXT" ]; then
      continue
    fi
    if [ "$AGY_FRAMED" = 1 ]; then
      if current_paste_matches "$ident" "$previous"; then PASTE_SEEN=1; return 0; fi
      continue
    fi
    # The fold we just caused: the box was empty, and the marker matches this message.
    if [ -z "$previous" ] && draft_store marker "$ident" "$CLI" "$DRAFT_TEXT" "$MSG"; then
      PASTE_SEEN=1
      return 0
    fi
    action="$(draft_store action "$ident" "$DRAFT_TEXT" "$MSG")"
    case "$action" in
      submit) PASTE_SEEN=1; return 0 ;;
      partial) last=partial ;;
      *) return 1 ;;
    esac
  done
  # agy and steward Claude /clear may be redrawing. Never submit blindly on timeout.
  if [ "$AGY_FRAMED" = 1 ] || claude_steward_clear; then return 1; fi
  if [ "$last" = partial ]; then
    PASTE_SEEN=1
    return 0
  fi
  if [ -n "$previous" ]; then
    return 1
  fi
  return 0
}

structured_composer() {
  [ "$CLAUDE_FRAMED" = 1 ] || [ "$CODEX_TARGET" = 1 ] || [ "$AGY_FRAMED" = 1 ]
}

# rejected: the terminal refused the slash line and left it in the box.
# menu: the command opened a picker. Anything else is not a slash result.
slash_fate() {
  python3 -B "$COMPOSER_DIR/slash_command.py" "$TARGET_STATE" "$DRAFT_TEXT" "$MSG" <<< "$TAIL"
}

# The TUI can keep the marker visible briefly while processing Enter (e.g.
# Codex starting a session). Observe it clearing; never send another Enter.
wait_for_empty_composer() {
  local delay
  SUBMISSION_STATUS=delivered
  for delay in 0 0.06 0.12 0.28 0.55 1.1; do
    [ "$delay" = 0 ] || sleep "$delay"
    refresh_composer || continue
    if [[ "${MSG:-}" == /* ]]; then
      fate="$(slash_fate)"
      if { [ "$AGY_FRAMED" = 1 ] || claude_steward_clear; } && [ "$fate" = menu ]; then continue; fi
      if [ "$fate" = rejected ] || [ "$fate" = menu ]; then
        SUBMISSION_STATUS="$fate"
        return 1
      fi
      # A refused command can clear the line a moment after Enter. Wait for
      # that notice before calling an empty box a delivery.
      if [ -z "$DRAFT_TEXT" ] && [ "$delay" != 1.1 ]; then
        continue
      fi
    fi
    [ -z "$DRAFT_TEXT" ] || continue
    case "$TARGET_STATE" in IDLE|WORKING) ;; *) continue ;; esac
    if [ "$CODEX_TARGET" = 1 ] && { [ "${submit_key:-}" = Tab ] || { [ "$dispatch_backend" = iterm ] && [ "$STARTED_WORKING" = 1 ]; }; }; then
      if [ "$codex_before" -ge 0 ] && [ "$(codex_queue_count)" -gt "$codex_before" ]; then
        SUBMISSION_STATUS=queued
        return 0
      fi
      if [ "$delay" = 1.1 ] && [ "$codex_before" = 0 ] && [ "$PASTE_SEEN" = 1 ] && [ -n "${FLEET_RECEIPT_CONTEXT:-}" ] &&
         python3 -B "$COMPOSER_DIR/../fleet_recall.py" codex-took "$dispatch_target" "$MSG" "$dispatch_backend"; then
        return 0
      fi
      continue
    fi
    if { [ "$CLAUDE_FRAMED" = 1 ] || [ "$AGY_FRAMED" = 1 ]; } && [ "$STARTED_WORKING" = 1 ]; then
      local queue_reader="$COMPOSER_DIR/claude_composer.py"
      [ "$AGY_FRAMED" = 1 ] && queue_reader="$COMPOSER_DIR/agy_composer.py"
      # Queued only when the badge belongs to the message we just submitted.
      if python3 -B "$queue_reader" shown "$MSG" <<< "$TAIL"; then
        SUBMISSION_STATUS=queued
        return 0
      fi
      # An old badge, or a blind Enter we could not read back, is not a delivery.
      if [ "${PASTE_SEEN:-0}" != 1 ]; then
        [ "$delay" = 1.1 ] && return 1
        continue
      fi
      # A queue badge is up, but it does not name this message. That is still
      # queued. Calling it delivered is what sends the plane straight in.
      if python3 -B "$queue_reader" queued <<< "$TAIL"; then
        [ "$delay" = 1.1 ] || continue
        SUBMISSION_STATUS=queued
        return 0
      fi
      # No badge. Our paste cleared into the turn itself. Give the badge one beat.
      [ "$delay" = 1.1 ] || continue
    elif [ "$AGY_FRAMED" = 1 ]; then
      # agy can transition from IDLE to WORKING right as Enter lands and enqueue
      # the message instead of starting a turn immediately.
      if python3 -B "$COMPOSER_DIR/agy_composer.py" shown "$MSG" <<< "$TAIL"; then
        SUBMISSION_STATUS=queued
        return 0
      fi
      if python3 -B "$COMPOSER_DIR/agy_composer.py" queued <<< "$TAIL"; then
        [ "$delay" = 1.1 ] || continue
        SUBMISSION_STATUS=queued
        return 0
      fi
    fi
    return 0
  done
  return 1
}

hand_message_file() {
  local dir="${FLEET_HOME:-$HOME/fleet-data}/.crew-last-send" file
  mkdir -p "$dir" || return 1
  file="$(mktemp "$dir/$1-XXXXXX")" || return 1
  printf '%s' "$MSG" > "$file" || return 1
  printf '%s\n' "$file"
}

# cursor-crew 的 input() 一行连回车最多 1024 字节，换行也会提前交出去。
hand_long_cursor_message() {
  [ "${FLEET_TARGET_VENDOR:-}" = Cursor ] || return 0
  local bytes file marker=""
  bytes="$(printf '%s' "$MSG" | wc -c | tr -d '[:space:]')"
  case "$MSG" in
    *$'\n'*|*$'\r'*) bytes=500 ;;
  esac
  [ "${bytes:-0}" -ge 500 ] || return 0
  file="$(hand_message_file cursor)" || return 0
  if [ "${FLEET_STEWARD_SEND:-}" = 1 ] && [[ "$MSG" =~ ^(\[CTX#[[:xdigit:]]{6}\])[[:space:]] ]]; then
    marker="${BASH_REMATCH[1]} "
  fi
  # 回执与重放用已核过抬头的原话，只有送进 Cursor 输入框的内容换为文件引用。
  if [ "${FLEET_ROOM:-}" = 1 ]; then
    cursor_room_text="$MSG"
    cursor_room_keyword="$KW"
  fi
  MSG="${marker}完整读 ${file} 照做。"
  KW="${MSG: -48}"
}

opencode_handoff() {
  [ "${FLEET_STEWARD_SEND:-}" = 1 ] && [ "${FLEET_TARGET_VENDOR:-}" = OpenCode ]
}

hand_long_opencode_message() {
  opencode_handoff || return 0
  local mark="" receipt="" file
  OPENCODE_HANDOFF_FILE=""
  case "$MSG" in
    *$'\n'*|*$'\r'*) ;;
    *) python3 -c 'import sys; sys.exit(len(sys.argv[1]) <= 120)' "$MSG" || return 0 ;;
  esac
  if [[ "$MSG" =~ ^(\[CTX#[[:xdigit:]]{6}\])[[:space:]] ]]; then
    mark="${BASH_REMATCH[1]} "
    if [[ "$MSG" =~ [[:space:]](HANDOFF-READY|TAKEOVER-DONE)([[:space:]（]|$) ]]; then
      receipt=" ${BASH_REMATCH[1]}"
    fi
  fi
  file="$(hand_message_file opencode)" || finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
  OPENCODE_HANDOFF_FILE="${file##*/}"
  MSG="${mark}完整读 $file 照做。${receipt}"
  KW="$OPENCODE_HANDOFF_FILE"
}

# Cursor 正在跑一轮时说清楚，别跟「看不出状态」混在一起。
# Handoffs are bound to the current turn. Never enqueue them for later replay.
handoff_foreground() {
  [ -n "${FLEET_HANDOFF_PID:-}" ] || return 0
  local info group fg tty started
  [[ "$FLEET_HANDOFF_PID" =~ ^[0-9]+$ ]] || return 1
  info="$(LC_ALL=C /bin/ps -p "$FLEET_HANDOFF_PID" -o pgid=,tpgid=,tty=,lstart=)" || return 1
  read -r group fg tty started <<< "$info"
  [ "$group" = "$fg" ] && [ "$tty" = "${FLEET_HANDOFF_TTY##*/}" ] &&
    [ "$(echo "$started" | tr -s ' ')" = "$FLEET_HANDOFF_STARTED" ]
}

handoff_provider_result() {
  [ "${FLEET_STEWARD_SEND:-}" = 1 ] || return 0
  case "$TARGET_STATE" in
    MODEL_UNAVAILABLE) finish_send 2 unavailable MODEL_UNAVAILABLE ;;
    TARGET_RATE_LIMITED) finish_send 2 target-rate-limited TARGET_RATE_LIMITED ;;
  esac
}

handoff_before_paste() {
  [ "${FLEET_STEWARD_SEND:-}" = 1 ] || return 0
  handoff_foreground || finish_send 3 session-mismatch SESSION_MISMATCH
  if claude_steward_clear; then
    claude_handoff_still_old || finish_send 3 session-mismatch SESSION_MISMATCH
    if claude_handoff_confirmed_old; then
      CLAUDE_SESSION_TRACKED=1
    fi
  fi
  handoff_provider_result
  case "$TARGET_STATE" in
    DRAFT_PRESENT) finish_send 2 draft-present DRAFT_PRESENT ;;
    WORKING)
      [[ "$CLI" != agy && "$MSG" != /* ]] || finish_send 2 target-working TARGET_WORKING
      if opencode_handoff && [ -n "$DRAFT_TEXT" ]; then finish_send 2 draft-present DRAFT_PRESENT; fi ;;
    IDLE) ;;
    BUSY|UNKNOWN)
      if [ "$CLI" = agy ] && [ -n "${FLEET_AGY_OWNER:-}" ]; then finish_unknown_target; fi
      finish_send 2 target-interactive TARGET_INTERACTIVE ;;
    *) finish_send 2 target-interactive TARGET_INTERACTIVE ;;
  esac
  if [ -n "${FLEET_HANDOFF_OLD:-}" ]; then HANDOFF_BEFORE="$TAIL"; fi
}

verify_opencode_handoff_paste() {
  local ident="$1" delay stamp frame proof reader
  reader="$COMPOSER_DIR/../steward/handoff_terminal.py"
  [ "${SKIP_PASTE:-0}" = 0 ] && [ -z "${BEFORE_DRAFT:-}" ] &&
    [ -n "${BEFORE_STAMP:-}" ] || return 1
  for delay in 0 0.1 0.15 0.25 0.4; do
    [ "$delay" = 0 ] || sleep "$delay"
    stamp="$(draft_store stamp "$ident")"
    [ "${stamp%:*}" = "${BEFORE_STAMP%:*}" ] && [ "$stamp" != "$BEFORE_STAMP" ] || continue
    refresh_composer || return 1
    case "$TARGET_STATE" in DRAFT_PRESENT|WORKING) ;; *) continue ;; esac
    proof="$(python3 -B "$reader" paste-proof "$DRAFT_TEXT" "$MSG" "${OPENCODE_HANDOFF_FILE:-}")" || continue
    if [ "$proof" = tail ]; then
      frame="$(read_opencode_cursor_frame)" || continue
      printf '%s' "$frame" | python3 -B "$reader" paste-tail "$DRAFT_TEXT" || continue
    fi
    [ "$stamp" = "$(draft_store stamp "$ident")" ] || return 1
    OPENCODE_PASTE_STAMP="$stamp"
    return 0
  done
  return 1
}

confirm_opencode_paste_stamp() {
  opencode_handoff || return 0
  [ "$OPENCODE_PASTE_STAMP" = "$(draft_store stamp "$1")" ] ||
    finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
}

handoff_before_enter() {
  [ "${FLEET_STEWARD_SEND:-}" = 1 ] || return 0
  handoff_foreground || finish_send 3 session-mismatch SESSION_MISMATCH
  if declare -F verify_steward_pane >/dev/null 2>&1; then
    verify_steward_pane || finish_send 3 session-mismatch SESSION_MISMATCH
  fi
  if claude_steward_clear; then
    claude_handoff_still_old || finish_send 3 session-mismatch SESSION_MISMATCH
  fi
  if opencode_handoff; then
    verify_opencode_handoff_paste "$1" || finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
    return 0
  fi
  refresh_composer || finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
  if [ "$TARGET_STATE" = DRAFT_PRESENT ] && texts_equal "$DRAFT_TEXT" "$MSG"; then return 0; fi
  if structured_composer && current_paste_matches "$1" ""; then return 0; fi
  finish_send 2 paste-not-verified PASTE_NOT_VERIFIED
}

handoff_after_enter() {
  [ -n "${FLEET_HANDOFF_OLD:-}" ] || return 0
  case "${FLEET_TARGET_VENDOR}:$MSG" in OpenCode:/new|Codex:/status) ;; *) return 0 ;; esac
  local delay after
  for delay in 0.15 0.35 0.7; do
    sleep "$delay"
    after="$(read_tail)" || return 0
    if [ "$MSG" = /status ] && [[ "$after" == *">_ Session status"* ]] && declare -F handoff_status_panel >/dev/null; then
      handoff_status_panel "$1" "$after"
    elif [ "$MSG" = /status ] && [[ "$after" == *"Session:"* ]] && declare -F handoff_inline_status >/dev/null; then
      handoff_inline_status "$1"
    fi
    if printf '%s\0%s' "${HANDOFF_BEFORE:-}" "$after" | python3 -B         "$COMPOSER_DIR/../steward/handoff_terminal.py" boundary "$FLEET_TARGET_VENDOR" "$MSG" "$FLEET_HANDOFF_OLD"; then
      draft_store clear "$1"
      finish_send 0 empty-new EMPTY_NEW
    fi
  done
}

finish_unknown_target() {
  if [ "${FLEET_STEWARD_SEND:-}" = 1 ] && [ -z "${FLEET_AGY_OWNER:-}" ]; then
    finish_send 2 target-unknown TARGET_STATE_UNKNOWN
  fi
  if [ "$CLI" = cursor ] && [ "${TARGET_STATE:-UNKNOWN}" = BUSY ]; then
    finish_send 2 cursor-turn "CURSOR_TURN"
  fi
  case "${TARGET_STATE:-UNKNOWN}" in
    BUSY|UNKNOWN) ;;
    *) finish_send 2 "busy-unknown-state:$TARGET_STATE" "TARGET_STATE_UNKNOWN cli=$CLI state=$TARGET_STATE" ;;
  esac
  local endpoint binding ident vendor
  endpoint="$dispatch_target"
  if [ "$dispatch_backend" = iterm ]; then endpoint="$SID"; fi
  binding="$(deferred_binding 2>/dev/null)" || binding=""
  vendor="${FLEET_TARGET_VENDOR:-}"
  if [ -z "$vendor" ]; then
    case "$CLI" in claude) vendor=Claude ;; agy) vendor=agy ;; codex) vendor=Codex ;; esac
  fi
  if [ -n "$binding" ] && ident="$(printf '%s' "${cursor_room_text:-$MSG}" | python3 -B "$COMPOSER_DIR/../deferred_send.py" enqueue \
      "$dispatch_backend" "$dispatch_target" "$endpoint" "$CLI" "$vendor" "$binding" "${cursor_room_keyword:-$KW}" "$dispatch_source" 2>/dev/null)"; then
    finish_send 0 deferred "QUEUED local id=$ident"
  fi
  finish_send 2 queue-write-failed QUEUE_WRITE_FAILED
}

deferred_binding() {
  if [ "$dispatch_backend" = tmux ]; then
    fleet_tmux display-message -p -t "=$KEY:" '#{session_created}:#{pane_id}:#{pane_pid}'
  else
    printf '%s' "$SID"
  fi
}

# Called under the normal sender lock, before draft handling or any paste.
require_deferred_idle() {
  [ "${FLEET_DEFERRED_RETRY:-}" = 1 ] || return 0
  local current_binding
  current_binding="$(deferred_binding)" || finish_send 2 deferred-wait DEFERRED_WAIT
  if [ "$current_binding" != "$FLEET_DEFERRED_BINDING" ]; then
    finish_send 3 session-mismatch SESSION_MISMATCH
  fi
  if [ "$TARGET_STATE" != IDLE ] || [ -n "$DRAFT_TEXT" ]; then
    finish_send 2 deferred-wait DEFERRED_WAIT
  fi
  python3 -B "$COMPOSER_DIR/../deferred_send.py" claim "$FLEET_DELIVERY_ID" ||
    finish_send 2 queue-write-failed QUEUE_WRITE_FAILED
}
