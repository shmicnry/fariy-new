# FairyApp SwiftUI package

This package is the native implementation starting point shared by macOS and iOS.

## Current screens

- macOS: a character-led conversation workspace with transcript search, request inbox, file exchange and local desktop settings. Use ⌘1–3 for the three work areas and ⌘, for settings. The service management menu opens the corresponding authenticated web page for memory, learning, autonomy, skills and permissions.
- macOS also includes a menu-bar Fairy host and an optional always-on-top draggable Fairy character. The transparent stage uses the existing Fairy artwork. The character blinks, tilts toward the pointer, and reacts to speech playback.
- The pet shows the worker and actionable approval state from the connected service.
- Drag position persists as normalized coordinates and clamps back into the visible frame after screen changes;
  drag the character to move her and double-click to bring forward the single workspace window. The pet controls offer quick chat, speech, pinning and mouse pass-through. When mouse pass-through is enabled, the desktop shows a separate clickable recovery button. The macOS menu bar and workspace settings also provide the toggle.
- iOS: three tabs for chat, inbox and library, with settings in the library toolbar. Library searches files, messages, confirmed memories and courses and hosts file exchange. The mind atlas belongs to the web management console. The dark conversation stage keeps the character and latest turn together. Earlier turns and receipts are available in history. The shared inbox separates pending requests, reminders and history. Open a request to read the evidence and decide.
- All screens use the same local Fairy API.
- The service password uses device-only Keychain storage scoped to the service address. Sign in once after upgrading from a build that shared one password entry across addresses. If storage is unavailable, the session stays usable until the app exits. Web and native clients use password sessions.
- Mobile memory correction, forgetting and course assessment stay available from Library. Skill lifecycle and autonomy administration use the service management menu.
- Eight-second foreground polling keeps native screens close to server state.
- Device-local notifications can be enabled from Settings; APNs still requires signing and Apple credentials.
- Native conversation playback uses Fairy service audio.

## Build

Swift Package:

```sh
swift build
swift build --triple arm64-apple-ios17.0-simulator --sdk "$(xcrun --sdk iphonesimulator --show-sdk-path)"
```

Multiplatform Xcode App target:

```sh
xcodebuild -project FairyApp.xcodeproj -scheme FairyApp \
  -destination 'platform=macOS' CODE_SIGNING_ALLOWED=NO build

xcodebuild -project FairyApp.xcodeproj -scheme FairyApp \
  -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```

The Xcode target uses `Config/Fairy-Info.plist`, an empty iOS entitlements file,
and an App Sandbox entitlement with outbound network access for macOS. It
builds un-signed for simulator and local verification. `Assets.xcassets`
contains a complete iPhone, iPad and macOS AppIcon set generated from the Fairy
SVG, with no alpha channel.

Owner-supplied character images are optional. A clean checkout uses the built-in mark until a portrait is available from the service. A local universal FairyDesktopCharacter image set can supply an offline figure.

The default local API address is `http://127.0.0.1:8010`. Opening a physical
iPhone requires a trusted HTTPS address. Fairy defaults to loopback-only Host
checking; see `FAIRY_ALLOW_LAN` and `FAIRY_ALLOWED_HOSTS` in the repository
README.

## Not yet included

There is no selected Apple Developer Team, signed archive, APNs entitlement,
microphone speech-recognition entitlement, Live2D/VRM avatar renderer or
real-device test suite. The current macOS pet is a native state-aware panel, not
a Live2D/VRM character. Local notification permission and TTS require execution
on a signed device app. Un-signed Xcode builds do not imply App Store or TCC
acceptance.
