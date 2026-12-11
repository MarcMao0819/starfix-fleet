#!/bin/bash
# 用空环境打开打好的程序包：先确认走进首次引导，再给一份舰队文件夹设置，确认三个窗口起来且用的是包里的脚本。
set -euo pipefail

MAC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
if [ "$#" -gt 1 ] || [[ "${1:-}" == -* ]]; then
  echo "用法：smoke-bundle.sh [<Starfix.app>]" >&2
  exit 2
fi
PASSED_APP=0
if [ "$#" -eq 1 ]; then
  PASSED_APP=1
fi
if [ "$PASSED_APP" -eq 0 ]; then
  bash "$MAC_DIR/scripts/build-app.sh"
fi
APP="$(cd -- "${1:-$MAC_DIR/build/Starfix.app}" && pwd -P)"
check_changelog() {
python3 - "$APP/Contents/Resources/changelog.json" "$APP/Contents/Info.plist" <<'PY'
import json
import plistlib
import sys

path, info_path = sys.argv[1:]
with open(info_path, "rb") as handle:
    bundle = str(plistlib.load(handle).get("CFBundleVersion", ""))

def builds_of(path):
    try:
        entries = json.loads(open(path, encoding="utf-8").read())["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(entries, list) or not entries:
        return None
    builds = []
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        value = entry.get("build")
        if type(value) is not int:
            return None
        builds.append(value)
    return builds

builds = builds_of(path)
if not builds:
    sys.stderr.write(f"changelog.json 最新是 （读不到），本包是 {bundle}，发版前先补日志\n")
    sys.exit(1)
if any(builds[index] <= builds[index + 1] for index in range(len(builds) - 1)):
    shown = "、".join(str(item) for item in builds)
    sys.stderr.write(f"changelog.json 的 build 不是严格降序：{shown}\n")
    sys.exit(1)
latest = max(builds)
if str(latest) != bundle:
    sys.stderr.write(f"changelog.json 最新是 {latest}，本包是 {bundle}，发版前先补日志\n")
    sys.exit(1)
PY
}

if [ "$PASSED_APP" -eq 1 ]; then
  PKG_COMMIT="$(/usr/libexec/PlistBuddy -c 'Print :FleetCommit' "$APP/Contents/Info.plist" 2>/dev/null || true)"
  HEAD_COMMIT="$(git -C "$MAC_DIR" rev-parse --short HEAD)"
  if [ "$PKG_COMMIT" != "$HEAD_COMMIT" ]; then
    echo "旧包，不判日志版本"
  else
    check_changelog
  fi
else
  check_changelog
fi
if [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleName' "$APP/Contents/Info.plist")" != "Starfix" ] ||
   [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleDisplayName' "$APP/Contents/Info.plist")" != "Starfix" ]; then
  echo "程序包名称不是 Starfix：$APP" >&2
  exit 1
fi
codesign --verify --deep --strict "$APP"
BIN="$APP/Contents/MacOS/FleetApp"
BUNDLED_SCRIPTS="$APP/Contents/Resources/scripts"

TMP="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP"
}
trap cleanup EXIT

HOME1="$TMP/fresh"
mkdir -p "$HOME1"
OUT1="$TMP/first.json"
env -i FLEET_TEST_QUIET_WINDOWS=1 HOME="$HOME1" PATH="/usr/bin:/bin" TMPDIR="$TMP" FLEET_PREFERENCES_SUITE="fleet.smoke.fresh.$$" "$BIN" --smoke "$OUT1"

python3 - "$OUT1" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
assert data.get("first_run") is True, data
deps = data.get("dependencies")
assert isinstance(deps, dict), data
for name in ("tmux", "python3", "claude", "codex", "cursor-agent", "agy", "opencode"):
    row = deps.get(name)
    assert isinstance(row, dict) and isinstance(row.get("found"), bool), (name, data)
PY

HOME2="$TMP/user"
FLEET="$TMP/fleet"
mkdir -p "$HOME2" "$FLEET"
cp -R "$BUNDLED_SCRIPTS/fleet-board/demo/." "$FLEET/"
python3 - "$FLEET/fleet-table.json" "$BUNDLED_SCRIPTS/tmux/demo-agent.py" <<'PY'
import json, shlex, sys
command = "python3 " + shlex.quote(sys.argv[2])
members = {
    key: {"name": name, "backend": "tmux", "cmd": command}
    for key, name in (("captain", "舰长"), ("crew-a", "舰员甲"), ("crew-b", "舰员乙"))
}
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump(members, handle)
PY

SUPPORT="$HOME2/Library/Application Support/org.multi-agent-commander.fleet"
mkdir -p "$SUPPORT"
python3 - "$SUPPORT/settings.json" "$FLEET" <<'PY'
import json, sys
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump({"fleet_home": sys.argv[2], "language": "zh"}, handle)
    handle.write("\n")
PY

# 不用默认端口，避免接到这台电脑上已经开着的看板。
FREE_PORT="$(python3 - "$BUNDLED_SCRIPTS/fleet-board/default-port" <<'PY'
import socket, sys
reserved = {8765, 8766, 8767, 8769, 8770, 8781}
with open(sys.argv[1]) as config:
    start = int(config.read())
port = start
while port < start + 20:
    if port not in reserved and not 8765 <= port <= 8795:
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            port += 1
            continue
        else:
            sock.close()
            print(port)
            break
    port += 1
else:
    raise SystemExit("没有空端口")
PY
)"

OUT2="$TMP/second.json"
env -i FLEET_TEST_QUIET_WINDOWS=1 HOME="$HOME2" PATH="/usr/bin:/bin" TMPDIR="$TMP" FLEET_PREFERENCES_SUITE="fleet.smoke.bundle.$$" FLEET_BOARD_PORT="$FREE_PORT" \
  "$BIN" --smoke "$OUT2"

python3 - "$OUT2" "$BUNDLED_SCRIPTS" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
assert data.get("first_run") is False, data
assert data.get("drawer_ready") is True, data
assert data.get("island_ready") is True, data
assert data.get("client_ready") is True, data
assert data.get("members") == 3, data
assert int(data.get("questions", 0)) >= 1, data
assert data.get("scripts_dir") == sys.argv[2], data
PY

env -i HOME="$HOME2" PATH="/usr/bin:/bin" FLEET_HOME="$FLEET" \
  python3 "$BUNDLED_SCRIPTS/fleet-member.py" list > "$TMP/members.txt"
grep -F '舰长' "$TMP/members.txt" >/dev/null
codesign --verify --deep --strict "$APP"
echo "SMOKE BUNDLE PASS"
