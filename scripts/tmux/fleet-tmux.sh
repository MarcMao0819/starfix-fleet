#!/bin/bash
# fleet-tmux.sh —— 按 $FLEET_HOME/fleet-table.json 起停、查看、接入 tmux 会话。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
source "$SCRIPT_DIR/lib.sh"

if [ -z "${FLEET_HOME:-}" ]; then
  echo "缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md" >&2
  exit 2
fi

ACTION="${1:-}"
if [ -n "$ACTION" ]; then
  shift
fi

read_row() {
  IFS= read -r -d '' key && IFS= read -r -d '' session &&
    IFS= read -r -d '' cmd && IFS= read -r -d '' cwd &&
    IFS= read -r -d '' env_file && IFS= read -r -d '' import_token && IFS= read -r -d '' direct_id
}

session_for() {
  local target="$1" key session cmd cwd env_file import_token direct_id
  while read_row; do
    if [ "$key" = "$target" ]; then
      printf '%s' "$session"
      return
    fi
  done < <(fleet_rows)
  # 允许直接接入或停止已知会话，即使它尚未登记。
  printf '%s' "$target"
}

tmux_command() {
  # if-shell takes a tmux command string. Quote each argument for its parser.
  local arg separator="" quote="'" escaped="'\\''"
  for arg in "$@"; do
    printf "%s'%s'" "$separator" "${arg//$quote/$escaped}"
    separator=" "
  done
}

