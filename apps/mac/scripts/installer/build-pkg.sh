#!/bin/bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${1:?missing app}"
stage="${2:?missing staging directory}"
disk="${3:?missing disk directory}"
info="$app/Contents/Info.plist"
minimum="$(/usr/bin/plutil -extract LSMinimumSystemVersion raw "$info")"
source "$here/../release-names.sh"
version="$(/usr/bin/plutil -extract CFBundleShortVersionString raw "$info")"
build="$(/usr/bin/plutil -extract CFBundleVersion raw "$info")"
[[ "$minimum" =~ ^[0-9]+(\.[0-9]+)*$ ]]
release_names "$version" "$build"

mkdir -p "$stage/payload"
/usr/bin/ditto "$app" "$stage/payload/Starfix.app"
/usr/bin/pkgbuild --root "$stage/payload" --install-location /Applications \
  --component-plist "$here/component.plist" --scripts "$here/scripts" \
  --identifier org.multi-agent-commander.fleet.installer --version "$build" "$stage/Starfix.pkg"

sed "s/@MINIMUM@/$minimum/g" "$here/Distribution.xml" > "$stage/Distribution"
/usr/bin/productbuild --distribution "$stage/Distribution" --package-path "$stage" \
  --resources "$here/resources" "$disk/$INSTALL_PKG"
sed "s/@INSTALL_PKG@/$INSTALL_PKG/g" "$here/先看我.txt" > "$disk/先看我.txt"
