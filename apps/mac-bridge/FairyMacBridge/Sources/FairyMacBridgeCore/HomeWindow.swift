import ApplicationServices
import Foundation
import ScreenCaptureKit

private let windowUnavailable = BridgeError(errorDescription: "window_ocr_unavailable")
private let wrongWindow = BridgeError(errorDescription: "document_mismatch")

// This helper runs without an AppKit event loop. ScreenCaptureKit assumes
// a CoreGraphics display connection already exists when it creates a filter.
func connectWindowServer(_ mainDisplay: () -> CGDirectDisplayID = CGMainDisplayID) throws {
    guard mainDisplay() != kCGNullDirectDisplay else { throw windowUnavailable }
}

struct WindowCandidate {
    let id: CGWindowID
    let bundleID: String
    let pid: pid_t
    let frame: CGRect
    var visible = true
    var layer = 0
}

func matchingWindow(_ windows: [WindowCandidate], bundleID: String, pid: pid_t, frame: CGRect) throws
    -> CGWindowID
{
    let matches = windows.filter {
        $0.bundleID == bundleID && $0.pid == pid && $0.visible && $0.layer == 0 && $0.frame == frame
    }
    guard !frame.isEmpty, matches.count == 1 else { throw windowUnavailable }
    return matches[0].id
}

extension HomeRequest {
    func windowToken(info: [[String: Any]], pid: pid_t, frame: CGRect, title: String? = nil) throws -> String {
        var candidates: [WindowCandidate] = []
        for item in info {
            guard item[kCGWindowOwnerPID as String] as? pid_t == pid,
                item[kCGWindowLayer as String] as? Int == 0,
                item[kCGWindowIsOnscreen as String] as? Bool == true
            else { continue }
            guard let raw = item[kCGWindowBounds as String] as? [String: Any],
                let rect = CGRect(dictionaryRepresentation: raw as CFDictionary),
                let id = item[kCGWindowNumber as String] as? CGWindowID
            else { throw wrongWindow }
            candidates.append(WindowCandidate(id: id, bundleID: bundleID, pid: pid, frame: rect))
        }
        // Titles are ephemeral tie breakers only. Never export them or choose by z-order.
        if candidates.filter({ $0.frame == frame }).count > 1, let title, !title.isEmpty {
            let ids = Set(info.compactMap { item -> CGWindowID? in
                guard item[kCGWindowOwnerPID as String] as? pid_t == pid,
                      item[kCGWindowName as String] as? String == title else { return nil }
                return item[kCGWindowNumber as String] as? CGWindowID
            })
            candidates.removeAll { !ids.contains($0.id) }
        }
        return try windowToken(candidates, pid: pid, frame: frame)
    }

    func windowToken(_ windows: [WindowCandidate], pid: pid_t, frame: CGRect) throws -> String {
        let id = try verifiedWindowID(windows, pid: pid, frame: frame)
        return "\(pid):\(id)"
    }

    private func verifiedWindowID(_ windows: [WindowCandidate], pid: pid_t, frame: CGRect) throws -> CGWindowID {
        guard pid > 0, let id = try? matchingWindow(windows, bundleID: bundleID, pid: pid, frame: frame),
            id != kCGNullWindowID
        else { throw wrongWindow }
        let value = "\(pid):\(id)"
        guard expectedWindow == nil || expectedWindow == value else { throw wrongWindow }
        return id
    }

    func captureID(_ windows: [WindowCandidate], pid: pid_t, frame: CGRect, liveToken: String?) throws -> CGWindowID {
        guard visualState == true else {
            return try matchingWindow(windows, bundleID: bundleID, pid: pid, frame: frame)
        }
        // Independently match the capture list against the current AX + Quartz
        // window, even on a first sample without a caller-supplied token.
        let id = try verifiedWindowID(windows, pid: pid, frame: frame)
        guard liveToken == "\(pid):\(id)" else { throw wrongWindow }
        return id
    }
}

// This is metadata only. The active PID, bundle and app URL have already been
// verified. Never inspect a title or capture an image to identify the window.
func activeWindowToken(_ request: HomeRequest, pid: pid_t, window: AXUIElement) throws -> String {
    guard let frame = try? bounds(window),
        let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]]
    else { throw wrongWindow }
    guard (try? bounds(window)) == frame else { throw wrongWindow }
    let title = attribute(window, kAXTitleAttribute as CFString) as? String
    return try request.windowToken(info: info, pid: pid, frame: frame, title: title)
}

