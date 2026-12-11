#!/bin/bash
# 发版前真机冒烟的起包入口：在本轮演示实例里起程序包；第 6 项只给登记过的那一个 iTerm 靶子开白名单。
# 用法：rsmoke-app.sh <Starfix.app> [<iTerm 靶子会话号>]
# 先照冒烟规矩建好 iTerm 专窗，把它的完整会话号按 backend=iterm 登记进 $FLEET_HOME/fleet-table.json，再起包。
# 白名单 FLEET_TEST_ITERM_ALLOW 只设给这一个程序进程：程序退出就跟着没了，脚本收尾再清一次。
set -euo pipefail

GUARD="$(cd "$(dirname "$0")/../../.." && pwd)/scripts/lib/isolation_guard.py"
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || [[ "$1" == -* ]]; then
  echo "用法：rsmoke-app.sh <Starfix.app> [<iTerm 靶子会话号>]" >&2
  exit 2
fi
BIN="$1/Contents/MacOS/FleetApp"
SID="${2:-}"
unset FLEET_TEST_ITERM_ALLOW TMUX TMUX_PANE
if [ ! -x "$BIN" ]; then
  echo "找不到程序：$BIN" >&2
  exit 2
fi
case "${FLEET_PREFERENCES_SUITE:-}" in
  RSMOKE-*) ;;
  *) echo "FLEET_PREFERENCES_SUITE 要以 RSMOKE- 开头" >&2; exit 2 ;;
esac
if [ -z "${FLEET_HOME:-}" ] || ! env -u FLEET_TEST_ISOLATED python3 -B "$GUARD" is-test; then
  echo "演示实例的 FLEET_HOME 必须在临时目录下" >&2
  exit 2
fi
export FLEET_TABLE="$FLEET_HOME/fleet-table.json" DISPATCH_LOG="$FLEET_HOME/dispatch.log"

status=0
if [ -n "$SID" ]; then
  if ! FLEET_TEST_ITERM_ALLOW="$SID" python3 -B "$GUARD" iterm rsmoke-app.sh "$SID"; then
    echo "白名单不成立：会话号要恰好一个、登记在本实例名册里、且不在正式名册里" >&2
    exit 2
  fi
  FLEET_TEST_ITERM_ALLOW="$SID" "$BIN" || status=$?
else
  "$BIN" || status=$?
fi
unset FLEET_TEST_ITERM_ALLOW
echo "程序已退出（退出码 ${status}），iTerm 白名单已清"
exit "$status"
