// Isolated trial only. Never enumerate or capture a personal window.
import AppKit
import ApplicationServices
import ScreenCaptureKit
import Vision

enum Stop: Error { case binding, changed, permission, unavailable }
func read(_ el: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(el, key as CFString, &value) == .success ? value : nil
}
func sizeOf(_ w: AXUIElement) throws -> CGSize {
    var s = CGSize.zero
    guard let value = read(w, kAXSizeAttribute), CFGetTypeID(value) == AXValueGetTypeID(),
          AXValueGetValue(value as! AXValue, .cgSize, &s), s.width > 100, s.height > 100 else { throw Stop.binding }
    return s
}
func resize(_ w: AXUIElement, _ value: CGSize) throws {
    var size = value
    guard let raw = AXValueCreate(.cgSize, &size),
          AXUIElementSetAttributeValue(w, kAXSizeAttribute as CFString, raw) == .success else { throw Stop.unavailable }
}
@main struct Trial {
    @MainActor static func main() async {
        setbuf(stdout, nil)
        guard CGMainDisplayID() != kCGNullDirectDisplay else { return }
        _ = NSApplication.shared
        let args = CommandLine.arguments
        if args.count == 1 {
            let options = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
            print(AXIsProcessTrustedWithOptions(options), CGRequestScreenCaptureAccess())
            return
        }
        print("permissions", AXIsProcessTrusted(), CGPreflightScreenCaptureAccess())
        guard args.count > 1, args[1] != "check" else { return }
        func quiet() -> Bool {
            guard let any = CGEventType(rawValue: UInt32.max), let state = CGSessionCopyCurrentDictionary() as? [String: Any],
                  state["CGSSessionScreenIsLocked"] as? Bool != true else { return false }
            return CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: any) >= 5
        }
        guard quiet() else { print("input"); return }
        guard args.count == 3, AXIsProcessTrusted(), CGPreflightScreenCaptureAccess() else { return }
        let url = URL(fileURLWithPath: args[1]).resolvingSymlinksInPath()
        guard ["/System/Applications", "/System/Applications/Utilities", "/Applications"].contains(url.deletingLastPathComponent().path),
              ["png","txt"].contains(args[2]), let bundle = Bundle(url: url)?.bundleIdentifier else { print("not idle"); return }
        let prior = Set(NSRunningApplication.runningApplications(withBundleIdentifier: bundle).map(\.processIdentifier))
        let name = "Trial-" + UUID().uuidString.prefix(10)
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(String(name)).appendingPathExtension(args[2])
        let marker = String(Int.random(in: 210000...899999))
        do {
            if args[2] == "txt" {
                try ("\n\n    Reference ID " + marker + "\n").write(to: file, atomically: true, encoding: .utf8)
            } else {
                let img = NSImage(size: NSSize(width: CGFloat.random(in: 680...780).rounded(), height: CGFloat.random(in: 340...410).rounded()))
                img.lockFocus()
                NSColor.white.setFill()
                NSRect(origin:.zero,size:img.size).fill()
                (("ID " + marker) as NSString).draw(at: .init(x: 164, y: 144), withAttributes: [.font: NSFont.monospacedDigitSystemFont(ofSize: 54, weight: .regular),.foregroundColor: NSColor.black])
                img.unlockFocus()
                try NSBitmapImageRep(data: img.tiffRepresentation!)!.representation(using: .png, properties: [:])!.write(to: file)
            }
            print("created")
            let config = NSWorkspace.OpenConfiguration()
            config.addsToRecentItems = false
            config.createsNewApplicationInstance = true
            let app = try await NSWorkspace.shared.open([file], withApplicationAt: url, configuration: config)
            guard !prior.contains(app.processIdentifier), app.bundleURL?.resolvingSymlinksInPath() == url, app.bundleIdentifier == bundle else { throw Stop.binding }
            print("opened")
            let root = AXUIElementCreateApplication(app.processIdentifier)
            func focus() throws -> AXUIElement {
                guard quiet(), app.isActive, let list = read(root,kAXWindowsAttribute) as? [AXUIElement],
                      let front = read(root,kAXFocusedWindowAttribute),
                      let w = list.first(where: { CFEqual($0,front) }),
                      (read(w,kAXTitleAttribute) as? String)?.contains(name) == true,
                      (read(w,"AXSheets") as? [AXUIElement] ?? []).isEmpty else { throw Stop.binding }
                return w
            }
            for _ in 0..<48 {
                try await Task.sleep(for: .milliseconds(250))
                if (try? focus()) != nil { break }
            }
            // Opening a document can replace a provisional window. Bind only after
            // three consistent observations of the same synthetic document.
            let request = HomeRequest(activity:"desktop",action:"scan",bundleID:bundle,visualState:true)
            let pid = app.processIdentifier
            var previous: String?
            var stable = 0
            for _ in 0..<16 {
                try await Task.sleep(for:.milliseconds(300))
                guard quiet() else { throw Stop.changed }
                let current = try? activeWindowToken(request,pid:pid,window:focus())
                stable = current != nil && current == previous ? stable + 1 : 0
                previous = current
                if stable == 2 { break }
            }
            guard stable == 2, let identity = previous else { throw Stop.binding }
            let w = try focus()
            defer {
                if (try? focus()).map({ CFEqual($0,w) }) == true, let close = read(w,kAXCloseButtonAttribute) {
                    print("closed",AXUIElementPerformAction(close as! AXUIElement,kAXPressAction as CFString) == .success)
                }
            }
            let initial = try sizeOf(w)
            func check() throws {
                guard try CFEqual(focus(),w), try activeWindowToken(request,pid:pid,window:w) == identity else { throw Stop.changed }
            }
            func confidence(fast: Bool) async throws -> Float {
                try check()
                let token = try activeWindowToken(request, pid:pid, window:w)
                print("bound")
                let frame = try bounds(w)
                let lines = try await readWindowLines(request, pid:pid, frame:frame, liveToken:token, fast:fast) {
                    try check()
                    guard try activeWindowToken(request, pid:pid, window:w) == token,
                          try bounds(w) == frame else { throw Stop.changed }
                }
                let scores = lines.compactMap { line -> Float? in
                    let text = (line["text"] as? String ?? "").split(whereSeparator: { !$0.isNumber })
                    return text.contains(Substring(marker)) ? line["confidence"] as? Float : nil
                }
                print("ocr",lines.count,scores)
                return scores.count == 1 ? scores[0] : 0
            }
            func matches() async throws -> Bool {
                // Synthetic oracle only. Require an exact unique random ID, confirmed by
                // both recognition modes when a single reading has low confidence.
                let primary = try await confidence(fast:false)
                if primary >= 0.8 { return true }
                guard primary >= 0.5 else { return false }
                return try await confidence(fast:true) >= 0.5
            }
            try await Task.sleep(for:.milliseconds(750))
            let observed = try await matches()
            print("content",observed)
            guard observed else { throw Stop.unavailable }
            let goal = CGSize(width:initial.width + (initial.width > 800 ? -72 : 72),height:initial.height)
            try check()
            try resize(w,goal)
            print("requested")
            try await Task.sleep(for:.milliseconds(600))
            try check()
            let moved = try sizeOf(w) == goal
            print("resize",moved)
            let refreshed = (try? await matches()) == true
            try check()
            try resize(w,initial)
            try await Task.sleep(for:.milliseconds(450))
            try check()
            print("reobserve+restore",try sizeOf(w) == initial && moved && refreshed)
        } catch { print("stopped",type(of:error),error as? Stop as Any,(error as? BridgeError)?.errorDescription ?? "") }
    }
}
