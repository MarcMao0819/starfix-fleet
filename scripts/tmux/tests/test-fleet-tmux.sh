#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
FLEET_TMUX_SH="$ROOT/scripts/tmux/fleet-tmux.sh"
DEMO_AGENT="$ROOT/scripts/tmux/demo-agent.py"
source "$ROOT/scripts/tmux/lib.sh"

TMP="$(mktemp -d)"
cleanup() {
  if [ -f "$FLEET_TMUX_SH" ]; then
    FLEET_HOME="$TMP/home" FLEET_TMUX_SOCKET="$TMP/sock" bash "$FLEET_TMUX_SH" stop --all >/dev/null 2>&1 || true
    FLEET_HOME="$TMP/loginhome" FLEET_TMUX_SOCKET="$TMP/loginsock" bash "$FLEET_TMUX_SH" stop --all >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

mkdir -p "$TMP/home"
export FLEET_HOME="$TMP/home"
export FLEET_TMUX_SOCKET="$TMP/sock"
unset FLEET_TABLE

# 1) 没设 FLEET_HOME 时退出码 2
set +e
(unset FLEET_HOME; bash "$FLEET_TMUX_SH" up >/dev/null 2>&1)
rc=$?
set -e
if [ "$rc" -ne 2 ]; then
  echo "FAIL: expected exit 2 without FLEET_HOME, got $rc" >&2
  exit 1
fi

# 2) 空的 fleet-table.json ({}) 时 up 输出 NO_TMUX_ROWS，退出码 0
printf '{}\n' > "$FLEET_HOME/fleet-table.json"
out_empty="$(bash "$FLEET_TMUX_SH" up)"
if [ "$out_empty" != "NO_TMUX_ROWS" ]; then
  echo "FAIL: expected NO_TMUX_ROWS, got: $out_empty" >&2
  exit 1
fi

# 3) 单独启动、指定 cwd、批量启动和停止
WORK_DIR="$TMP/crew work"
mkdir -p "$WORK_DIR"
cat > "$FLEET_HOME/fleet-table.json" <<EOF
{
  "_说明": "测试用清单",
  "captain": {
    "name": "舰长",
    "backend": "tmux",
    "cmd": "python3 \"$DEMO_AGENT\""
  },
  "crew-a": {
    "name": "舰员甲",
    "backend": "tmux",
    "cwd": "$WORK_DIR",
    "cmd": "python3 \"$DEMO_AGENT\""
  },
  "legacy-iterm": {
    "name": "舰员乙",
    "cmd": "python3 \"$DEMO_AGENT\""
  }
}
EOF

out_up1="$(bash "$FLEET_TMUX_SH" up crew-a)"
expected_up1='UP crew-a'
if [ "$out_up1" != "$expected_up1" ]; then
  echo "FAIL: first up mismatch: $out_up1" >&2
  exit 1
fi

out_single="$(bash "$FLEET_TMUX_SH" ls)"
if [ "$out_single" != $'captain\tdead\ncrew-a\talive' ]; then
  echo "FAIL: isolated up started an unexpected session: $out_single" >&2
  exit 1
fi
if [ "$(fleet_tmux display-message -p -t '=crew-a:' '#{pane_current_path}')" != "$(cd "$WORK_DIR" && pwd -P)" ]; then
  echo "FAIL: crew-a did not start in its configured cwd" >&2
  exit 1
fi
if fleet_tmux show-options -p -t '=crew-a:' | grep -q '^remain-on-exit'; then
  echo "FAIL: live pane retained a startup override" >&2
  exit 1
fi
python3 "$ROOT/scripts/fleet-member.py" add --key early --name early --role captain \
  --cmd 'echo first; echo TEST_API_KEY=fixture; echo second >&2; exit 3' >/dev/null
if reason="$(bash "$FLEET_TMUX_SH" up early 2>&1)"; then
  echo "FAIL: dead pane reported UP" >&2
  exit 1
fi
if [ "$reason" != $'成员 early 启动后退出（退出码 3）\nfirst\n[凭据已隐藏]\nsecond' ] || fleet_tmux has-session -t '=early' 2>/dev/null; then
  echo "FAIL: failed pane diagnostics or cleanup: $reason" >&2
  exit 1
fi
python3 "$ROOT/scripts/fleet-member.py" remove early >/dev/null

out_targeted="$(bash "$FLEET_TMUX_SH" up crew-a captain)"
if [ "$out_targeted" != $'SKIP crew-a\nUP captain' ]; then
  echo "FAIL: targeted up mismatch: $out_targeted" >&2
  exit 1
fi

start_cmd="$(fleet_tmux list-panes -t "=captain:" -F '#{pane_start_command}')"
case "$start_cmd" in
  *-lc*) ;;
  *)
    echo "FAIL: expected -lc in pane_start_command, got: $start_cmd" >&2
    exit 1
    ;;
esac

out_up2="$(bash "$FLEET_TMUX_SH" up)"
expected_up2=$'SKIP captain\nSKIP crew-a'
if [ "$out_up2" != "$expected_up2" ]; then
  echo "FAIL: second up mismatch: $out_up2" >&2
  exit 1
fi

out_ls1="$(bash "$FLEET_TMUX_SH" ls)"
expected_ls1=$'captain\talive\ncrew-a\talive'
if [ "$out_ls1" != "$expected_ls1" ]; then
  echo "FAIL: ls before stop mismatch: $out_ls1" >&2
  exit 1
