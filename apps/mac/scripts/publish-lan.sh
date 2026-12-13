#!/bin/bash
# 把打好的安装包放到发布目录，写版本说明和下载页，并在局域网提供下载。
set -euo pipefail

MAC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPT_PATH="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

FROM="${FLEET_RELEASE_FROM:-$MAC_DIR/build}"
REL="${FLEET_RELEASE_DIR:-$HOME/fleet-data/release}"
PORT="${FLEET_RELEASE_PORT:-8790}"
LABEL="${FLEET_RELEASE_LABEL:-org.multi-agent-commander.fleet.lan-release}"
PLIST="${FLEET_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}/$LABEL.plist"
LAUNCHCTL="${FLEET_LAUNCHCTL:-launchctl}"
UID_NUM="$(id -u)"

usage() {
  cat <<'EOF'
用法：publish-lan.sh [--files-only|--status|--stop|--serve]
  默认发布 apps/mac/build 里的压缩包和安装盘，并启动局域网下载服务。
  --files-only         只生成下载文件，供普通 HTTP 服务使用
  FLEET_LAUNCH_AGENTS_DIR  启动项存放目录
  FLEET_LAUNCHCTL       服务管理命令，默认 launchctl
  FLEET_RELEASE_FROM   安装包目录，默认 apps/mac/build
  FLEET_RELEASE_DIR    发布目录，默认是舰队数据目录下的 release
  FLEET_RELEASE_PORT   端口，默认 8790。被别人占用就停下并报错
  FLEET_RELEASE_LABEL  服务标签。测试请换一个临时标签
EOF
}

mode=publish
while [ "$#" -gt 0 ]; do
  case "$1" in
    --files-only) mode=files ;;
    --status) mode=status ;;
    --stop) mode=stop ;;
    --serve) mode=serve ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done

if ! [[ "$PORT" =~ ^[0-9]+$ ]] || { [ "$PORT" -lt 1 ] && [ "$mode" != serve ]; } || [ "$PORT" -gt 65535 ]; then
  echo "端口不正确。" >&2
  exit 2
fi
if ! [[ "$LABEL" =~ ^[A-Za-z0-9._-]{1,80}$ ]]; then
  echo "服务标签不正确。" >&2
  exit 2
fi

listener_pid() {
  lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null | head -1 || true
}

our_pid() {
  "$LAUNCHCTL" print "gui/$UID_NUM/$LABEL" 2>/dev/null | awk '/pid = / { print $3; exit }' || true
}

write_plist() {
  mkdir -p -- "$(dirname "$PLIST")"
  python3 - "$PLIST" "$LABEL" "$SCRIPT_PATH" "$REL" "$PORT" <<'PY'
import plistlib
import sys

path, label, script, directory, port = sys.argv[1:]
plist = {
    "Label": label,
    "ProgramArguments": ["/bin/bash", script, "--serve"],
    "EnvironmentVariables": {
        "FLEET_RELEASE_DIR": directory,
        "FLEET_RELEASE_PORT": port,
        "FLEET_RELEASE_LABEL": label,
    },
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 5,
    "WorkingDirectory": directory,
    "StandardOutPath": f"/tmp/{label}.log",
    "StandardErrorPath": f"/tmp/{label}.log",
}
with open(path, "wb") as handle:
    plistlib.dump(plist, handle)
os_mode = 0o644
import os
os.chmod(path, os_mode)
PY
}