start_one() {
  local key="$1" session="$2" cmd="$3" cwd="$4" env_file="$5" pending="$6" direct_id="$7" all="${8:-}"
  local outcome check status signal empty launched=0 started=""
  local pane=("${SHELL:-/bin/zsh}" -lc "$cmd")
  local options=()
  if [ "$pending" != "$REQUEST_TOKEN" ]; then
    if [ "$all" = "all" ]; then
      echo "SKIP $key"
      return
    fi
    echo "接管登记的所有者不匹配：$key" >&2
    return 3
  fi
  if [ -n "$pending" ]; then
    options=(-e "FLEET_IMPORT_TOKEN=$pending" -e "FLEET_MEMBER_KEY=$key" -e "FLEET_HOME=$FLEET_HOME")
  fi
  if [ -n "$direct_id" ]; then
    local table_env
    table_env="$(fleet_table_env fleet-tmux.start_one)" || return 4
    options+=(-e "FLEET_DIRECT_ID=$direct_id" -e "FLEET_MEMBER_KEY=$key" -e "FLEET_HOME=$FLEET_HOME"
              -e "FLEET_TABLE=${table_env%.}"
              -e "FLEET_TMUX_SOCKET=${FLEET_TMUX_SOCKET:-}" -e "FLEET_CLAUDE_RESUMED_FROM=")
  fi
  if fleet_tmux has-session -t "=$session" </dev/null 2>/dev/null; then
    echo "SKIP $key"
    return
  fi
  if [ -z "${cmd//[[:space:]]/}" ]; then
    if [ "$all" = "all" ]; then
      # 仅登记的会话不由 up 全量重建。
      echo "SKIP $key"
      return
    fi
    echo "登记的 tmux 会话未运行：${session}（${key}）" >&2
    return 3
  fi
  if [ -z "$cwd" ]; then
    cwd="$FLEET_HOME"
    mkdir -p "$cwd"
  else
    case "$cwd" in
      '~') cwd="$HOME" ;;
      '~/'*) cwd="$HOME/${cwd:2}" ;;
      /*) ;;
      *) cwd="$FLEET_HOME/$cwd" ;;
    esac
    if [ ! -d "$cwd" ]; then
      echo "工作目录不存在：${cwd}（${key}）" >&2
      return 3
    fi
  fi
  if [ -n "$env_file" ]; then
    python3 "$SCRIPT_DIR/env-file.py" check "$env_file"
    pane=(python3 "$SCRIPT_DIR/env-file.py" run "$env_file" "${pane[@]}")
  fi
  # An existing server can still have another agent's environment. Clean it
  # before loading the member's env_file or evaluating its shell command.
  pane=(python3 "$SCRIPT_DIR/launch_env.py" "${pane[@]}")

  # The placeholder keeps an immediate member exit from racing option setup.
  local snapshot identity='^([1-9][0-9]*)\|(\$[0-9]+)\|(%[0-9]+)\|([1-9][0-9]*)\|0\|0$'
  snapshot="$(fleet_tmux new-session -d -P \
    -F '#{pid}|#{session_id}|#{pane_id}|#{pane_pid}|#{window_linked}|#{pane_dead}' \
    -s "$session" -c "$cwd" ${options[@]+"${options[@]}"} /bin/sleep 60 \; \
    set-option -p -t "=$session:" remain-on-exit off </dev/null)"
  if [[ ! "$snapshot" =~ $identity ]]; then
    echo "tmux 未确认已创建会话：${session}（${key}）" >&2
    return 3
  fi
  local server="${BASH_REMATCH[1]}" sid="${BASH_REMATCH[2]}"
  local pane_id="${BASH_REMATCH[3]}" pane_pid="${BASH_REMATCH[4]}" guard launch
  if ! printf '%s|0|0\n' "$pane_pid" | python3 -B "$SCRIPT_DIR/../lib/kill_audit.py" "$0" respawn-pane "$key"; then
    return 3
  fi

  # Bind tmux IDs before the delay. All commands run on this server connection,
  # including cleanup if the name is reused or the server is stopped externally.
  # Double hashes leave the dead/status formats to be evaluated after the wait.
  check="run-shell -d 2 ; if-shell -F -t #{pane_id} '##{pane_dead}' {
    display-message -p -t #{pane_id} '##{pane_dead_status}:##{pane_dead_signal}'
    capture-pane -p -J -S -60 -t #{pane_id}
    kill-session -t '#{session_id}'
  } {
    set-option -up -t #{pane_id} remain-on-exit
    set-option -up -t #{pane_id} remain-on-exit-format
    display-message -p alive
  }"
  guard="#{&&:#{==:#{pid},$server},#{&&:#{==:#{session_id},$sid},#{==:#{pane_pid},$pane_pid}}}"
  guard="#{&&:$guard,#{&&:#{==:#{window_linked},0},#{==:#{pane_dead},0}}}"
  launch="$(tmux_command set-option -p -t "$pane_id" remain-on-exit-format '')"
  launch+=" ; $(tmux_command set-option -p -t "$pane_id" remain-on-exit on)"
  launch+=" ; $(tmux_command set-option -t "$sid" status-left '[#{session_name}] ')"
  launch+=" ; $(tmux_command set-option -t "$sid" status-left-length 40)"
  launch+=" ; $(tmux_command set-option -t "$sid" status-right '#{?#{e|>=:#{client_width},76},"#{=18:pane_title}" %H:%M,%H:%M}')"
  launch+=" ; $(tmux_command set-option -t "$sid" status-right-length 32)"
  launch+=" ; $(tmux_command respawn-pane -k -t "$pane_id" -c "$cwd" "${pane[@]}")"
  if [ -n "$RESTORE_UP" ]; then
    # 在同一条连接上立即取新进程的身份，不能等核实失败后再按名字找。
    launch+=" ; $(tmux_command display-message -p -t "$pane_id" '#{pid}|#{session_id}|#{pane_id}|#{pane_pid}')"
  fi
  launch+=" ; $(tmux_command run-shell -t "$pane_id" -C "$check")"
  outcome="$(fleet_tmux if-shell -F -t "$pane_id" "$guard" "$launch" </dev/null)" || launched=$?
  if [ -n "$RESTORE_UP" ] && [[ "$outcome" == "$server|$sid|$pane_id|"*$'\n'* ]]; then
    started="${outcome%%$'\n'*}"
    outcome="${outcome#*$'\n'}"
  fi
  if [ "$launched" -eq 0 ] && [ "$outcome" = alive ]; then
    echo "UP $key"
    if [ -n "$started" ]; then
      echo "STARTED $started"
    fi
    return
  fi
  # A respawn that could not fork leaves a live pane with pane_pid -1 and no process. Audit and remove
  # that session; a failed audit write is reported but never keeps the empty session.
  empty="#{&&:#{==:#{pid},$server},#{&&:#{==:#{session_id},$sid},#{e|<=:#{pane_pid},0}}}"
  empty="#{&&:$empty,#{&&:#{==:#{window_linked},0},#{==:#{pane_dead},0}}}"
  snapshot="$(fleet_tmux if-shell -F -t "$pane_id" "$empty" \
    "display-message -p -t '$pane_id' '#{pane_pid}|#{window_linked}|#{pane_dead}'" </dev/null 2>/dev/null)" || snapshot=""
  if [ -n "$snapshot" ]; then
    if ! printf '%s\n' "$snapshot" | python3 -B "$SCRIPT_DIR/../lib/kill_audit.py" "$0" startup-no-process "$key"; then
      echo "开窗收壳的审计没写上，照旧收掉会话：${session}（${key}）" >&2
    fi
    if [ "$(fleet_tmux if-shell -F -t "$pane_id" "$empty" "display-message -p no-process ; kill-session -t '$sid'" </dev/null 2>/dev/null)" = no-process ]; then
      echo "成员 $key 启动失败：窗格没有进程（pane_pid ≤ 0），已收掉会话 ${session}" >&2
      return 3
    fi
  fi
  if [ "$launched" -ne 0 ]; then
    return "$launched"
  fi
  if [ -z "$outcome" ]; then
    echo "tmux 未确认已创建会话：${session}（${key}）" >&2
    return 3
  fi
  IFS=: read -r status signal <<< "$outcome"
  if [ -n "$signal" ]; then
    status="$((128 + $(kill -l "$signal")))，信号 $signal"
  fi
  echo "成员 $key 启动后退出（退出码 ${status:-未知}）" >&2
  printf '%s\n' "$outcome" | awk '
    NR == 1 || /^[[:space:]]*$/ { next }
    tolower($0) ~ /(token|password|secret|api[_-]?key|authorization)[" ]*[=:]|bearer[[:space:]]+|sk-[a-z0-9_-]{12,}/ {
      print "[凭据已隐藏]"; next
    }
    { print }
  ' | tail -n 6 >&2
  return 3
}

case "$ACTION" in
  resume-all)
    exec python3 "$SCRIPT_DIR/../fleet-member.py" resume-all
    ;;
  restore)
    exec python3 "$SCRIPT_DIR/member_restore.py" --entry app "$@"
    ;;
  up)
    REQUEST_TOKEN=""
    RESTORE_UP=""
    start_table=""
    if [ "${1:-}" = "--restore" ]; then
      [ "$#" -eq 2 ] || exit 3
      RESTORE_UP=1
      shift
    elif [ "${1:-}" = "--import-token" ]; then
      REQUEST_TOKEN="${2:?缺少接管标识}"
      shift 2
      if [ "${1:-}" = "--import-table" ]; then
        start_table="${2:?缺少接管清单}"
        shift 2
      fi
      [ "$#" -eq 1 ] || exit 3
    fi
    keys=() sessions=() commands=() directories=() env_files=() tokens=() direct_ids=()
    count=0
    while read_row; do
      keys+=("$key")
      sessions+=("$session")
      commands+=("$cmd")
      directories+=("$cwd")
      env_files+=("$env_file")
      tokens+=("$import_token")
      direct_ids+=("$direct_id")
      count=$((count + 1))
    done < <(fleet_rows "$start_table" "$RESTORE_UP")
    if [ "$#" -eq 0 ]; then
      if [ "$count" -eq 0 ]; then
        echo "NO_TMUX_ROWS"
      fi
      for ((i = 0; i < count; i++)); do
        start_one "${keys[i]}" "${sessions[i]}" "${commands[i]}" "${directories[i]}" "${env_files[i]}" "${tokens[i]}" "${direct_ids[i]}" all
      done
    else
      for target in "$@"; do
        for ((i = 0; i < count; i++)); do
          if [ "${keys[i]}" = "$target" ]; then
            break
          fi
        done
        if [ "$i" -eq "$count" ]; then
          echo "清单里没有名为 $target 的 tmux 成员" >&2
          exit 3
        fi
        start_one "${keys[i]}" "${sessions[i]}" "${commands[i]}" "${directories[i]}" "${env_files[i]}" "${tokens[i]}" "${direct_ids[i]}"
      done
    fi
    ;;
  ls)
    while read_row; do
      if fleet_tmux has-session -t "=$session" </dev/null 2>/dev/null; then
        printf '%s\talive\n' "$key"
      else
        printf '%s\tdead\n' "$key"
      fi
    done < <(fleet_rows)
    ;;
  attach)
    target="${1:-}"
    if [ -z "$target" ]; then
      echo "用法：$0 attach <会话键>" >&2
      exit 3
    fi
    session="$(session_for "$target")"
    fleet_tmux set-option -t "=${session}:" status-left '[#{session_name}] ' \; \
      set-option -t "=${session}:" status-left-length 40 \; \
      set-option -t "=${session}:" status-right '#{?#{e|>=:#{client_width},76},"#{=18:pane_title}" %H:%M,%H:%M}' \; \
      set-option -t "=${session}:" status-right-length 32 </dev/null 2>/dev/null || true
    bin="$(resolve_tmux_bin)" || exit $?
    if [ -n "${FLEET_TMUX_SOCKET:-}" ]; then
      exec "$bin" -S "$FLEET_TMUX_SOCKET" attach-session -t "=$session"
    else
      exec "$bin" -L fleet attach-session -t "=$session"
    fi
    ;;
  stop)
    member=""
    if [ "$#" -eq 1 ] && [ "$1" = "--all" ]; then
      action=kill-server
      inventory=(-a)
    else
      if [ "${1:-}" = "--" ]; then
        shift
      fi
      if [ "$#" -ne 1 ] || [ -z "$1" ]; then
        echo "用法：$0 stop [--] <会话键> | stop --all" >&2
        exit 3
      fi
      member="$1"
      session="$(session_for "$member")"
      action=kill-session
      inventory=(-s -t "=$session:")
    fi
    if ! panes="$(LC_ALL=C fleet_tmux list-panes "${inventory[@]}" -F '#{pane_pid}|#{window_linked}|#{pane_dead}' 2>&1)"; then
      if [[ "$panes" != *$'\n'* ]]; then
        case "$panes" in
          "no server running on "* | "error connecting to "*" (No such file or directory)") exit 0 ;;
          "can't find session: ${session:-}") [ "$action" != kill-session ] || exit 0 ;;
        esac
      fi
      echo "无法核实 tmux 目标窗格" >&2
      exit 3
    fi
    if ! printf '%s\n' "$panes" | python3 -B "$SCRIPT_DIR/../lib/kill_audit.py" "$0" "$action" "$member"; then
      exit 3
    fi
    if [ "$action" = kill-server ]; then
      fleet_tmux kill-server 2>/dev/null || true
      exit 0
    fi
    if error="$(LC_ALL=C fleet_tmux kill-session -t "=$session" 2>&1)"; then
      exit 0
    fi
    case "$error" in
      "can't find session:"* | "no server running"* | *"No such file or directory)"*) ;;
      *) printf '%s\n' "$error" >&2; exit 3 ;;
    esac
    ;;
  *)
    echo "用法：$0 up [键...] | restore <键> | resume-all | ls | attach <键> | stop [--] <键> | stop --all" >&2
    exit 3
    ;;
esac
