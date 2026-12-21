import CoreGraphics
import XCTest

@testable import FairyMacBridgeCore

final class HomeGuardTests: XCTestCase {
    private func request(_ flag: String) throws -> HomeRequest {
        let input = """
        {"activity":"douyin","action":"open","bundle_id":"com.apple.Safari"\(flag)}
        """
        return try JSONDecoder().decode(HomeRequest.self, from: Data(input.utf8))
    }

    func testMalformedIdleFlagCannotSilentlyDisableGuard() {
        for flag in ["1", "\"true\"", "{}", "[]"] {
            XCTAssertThrowsError(try request(",\"require_idle\":" + flag))
        }
    }

    func testIdleGuardProbesOnlyWhenEnabledAndReportsTakeover() throws {
        var checks = 0
        func activeUser() -> Bool {
            checks += 1
            return false
        }
        for flags in ["", ",\"require_idle\":false"] {
            let manual = try request(flags)
            try manual.checkIdle(activeUser())
            XCTAssertNil(try manual.response("foreground_verified", labels: [])["idle_guarded"])
        }
        XCTAssertEqual(checks, 0)
        let automatic = try request(",\"require_idle\":true")
        try automatic.checkIdle(true)
        XCTAssertEqual(try automatic.response("foreground_verified", labels: [])["idle_guarded"] as? Bool, true)
        XCTAssertThrowsError(try automatic.checkIdle(activeUser())) { error in
            XCTAssertEqual(error.localizedDescription, "desktop_interrupted")
        }
        XCTAssertThrowsError(try automatic.checkIdle(activeUser(), dispatched: true)) { error in
            XCTAssertEqual(error.localizedDescription, "outcome_unknown")
        }
        XCTAssertEqual(checks, 2)
    }

    func testOnlyStartupCanWaitForBrowserFocusAndOnlyBriefly() throws {
        var value = try request("")
        XCTAssertTrue(value.canWaitForNavigation("focus_mismatch", elapsed: .milliseconds(150)))
        XCTAssertFalse(value.canWaitForNavigation("focus_mismatch", elapsed: .seconds(2)))
        XCTAssertTrue(value.canWaitForNavigation("document_mismatch", elapsed: .seconds(2)))
        XCTAssertFalse(value.canWaitForNavigation("document_mismatch", elapsed: .seconds(4)))
        for code in ["desktop_interrupted", "unsafe_focus", "login_required", "outcome_unknown"] {
            XCTAssertFalse(value.canWaitForNavigation(code, elapsed: .zero))
        }
        value = HomeRequest(activity: "douyin", action: "next", bundleID: value.bundleID)
        XCTAssertFalse(value.canWaitForNavigation("focus_mismatch", elapsed: .zero))
        value = HomeRequest(activity: "desktop", action: "open", bundleID: value.bundleID)
        XCTAssertFalse(value.canWaitForNavigation("focus_mismatch", elapsed: .zero))
    }

    func testWindowGuardOnlyForSupportedActionsWithCanonicalIdentity() throws {
        var open = try request(",\"bind_window\":true")
        XCTAssertEqual(try open.operation(), .open)
        open.expectedWindow = "2:4"
        XCTAssertThrowsError(try open.operation())
        let safari = "com.apple.Safari"
        var next = HomeRequest(activity: "douyin", action: "next", bundleID: safari, bindWindow: true)
        next.postID = "301"
        XCTAssertThrowsError(try next.operation())
        for malformed in ["0:2", "1:0", "-2:1", "+1:2", "01:2", "1:2:3", "1:3\n", "2147483648:3", "1:4294967296"] {
            next.expectedWindow = malformed
            XCTAssertThrowsError(try next.operation(), malformed)
        }
        next.expectedWindow = "44:5"
        next.postID = nil
        XCTAssertThrowsError(try next.operation())
        next.postID = "301"
        XCTAssertEqual(try next.operation(), .key(125))
        next.bindWindow = false
        XCTAssertThrowsError(try next.operation())
        for invalid in [
            HomeRequest(activity: "douyin", action: "scan", bundleID: safari, bindWindow: true),
            HomeRequest(activity: "desktop", action: "observe", bundleID: safari, bindWindow: true),
            HomeRequest(activity: "game", action: "open", bundleID: "com.apple.Chess", bindWindow: true),
        ] {
            XCTAssertThrowsError(try invalid.operation())
        }
    }

