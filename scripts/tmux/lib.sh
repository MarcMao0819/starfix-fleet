#!/bin/bash
# lib.sh —— tmux 路径、专用套接字与 fleet-table.json 读取公共函数。

resolve_tmux_bin() {
  if [ -n "${FLEET_TMUX:-}" ]; then
    if [ -x "$FLEET_TMUX" ]; then
      printf '%s\n' "$FLEET_TMUX"
      return 0
    fi
    echo "找不到指定的 tmux 可执行文件：$FLEET_TMUX" >&2
    return 2
  fi
  if command -v tmux >/dev/null 2>&1; then
    command -v tmux
    return 0
  fi
  local cand
  for cand in /opt/homebrew/bin/tmux /usr/local/bin/tmux; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  echo "找不到 tmux，请先安装（如 brew install tmux）或设置 FLEET_TMUX" >&2
  return 2
}

fleet_tmux() {
  local bin
  bin="$(resolve_tmux_bin)" || return $?
  local client=("$bin")
  if [ "${1:-}" = new-session ]; then
    # This client may be the process that starts the server.
    # Strip TMUX/TMUX_PANE so chained commands never target the calling agent's pane.
    client=(env -u TMUX -u TMUX_PANE python3 "${BASH_SOURCE[0]%/*}/launch_env.py" "$bin")
  fi
  if [ -n "${FLEET_TMUX_SOCKET:-}" ]; then
    "${client[@]}" -S "$FLEET_TMUX_SOCKET" "$@"
  else
    "${client[@]}" -L fleet "$@"
  fi
}

# Return the checked path with a trailing dot to preserve trailing newlines through command substitution.
fleet_roster_path() {
  python3 -B "${BASH_SOURCE[0]%/*}/../lib/isolation_guard.py" roster-path "$1" "$2" && printf '.'
}

# Check the configured table and any fallback before passing either to a reader or a started member.
fleet_table_env() {
  if [ -n "${FLEET_TABLE:-}" ] &&
     fleet_roster_path "$1" "$FLEET_TABLE"; then
    return 0
  fi
  fleet_roster_path "$1" "$FLEET_HOME/fleet-table.json"
}

fleet_rows() {
  local roster_env table
  [ -n "${FLEET_HOME:-}" ] || return 0
  if [ -n "${1:-}" ]; then
    table="$(fleet_roster_path tmux/lib.sh.fleet_rows "$1")" || return 0
  fi
  roster_env="$(fleet_table_env tmux/lib.sh.fleet_rows)" || return 0
  table="${table:-$roster_env}"
  [ -f "${table%.}" ] || return 0
  FLEET_TABLE="${roster_env%.}" python3 - "${table%.}" "${BASH_SOURCE[0]%/*}/member_launch.py" <<'PY'
import json, os, sys, shlex
from pathlib import Path

path = sys.argv[1]
try:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
except Exception:
    sys.exit(0)

if not isinstance(data, dict):
    sys.exit(0)

for key, val in data.items():
    if not isinstance(key, str) or not key or key.startswith("_"):
        continue
    if not isinstance(val, dict):
        continue
    if val.get("backend") != "tmux":
        continue
    cmd = val.get("cmd") or ""
    session = val.get("session") or ""
    direct_id = val.get("direct_id") or ""
    if direct_id and val.get("vendor") == "claude" and "resume_argv" not in val:
        sys.path.insert(0, str(Path(sys.argv[2]).resolve().parents[1]))
        from fleet_roster import launch_words
        from tmux.session_binding import hook_settings
        words = launch_words(cmd)
        if words and not any(w.partition("=")[0] == "--settings" for w in words):
            cmd = cmd.rstrip().removesuffix(";") + " --settings " + shlex.quote(hook_settings())
    if "resume_argv" in val:
        argv = val["resume_argv"]
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) and "\0" not in arg for arg in argv):
            continue
        home = os.environ["FLEET_HOME"]
        credentials = ["FLEET_LOAD_MINIMAX_KEY=1"] if val.get("minimax_key_file") else []
        cmd = shlex.join(["env", *credentials, "FLEET_HOME=" + home, "FLEET_MEMBER_KEY=" + key,
                          "FLEET_TMUX_SOCKET=" + os.environ.get("FLEET_TMUX_SOCKET", ""),
                          "FLEET_TABLE=" + (os.environ.get("FLEET_TABLE") or os.path.join(home, "fleet-table.json")),
                          sys.executable, sys.argv[2], val.get("seat", ""), *argv])
    elif val.get("seat") in ("main", "pro") and cmd.strip():
        try:
            words = shlex.split(cmd)
        except ValueError:
            words = []
        if words and Path(words[0]).name == "claude":
            home = os.environ["FLEET_HOME"]
            cmd = shlex.join(["env", "FLEET_HOME=" + home, "FLEET_MEMBER_KEY=" + key,
                              "FLEET_TMUX_SOCKET=" + os.environ.get("FLEET_TMUX_SOCKET", ""),
                              "FLEET_TABLE=" + (os.environ.get("FLEET_TABLE") or os.path.join(home, "fleet-table.json")),
                              sys.executable, sys.argv[2], "--new", val["seat"], *words])
    elif val.get("minimax_key_file") is True and cmd.strip():
        try:
            words = shlex.split(cmd)
        except ValueError:
            words = []
        if words and Path(words[0]).name == "codex":
            home = os.environ["FLEET_HOME"]
            cmd = shlex.join(["env", "FLEET_LOAD_MINIMAX_KEY=1", "FLEET_HOME=" + home, "FLEET_MEMBER_KEY=" + key,
                              "FLEET_TMUX_SOCKET=" + os.environ.get("FLEET_TMUX_SOCKET", ""),
                              "FLEET_TABLE=" + (os.environ.get("FLEET_TABLE") or os.path.join(home, "fleet-table.json")),
                              sys.executable, sys.argv[2], "--new", "codex", *words])
    cwd = val.get("cwd") or ""
    env_file = val.get("env_file") or ""
    import_token = val.get("import_token") or ""
    if not all(isinstance(field, str) and "\0" not in field for field in (key, session, cmd, cwd, env_file, import_token, direct_id)):
        continue
    if not cmd.strip() and not session:
        continue
    # NUL delimiters preserve empty fields, spaces, tabs, and multiline shell commands.
    for field in (key, session or key, cmd, cwd, env_file, import_token, direct_id):
        sys.stdout.buffer.write(field.encode("utf-8") + b"\0")
PY
}
