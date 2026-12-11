#!/bin/bash
set -euo pipefail

MAC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
source_app="$MAC_DIR/build/Starfix.app"
target_dir=/Applications
launch_mode=open
wait_pid=
cleanup_dir=
ready_file=

usage() {
  echo "用法：install-app.sh [--source <Starfix.app>] [--target-dir <目录>] [--wait-pid <进程号>] [--ready <文件>] [--cleanup <目录>] [--no-open|--exec]"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --source|--target-dir|--wait-pid|--cleanup|--ready)
      if [ "$#" -lt 2 ] || [ -z "$2" ] || [[ "$2" == --* ]]; then
        usage >&2
        exit 2
      fi
      case "$1" in
        --source) source_app="$2" ;;
        --target-dir) target_dir="$2" ;;
        --wait-pid) wait_pid="$2" ;;
        --cleanup) cleanup_dir="$2" ;;
        --ready) ready_file="$2" ;;
      esac
      shift 2
      ;;
    --no-open) launch_mode=none; shift ;;
    --exec) launch_mode=exec; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

if [ -n "$wait_pid" ]; then
  if ! [[ "$wait_pid" =~ ^[1-9][0-9]*$ ]] || [ "$wait_pid" = "$$" ]; then
    echo "进程号不正确。" >&2
    exit 2
  fi
  # 更新时本程序会先退出。挂断信号不能把安装过程一起带走。
  trap '' HUP
fi

source_app="$(cd -- "$(dirname -- "$source_app")" && pwd -P)/$(basename -- "$source_app")"
if [ ! -x "$source_app/Contents/MacOS/FleetApp" ] ||
   [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$source_app/Contents/Info.plist")" != org.multi-agent-commander.fleet ]; then
  echo "找不到有效的 Starfix 程序包：$source_app" >&2
  exit 1
fi
codesign --verify --deep --strict "$source_app"

mkdir -p -- "$target_dir"
logical_dir="$(cd -- "$target_dir" && pwd -L)"
target_dir="$(cd -- "$logical_dir" && pwd -P)"
dest="$target_dir/Starfix.app"
logical_dest="$logical_dir/Starfix.app"
legacy_dest="$target_dir/Fleet.app"
logical_legacy="$logical_dir/Fleet.app"

# 等要换掉的那一份退出，最多等这么久（秒）。到了就不装，原来的程序不动。测试时可调小。
wait_seconds="${FLEET_INSTALL_WAIT_SECONDS:-60}"
if ! [[ "$wait_seconds" =~ ^[1-9][0-9]*$ ]]; then
  wait_seconds=60
fi