print_addresses() {
  python3 - "$PORT" <<'PY'
import socket
import subprocess
import sys

port = sys.argv[1]
try:
    name = subprocess.check_output(["scutil", "--get", "LocalHostName"], text=True).strip()
except (OSError, subprocess.CalledProcessError):
    name = ""
if not name:
    name = "localhost"
print(f"http://{name}.local:{port}/")

ip = ""
for family, _, _, _, address in socket.getaddrinfo(socket.gethostname(), None):
    if family != socket.AF_INET:
        continue
    candidate = address[0]
    if candidate.startswith("127."):
        continue
    ip = candidate
    break
if not ip:
    for iface in ("en0", "en1", "en2", "bridge0"):
        try:
            candidate = subprocess.check_output(["ipconfig", "getifaddr", iface], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            continue
        if candidate and not candidate.startswith("127."):
            ip = candidate
            break
if ip:
    print(f"http://{ip}:{port}/")
else:
    print("没有找到局域网地址。")
PY
}

stop_service() {
  "$LAUNCHCTL" bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
  rm -f -- "$PLIST" "/tmp/$LABEL.log"
}

serve() {
  exec python3 -u - "$REL" "$PORT" <<'PY'
from datetime import datetime
from zoneinfo import ZoneInfo
import json
import os
import re
import socket
import sys
from time import monotonic
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

root = Path(sys.argv[1]).resolve()
port = int(sys.argv[2])

def reject_constant(value):
    raise ValueError(value)

inbox = Path.home() / "fleet-data" / "diag-inbox"
max_report = 1024 * 1024
max_discard = 4 * 1024 * 1024

class Handler(BaseHTTPRequestHandler):
    def discard_body(self, remaining):
        deadline = monotonic() + 10
        while remaining:
            timeout = deadline - monotonic()
            if timeout <= 0:
                break
            self.connection.settimeout(timeout)
            try:
                count = len(self.rfile.read1(min(remaining, 64 * 1024)))
            except OSError:
                break
            if not count:
                break
            remaining -= count

    def do_POST(self):
        if self.path != "/diag":
            self.send_error(404)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_error(415)
            return
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]):
            self.send_error(400)
            return
        length = int(lengths[0])
        if length > max_report:
            if length <= max_discard:
                self.discard_body(length)
            self.send_error(413)  # Includes Connection: close.
            return
        try:
            self.connection.settimeout(10)
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError()
            report = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
            name = report.get("computerName") if isinstance(report, dict) else None
            if (not isinstance(name, str) or not name.strip() or len(name) > 255
                    or ".." in name or any(c in "/\\:" or not c.isprintable() for c in name)):
                raise ValueError()
            slug = re.sub(r"[^\w-]+|_", "-", name, flags=re.UNICODE).strip("-") or "computer"
            slug = slug[:40]  # Even four-byte characters fit the filesystem byte limit.
        except (ValueError, RecursionError, OSError):
            self.send_error(400)
            return
        try:
            inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = os.open(inbox, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                stamp = datetime.now(ZoneInfo("Asia/Singapore")).strftime("%Y%m%dT%H%M%S%f")
                for index in range(100):
                    suffix = f"-{index}" if index else ""
                    filename = f"{stamp}-{slug}{suffix}.json"
                    try:
                        fd = os.open(filename, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=folder)
                    except FileExistsError:
                        continue
                    try:
                        with os.fdopen(fd, "wb") as output:
                            output.write(data)
                    except OSError:
                        os.unlink(filename, dir_fd=folder)
                        raise
                    break
                else:
                    raise OSError()
            finally:
                os.close(folder)
        except OSError:
            self.send_error(500)
            return
        self.send_response(201)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        raw = unquote(self.path.split("?", 1)[0])
        if raw in ("", "/"):
            raw = "/index.html"
        name = raw[1:] if raw.startswith("/") else raw
        if (not name or name.startswith(".") or "/" in name or "\\" in name
                or ".." in name or "\x00" in name):
            self.send_error(404)
            return
        file = (root / name).resolve()
        if file != root and root not in file.parents:
            self.send_error(404)
            return
        if not file.is_file() or file.is_symlink():
            self.send_error(404)
            return
        data = file.read_bytes()
        kind = "application/octet-stream"
        if file.suffix == ".html":
            kind = "text/html; charset=utf-8"
        elif file.suffix == ".json":
            kind = "application/json; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        return

class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    address_family = socket.AF_INET

try:
    httpd = Server(("127.0.0.1" if port == 0 else "0.0.0.0", port), Handler)
except OSError:
    sys.stderr.write("端口没有绑上。\n")
    sys.exit(1)
if port == 0:
    print(httpd.server_port, flush=True)
httpd.serve_forever()
PY
}

