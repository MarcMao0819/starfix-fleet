#!/bin/bash
# 在指定的 WSL 发行版里调用 tmux。没写发行版就停，不猜。
set -euo pipefail
distro="${FLEET_WSL_DISTRO:-}"
if [ -z "$distro" ]; then
  echo "没有指定 WSL 发行版。舰员要跑在 WSL 的 tmux 里，或改用 WezTerm。" >&2
  exit 2
fi
case "$distro" in
  *[!A-Za-z0-9_.-]*)
    echo "WSL 发行版名不对" >&2
    exit 2
    ;;
esac
exec wsl.exe -d "$distro" -- tmux "$@"