fi
if printf '%s\n' "$out_ls1" | /usr/bin/grep -q "legacy-iterm"; then
  echo "FAIL: non-tmux row appeared in ls" >&2
  exit 1
fi

bash "$FLEET_TMUX_SH" stop crew-a
out_ls2="$(bash "$FLEET_TMUX_SH" ls)"
expected_ls2=$'captain\talive\ncrew-a\tdead'
if [ "$out_ls2" != "$expected_ls2" ]; then
  echo "FAIL: ls after stop mismatch: $out_ls2" >&2
  exit 1
fi

# A registered alias is resolved to the exact session for status and stop.
python3 "$ROOT/scripts/fleet-member.py" add --key crew-live --name "现场舰员" \
  --role crew --captain captain --attach captain-live >/dev/null && {
  echo "FAIL: accepted an attachment to a missing session" >&2
  exit 1
}
fleet_tmux new-session -d -s captain-live "${SHELL:-/bin/zsh}" -lc "python3 \"$DEMO_AGENT\""
FLEET_SEND_WAIT=5 python3 "$ROOT/scripts/fleet-member.py" add --key crew-live --name "现场舰员" \
  --role crew --captain captain --attach captain-live --start --brief "核对样例"
if [[ "$(bash "$FLEET_TMUX_SH" ls)" != *$'crew-live\talive' ]]; then
  echo "FAIL: attached session did not appear alive" >&2
  exit 1
fi
python3 "$ROOT/scripts/fleet-member.py" remove crew-live --stop
if fleet_tmux has-session -t '=captain-live' 2>/dev/null || ! fleet_tmux has-session -t '=captain' 2>/dev/null; then
  echo "FAIL: stopping the alias affected the wrong session" >&2
  exit 1
fi

# 4) 低 PATH 环境（模拟访达打开程序）下用登录 shell 起会话，能找到命令路径
mkdir -p "$TMP/loginhome"
PY_PATH_OUT="$TMP/py-path.txt"
cat > "$TMP/loginhome/fleet-table.json" <<EOF
{
  "probe": {
    "name": "探针",
    "backend": "tmux",
    "cmd": "command -v python3 > \"$PY_PATH_OUT\"; exec sleep 60"
  }
}
EOF

if [ -n "${FLEET_TMUX:-}" ]; then
  env -i HOME="$HOME" PATH=/usr/bin:/bin \
    FLEET_HOME="$TMP/loginhome" \
    FLEET_TMUX_SOCKET="$TMP/loginsock" \
    FLEET_TMUX="$FLEET_TMUX" \
    bash "$FLEET_TMUX_SH" up >/dev/null
else
  env -i HOME="$HOME" PATH=/usr/bin:/bin \
    FLEET_HOME="$TMP/loginhome" \
    FLEET_TMUX_SOCKET="$TMP/loginsock" \
    bash "$FLEET_TMUX_SH" up >/dev/null
fi

for _ in $(seq 1 50); do
  if [ -s "$PY_PATH_OUT" ]; then
    break
  fi
  sleep 0.1
done

py_found="$(tr -d '\r\n' < "$PY_PATH_OUT" 2>/dev/null || true)"
case "$py_found" in
  /*python3*) ;;
  *)
    echo "FAIL: expected python3 path in $PY_PATH_OUT, got: '$py_found'" >&2
    exit 1
    ;;
esac


# 5) A 600 env_file is loaded as literal data only inside the new pane.
ENV_FILE="$TMP/example env"
ENV_OUT="$TMP/env.out"
MARK="$TMP/should-not-be-created"
(
  umask 077
  printf 'FLEET_TEST_ACCOUNT=%s\n' 'account with space=literal'
  printf 'FLEET_TEST_LITERAL=$(touch %s)\n' "$MARK"
) > "$ENV_FILE"
chmod 600 "$ENV_FILE"
python3 "$ROOT/scripts/fleet-member.py" add --key env-check --name "环境验证" --role captain \
  --env-file "$ENV_FILE" --cmd="printf '%s\n%s\n' \"\$FLEET_TEST_ACCOUNT\" \"\$FLEET_TEST_LITERAL\" > \"$ENV_OUT\"; exec sleep 60"
chmod 644 "$ENV_FILE"
if bash "$FLEET_TMUX_SH" up env-check || fleet_tmux has-session -t '=env-check' 2>/dev/null; then
  echo "FAIL: accepted env_file with permissions other than 600" >&2
  exit 1
fi
chmod 600 "$ENV_FILE"
bash "$FLEET_TMUX_SH" up env-check
for _ in $(seq 1 50); do
  [ ! -s "$ENV_OUT" ] || break
  sleep 0.1
done
expected="$(printf 'account with space=literal\n$(touch %s)' "$MARK")"
if [ "$(cat "$ENV_OUT")" != "$expected" ] || [ -e "$MARK" ]; then
  echo "FAIL: env_file did not enter the pane as literal data" >&2
  exit 1
fi

# 6) Newly created sessions configure full session name display in tmux status bar.
left_len="$(fleet_tmux show-options -v -t '=env-check:' status-left-length)"
left_fmt="$(fleet_tmux show-options -v -t '=env-check:' status-left)"
if [ "$left_len" != "40" ] || [ "$left_fmt" != "[#{session_name}] " ]; then
  echo "FAIL: expected status-left-length=40 and full session_name format, got len='$left_len' fmt='$left_fmt'" >&2
  exit 1
fi

echo "ALL PASS"
