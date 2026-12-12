#!/bin/bash
set -euo pipefail

MAC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$MAC_DIR"

EXTRA=()
if [ -n "${SWIFT_EXTRA_FLAGS:-}" ]; then
  read -r -a EXTRA <<< "$SWIFT_EXTRA_FLAGS"
fi

# 共享 SwiftPM 缓存：新工位、临时构建目录都从这里取依赖，不再各自联网拉。
# 调用方在 SWIFT_EXTRA_FLAGS 或参数里自己给了 --cache-path，就以调用方为准。
SWIFTPM_CACHE="${STARFIX_SWIFTPM_CACHE:-$HOME/.cache/starfix-swiftpm}"
has_cache_path() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      --cache-path|--cache-path=*) return 0 ;;
    esac
  done
  return 1
}
CACHE_ARGS=()
if ! has_cache_path ${EXTRA[@]+"${EXTRA[@]}"} "$@"; then
  mkdir -p "$SWIFTPM_CACHE"
  CACHE_ARGS=(--cache-path "$SWIFTPM_CACHE")
fi

DEV_DIR="$(xcode-select -p 2>/dev/null || true)"
F="/Library/Developer/CommandLineTools/Library/Developer/Frameworks"
L="/Library/Developer/CommandLineTools/Library/Developer/usr/lib"
P="/Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing"
TESTING_PLUGIN_ARGS=()
if [ -d "$P" ]; then
  TESTING_PLUGIN_ARGS=(-Xswiftc -plugin-path -Xswiftc "$P")
fi

export FLEET_TEST_QUIET_WINDOWS=1
# 测试实例：投递总闸据此拒投 iTerm、只许投本测试私有目录下的 tmux（scripts/lib/isolation_guard.py）
export FLEET_TEST_ISOLATED=1
# 从 tmux 启动测试时，别把外层窗格当成隔离实例的投递发送者。
unset TMUX TMUX_PANE

# 看板 stderr 默认写进用户家目录下的日志。外层给的 STARFIX_LOG_DIR 是绝对路径才沿用
# （配对夹具会自己设）。没设、空白（含 Unicode 空白，Swift 那边会判成没设、落回真日志目录）、
# 相对路径都建临时目录。主遍和串行遍都在这之后启动，所以都吃到。
# 全过就删掉自己建的目录；没过就留下，并把路径打出来。
STARFIX_LOG_DIR_OWNED=0
case "${STARFIX_LOG_DIR:-}" in
  /*) ;;
  *)
    STARFIX_LOG_DIR="$(mktemp -d)"
    STARFIX_LOG_DIR_OWNED=1
    ;;
esac
export STARFIX_LOG_DIR

cleanup_starfix_log_dir() {
  local rc=$?
  trap - EXIT
  # 删不掉、标准错误关着这类收尾失败，都不能改掉上面存下的退出码。
  set +e
  if [ "$STARFIX_LOG_DIR_OWNED" -eq 1 ] && [ -n "$STARFIX_LOG_DIR" ] && [ "$STARFIX_LOG_DIR" != "/" ]; then
    if [ "$rc" -eq 0 ]; then
      rm -rf "$STARFIX_LOG_DIR"
    else
      echo "测试没过，看板日志留在：$STARFIX_LOG_DIR" >&2
    fi
  fi
  exit "$rc"
}
trap cleanup_starfix_log_dir EXIT

SERIAL_SUITE_FILTER="ModuleWindowsDeactivationTests"

# 跑一遍 swift test：缓存与框架参数只在这里拼一次，主遍和串行遍都调它。
run_swift_test() {
  if [[ "$DEV_DIR" == *"CommandLineTools"* ]] && [ -d "$F" ]; then
    swift test ${CACHE_ARGS[@]+"${CACHE_ARGS[@]}"} ${EXTRA[@]+"${EXTRA[@]}"} \
      -Xswiftc -F -Xswiftc "$F" \
      -Xlinker -F -Xlinker "$F" \
      -Xlinker -rpath -Xlinker "$F" \
      -Xlinker -rpath -Xlinker "$L" \
      ${TESTING_PLUGIN_ARGS[@]+"${TESTING_PLUGIN_ARGS[@]}"} \
      "$@"
  else
    swift test ${CACHE_ARGS[@]+"${CACHE_ARGS[@]}"} ${EXTRA[@]+"${EXTRA[@]}"} "$@"
  fi
}

# 调用方自己给了 --filter/--skip/-s/--specifier（含 =值 写法）就算自带选择，串行遍默认不起，和以前一样。
has_filter_or_skip() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      --filter|--filter=*|--skip|--skip=*|-s|--specifier|--specifier=*) return 0 ;;
    esac
  done
  return 1
}

# 但 --filter/-s/--specifier 的值里点名了串行套件时，主遍过了之后串行遍照跑：
# 那条在主遍里只是 skipped，不跑串行遍的话「单跑它」是假绿。
selection_names_serial_suite() {
  local arg prev=""
  for arg in "$@"; do
    case "$prev" in
      --filter|--specifier|-s) [[ "$arg" == *"$SERIAL_SUITE_FILTER"* ]] && return 0 ;;
    esac
    case "$arg" in
      --filter=*|--specifier=*) [[ "${arg#*=}" == *"$SERIAL_SUITE_FILTER"* ]] && return 0 ;;
    esac
    prev="$arg"
  done
  return 1
}

# 主遍不带 FLEET_SERIAL_SUITE：显式清掉，防调用方环境里带进来。
unset FLEET_SERIAL_SUITE
run_swift_test "$@"

# ModuleWindowsDeactivationTests 会向整个进程发 didResignActive 通知，并行那遍里
# 别的套件的 ModuleWindows 也会收到（EdgeBounceTests 曾因此多弹一次）。所以它只在
# 主遍之外单独起一次进程跑，那时进程里没有别的套件。
# 调用方没自带选择、或自带的 --filter/-s/--specifier 点名了这条，才跑串行遍。
if ! has_filter_or_skip "$@" ${EXTRA[@]+"${EXTRA[@]}"} \
   || selection_names_serial_suite "$@" ${EXTRA[@]+"${EXTRA[@]}"}; then
  # 输出照常给调用方看，同时留一份核条数：过滤串没命中时 swift 只打 warning、仍 rc=0，会静默 0 条。
  serial_log="$(mktemp)"
  serial_rc=0
  FLEET_SERIAL_SUITE=1 run_swift_test --filter "$SERIAL_SUITE_FILTER" 2>&1 | tee "$serial_log" || serial_rc=$?
  if [ "$serial_rc" -ne 0 ]; then
    rm -f "$serial_log"
    exit "$serial_rc"
  fi
  if grep -q 'No matching test cases were run' "$serial_log" || ! grep -qE 'Test run with [1-9]' "$serial_log"; then
    rm -f "$serial_log"
    echo "串行遍没命中 ${SERIAL_SUITE_FILTER}：这条测试改名或挪套件时，要同步改本脚本的 SERIAL_SUITE_FILTER。" >&2
    exit 1
  fi
  rm -f "$serial_log"
fi
