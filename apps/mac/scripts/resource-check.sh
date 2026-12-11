#!/bin/bash
# Use the local bundle from smoke-bundle, or build this checkout when it is missing/stale.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
for option in "$@"; do
  case "$option" in
    -h|--help|--self-test) exec /usr/bin/python3 "$here/resource_check.py" "$@" ;;
  esac
done
if [[ -z "${STARFIX_CHECK_APP:-}" ]]; then
  bundle="$here/../build/Starfix.app"
  expected=$(git -C "$here" rev-parse --short HEAD)
  built=$(/usr/libexec/PlistBuddy -c 'Print FleetCommit' "$bundle/Contents/Info.plist" 2>/dev/null || true)
  if [[ ! -x "$bundle/Contents/MacOS/FleetApp" || "$built" != "$expected" ]]; then
    (
      scratch=$(mktemp -d /tmp/starfix-resource-build.XXXXXX)
      trap 'rm -rf "$scratch"' EXIT
      FLEET_SWIFT_SRC="$scratch/src" FLEET_SWIFT_BUILD_PATH="$scratch/build" \
        FLEET_SWIFT_CACHE_PATH="$scratch/cache" bash "$here/build-app.sh" >&2
    )
  fi
fi
exec /usr/bin/python3 "$here/resource_check.py" "$@"