// Only these fixed labels can leave the helper. Screenshots, OCR text and
// Accessibility strings (which can include account or chat data) stay local.
func observationSummary(_ labels: [String]) throws -> String {
    guard !loginRequired(labels) else { throw BridgeError(errorDescription: "login_required") }
    let markers = [
        "播放", "暂停", "下一条", "上一条", "推荐", "下一页", "上一页", "继续",
        "开始", "得分", "关卡", "胜利", "失败", "游戏结束", "Play", "Pause", "Game Over",
    ]
    let found = markers.filter { marker in labels.contains { $0.contains(marker) } }
    guard !labels.isEmpty else { return "" }
    return (["识别到 \(labels.count) 处文字"] + found).joined(separator: " · ")
}

func bounds(_ window: AXUIElement) throws -> CGRect {
    var position = CGPoint.zero
    var size = CGSize.zero
    guard let origin = attribute(window, kAXPositionAttribute as CFString),
        let extent = attribute(window, kAXSizeAttribute as CFString),
        CFGetTypeID(origin) == AXValueGetTypeID(), CFGetTypeID(extent) == AXValueGetTypeID(),
        AXValueGetValue(origin as! AXValue, .cgPoint, &position),
        AXValueGetValue(extent as! AXValue, .cgSize, &size),
        size.width.isFinite, size.height.isFinite, size.width > 0, size.height > 0
    else { throw windowUnavailable }
    return CGRect(origin: position, size: size)
}

func verifyScanAccess(accessibility: Bool, recording: Bool) throws {
    guard accessibility else { throw BridgeError(errorDescription: "accessibility_permission_required") }
    guard recording else { throw BridgeError(errorDescription: "screen_recording_permission_required") }
}

struct WindowScan {
    var labels: [String] = []
    var token: String?
    var vision: VisualState?
}

@MainActor
func scanWindow(
    _ request: HomeRequest, pid: pid_t, verifyFocus: () throws -> InputTarget<AXUIElement>
) async throws -> WindowScan {
    try verifyScanAccess(accessibility: AXIsProcessTrusted(), recording: CGPreflightScreenCaptureAccess())
    let original = try verifyFocus()
    let frame = try bounds(original.window)
    func recheck() throws {
        try verifyScanAccess(accessibility: AXIsProcessTrusted(), recording: CGPreflightScreenCaptureAccess())
        let fresh = try verifyFocus()
        if request.visualState == true {
            try original.verify(against: fresh, equal: { CFEqual($0, $1) })
        }
        guard CFEqual(original.window, fresh.window), try bounds(original.window) == frame else {
            throw windowUnavailable
        }
        try request.checkIdle(desktopIdle())
    }
    if request.calculatorScan {
        // Only the verified, enabled keypad is relevant. Never capture calculations.
        guard let controls = original.controls, !controls.names.isEmpty else { throw windowUnavailable }
        try recheck()
        return WindowScan(token: original.token, vision: try VisualState(controls: controls, lines: []))
    }
    let lines = try await readWindowLines(request, pid: pid, frame: frame, liveToken: original.token, recheck: recheck)
    if request.visualState == true {
        guard let controls = original.controls else { throw windowUnavailable }
        let vision = try VisualState(controls: controls, lines: lines)
        try recheck()
        return WindowScan(token: original.token, vision: vision)
    }
    return WindowScan(labels: lines.compactMap { $0["text"] as? String })
}

@MainActor
func readWindowLines(_ request: HomeRequest, pid: pid_t, frame: CGRect, liveToken: String?,
                     literalASCII: Bool = false, relativeScale: CGFloat = 1, recheck: () throws -> Void) async throws -> [[String: Any]] {
    try connectWindowServer()
    try recheck()
    let shared = try? await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let windows = shared?.windows else { throw windowUnavailable }
    let candidates = windows.compactMap { window -> WindowCandidate? in
        guard let owner = window.owningApplication else { return nil }
        return WindowCandidate(
            id: window.windowID, bundleID: owner.bundleIdentifier, pid: owner.processID,
            frame: window.frame, visible: window.isOnScreen, layer: window.windowLayer)
    }
    let scoped = candidates.filter { candidate in
        liveToken == nil || liveToken == "\(pid):\(candidate.id)"
    }
    let id = try request.captureID(scoped, pid: pid, frame: frame, liveToken: liveToken)
    guard let target = windows.first(where: { $0.windowID == id }) else { throw windowUnavailable }
    // A window-only filter excludes unrelated windows even if they overlap.
    // Never fall back to a display, a screen rectangle, or a different app.
    let filter = SCContentFilter(desktopIndependentWindow: target)
    let config = SCStreamConfiguration()
    let scale = min(2, 1800 / max(frame.width, frame.height)) * relativeScale
    config.width = max(1, Int(frame.width * scale))
    config.height = max(1, Int(frame.height * scale))
    config.showsCursor = false
    if #available(macOS 14.2, *) { config.includeChildWindows = false }
    try recheck()
    let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
    try recheck()
    guard let image, let lines = try? recognizeImage(image, literalASCII: literalASCII)["lines"] as? [[String: Any]]
    else { throw windowUnavailable }
    try recheck()
    return lines
}
