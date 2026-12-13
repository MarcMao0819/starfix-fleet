#!/bin/bash
set -euo pipefail

MAC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$MAC_DIR/../.." && pwd)"
cd "$MAC_DIR"

EXTRA=()
if [ -n "${SWIFT_EXTRA_FLAGS:-}" ]; then
  read -r -a EXTRA <<< "$SWIFT_EXTRA_FLAGS"
fi

# 这版编译器的 -file-prefix-map 不会改写源文件路径字面量。
# 所以在家目录外的副本上编译，源路径和资源包路径都不进家目录。资源怎么找，这里不改。
SRC_COPY="${FLEET_SWIFT_SRC:-/tmp/fleet-mac-src}"
BUILD_PATH="${FLEET_SWIFT_BUILD_PATH:-/tmp/fleet-mac-build}"
CACHE_PATH="${FLEET_SWIFT_CACHE_PATH:-/tmp/fleet-mac-cache}"
# SwiftPM 依赖缓存和 clang 模块缓存分开：前者走共享目录（新工位不用再联网拉依赖），
# 后者留在 CACHE_PATH/clang，不挪进家目录。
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
mkdir -p "$SRC_COPY" "$CACHE_PATH/clang"
rsync -a --delete \
  --exclude '/build/' \
  --exclude '/.build/' \
  "$MAC_DIR/" "$SRC_COPY/"

prefix_args=()
add_prefix() {
  local from="${1%/}/"
  prefix_args+=(-Xswiftc -file-prefix-map -Xswiftc "${from}=src/")
  prefix_args+=(-Xswiftc -debug-prefix-map -Xswiftc "${from}=src/")
}
add_prefix "$SRC_COPY"
real_src="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$SRC_COPY")"
if [ "$real_src" != "${SRC_COPY%/}" ]; then
  add_prefix "$real_src"
fi

# 不把家目录写进编译命令。-no-serialize-debugging-options 是前端参数，
# 交给驱动会被存进构建记录，下一次编译直接崩。
SWIFT_ARGS=(
  -c release
  --build-path "$BUILD_PATH"
  ${CACHE_ARGS[@]+"${CACHE_ARGS[@]}"}
  -Xswiftc -Xfrontend -Xswiftc -no-serialize-debugging-options
  -Xswiftc -prefix-serialized-debugging-options
  -Xcc "-fmodules-cache-path=$CACHE_PATH/clang"
  "${prefix_args[@]}"
)

run_swift() {
  (
    cd "$SRC_COPY"
    export CLANG_MODULE_CACHE_PATH="$CACHE_PATH/clang"
    swift build "${SWIFT_ARGS[@]}" ${EXTRA[@]+"${EXTRA[@]}"} "$@"
  )
}

run_swift --product FleetApp
BIN_DIR="$(run_swift --show-bin-path)"

OUTPUT="$MAC_DIR/build"
mkdir -p "$OUTPUT"
STAGE="$(mktemp -d "$OUTPUT/.fleet-build.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

APP_DIR="$STAGE/Starfix.app"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RES_DIR="$CONTENTS_DIR/Resources"

mkdir -p "$MACOS_DIR" "$RES_DIR"

cp "$BIN_DIR/FleetApp" "$MACOS_DIR/FleetApp"
chmod +x "$MACOS_DIR/FleetApp"

cp -R "$MAC_DIR/Sources/FleetApp/Resources/web" "$RES_DIR/web"
cp "$MAC_DIR/Sources/FleetApp/Resources/changelog.json" "$RES_DIR/changelog.json"
test -f "$RES_DIR/changelog.json"