scan_app() {
  python3 - "$1" <<'PY'
import os
import re
import sys

root = sys.argv[1]
pattern = re.compile(br"/Users/[A-Za-z][A-Za-z0-9._-]*")
hits = []
for dirpath, _dirnames, filenames in os.walk(root):
    for name in filenames:
        path = os.path.join(dirpath, name)
        if os.path.islink(path):
            continue
        try:
            data = open(path, "rb").read()
        except OSError:
            continue
        if pattern.search(data):
            hits.append(os.path.relpath(path, root))
if hits:
    sys.stderr.write("包里有家目录路径，已停止发布：\n" + "\n".join(sorted(set(hits))) + "\n")
    sys.exit(1)
PY
}

publish_files() {
  local app="$FROM/Starfix.app"
  local version build commit built_at
  source "$MAC_DIR/scripts/release-names.sh"
  version="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$app/Contents/Info.plist" 2>/dev/null || true)"
  build="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$app/Contents/Info.plist" 2>/dev/null || true)"
  release_names "$version" "$build"
  local zip="$FROM/$RELEASE_STEM.zip" dmg="$FROM/$RELEASE_STEM.dmg"
  if [ ! -f "$zip" ] || [ ! -f "$dmg" ]; then
    echo "找不到与程序版本相符的压缩包和安装盘。" >&2
    exit 1
  fi
  scan_app "$app"
  commit="$(/usr/libexec/PlistBuddy -c 'Print :FleetCommit' "$app/Contents/Info.plist" 2>/dev/null || true)"
  built_at="$(/usr/libexec/PlistBuddy -c 'Print :FleetBuiltAt' "$app/Contents/Info.plist" 2>/dev/null || true)"
  if [ -z "$commit" ] || [ -z "$built_at" ]; then
    echo "程序包里的版本不完整，已停止发布。" >&2
    exit 1
  fi
  python3 - "$app/Contents/Resources/changelog.json" "$build" <<'PY'
import json
import sys

path, build = sys.argv[1:]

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
    sys.stderr.write(f"changelog.json 最新是 （读不到），本包是 {build}，发版前先补日志\n")
    sys.exit(1)
if any(builds[index] <= builds[index + 1] for index in range(len(builds) - 1)):
    shown = "、".join(str(item) for item in builds)
    sys.stderr.write(f"changelog.json 的 build 不是严格降序：{shown}\n")
    sys.exit(1)
latest = max(builds)
if latest != int(build):
    sys.stderr.write(f"changelog.json 最新是 {latest}，本包是 {build}，发版前先补日志\n")
    sys.exit(1)
PY
  mkdir -p -- "$REL"
  # The installed Fleet updater only recognizes an actual Fleet.app at the zip root.
  # The manual download keeps the public Starfix.app name.
  (
    stage="$(mktemp -d "$REL/.update.XXXXXX")"
    trap 'rm -rf -- "$stage"' EXIT
    ditto "$app" "$stage/Fleet.app"
    ditto -c -k --keepParent "$stage/Fleet.app" "$stage/$UPDATE_ZIP"
    mv -f -- "$stage/$UPDATE_ZIP" "$REL/$UPDATE_ZIP"
  )
  cp -f -- "$zip" "$dmg" "$REL/"
  python3 - "$REL" "$version" "$build" "$commit" "$built_at" "$RELEASE_STEM" "$UPDATE_ZIP" "$INSTALL_PKG" \
    "$app/Contents/Resources/changelog.json" <<'PY'
import hashlib
import html
import json
import sys
from pathlib import Path

directory, version, build, commit, built_at, stem, update_zip, installer, changelog = sys.argv[1:]
root = Path(directory)
digest = hashlib.sha256((root / update_zip).read_bytes()).hexdigest()
payload = {
    "version": version,
    "build": int(build),
    "commit": commit,
    "built_at": built_at,
    "zip": update_zip,
    "zip_sha256": digest,
    "dmg": stem + ".dmg",
}
notes_file = root / ".changelog.json.tmp"
notes_file.write_bytes(Path(changelog).read_bytes())
notes_file.replace(root / "changelog.json")

