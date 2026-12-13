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
    FLEET_HOME="$TMP/forkhome" FLEET_TMUX_SOCKET="$TMP/forksock" bash "$FLEET_TMUX_SH" stop --all >/dev/null 2>&1 || true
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

# 7) A respawn that cannot fork leaves a live pane with pane_pid -1. Startup reports it, audits and removes
#    the session; stop removes such a session and audits it as having no process. The private server runs
#    under a process limit, and short-lived sleeps push this account past it only around the respawn.
FORK_HOME="$TMP/forkhome" FORK_SOCK="$TMP/forksock"
mkdir -p "$FORK_HOME"
user_processes() { ps -U "$(id -u)" -o pid= | wc -l | tr -d ' '; }
FORK_LIMIT=$(( $(user_processes) + 200 ))
(ulimit -u "$FORK_LIMIT"; FLEET_HOME="$FORK_HOME" FLEET_TMUX_SOCKET="$FORK_SOCK" fleet_tmux new-session -d -s holder /bin/sleep 600)
FORK_ADAPTER="$TMP/tmux-fork-adapter"
cat > "$FORK_ADAPTER" <<ADAPTER
#!/bin/bash
real="$(resolve_tmux_bin)"
case "\$*" in
  *respawn-pane*) ;;
  *) exec "\$real" "\$@" ;;
esac
hogs=()
n=\$(( $FORK_LIMIT + 40 - \$(ps -U "\$(id -u)" -o pid= | wc -l) ))
for ((; n > 0; n--)); do /bin/sleep 30 & hogs+=(\$!); done
"\$real" "\$@"; rc=\$?
kill "\${hogs[@]}" 2>/dev/null; wait 2>/dev/null
# Make the audit unwritable only after the placeholder respawn was audited.
[ -z "\${FORK_BLOCK_AUDIT:-}" ] || chmod 400 "\$FLEET_HOME/.audit/kill.log"
exit \$rc
ADAPTER
chmod 700 "$FORK_ADAPTER"
printf '{"hollow":{"name":"hollow","backend":"tmux","cmd":"exec sleep 60"}}\n' > "$FORK_HOME/fleet-table.json"
last_audit() {
  python3 -c 'import json, sys; r = json.loads(open(sys.argv[1]).read().splitlines()[-1]); print(r["action"], r["signal"], r["pids"], r.get("no_process_panes"), r["member"])' "$FORK_HOME/.audit/kill.log"
}
start_hollow() {
  if reason="$(FLEET_HOME="$FORK_HOME" FLEET_TMUX_SOCKET="$FORK_SOCK" FLEET_TMUX="$FORK_ADAPTER" FORK_BLOCK_AUDIT="${1:-}" bash "$FLEET_TMUX_SH" up hollow 2>&1)"; then
    echo "FAIL: pane without a process reported UP: $reason" >&2
    exit 1
  fi
  if [[ "$reason" != *"窗格没有进程"* ]] ||
     FLEET_TMUX_SOCKET="$FORK_SOCK" fleet_tmux has-session -t '=hollow' 2>/dev/null ||
     ! FLEET_TMUX_SOCKET="$FORK_SOCK" fleet_tmux has-session -t '=holder' 2>/dev/null; then
    echo "FAIL: pane without a process was not reported and removed: $reason" >&2
    exit 1
  fi
}
# An audit that cannot be written is reported, and the empty session is still removed.
start_hollow block-audit
if [[ "$reason" != *"开窗收壳的审计没写上"* ]] || [[ "$(last_audit)" != "respawn-pane SIGHUP ["*"] None hollow" ]]; then
  echo "FAIL: failed startup audit was not reported: $reason" >&2
  exit 1
fi
chmod 600 "$FORK_HOME/.audit/kill.log"
start_hollow
if [ "$(last_audit)" != "startup-no-process none [] 1 hollow" ]; then
  echo "FAIL: startup did not audit the removed pane without a process: $(last_audit)" >&2
  exit 1
fi

FLEET_TMUX_SOCKET="$FORK_SOCK" fleet_tmux new-session -d -s hollow /bin/sleep 600
FLEET_TMUX_SOCKET="$FORK_SOCK" "$FORK_ADAPTER" -S "$FORK_SOCK" respawn-pane -k -t '=hollow:' /bin/sleep 600 2>/dev/null || true
hollow="$(FLEET_TMUX_SOCKET="$FORK_SOCK" fleet_tmux list-panes -s -t '=hollow:' -F '#{pane_pid}|#{window_linked}|#{pane_dead}')"
if [ "$hollow" != "-1|0|0" ]; then
  echo "FAIL: fixture did not produce a pane without a process: $hollow" >&2
  exit 1
fi
if ! FLEET_HOME="$FORK_HOME" FLEET_TMUX_SOCKET="$FORK_SOCK" bash "$FLEET_TMUX_SH" stop hollow ||
   FLEET_TMUX_SOCKET="$FORK_SOCK" fleet_tmux has-session -t '=hollow' 2>/dev/null; then
  echo "FAIL: stop did not remove the pane without a process" >&2
  exit 1
fi
audit="$(last_audit)"
if [ "$audit" != "kill-session none [] 1 hollow" ]; then
  echo "FAIL: stop did not audit the pane without a process: $audit" >&2
  exit 1
fi
FLEET_HOME="$FORK_HOME" FLEET_TMUX_SOCKET="$FORK_SOCK" bash "$FLEET_TMUX_SH" stop --all >/dev/null

echo "ALL PASS"
