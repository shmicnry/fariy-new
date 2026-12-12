import ApplicationServices
import Foundation
import ScreenCaptureKit

private let windowUnavailable = BridgeError(errorDescription: "window_ocr_unavailable")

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

private func bounds(_ window: AXUIElement) throws -> CGRect {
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

@MainActor
func scanWindow(_ request: HomeRequest, pid: pid_t, verifyFocus: () throws -> AXUIElement) async throws
    -> [String]
{
    guard CGPreflightScreenCaptureAccess() else {
        throw BridgeError(errorDescription: "screen_recording_permission_required")
    }
    let original = try verifyFocus()
    let frame = try bounds(original)
    let shared = try? await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let windows = shared?.windows else { throw windowUnavailable }
    let candidates = windows.compactMap { window -> WindowCandidate? in
        guard let owner = window.owningApplication else { return nil }
        return WindowCandidate(
            id: window.windowID, bundleID: owner.bundleIdentifier, pid: owner.processID,
            frame: window.frame, visible: window.isOnScreen, layer: window.windowLayer)
    }
    let id = try matchingWindow(candidates, bundleID: request.bundleID, pid: pid, frame: frame)
    guard let target = windows.first(where: { $0.windowID == id }) else { throw windowUnavailable }
    // A window-only filter excludes unrelated windows even if they overlap.
    // Never fall back to a display, a screen rectangle, or a different app.
    let filter = SCContentFilter(desktopIndependentWindow: target)
    let config = SCStreamConfiguration()
    let scale = min(2, 1800 / max(frame.width, frame.height))
    config.width = max(1, Int(frame.width * scale))
    config.height = max(1, Int(frame.height * scale))
    config.showsCursor = false
    if #available(macOS 14.2, *) { config.includeChildWindows = false }
    guard CFEqual(original, try verifyFocus()), try bounds(original) == frame else { throw windowUnavailable }
    let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
    guard let image, CFEqual(original, try verifyFocus()), try bounds(original) == frame,
        let lines = try? recognizeImage(image)["lines"] as? [[String: Any]]
    else { throw windowUnavailable }
    return lines.compactMap { $0["text"] as? String }
}
