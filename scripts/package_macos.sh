#!/bin/bash
# Build a local Apple Silicon application and the matching service installer.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
output=${1:?Specify an output DMG path}
case "$output" in /*) ;; *) output="$PWD/$output" ;; esac
test ! -e "$output" || { echo "Output already exists" >&2; exit 1; }
mkdir -p "$(dirname "$output")"
work=$(mktemp -d "${TMPDIR:-/tmp}/fairy-package.XXXXXX")
trap 'rm -rf "$work"' EXIT
stage="$work/image"
service="$stage/FairyService"
mkdir -p "$service/apps/web" "$service/server" "$service/scripts"
xcodebuild -project "$root/apps/ios/FairyApp/FairyApp.xcodeproj" -scheme FairyApp \
    -configuration Release -destination 'platform=macOS,arch=arm64' -derivedDataPath "$work/mac" \
    CODE_SIGN_IDENTITY=- CODE_SIGN_STYLE=Manual build
swift build -c release --package-path "$root/apps/mac-bridge/FairyMacBridge" --scratch-path "$work/bridge"
ditto "$work/mac/Build/Products/Release/Fairy.app" "$stage/Fairy.app"
rsync -a --exclude __pycache__ --exclude '*.pyc' "$root/server/" "$service/server/"
rsync -a "$root/apps/web/" "$service/apps/web/"
cp "$root/requirements.lock" "$service/"
cp "$root/scripts/fairy_local.py" "$root/scripts/fairy_home.py" "$root/scripts/fairy_archive.py" "$service/scripts/"
cp "$root/scripts/安装 Fairy 服务.command" "$stage/"
mkdir -p "$service/apps/mac-bridge/FairyMacBridge/.build/release"
cp "$work/bridge/release/FairyMacBridge" "$service/apps/mac-bridge/FairyMacBridge/.build/release/"
ln -s /Applications "$stage/Applications"
codesign --verify --deep --strict "$stage/Fairy.app"
hdiutil create -quiet -format UDZO -volname 'Fairy' -srcfolder "$stage" "$output"
hdiutil verify "$output"
