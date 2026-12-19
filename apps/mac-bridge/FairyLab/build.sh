#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
: "${1:?pass an empty private build directory}"
out=$1
mkdir -p "$out"
app="$out/Fairy Lab.app/Contents"
mkdir -p "$app/MacOS"
swiftc -module-cache-path "$out/cache" -parse-as-library Host.swift -o "$out/FairyLabHost"
codesign -s - -f --entitlements virtual.plist "$out/FairyLabHost"
swiftc -module-cache-path "$out/cache" -parse-as-library Agent.swift Provision.swift Runner.swift -o "$app/MacOS/Practice"
cat > "$app/Info.plist" <<'END'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Fairy Lab</string>
<key>CFBundleIdentifier</key><string>io.fairy.practice.guest</string>
<key>CFBundleExecutable</key><string>Practice</string>
<key>CFBundleVersion</key><string>1</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
</dict></plist>
END
codesign -s - -f "$out/Fairy Lab.app"
codesign --verify --strict "$out/Fairy Lab.app"
codesign --verify --strict "$out/FairyLabHost"
