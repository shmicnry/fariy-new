import XCTest
@testable import FairyMacBridgeCore

final class LiveTests: XCTestCase {
    func testDelayedFinalFocusCheckCannotOutliveAPermit() throws {
        var checked = false
        var now = ContinuousClock.now
        XCTAssertThrowsError(try withLivePermit("dispatch", permit: { _ in
            now.advanced(by: .milliseconds(2))
        }, now: { now }) {
            checked = true
            now = now.advanced(by: .milliseconds(3))
        })
        XCTAssertTrue(checked)
        XCTAssertThrowsError(try withLivePermit("read", permit: { _ in .now }) {
            XCTFail("already expired")
        })
        XCTAssertNoThrow(try withLivePermit("read", permit: { _ in
            ContinuousClock.now.advanced(by: .seconds(1))
        }) {})
    }

    func testNoDeviceNameOrRawIdentifierAndNoFallback() throws {
        let identifier = externalCameraID("same-model-serial-one")
        let other = externalCameraID("same-model-serial-two")
        XCTAssertEqual(identifier.count, 64)
        XCTAssertNotEqual(identifier, other)
        XCTAssertEqual(try cameraIndex(identifier, ids: [other, identifier]), 1)
        XCTAssertThrowsError(try cameraIndex(identifier, ids: [other]))
        XCTAssertThrowsError(try cameraIndex(identifier, ids: [identifier, identifier]))
        XCTAssertThrowsError(try cameraIndex("private", ids: ["private"]))
    }

    func testPointingCannotBecomeAnInputOrInspectArbitraryApps() throws {
        var request = HomeRequest(activity: "desktop", action: "point", bundleID: "com.apple.calculator")
        request.control = "="
        XCTAssertThrowsError(try request.operation())
        request.requireIdle = true
        XCTAssertEqual(try request.operation(), .point)
        request.control = "send"
        XCTAssertThrowsError(try request.operation())
        var other = HomeRequest(activity: "desktop", action: "point", bundleID: "com.apple.Safari")
        other.requireIdle = true
        other.control = "7"
        XCTAssertThrowsError(try other.operation())
    }

    func testPointConversionRejectsInvalidOrDriftingGeometry() throws {
        let window = CGRect(x: 0, y: 100, width: 500, height: 700)
        let rect = CGRect(x: 140, y: 700, width: 60, height: 30)
        XCTAssertEqual(try markerFrame(rect, window: window, height: 900),
                       CGRect(x: 140, y: 170, width: 60, height: 30))
        XCTAssertThrowsError(try markerFrame(.zero, window: window, height: 900))
        XCTAssertThrowsError(try markerFrame(rect.offsetBy(dx: 380, dy: 0), window: window, height: 900))
        XCTAssertThrowsError(try markerFrame(rect, window: window, height: .infinity))
    }
}