escape_regex() {
  printf '%s\n' "$1" | sed 's/[][\\.^$*+?(){}|]/\\&/g'
}
pids_for_exe() {
  pgrep -f "^$(escape_regex "$1")([[:space:]]|$)" || true
}
bundle_pids() {
  # 从这份程序包启动的进程号。/tmp 是符号链接，进程命令行可能写实体路径，也可能写符号链接路径。
  local physical="$1"
  local logical="$2"
  local linked=
  case "$physical" in
    /private/tmp/*) linked="/tmp/${physical#/private/tmp/}" ;;
  esac
  {
    pids_for_exe "$physical/Contents/MacOS/FleetApp"
    if [ "$logical" != "$physical" ]; then
      pids_for_exe "$logical/Contents/MacOS/FleetApp"
    fi
    if [ -n "$linked" ] && [ "$linked" != "$physical" ] && [ "$linked" != "$logical" ]; then
      pids_for_exe "$linked/Contents/MacOS/FleetApp"
    fi
  } | sort -u | grep . || true
}
target_pids() {
  # 这次要换掉的那一份：目标目录里的 Starfix.app，加上旧名字 Fleet.app（目录、符号链接两种写法都算）。
  bundle_pids "$dest" "$logical_dest"
  bundle_pids "$legacy_dest" "$logical_legacy"
  return 0
}
target_running() {
  [ -n "$(target_pids)" ]
}
pid_alive() {
  # 退了但还没被父进程收尸的僵尸也算退了：kill -0 对僵尸照样说它在。
  kill -0 "$1" 2>/dev/null || return 1
  case "$(ps -o stat= -p "$1" 2>/dev/null || true)" in
    Z*) return 1 ;;
  esac
  return 0
}
describe_pid() {
  local command
  command="$(ps -o command= -p "$1" 2>/dev/null | cut -c1-160 || true)"
  printf 'pid %s，%s' "$1" "${command:-$dest}"
}
describe_pids() {
  local pid out=
  for pid in $(target_pids); do
    out="${out:+$out、}$(describe_pid "$pid")"
  done
  printf '%s' "$out"
}
report_waiting() {
  # 等待时往 stderr 说清楚在等哪个进程（pid、路径），以后好查。
  local pid
  for pid in $(target_pids); do
    echo "在等 Starfix 退出：$(describe_pid "$pid")" >&2
  done
}
launch_app() {
  if [ "$launch_mode" = open ]; then
    open "$dest"
  elif [ "$launch_mode" = exec ]; then
    /usr/bin/nohup "$dest/Contents/MacOS/FleetApp" >/dev/null 2>&1 &
    disown || true
  fi
}
lock=
stage=
backup=
launched=0
waited_target=0
cleanup() {
  local status=$?
  if [ -n "$backup" ] && [ ! -e "$dest" ]; then
    if [ -d "$backup/Starfix.app" ]; then
      mv "$backup/Starfix.app" "$dest" || echo "旧包仍在 $backup/Starfix.app" >&2
    fi
    if [ -d "$backup/Fleet.app" ] && [ ! -e "$legacy_dest" ]; then
      mv "$backup/Fleet.app" "$legacy_dest" || echo "旧包仍在 $backup/Fleet.app" >&2
    fi
  fi
  if [ -n "$stage" ]; then rm -rf "$stage"; fi
  if [ -n "$lock" ] && [ -d "$lock" ]; then rmdir "$lock" || true; fi
  # 只有确实有程序为这次安装退出了（自动更新，或手动安装等过目标那一份），失败才需要把它拉回来。
  if [ "$status" -ne 0 ] && [ "$launched" = 0 ] && [ "$launch_mode" != none ] &&
     { [ -n "$wait_pid" ] || [ "$waited_target" = 1 ]; } &&
     [ -x "$dest/Contents/MacOS/FleetApp" ] && ! target_running; then
    # 换包没成：目标位置上原来的程序包没开着，就重新打开，别让用户手上什么都没有。
    echo "这次没装上，重新打开原来的 Starfix：$dest" >&2
    launch_app || true
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "$source_app" -ef "$dest" ] || { [ ! -L "$legacy_dest" ] && [ "$source_app" -ef "$legacy_dest" ]; }; then
  echo "来源和目的地是同一个 Starfix.app。" >&2
  exit 1
fi
if [ -L "$dest" ] || { [ -e "$dest" ] && [ ! -d "$dest" ]; }; then
  echo "安装位置已有其他类型的文件：$dest" >&2
  exit 1
fi
if [ ! -L "$legacy_dest" ] && [ -e "$legacy_dest" ] && [ ! -d "$legacy_dest" ]; then
  echo "安装位置已有其他类型的文件：$legacy_dest" >&2
  exit 1
fi
if [ -n "$cleanup_dir" ]; then
  mkdir -p -- "$cleanup_dir"
  cleanup_dir="$(cd -- "$cleanup_dir" && pwd -P)"
  case "$cleanup_dir" in
    /|/tmp|/private|/private/tmp|/var|/var/folders)
      echo "清理范围太大。" >&2
      exit 2
      ;;
  esac
  case "$dest/" in
    "$cleanup_dir"/*)
      echo "不能清理安装位置。" >&2
      exit 2
      ;;
  esac
fi

lock="$target_dir/.fleet-install.lock"
if ! mkdir "$lock"; then
  echo "无法取得安装锁：$lock" >&2
  exit 1
fi

stage="$(mktemp -d "$target_dir/.fleet-install.XXXXXX")"
ditto "$source_app" "$stage/Starfix.app"
codesign --verify --deep --strict "$stage/Starfix.app"
if [ -n "$ready_file" ]; then
  mkdir -p -- "$(dirname -- "$ready_file")"
  : > "$ready_file"
fi

if [ -n "$wait_pid" ] && pid_alive "$wait_pid"; then
  echo "在等 Starfix 退出：$(describe_pid "$wait_pid")" >&2
  while pid_alive "$wait_pid"; do sleep 0.2; done
fi
if target_running; then
  # 自动更新和手动安装都只等这次要换掉的那一份；别处（工位、/tmp、演示目录）开着的 Starfix 不等。
  waited_target=1
  report_waiting
  reported=$SECONDS
  deadline=$((SECONDS + wait_seconds))
  while target_running; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "等了 ${wait_seconds} 秒 Starfix 还没退出（$(describe_pids)），这次不装了，原来的程序没动。" >&2
      exit 1
    fi
    if [ $((SECONDS - reported)) -ge 10 ]; then
      report_waiting
      reported=$SECONDS
    fi
    sleep 2
  done
fi

if [ -d "$dest" ] || { [ ! -L "$legacy_dest" ] && [ -d "$legacy_dest" ]; }; then
  backups="$target_dir/.fleet-backups.noindex"
  mkdir -p "$backups"
  backup="$(mktemp -d "$backups/Starfix-$(TZ=Asia/Singapore date +%Y%m%d-%H%M%S).XXXXXX")"
  if [ -d "$dest" ]; then
    mv "$dest" "$backup/Starfix.app"
  fi
  if [ ! -L "$legacy_dest" ] && [ -d "$legacy_dest" ]; then
    mv "$legacy_dest" "$backup/Fleet.app"
  fi
fi

mv "$stage/Starfix.app" "$dest"
rm -f -- "$legacy_dest"
ln -s Starfix.app "$legacy_dest"
chflags -h hidden "$legacy_dest"

echo "已安装 $dest"
if [ -n "$backup" ]; then echo "旧包已备份在 $backup"; fi
launched=1
launch_app
if [ -n "$cleanup_dir" ]; then
  rm -rf -- "$cleanup_dir"
fi
