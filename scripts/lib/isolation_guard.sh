#!/bin/bash
# isolation_guard.sh —— 测试实例投递闸的 shell 入口。判法只有 isolation_guard.py 一份，这里只调它。
# 返回 0 = 放行；其它 = 拒投（isolation_guard.py 已往 stderr 打了 TEST_ISOLATION_BLOCKED 那一行）。

fleet_isolation_guard() {
  python3 -B "${BASH_SOURCE[0]%/*}/isolation_guard.py" "$@"
}

# 0 = 测试实例
fleet_is_test_instance() {
  fleet_isolation_guard is-test
}

# 用法：fleet_tmux_guard <出口> <目标>。测试实例输出已核准的 -S 路径，正式实例输出为空。
fleet_tmux_guard() {
  if [ -n "${FLEET_TMUX_SOCKET:-}" ]; then
    fleet_isolation_guard tmux-resolve "$1" "$2" -S "$FLEET_TMUX_SOCKET"
  else
    fleet_isolation_guard tmux-resolve "$1" "$2" -L fleet
  fi
}
