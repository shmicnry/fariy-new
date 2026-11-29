#if os(macOS)
import AppKit
import XCTest
@testable import FairyApp

@MainActor
final class PetPositionTests: XCTestCase {
    private let frame = NSRect(x: 0, y: 25, width: 1440, height: 875)
    private let size = DesktopPetController.stageSize

    func testDefaultOriginSitsInsideVisibleFrame() {
        let origin = DesktopPetController.origin(
            normalizedX: nil, normalizedY: nil, in: frame, size: size
        )
        XCTAssertGreaterThanOrEqual(origin.x, frame.minX)
        XCTAssertGreaterThanOrEqual(origin.y, frame.minY)
        XCTAssertLessThanOrEqual(origin.x + size.width, frame.maxX)
        XCTAssertLessThanOrEqual(origin.y + size.height, frame.maxY)
    }

    func testSavedFractionRestoresProportionallyOnSmallerScreen() {
        let smaller = NSRect(x: 0, y: 25, width: 1024, height: 640)
        let origin = DesktopPetController.origin(
            normalizedX: 0.5, normalizedY: 0.35, in: smaller, size: size
        )
        XCTAssertEqual(origin.x, smaller.minX + 0.5 * smaller.width, accuracy: 0.001)
        XCTAssertEqual(origin.y, smaller.minY + 0.35 * smaller.height, accuracy: 0.001)
    }

    func testOffscreenPositionClampsBackIntoVisibleFrame() {
        let origin = DesktopPetController.origin(
            normalizedX: 1.4, normalizedY: -0.3, in: frame, size: size
        )
        XCTAssertEqual(origin.x, frame.maxX - size.width, accuracy: 0.001)
        XCTAssertEqual(origin.y, frame.minY, accuracy: 0.001)
    }

    func testStageLargerThanVisibleFrameKeepsItsOriginOnScreen() {
        let small = NSRect(x: 30, y: 80, width: 160, height: 300)
        let origin = DesktopPetController.origin(
            normalizedX: nil, normalizedY: nil, in: small, size: size
        )
        XCTAssertEqual(origin, small.origin)
    }

    func testClickThroughKeepsRecoveryWindowInteractiveAndResetsOnHide() async throws {
        let application = NSApplication.shared
        let controller = DesktopPetController()
        controller.setVisible(true, model: FairyModel())
        defer { controller.hide() }
        for _ in 0..<20 where !controller.isVisible {
            try await Task.sleep(for: .milliseconds(10))
        }
        let stage = try XCTUnwrap(application.windows.first { $0.title == "Fairy 桌宠" })

        controller.setClickThrough(true)
        let recovery = try XCTUnwrap(application.windows.first { $0.title == "Fairy 穿透控制" })
        XCTAssertTrue(controller.isClickThrough)
        XCTAssertTrue(stage.ignoresMouseEvents)
        XCTAssertTrue(recovery.isVisible)
        XCTAssertFalse(recovery.ignoresMouseEvents)

        controller.setClickThrough(false)
        XCTAssertFalse(stage.ignoresMouseEvents)
        XCTAssertFalse(recovery.isVisible)

        controller.setClickThrough(true)
        controller.hide()
        XCTAssertFalse(controller.isClickThrough)
        XCTAssertFalse(stage.ignoresMouseEvents)
        XCTAssertFalse(recovery.isVisible)
    }

    func testMouseDownRoutesSinglePressToDragAndDoubleClickToWorkspace() throws {
        let window = PetDragProbe(
            contentRect: NSRect(x: 0, y: 0, width: 100, height: 100),
            styleMask: .borderless, backing: .buffered, defer: true
        )
        let surface = FairyPetPointer.Surface(frame: window.contentLayoutRect)
        window.contentView = surface
        var opens = 0
        surface.onActivate = { opens += 1 }

        func event(clicks: Int) throws -> NSEvent {
            try XCTUnwrap(NSEvent.mouseEvent(
                with: .leftMouseDown, location: NSPoint(x: 50, y: 50),
                modifierFlags: [], timestamp: 1, windowNumber: window.windowNumber,
                context: nil, eventNumber: clicks, clickCount: clicks, pressure: 1
            ))
        }

        surface.mouseDown(with: try event(clicks: 1))
        XCTAssertEqual(window.drags, 1)
        XCTAssertEqual(opens, 0)
        surface.mouseDown(with: try event(clicks: 2))
        XCTAssertEqual(window.drags, 1)
        XCTAssertEqual(opens, 1)
    }
}
private final class PetDragProbe: NSWindow {
    private(set) var drags = 0
    override func performDrag(with event: NSEvent) { drags += 1 }
}
#endif