# 程序实际会调到的脚本，按调用关系列全。演示播放器若已在 demo 目录里，会一起拷走。
SCRIPT_FILES=(
  lib/agy_composer.py
  lib/codex_composer.py
  lib/codex_config.py
  lib/claude_composer.py
  lib/kill_audit.py
  lib/opencode_profiles.py
  opencode/opencode
  lib/member_ready.py
  lib/member_rules.py
  lib/dispatch.sh
  lib/delivery_headers.py
  lib/composer.sh
  lib/composer_state.py
  lib/own-draft.sh
  lib/iterm_channel.py
  lib/iterm_draft.py
  lib/iterm_resolve.py
  lib/isolation_guard.py
  lib/isolation_guard.sh
  lib/slash_command.py
  relay/local-say.py
  relay/owner_room.py
  fleet-import.py
  fleet_direct.py
  fleet_move.py
  fleet_iterm_reseat.py
  fleet_seat_result.py
  fleet_reseat.py
  fleet_roster.py
  fleet_features.py
  vendor_label.py
  fleet-create-session.py
  fleet_session_catalog.py
  fleet_session_sources.py
  fleet-member.py
  fleet_recall.py
  deferred_send.py
  composer-state.py
  send_feed.py
  send-to-session.sh
  send-to-tmux.sh
  usage/codex-profiles.awk
  usage/config.py
  usage/api_ledger.py
  usage/api_meter.py
  usage/api_proxy.py
  usage/api_runtime.py
  usage/api_seats.py
  usage/api_settings.py
  usage/quota.py
  usage/tokens.py
  steward/_fleet_paths.py
  steward/_handoff_io.py
  steward/clear_proof.py
  steward/codex_status.py
  steward/delivery_retry.py
  steward/handoff_terminal.py
  steward/cursor_restart.py
  steward/universal_steward.py
  steward/交接卡写法.md
  fleet-board/default-port
  fleet-board/board.py
  fleet-board/owner_room_api.py
  fleet-board/board_discovery.py
  fleet-board/owner_stdin.py
  fleet-board/server.py
  fleet-board/quota_alerts.py
  fleet-board/mass_exit.py
  fleet-board/member_ops.py
  fleet-board/member_create.py
  fleet-board/opencode_models.py
  fleet-board/member_terminal.py
  fleet-board/seat_operations.py
  fleet-board/peer_inbox.py
  fleet-board/peer_outbox.py
  fleet-board/peer_chat.py
  fleet-board/peer_queue.py
  fleet-board/peer_pairing.py
  fleet-board/peer_say.py
  fleet-board/authorized_keys.py
  fleet-board/peer_api.py
  fleet-board/peer_import.py
  fleet-board/host_send.py
  fleet-board/wezterm_backend.py
  remote-board.py
  fleet-peer.py
  fleet-matter.py
  fleet-board/matter_import.py
  fleet-board/matters.py
  fleet-board/away_cards.py
  fleet-board/away_journal.py
  fleet-board/report.py
  sessions/__init__.py
  sessions/agy_reader.py
  sessions/agents.py
  sessions/live_vendor.py
  sessions/cursor_desktop.py
  sessions/desktop_snapshot.py
  sessions/desktops.py
  sessions/terminal_receipts.py
  sessions/send_confirmation.py
  sessions/confirmation_files.py
  sessions/codex_queue.py
  sessions/codex_cli.py
  sessions/codex_desktop.py
  sessions/codex_receipts.py
  sessions/gemini_ax.py
  sessions/gemini_desktop.py
  sessions/gemini_send.py
  sessions/isolation_guard.py
  sessions/starfix_mcp_ctl.py
  sessions/starfix_mcp_server.py
  send-desktop.py
  send-codex-desktop.py
  sessions/opencode_catalog.py
  sessions/opencode_reader.py
  sessions/kimi_reader.py
  sessions/zcode_reader.py
  sessions/dsh_reader.py
  sessions/gemini_reader.py
  sessions/screen_guess.py
  sessions/iterm_process.py
  sessions/current_iterm.py
  sessions/tmux_activity.py
  sessions/member_activity.py
  sessions/handoff_target.py
  sessions/session_history.py
  sessions/member_transcript.py
  sessions/terminal_questions.py
  sessions/question_panel.py
  sessions/answer_question.py
  sessions/reply_summaries.py
  sessions/transcript.py
  tmux/lib.sh
  tmux/launch_env.py
  tmux/member_launch.py
  tmux/member_restore.py
  tmux/session_binding.py
  tmux/env-file.py
  tmux/fleet-tmux.sh
  tmux/cursor-crew
  tmux/demo-agent.py
)
mkdir -p "$RES_DIR/scripts"
for rel in "${SCRIPT_FILES[@]}"; do
  mkdir -p "$RES_DIR/scripts/$(dirname "$rel")"
  cp "$ROOT/scripts/$rel" "$RES_DIR/scripts/$rel"
done
mkdir -p "$RES_DIR/scripts/fleet-board/demo"
cp -R "$ROOT/scripts/fleet-board/demo/." "$RES_DIR/scripts/fleet-board/demo/"
cp "$MAC_DIR/scripts/install-app.sh" "$RES_DIR/scripts/install-app.sh"
chmod +x "$RES_DIR/scripts/tmux/fleet-tmux.sh" \
  "$RES_DIR/scripts/opencode/opencode" \
  "$RES_DIR/scripts/composer-state.py" \
  "$RES_DIR/scripts/send-to-session.sh" \
  "$RES_DIR/scripts/send-to-tmux.sh" \
  "$RES_DIR/scripts/tmux/demo-agent.py" \
  "$RES_DIR/scripts/tmux/cursor-crew" \
  "$RES_DIR/scripts/relay/local-say.py" \
  "$RES_DIR/scripts/sessions/gemini_send.py" \
  "$RES_DIR/scripts/sessions/starfix_mcp_ctl.py" \
  "$RES_DIR/scripts/sessions/starfix_mcp_server.py" \
  "$RES_DIR/scripts/install-app.sh"

cp -R "$ROOT/skill" "$RES_DIR/skill"
cp -R "$ROOT/templates" "$RES_DIR/templates"
test -f "$RES_DIR/scripts/fleet-board/demo/play.py"
test -f "$RES_DIR/scripts/fleet-board/demo/script.json"
test -f "$RES_DIR/scripts/fleet-create-session.py"
test -x "$RES_DIR/scripts/install-app.sh"
test -f "$RES_DIR/skill/onboarding-first-message.md"
test -f "$RES_DIR/skill/onboarding-first-message.en.md"

