#!/bin/bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${1:?missing app}"
stage="${2:?missing staging directory}"
disk="${3:?missing disk directory}"
info="$app/Contents/Info.plist"
minimum="$(/usr/bin/plutil -extract LSMinimumSystemVersion raw "$info")"
version="$(/usr/bin/plutil -extract CFBundleVersion raw "$info")"
[[ "$minimum" =~ ^[0-9]+(\.[0-9]+)*$ && "$version" =~ ^[0-9]+$ ]]

mkdir -p "$stage/payload"
/usr/bin/ditto "$app" "$stage/payload/Starfix.app"
/usr/bin/pkgbuild --root "$stage/payload" --install-location /Applications \
  --component-plist "$here/component.plist" --scripts "$here/scripts" \
  --identifier org.multi-agent-commander.fleet.installer --version "$version" "$stage/Starfix.pkg"

sed "s/@MINIMUM@/$minimum/g" "$here/Distribution.xml" > "$stage/Distribution"
/usr/bin/productbuild --distribution "$stage/Distribution" --package-path "$stage" \
  --resources "$here/resources" "$disk/安装 Starfix.pkg"
cp "$here/先看我.txt" "$disk/先看我.txt"
