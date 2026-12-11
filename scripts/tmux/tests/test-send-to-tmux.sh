#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
FLEET_TMUX_SH="$ROOT/scripts/tmux/fleet-tmux.sh"
SEND_SH="$ROOT/scripts/send-to-tmux.sh"
DEMO_AGENT="$ROOT/scripts/tmux/demo-agent.py"
source "$ROOT/scripts/tmux/lib.sh"

TMP="$(mktemp -d)"
cleanup() {
  FLEET_HOME="$TMP/home" FLEET_TMUX_SOCKET="$TMP/sock" bash "$FLEET_TMUX_SH" stop --all >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

mkdir -p "$TMP/home"
export FLEET_HOME="$TMP/home"
export FLEET_TMUX_SOCKET="$TMP/sock"
unset FLEET_TABLE
export FLEET_SEND_WAIT=2
export DISPATCH_LOG="$TMP/dispatch.log"

wait_prompt() {
  local key="$1" i
  for i in $(seq 1 30); do
    if fleet_tmux capture-pane -p -J -S -20 -t "=$key:" 2>/dev/null | /usr/bin/grep -q '❯'; then
      return 0
    fi
    sleep 0.1
  done
  echo "FAIL: prompt did not appear for $key" >&2
  return 1
}

# 1) 关键词不在正文 -> 退出 3、首词 KW_NOT_IN_MSG_ABORT
set +e
out_kw="$(bash "$SEND_SH" captain "正文没有对应词" OTHER_KW 2>&1)"
rc_kw=$?
set -e
first_kw="${out_kw%%[[:space:]]*}"
if [ "$rc_kw" -ne 3 ] || [ "$first_kw" != "KW_NOT_IN_MSG_ABORT" ]; then
  echo "FAIL: expected 3/KW_NOT_IN_MSG_ABORT, got $rc_kw/$out_kw" >&2
  exit 1
fi

cat > "$FLEET_HOME/fleet-table.json" <<EOF
{
  "captain": {
    "name": "舰长",
    "backend": "tmux",
    "cmd": "python3 \"$DEMO_AGENT\""
  }
}
EOF

bash "$FLEET_TMUX_SH" up >/dev/null
wait_prompt captain

# 2) 会话不存在 -> 退出 3、首词 SESSION_GONE（登记状态仍是 session-not-found）
set +e
out_nosess="$(bash "$SEND_SH" ghost-session "你好 KW0" KW0 2>&1)"
rc_nosess=$?
set -e
first_nosess="${out_nosess%%[[:space:]]*}"
if [ "$rc_nosess" -ne 3 ] || [ "$first_nosess" != "SESSION_GONE" ]; then
  echo "FAIL: expected 3/SESSION_GONE, got $rc_nosess/$out_nosess" >&2
  exit 1
fi

# 3) 正常投递 -> 退出 0、首词 DELIVERED，屏幕有 收到：投递自测：你好 KW1
out_ok="$(bash "$SEND_SH" captain "投递自测：你好 KW1" KW1)"
first_ok="${out_ok%%[[:space:]]*}"
if [ "$first_ok" != "DELIVERED" ]; then
  echo "FAIL: expected DELIVERED, got: $out_ok" >&2
  exit 1
fi
pane_ok="$(fleet_tmux capture-pane -p -J -S -60 -t "=captain:")"
if ! printf '%s\n' "$pane_ok" | /usr/bin/grep -Fq "收到：投递自测：你好 KW1"; then
  echo "FAIL: missing echoed receipt for KW1: $pane_ok" >&2
  exit 1
fi

# 4) 人在打字不回车 -> 退出 2、首词 COMPOSER_BUSY_ABORT，屏幕没有 收到：人在打字
fleet_tmux send-keys -l -t "=captain:" "人在打字"
sleep 0.2
set +e
out_busy="$(bash "$SEND_SH" captain "不该发出 KW_BUSY" KW_BUSY 2>&1)"
rc_busy=$?
set -e
first_busy="${out_busy%%[[:space:]]*}"
if [ "$rc_busy" -ne 2 ] || [ "$first_busy" != "COMPOSER_BUSY_ABORT" ]; then
  echo "FAIL: expected 2/COMPOSER_BUSY_ABORT, got $rc_busy/$out_busy" >&2
  exit 1
fi
pane_busy="$(fleet_tmux capture-pane -p -J -S -60 -t "=captain:")"
if printf '%s\n' "$pane_busy" | /usr/bin/grep -Fq "收到：人在打字"; then
  echo "FAIL: pressed Enter on human draft: $pane_busy" >&2
  exit 1
fi

# 5) 换行、$(...)、反引号、引号、中文 -> 一次提交，不执行命令
bash "$FLEET_TMUX_SH" stop captain
bash "$FLEET_TMUX_SH" up captain >/dev/null
wait_prompt captain

PWNED="$TMP/pwned"
COMPLEX_MSG=$'第一行\n第二行 $(touch '"$PWNED"$') `x` "引号" KW2'
out_ml="$(bash "$SEND_SH" captain "$COMPLEX_MSG" KW2)"
first_ml="${out_ml%%[[:space:]]*}"
if [ "$first_ml" != "DELIVERED" ]; then
  echo "FAIL: expected DELIVERED on multiline, got: $out_ml" >&2
  exit 1
fi
if [ -e "$PWNED" ]; then
  echo "FAIL: command substitution was executed ($PWNED exists)" >&2
  exit 1
fi
pane_ml="$(fleet_tmux capture-pane -p -J -S -60 -t "=captain:")"
cnt_ml="$(printf '%s\n' "$pane_ml" | /usr/bin/grep -c '收到：' || true)"
if [ "$cnt_ml" -ne 1 ]; then
  echo "FAIL: expected exactly 1 收到：, got $cnt_ml: $pane_ml" >&2
  exit 1
fi
if ! printf '%s\n' "$pane_ml" | /usr/bin/grep -Fq "收到：第一行"; then
  echo "FAIL: missing first line in receipt: $pane_ml" >&2
  exit 1
fi
if ! printf '%s\n' "$pane_ml" | /usr/bin/grep -Fq "第二行 \$(touch $PWNED) \`x\` \"引号\" KW2"; then
  echo "FAIL: missing second line in receipt: $pane_ml" >&2
  exit 1
fi

# 6) 自己留下的字：第一次忙、字还在框里；再发同一句能送达。别人的字不动。
source "$ROOT/scripts/lib/composer.sh"
source "$ROOT/scripts/lib/own-draft.sh"

draft_fix=$'历史\n❯ 留在框里的话\n\n\n'
if [ "$(composer_draft_text codex "$draft_fix")" != "留在框里的话" ]; then
  echo "FAIL: draft text parse: $(composer_draft_text codex "$draft_fix")" >&2
  exit 1
fi
multi_fix=$'❯ 第一行\n第二行\n\n'
if [ "$(composer_draft_text codex "$multi_fix")" != $'第一行\n第二行' ]; then
  echo "FAIL: multiline draft parse: $(composer_draft_text codex "$multi_fix")" >&2
  exit 1
fi
if [ -n "$(composer_draft_text codex $'❯ \n')" ]; then
  echo "FAIL: empty prompt should have no draft" >&2
  exit 1
fi

draft_store save captain "同一句"
if [ "$(draft_store action captain "同一句" "同一句")" != "submit" ]; then
  echo "FAIL: same leftover should submit" >&2
  exit 1
fi
if [ "$(draft_store action captain "同一句" "另一句")" != "replace" ]; then
  echo "FAIL: different text should replace own leftover" >&2
  exit 1
fi
if [ "$(draft_store action captain "人在打字" "另一句")" != "human" ]; then
  echo "FAIL: someone else's text must stay human" >&2
  exit 1
fi
if [ "$(draft_store action captain "同一句" "同一句")" != "human" ]; then
  echo "FAIL: stale record must be dropped once the box changes" >&2
  exit 1
fi
draft_store save captain "同一句"
if [ "$(draft_store action captain "" "另一句")" != "idle" ]; then
  echo "FAIL: empty box should be idle" >&2
  exit 1
fi

bash "$FLEET_TMUX_SH" stop captain
bash "$FLEET_TMUX_SH" up captain >/dev/null
wait_prompt captain

set +e
out_hold="$(FLEET_SEND_HOLD_DRAFT=1 bash "$SEND_SH" captain "留在框里的话" "留在框里的话" 2>&1)"
rc_hold=$?
set -e
first_hold="${out_hold%%[[:space:]]*}"
if [ "$rc_hold" -ne 2 ] || [ "$first_hold" != "COMPOSER_BUSY_ABORT" ]; then
  echo "FAIL: expected hold 2/COMPOSER_BUSY_ABORT, got $rc_hold/$out_hold" >&2
  exit 1
fi
pane_hold="$(fleet_tmux capture-pane -p -J -S -30 -t "=captain:")"
if ! printf '%s\n' "$pane_hold" | /usr/bin/grep -Fq "留在框里的话"; then
  echo "FAIL: held draft missing from composer: $pane_hold" >&2
  exit 1
fi
if printf '%s\n' "$pane_hold" | /usr/bin/grep -Fq "收到：留在框里的话"; then
  echo "FAIL: hold pressed Enter: $pane_hold" >&2
  exit 1
fi

out_retry="$(bash "$SEND_SH" captain "留在框里的话" "留在框里的话")"
first_retry="${out_retry%%[[:space:]]*}"
if [ "$first_retry" != "DELIVERED" ]; then
  echo "FAIL: retry of own draft expected DELIVERED, got: $out_retry" >&2
  exit 1
fi
pane_retry="$(fleet_tmux capture-pane -p -J -S -40 -t "=captain:")"
if ! printf '%s\n' "$pane_retry" | /usr/bin/grep -Fq "收到：留在框里的话"; then
  echo "FAIL: retry did not deliver: $pane_retry" >&2
  exit 1
fi

bash "$FLEET_TMUX_SH" stop captain
bash "$FLEET_TMUX_SH" up captain >/dev/null
wait_prompt captain
set +e
out_hold2="$(FLEET_SEND_HOLD_DRAFT=1 bash "$SEND_SH" captain "旧的一句" "旧的一句" 2>&1)"
rc_hold2=$?
set -e
if [ "$rc_hold2" -ne 2 ]; then
  echo "FAIL: second hold rc=$rc_hold2 $out_hold2" >&2
  exit 1
fi
out_replace="$(bash "$SEND_SH" captain "新的一句 KW4" KW4)"
if [ "${out_replace%%[[:space:]]*}" != "DELIVERED" ]; then
  echo "FAIL: replace own draft expected DELIVERED, got: $out_replace" >&2
  exit 1
fi
pane_replace="$(fleet_tmux capture-pane -p -J -S -40 -t "=captain:")"
if ! printf '%s\n' "$pane_replace" | /usr/bin/grep -Fq "收到：新的一句 KW4"; then
  echo "FAIL: replacement missing: $pane_replace" >&2
  exit 1
fi
if printf '%s\n' "$pane_replace" | /usr/bin/grep -Fq "收到：旧的一句"; then
  echo "FAIL: old draft was submitted: $pane_replace" >&2
  exit 1
fi

bash "$FLEET_TMUX_SH" stop captain
bash "$FLEET_TMUX_SH" up captain >/dev/null
wait_prompt captain
draft_store save captain "别的句子"
fleet_tmux send-keys -l -t "=captain:" "人在打字"
sleep 0.2
set +e
out_human2="$(bash "$SEND_SH" captain "不该碰人的字 KW5" KW5 2>&1)"
rc_human2=$?
set -e
if [ "$rc_human2" -ne 2 ] || [ "${out_human2%%[[:space:]]*}" != "COMPOSER_BUSY_ABORT" ]; then
  echo "FAIL: human draft with stale record expected busy, got $rc_human2/$out_human2" >&2
  exit 1
fi
pane_human2="$(fleet_tmux capture-pane -p -J -S -30 -t "=captain:")"
if ! printf '%s\n' "$pane_human2" | /usr/bin/grep -Fq "人在打字"; then
  echo "FAIL: human draft was deleted: $pane_human2" >&2
  exit 1
fi
if printf '%s\n' "$pane_human2" | /usr/bin/grep -Fq "收到："; then
  echo "FAIL: pressed Enter on human draft: $pane_human2" >&2
  exit 1
fi

# 7) 干活中：不允许排队就忙且不写字；允许排队就直接送进去。有人在打字时即使允许排队也不碰。
cat > "$FLEET_HOME/fleet-table.json" <<EOF
{
  "captain": {
    "name": "舰长",
    "backend": "tmux",
    "cmd": "python3 \\"$DEMO_AGENT\\" --working"
  }
}
EOF
bash "$FLEET_TMUX_SH" stop captain
bash "$FLEET_TMUX_SH" up captain >/dev/null
wait_prompt captain
set +e
out_work="$(bash "$SEND_SH" captain "干活中不该写 KW6" KW6 2>&1)"
rc_work=$?
set -e
if [ "$rc_work" -ne 2 ] || [ "${out_work%%[[:space:]]*}" != "COMPOSER_BUSY_ABORT" ]; then
  echo "FAIL: working without queue expected busy, got $rc_work/$out_work" >&2
  exit 1
fi
pane_work="$(fleet_tmux capture-pane -p -J -S -30 -t "=captain:")"
if printf '%s\n' "$pane_work" | /usr/bin/grep -Fq "干活中不该写"; then
  echo "FAIL: typed into a working composer: $pane_work" >&2
  exit 1
fi
if printf '%s\n' "$pane_work" | /usr/bin/grep -Fq "收到："; then
  echo "FAIL: submitted while working without queue: $pane_work" >&2
  exit 1
fi

out_queue="$(bash "$SEND_SH" --queue-ok captain "干活中插一句 KW7" KW7)"
if [ "${out_queue%%[[:space:]]*}" != "DELIVERED" ]; then
  echo "FAIL: working with queue expected DELIVERED, got: $out_queue" >&2
  exit 1
fi
pane_queue="$(fleet_tmux capture-pane -p -J -S -40 -t "=captain:")"
if ! printf '%s\n' "$pane_queue" | /usr/bin/grep -Fq "收到：干活中插一句 KW7"; then
  echo "FAIL: queued delivery missing: $pane_queue" >&2
  exit 1
fi

fleet_tmux send-keys -l -t "=captain:" "人还在打"
sleep 0.2
set +e
out_mix="$(bash "$SEND_SH" --queue-ok captain "不该盖住人的字 KW8" KW8 2>&1)"
rc_mix=$?
set -e
if [ "$rc_mix" -ne 2 ]; then
  echo "FAIL: working plus human draft expected busy, got $rc_mix/$out_mix" >&2
  exit 1
fi
pane_mix="$(fleet_tmux capture-pane -p -J -S -40 -t "=captain:")"
if ! printf '%s\n' "$pane_mix" | /usr/bin/grep -Fq "人还在打"; then
  echo "FAIL: human text lost while target working: $pane_mix" >&2
  exit 1
fi
if printf '%s\n' "$pane_mix" | /usr/bin/grep -Fq "不该盖住人的字"; then
  echo "FAIL: pasted over a human draft while working: $pane_mix" >&2
  exit 1
fi

# 8) 刚起的 Codex、还没绑号：草稿下面临时显示 tab to queue message，几秒后自己走掉（test_codex_queue.py
#    的 idle 夹具，经 fleet-tmux.sh 起，进程名不是 codex、名单没有 agent_session，所以取不到书签）。
#    不按 Tab、不撤稿：一条常驻连接读到这行走掉、框里还是这句，才 Enter 一次 → DELIVERED，转录恰一次。
start_codex_fixture() {
  local key="$1" hint_seconds="${2:-}"
  mkdir -p "$TMP/fix-$key" "$FLEET_HOME/.codex/sessions"
  printf 'idle\n' > "$TMP/fix-$key/mode"
  [ -z "$hint_seconds" ] || printf '%s\n' "$hint_seconds" > "$TMP/fix-$key/hint-seconds"
  local rollout="$FLEET_HOME/.codex/sessions/rollout-$key.jsonl"
  printf '{"type":"session_meta","payload":{"id":"%s","cwd":"%s"}}\n' "$key" "$TMP/fix-$key" > "$rollout"
  cat > "$FLEET_HOME/fleet-table.json" <<ROSTER
{"$key": {"name": "一次性靶子", "backend": "tmux", "vendor": "codex",
  "cmd": "exec python3 '$ROOT/scripts/tests/test_codex_queue.py' --fixture '$TMP/fix-$key' '$rollout'"}}
ROSTER
  bash "$FLEET_TMUX_SH" stop "$key"
  bash "$FLEET_TMUX_SH" up "$key" >/dev/null
  for _ in $(seq 1 50); do [ -f "$TMP/fix-$key/ready" ] && return 0; sleep 0.1; done
  echo "FAIL: Codex fixture $key did not come up" >&2
  return 1
}
fixture_count() { [ -f "$TMP/fix-$1/$2" ] && cat "$TMP/fix-$1/$2" || echo 0; }

start_codex_fixture newcodex 5
out_new="$(bash "$SEND_SH" --codex newcodex "新起首句 KW9" KW9 2>&1)"
if [ "${out_new%%[[:space:]]*}" != "DELIVERED" ]; then
  echo "FAIL: new Codex whose hint leaves expected DELIVERED, got: $out_new" >&2
  exit 1
fi
if [ "$(fixture_count newcodex enters)" != 1 ] || [ "$(fixture_count newcodex submits)" != 1 ] ||
   [ "$(fixture_count newcodex queued)" != 0 ] || [ "$(fixture_count newcodex backspaces)" != 0 ]; then
  echo "FAIL: new Codex keys: enters=$(fixture_count newcodex enters) submits=$(fixture_count newcodex submits) queued=$(fixture_count newcodex queued) backspaces=$(fixture_count newcodex backspaces)" >&2
  exit 1
fi
transcript_hits="$(/usr/bin/grep -Fc 'KW9' "$FLEET_HOME/.codex/sessions/rollout-newcodex.jsonl")"   # json escapes the Chinese; the keyword is ASCII
if [ "$transcript_hits" != 2 ]; then
  echo "FAIL: first sentence should reach the transcript once (event + mirror = 2 lines), got $transcript_hits" >&2
  exit 1
fi

# 9) 同一种靶子，提示一直不走：等到上限就只撤自己的稿，回 rc2 TARGET_STATE_UNKNOWN（调用方等就绪再投），
#    不冒称可能已送到，转录里没有这句，框里不留字。
start_codex_fixture stuckcodex
set +e
out_stuck="$(FLEET_CODEX_MARK_WAIT=1 FLEET_CODEX_WAIT=1 bash "$SEND_SH" --codex stuckcodex "提示不走 KW10" KW10 2>&1)"
rc_stuck=$?
set -e
if [ "$rc_stuck" -ne 2 ] || [ "${out_stuck%%[[:space:]]*}" != "TARGET_STATE_UNKNOWN" ]; then
  echo "FAIL: hint that stays expected 2/TARGET_STATE_UNKNOWN, got $rc_stuck/$out_stuck" >&2
  exit 1
fi
if [ "$(fixture_count stuckcodex enters)" != 0 ] || [ "$(fixture_count stuckcodex submits)" != 0 ] ||
   [ "$(fixture_count stuckcodex queued)" != 0 ]; then
  echo "FAIL: stuck hint typed a key: enters=$(fixture_count stuckcodex enters) submits=$(fixture_count stuckcodex submits) queued=$(fixture_count stuckcodex queued)" >&2
  exit 1
fi
if [ "$(fixture_count stuckcodex backspaces)" != 9 ]; then       # 提示不走 KW10 is 9 characters: our draft taken back one BSpace each
  echo "FAIL: our draft not taken back: backspaces=$(fixture_count stuckcodex backspaces)" >&2
  exit 1
fi
if /usr/bin/grep -Fq 'KW10' "$FLEET_HOME/.codex/sessions/rollout-stuckcodex.jsonl"; then
  echo "FAIL: withdrawn sentence reached the transcript" >&2
  exit 1
fi
pane_stuck="$(fleet_tmux capture-pane -p -J -t "=stuckcodex:")"
if printf '%s\n' "$pane_stuck" | /usr/bin/grep -Fq "提示不走"; then
  echo "FAIL: withdrawn draft left in the box: $pane_stuck" >&2
  exit 1
fi

python3 - "$DISPATCH_LOG" <<'PYLOG'
from pathlib import Path
import sys

rows = [line.split("\t") for line in Path(sys.argv[1]).read_text().splitlines()]
assert all(len(row) == 4 and row[2] == "tmux" for row in rows), rows
assert [row[3] for row in rows] == [
    "kw-not-in-msg", "session-not-found", "delivered", "draft-present", "delivered",
    "held-draft", "delivered", "held-draft", "delivered", "draft-present",
    "busy:WORKING", "delivered", "draft-present",
    "delivered", "busy:IDLE",
], rows
PYLOG

echo "ALL PASS"
