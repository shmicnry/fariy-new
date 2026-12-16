import AppKit
import ApplicationServices

// AX uses the primary display's top-left origin. Never point outside the
// verified window and never accept a position supplied by a caller.
func markerFrame(_ rect: CGRect, window: CGRect, height: CGFloat) throws -> CGRect {
    guard height.isFinite, height > 0, !window.isEmpty, !window.isInfinite, !rect.isEmpty,
        rect.minX.isFinite, rect.minY.isFinite, rect.width <= 400, rect.height <= 240,
        window.contains(rect)
    else { throw mismatch }
    return CGRect(x: rect.minX, y: height - rect.maxY, width: rect.width, height: rect.height)
}

@MainActor
func showMarker(_ initial: InputTarget<AXUIElement>, verify: () throws -> InputTarget<AXUIElement>) async throws {
    func frame() throws -> CGRect {
        guard let button = initial.button, let main = NSScreen.screens.first else { throw mismatch }
        return try markerFrame(bounds(button), window: bounds(initial.window), height: main.frame.height)
    }
    let rect = try frame()
    let panel = NSPanel(contentRect: rect, styleMask: [.nonactivatingPanel, .borderless],
                        backing: .buffered, defer: false)
    panel.level = .floating
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.hasShadow = false
    panel.ignoresMouseEvents = true
    panel.hidesOnDeactivate = false
    panel.sharingType = .none
    guard let view = panel.contentView else { throw mismatch }
    view.wantsLayer = true
    view.layer?.borderWidth = 3
    view.layer?.borderColor = NSColor.systemIndigo.cgColor
    view.layer?.backgroundColor = NSColor.systemIndigo.withAlphaComponent(0.12).cgColor
    view.layer?.cornerRadius = min(14, rect.height / 2)
    defer { panel.orderOut(nil) }
    let deadline = ContinuousClock.now.advanced(by: .milliseconds(1200))
    var shown = false
    repeat {
        try initial.verify(against: verify(), equal: { CFEqual($0, $1) })
        guard try frame() == rect, desktopIdle() else { throw mismatch }
        if !shown {
            panel.orderFrontRegardless()
            guard panel.isVisible else { throw mismatch }
            shown = true
        }
        try await Task.sleep(for: .milliseconds(120))
    } while ContinuousClock.now < deadline
}