python3 "$MAC_DIR/scripts/make-icon.py" "$RES_DIR/AppIcon.icns"

for bundle in "$BIN_DIR"/*.bundle; do
  if [ -d "$bundle" ]; then
    cp -R "$bundle" "$RES_DIR/"
  fi
done

source "$MAC_DIR/scripts/release-names.sh"
VERSION="$(cat "$ROOT/VERSION")"
BUILD_NUM="$(git -C "$ROOT" rev-list --count HEAD)"
COMMIT="$(git -C "$ROOT" rev-parse --short HEAD)"
BUILT_AT="$(TZ=Asia/Singapore date +%Y-%m-%dT%H:%M:%S%z)"
release_names "$VERSION" "$BUILD_NUM"
if [ -z "$COMMIT" ] || [ -z "$BUILT_AT" ]; then
  echo "读不到版本号，没法打包。" >&2
  exit 1
fi
python3 - "$CONTENTS_DIR/Info.plist" "$VERSION" "$BUILD_NUM" "$COMMIT" "$BUILT_AT" "${FLEET_UPDATE_URL:-}" <<'PY'
import plistlib
import sys

path, version, build, commit, built_at, update = sys.argv[1:]
info = {
    "CFBundleDevelopmentRegion": "zh_CN",
    "CFBundleDisplayName": "Starfix",
    "CFBundleExecutable": "FleetApp",
    "CFBundleIconFile": "AppIcon",
    "CFBundleIdentifier": "org.multi-agent-commander.fleet",
    "CFBundleInfoDictionaryVersion": "6.0",
    "CFBundleName": "Starfix",
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": version,
    "CFBundleVersion": build,
    "FleetCommit": commit,
    "FleetBuiltAt": built_at,
    "LSMinimumSystemVersion": "14.0",
    "NSLocalNetworkUsageDescription": "用来在局域网里检查 Starfix 更新，连接其他电脑的舰队看板。",
    "NSAppleEventsUsageDescription": "用来找到你在 iTerm2 里开着的会话，并把你在 Starfix 里写的话送到那个标签。",
    "NSHighResolutionCapable": True,
}
update = update.strip()
if update:
    info["FleetUpdateURL"] = update
with open(path, "wb") as handle:
    plistlib.dump(info, handle, sort_keys=False)
PY

LOCAL_IDENTITY_NAME='Fleet 本机签名'
identities="$(security find-identity -v -p codesigning)"
signer="$(awk -v name="$LOCAL_IDENTITY_NAME" 'substr($0, index($0, "\"")) == "\"" name "\"" {print $2}' <<< "$identities")"
if [[ "$signer" == *$'\n'* ]]; then
  echo "找到多个「${LOCAL_IDENTITY_NAME}」，请在钥匙串中确认要保留的签名身份。" >&2
  exit 1
fi
if [ -n "$signer" ]; then
  echo "SIGN $LOCAL_IDENTITY_NAME"
elif [ "${FLEET_REQUIRE_LOCAL_SIGNATURE:-0}" = 1 ]; then
  echo "找不到可用的「${LOCAL_IDENTITY_NAME}」代码签名身份。" >&2
  exit 1
else
  echo "SIGN ad hoc"
  signer=-
fi
codesign --force --deep --timestamp=none --sign "$signer" "$APP_DIR"
codesign --verify --deep --strict "$APP_DIR"
ditto -c -k --keepParent "$APP_DIR" "$STAGE/$RELEASE_STEM.zip"

DMG_ROOT="$STAGE/dmg"
mkdir "$DMG_ROOT"
bash "$MAC_DIR/scripts/installer/build-pkg.sh" "$APP_DIR" "$STAGE/pkg" "$DMG_ROOT"
hdiutil create -fs HFS+ -format UDZO -volname Starfix -srcfolder "$DMG_ROOT" "$STAGE/$RELEASE_STEM.dmg"

rm -rf "$OUTPUT/Starfix.app" "$OUTPUT/Fleet.app" "$OUTPUT/Fleet.zip" "$OUTPUT/Fleet.dmg"
mv "$APP_DIR" "$OUTPUT/Starfix.app"
mv -f "$STAGE/$RELEASE_STEM.zip" "$STAGE/$RELEASE_STEM.dmg" "$OUTPUT/"
python3 - "$OUTPUT/Starfix.app" <<'PY'
import os
import re
import sys

root = sys.argv[1]
pattern = re.compile(br"/Users/[A-Za-z][A-Za-z0-9._-]*")
hits = []
for dirpath, dirnames, filenames in os.walk(root):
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
    sys.stderr.write("包里有家目录路径：\n" + "\n".join(sorted(set(hits))) + "\n")
    sys.exit(1)
PY
echo "BUILT $OUTPUT/Starfix.app"
echo "ZIP $OUTPUT/$RELEASE_STEM.zip"
echo "DMG $OUTPUT/$RELEASE_STEM.dmg"
