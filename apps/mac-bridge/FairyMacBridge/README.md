# FairyMacBridge

Local macOS 14+ helper for permission probes, Accessibility, file OCR and
single actions in the app selected by Fairy's owner.

```sh
swift test
swift build -c release
.build/release/FairyMacBridge status
.build/release/FairyMacBridge applications
.build/release/FairyMacBridge ax-tree com.apple.TextEdit
.build/release/FairyMacBridge ocr /path/to/image.png
.build/release/FairyMacBridge ocr-pdf /path/to/document.pdf
```

The server finds the release build above or uses `FAIRY_MAC_BRIDGE_EXECUTABLE`.
The `status` command returns helper capabilities (`home_actions` and
`home_window_ocr`) separately from the current macOS permissions in `tcc`.
The status probe itself does not capture a window or post an event.

The separate `home-idle` probe reports a single Boolean for the automatic
scheduler. It checks for an active display, the current user's console
session, an unlocked desktop, a foreground application and at least 120
seconds since hardware input. It never returns an application name, event
or window title. Unavailable sessions and probe errors yield no permission
for automatic activity.

## Home actions

The local server checks the owner's Home settings, host identity,
`mac_execute`, application allowlist and media path before passing one JSON
request on standard input to `FairyMacBridge home`. The CLI only accepts a
fixed activity and action vocabulary. It has no shell, script, arbitrary URL,
typing, return key, clipboard or coordinate-click command. Keep this local
binary private to the Mac user running Fairy. It does not consult the server's
database when invoked directly.

| Activity | Default targets in priority order | Actions besides open and observe |
| --- | --- | --- |
| douyin | Safari, Google Chrome | next, previous, play_pause, scan |
| read | Preview or Books for PDFs, Books for EPUB, TextEdit for other supported documents | next, previous |
| music | Music, QuickTime Player, VLC | play_pause |
| video | QuickTime Player, TV, VLC | play_pause |
| game | Chess or an explicitly selected app in a macOS game category | up, down, left, right, scan |
| desktop | Explicitly selected app | click for Calculator only |

VLC takes priority for MKV, WebM, Ogg and FLAC when allowed. The selected
player must support the actual file's codecs. The helper checks file type,
link count and the device and inode approved by the server immediately before
asking Launch Services to open a file.

Grant Accessibility on the backend Mac for observation, controls and Douyin.
Grant Screen Recording only if using `scan`. A signed stable build helps
preserve macOS permissions across upgrades. Missing permissions stop the
action. The helper does not prompt for a password or handle sign-in.

* Only `open` brings an app to the front. Other actions verify the active PID,
  bundle ID and application path. Douyin requires a verified HTTPS feed or
  video page on douyin.com. A detected sign-in wall returns `login_required`.
* Navigation and playback post one fixed key pair to the selected PID.
  `input_posted_effect_unverified` describes that dispatch. The app may ignore
  it. Calculator uses Accessibility to press an enabled named button from
  `0–9`, `.`, `+`, `-`, `×`, `÷`, `=`, `AC`.
* `scan` takes one in-memory image through a ScreenCaptureKit window filter.
  It requires a unique visible window matching the focused Accessibility
  window's owner and bounds. No full-display fallback is available. Vision
  runs locally. Home returns a count and fixed state markers only. Raw AX
  strings, OCR text and images are excluded from Home results.
* `ax-tree`, `ocr` and `ocr-pdf` are separate local inspection tools that
  return content. They are never used as a fallback for Home actions.

The unit tests use synthetic documents and window metadata. They do not
grant permissions, capture desktop content or operate installed apps. Test
signing, permissions, focus changes and app-specific shortcuts in a separate
macOS session before unattended use.
