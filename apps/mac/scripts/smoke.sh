#!/bin/bash
set -euo pipefail

# The smoke starts only its own roster below: drop whatever fleet or tmux pane launched it.
unset FLEET_HOME FLEET_TABLE TMUX TMUX_PANE

MAC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$MAC_DIR/../.." && pwd)"
FLEET_TMUX_SH="$ROOT/scripts/tmux/fleet-tmux.sh"
DEMO_AGENT="$ROOT/scripts/tmux/demo-agent.py"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/fs-$$-XXXXXX")"
cleanup() {
  FLEET_HOME="$TMP/home" FLEET_TABLE="$TMP/home/fleet-table.json" FLEET_TMUX_SOCKET="$TMP/sock" \
    bash "$FLEET_TMUX_SH" stop --all >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

mkdir -p "$TMP/home"
export FLEET_HOME="$TMP/home"
export FLEET_TABLE="$TMP/home/fleet-table.json"
cp -R "$ROOT/scripts/fleet-board/demo/." "$TMP/home/"

cat > "$TMP/home/fleet-table.json" <<EOF
{
  "captain": {
    "name": "舰长",
    "backend": "tmux",
    "cmd": "python3 \"$DEMO_AGENT\""
  },
  "crew-a": {
    "name": "舰员甲",
    "backend": "tmux",
    "cmd": "python3 \"$DEMO_AGENT\""
  },
  "crew-b": {
    "name": "舰员乙",
    "backend": "tmux",
    "cmd": "python3 \"$DEMO_AGENT\""
  }
}
EOF

EXTRA=()
if [ -n "${SWIFT_EXTRA_FLAGS:-}" ]; then
  read -r -a EXTRA <<< "$SWIFT_EXTRA_FLAGS"
fi

cd "$MAC_DIR"
swift build ${EXTRA[@]+"${EXTRA[@]}"} --product FleetApp
BIN_PATH="$(swift build ${EXTRA[@]+"${EXTRA[@]}"} --show-bin-path)/FleetApp"

FREE_PORT="$(python3 -c "import socket; s=socket.socket(); s.bind(('127.0.0.1', 0)); print(s.getsockname()[1]); s.close()")"

export FLEET_SCRIPTS_DIR="$ROOT/scripts"
export FLEET_TMUX_SOCKET="$TMP/sock"
export FLEET_BOARD_PORT="$FREE_PORT"
export FLEET_BOARD_DEMO=1

bash "$FLEET_TMUX_SH" up

OUT_JSON="$TMP/smoke.json"
FLEET_TEST_QUIET_WINDOWS=1 "$BIN_PATH" --smoke "$OUT_JSON"

python3 - "$OUT_JSON" <<'PY'
import json, sys

path = sys.argv[1]
with open(path, encoding="utf-8") as f:
    data = json.load(f)

assert data.get("drawer_ready") is True, f"drawer_ready != True: {data}"
assert data.get("island_ready") is True, f"island_ready != True: {data}"
assert data.get("client_ready") is True, f"client_ready != True: {data}"
assert data.get("members") == 3, f"members != 3: {data}"
assert int(data.get("questions", 0)) >= 1, f"questions < 1: {data}"
PY

echo "SMOKE PASS"