def shown(value):
    text = value.strip()
    if len(text) >= 16 and text[4] == "-" and text[7] == "-" and text[10] == "T":
        return text[:10] + " " + text[11:16]
    return text

page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Starfix</title>
<style>
  body {{ margin: 0; background: #f5f5f7; color: #1d1d1f; font: 17px/1.6 "PingFang SC", "Hiragino Sans GB", sans-serif; }}
  main {{ max-width: 40rem; margin: 0 auto; padding: 3rem 1.5rem 4rem; }}
  h1 {{ font-size: 2rem; font-weight: 600; margin: 0 0 0.4rem; }}
  .meta {{ color: #6e6e73; margin: 0 0 1.5rem; }}
  a.button {{ display: inline-block; margin: 0 0.75rem 0.75rem 0; padding: 0.55rem 1.1rem; background: #1d1d1f; color: #fff; text-decoration: none; border-radius: 8px; }}
  h2 {{ font-size: 1.15rem; margin: 2rem 0 0.4rem; }}
</style>
</head>
<body>
<main>
  <h1>Starfix</h1>
  <p class="meta">版本 {version}（{build}），打包于 {html.escape(shown(built_at))}，记号 {html.escape(commit)}。</p>
  <p><a class="button" href="{stem}.zip">下载压缩包</a><a class="button" href="{stem}.dmg">下载安装盘</a></p>
  <h2>第一次打开</h2>
  <p>打开安装盘，双击「{installer}」，跟着安装器操作。如系统提示无法验证开发者，请确认安装盘来源，再到「系统设置 → 隐私与安全性」点「仍要打开」。详细步骤见盘里的「先看我.txt」。</p>
  <h2>以后更新</h2>
  <p>装过一次以后，Starfix 自己会提示有新版本。你也可以随时从菜单「Starfix」里点「检查更新」。</p>
</main>
</body>
</html>
"""
notes = ""
try:
    lines = json.loads(Path(changelog).read_text(encoding="utf-8"))["entries"][0]["zh"]
    items = [f"  <li>{html.escape(line.strip())}</li>" for line in lines if isinstance(line, str) and line.strip()]
    if items:
        notes = "  <h2>这一版</h2>\n  <ul>\n" + "\n".join(items) + "\n  </ul>\n"
except (OSError, ValueError, KeyError, IndexError, TypeError):
    notes = ""
page = page.replace("</main>", notes + "</main>", 1)
(root / "index.html").write_text(page, encoding="utf-8")
manifest = root / ".latest.json.tmp"
manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
manifest.replace(root / "latest.json")
PY
}

ensure_service() {
  local listener ours
  listener="$(listener_pid)"
  ours="$(our_pid)"
  if [ -n "$listener" ]; then
    if [ -n "$ours" ] && [ "$listener" = "$ours" ]; then
      echo "下载服务已在运行。"
      return 0
    fi
    echo "端口已被占用，发布服务没有启动。" >&2
    exit 1
  fi
  if [ -n "$ours" ]; then
    "$LAUNCHCTL" bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
  fi
  write_plist
  "$LAUNCHCTL" bootstrap "gui/$UID_NUM" "$PLIST"
  local _try
  for _try in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    if [ -n "$(listener_pid)" ]; then
      echo "下载服务已启动。"
      return 0
    fi
    sleep 0.2
  done
  echo "下载服务没有听端口。" >&2
  exit 1
}

case "$mode" in
  files) publish_files ;;
  serve) serve ;;
  stop)
    stop_service
    echo "下载服务已停下。"
    ;;
  status)
    if [ -f "$PLIST" ]; then
      PORT="$(python3 -c 'import plistlib,sys; print(plistlib.load(open(sys.argv[1], "rb"))["EnvironmentVariables"]["FLEET_RELEASE_PORT"])' "$PLIST")"
    fi
    if [ -n "$(our_pid)" ]; then
      echo "下载服务在运行。"
    else
      echo "下载服务没在运行。"
    fi
    print_addresses
    ;;
  publish)
    publish_files
    ensure_service
    print_addresses
    ;;
esac