    func testVisibleQuartzMetadataOnlyBindsToTheExactBrowserWindow() throws {
        let tracked = try request(",\"bind_window\":true")
        let frame = CGRect(x: -12, y: 10, width: 550, height: 400)
        func item(_ pid: Int, _ id: Int, layer: Int = 0, visible: Bool = true) -> [String: Any] {
            [
                kCGWindowOwnerPID as String: NSNumber(value: pid),
                kCGWindowNumber as String: NSNumber(value: id),
                kCGWindowLayer as String: NSNumber(value: layer),
                kCGWindowBounds as String: frame.dictionaryRepresentation,
                kCGWindowIsOnscreen as String: NSNumber(value: visible),
            ]
        }
        let others = [item(42, 2), item(41, 2, layer: 1), item(41, 2, visible: false)]
        let input = [item(41, 1)] + others
        XCTAssertEqual(try tracked.windowToken(info: input, pid: 41, frame: frame), "41:1")
        XCTAssertThrowsError(try tracked.windowToken(info: others, pid: 41, frame: frame))
        XCTAssertThrowsError(try tracked.windowToken(info: input + [item(41, 2)], pid: 41, frame: frame))
        var first = item(41, 1)
        var second = item(41, 2)
        first[kCGWindowName as String] = "Draft"
        second[kCGWindowName as String] = "Other"
        XCTAssertEqual(try tracked.windowToken(info:[first,second],pid:41,frame:frame,title:"Draft"),"41:1")
        XCTAssertThrowsError(try tracked.windowToken(info:[first,second],pid:41,frame:frame,title:"Dr"))
        second[kCGWindowName as String] = "Draft"
        XCTAssertThrowsError(try tracked.windowToken(info:[first,second],pid:41,frame:frame,title:"Draft"))
        var incomplete = item(41, 2)
        incomplete.removeValue(forKey: kCGWindowNumber as String)
        XCTAssertThrowsError(try tracked.windowToken(info: input + [incomplete], pid: 41, frame: frame))
    }

    func testWindowTokenRequiresExactSingleMatchAndStaysOutOfOtherReplies() throws {
        let frame = CGRect(x: -200, y: 4, width: 750, height: 800)
        let safari = "com.apple.Safari"
        let target = WindowCandidate(id: 6, bundleID: safari, pid: 28, frame: frame)
        let other = WindowCandidate(id: 7, bundleID: safari, pid: 28, frame: frame)
        var tracked = try request(",\"bind_window\":true")
        let token = try tracked.windowToken([target], pid: 28, frame: frame)
        XCTAssertEqual(token, "28:6")
        XCTAssertEqual(try tracked.response("foreground_verified", labels: [], windowToken: token)["window_token"] as? String, token)
        XCTAssertThrowsError(try tracked.response("foreground_verified", labels: []))
        XCTAssertNil(try request("").response("foreground_verified", labels: [], windowToken: token)["window_token"])
        tracked = HomeRequest(activity: "douyin", action: "observe", bundleID: safari, bindWindow: true, expectedWindow: token)
        XCTAssertNoThrow(try tracked.operation())
        XCTAssertEqual(try tracked.windowToken([target], pid: 28, frame: frame), token)
        for candidates in [[], [target, other], [other], [WindowCandidate(id: 0, bundleID: safari, pid: 28, frame: frame)]] {
            XCTAssertThrowsError(try tracked.windowToken(candidates, pid: 28, frame: frame)) { error in
                XCTAssertEqual(error.localizedDescription, "document_mismatch")
            }
        }
        XCTAssertThrowsError(try tracked.windowToken([target], pid: 29, frame: frame))
        XCTAssertThrowsError(try tracked.windowToken([target], pid: 28, frame: frame.offsetBy(dx: 1, dy: 0)))
    }

    func testFinalCheckStopsChangedFocusWindowPageDocumentOrUserInput() throws {
        let focus = HomeFocus(bundleID: "com.apple.Safari", pid: 8, document: "https://www.douyin.com/video/7",
                              role: "AXWebArea", webURL: "https://www.douyin.com/video/7")
        let original = InputTarget(window: 12, element: 8, focus: focus, webArea: 5, button: nil, token: "8:5")
        var events = 0
        func perform(_ fresh: InputTarget<Int>, idle: Bool = true, succeeded: Bool = true) throws {
            let guarded = try request(",\"require_idle\":true")
            try original.dispatch(against: fresh, equal: ==, check: { try guarded.checkIdle(idle) }) {
                events += 1
                return succeeded
            }
        }
        var changed = original
        changed.window = 13
        XCTAssertThrowsError(try perform(changed))
        changed = original
        changed.focus.document = "https://www.douyin.com/video/8"
        XCTAssertThrowsError(try perform(changed))
        changed = original
        changed.focus.webURL = "https://www.douyin.com/video/9"
        XCTAssertThrowsError(try perform(changed))
        changed = original
        changed.token = "8:4"
        XCTAssertThrowsError(try perform(changed))
        changed = original
        changed.element = 9
        XCTAssertThrowsError(try perform(changed))
        changed = original
        changed.webArea = nil
        XCTAssertThrowsError(try perform(changed))
        changed = original
        changed.button = 15
        XCTAssertThrowsError(try perform(changed))
        XCTAssertThrowsError(try perform(original, idle: false))
        XCTAssertEqual(events, 0)
        try perform(original)
        XCTAssertEqual(events, 1)
        XCTAssertThrowsError(try perform(original, succeeded: false)) { error in
            XCTAssertEqual(error.localizedDescription, "outcome_unknown")
        }
        XCTAssertEqual(events, 2)
    }

    func testCalculatorControlMustBeUniqueEnabledAndInTheCurrentWindow() throws {
        XCTAssertEqual(try calculatorButton([3], complete: true) { $0 == 3 }, 3)
        XCTAssertThrowsError(try calculatorButton([3, 4], complete: true) { $0 == 3 })
        XCTAssertThrowsError(try calculatorButton([3], complete: true) { _ in false })
        XCTAssertThrowsError(try calculatorButton([3], complete: false) { _ in true })
    }
}
