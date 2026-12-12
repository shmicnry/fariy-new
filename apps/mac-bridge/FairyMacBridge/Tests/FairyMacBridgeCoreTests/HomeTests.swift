import ApplicationServices
import CoreGraphics
import XCTest

@testable import FairyMacBridgeCore

final class HomeTests: XCTestCase {
    func testDisplayConnectionIsInitializedBeforeUsingWindowFilters() throws {
        var probes = 0
        try connectWindowServer {
            probes += 1
            return 1
        }
        XCTAssertEqual(probes, 1)
        XCTAssertThrowsError(try connectWindowServer { kCGNullDirectDisplay }) { error in
            XCTAssertEqual(error.localizedDescription, "window_ocr_unavailable")
        }
    }

    func testApplicationFocusCanBeCorroboratedWhenSystemWideQueryFails() {
        let view = HomeRequest(activity: "game", action: "scan", bundleID: "com.apple.Chess")
        let move = HomeRequest(activity: "game", action: "left", bundleID: "com.apple.Chess")
        for request in [view, move] {
            XCTAssertTrue(request.acceptsAppFocus(.cannotComplete, pid: 75, owner: 75, frontmost: true, main: true))
            XCTAssertFalse(request.acceptsAppFocus(.cannotComplete, pid: 75, owner: 76, frontmost: true, main: true))
            XCTAssertFalse(request.acceptsAppFocus(.cannotComplete, pid: 75, owner: 75, frontmost: false, main: true))
            XCTAssertFalse(request.acceptsAppFocus(.apiDisabled, pid: 75, owner: 75, frontmost: true, main: true))
            XCTAssertFalse(request.acceptsAppFocus(.success, pid: 75, owner: 75, frontmost: true, main: true))
            XCTAssertFalse(request.acceptsAppFocus(.cannotComplete, pid: 75, owner: 75, frontmost: nil, main: false))
        }
        XCTAssertTrue(view.acceptsAppFocus(.cannotComplete, pid: 75, owner: 75, frontmost: nil, main: true))
        XCTAssertFalse(move.acceptsAppFocus(.cannotComplete, pid: 75, owner: 75, frontmost: nil, main: true))
    }

    func testChessBoardTileCanBeReadButCannotReceiveKeys() throws {
        let scan = HomeRequest(activity: "game", action: "scan", bundleID: "com.apple.Chess")
        var focus = HomeFocus(bundleID: scan.bundleID, pid: 3, role: "AXButton")
        try focus.validate(scan, expectedPID: 3)
        let move = HomeRequest(activity: "game", action: "left", bundleID: scan.bundleID)
        XCTAssertThrowsError(try focus.validate(move, expectedPID: 3))
        focus.secure = true
        XCTAssertThrowsError(try focus.validate(scan, expectedPID: 3))
    }

    func testWindowOnlyFocusIsLimitedToPassiveChecksOnVerifiedNativeWindows() {
        for (activity, action, bundle, allowed) in [
            ("game", "observe", "com.apple.Chess", true),
            ("game", "scan", "com.apple.Chess", true),
            ("desktop", "observe", "com.apple.calculator", true),
            ("desktop", "click", "com.apple.calculator", false),
            ("game", "left", "com.apple.Chess", false),
            ("game", "scan", "com.example.Game", false),
            ("douyin", "scan", "com.apple.Safari", false),
        ] {
            let request = HomeRequest(activity: activity, action: action, bundleID: bundle)
            for error in [AXError.noValue, .attributeUnsupported, .cannotComplete, .apiDisabled, .success] {
                let safe = allowed && [.noValue, .attributeUnsupported].contains(error)
                XCTAssertEqual(request.allowsWindowRead(error, standard: true, sensitive: false), safe)
                XCTAssertFalse(request.allowsWindowRead(error, standard: false, sensitive: false))
                XCTAssertFalse(request.allowsWindowRead(error, standard: true, sensitive: true))
            }
        }
    }

    func testActionsBelongToTheIntendedAppAndActivity() throws {
        let next = HomeRequest(activity: "douyin", action: "next", bundleID: "com.apple.Safari")
        XCTAssertEqual(try next.operation(), .key(125))
        let page = HomeRequest(activity: "read", action: "previous", bundleID: "com.apple.Preview")
        XCTAssertEqual(try page.operation(), .key(116))
        let pause = HomeRequest(activity: "video", action: "play_pause", bundleID: "com.apple.QuickTimePlayerX")
        XCTAssertEqual(try pause.operation(), .key(49))
        let game = HomeRequest(activity: "game", action: "left", bundleID: "com.example.Puzzle")
        XCTAssertThrowsError(try game.operation())
        XCTAssertEqual(try game.operation(isGame: true), .key(123))
        for (activity, action, bundle) in [
            ("douyin", "next", "com.apple.Terminal"),
            ("desktop", "return", "com.tencent.xinWeChat"),
            ("desktop", "play_pause", "com.apple.Safari"),
            ("music", "play_pause", "com.apple.Terminal"),
            ("game", "send", "com.apple.Chess"),
            ("video", "left", "com.apple.QuickTimePlayerX"),
        ] {
            XCTAssertThrowsError(
                try HomeRequest(activity: activity, action: action, bundleID: bundle).operation())
        }
    }

    func testCalculatorPressIsLimitedToNamedControls() throws {
        let plus = HomeRequest(
            activity: "desktop", action: "click", bundleID: "com.apple.calculator", control: "+")
        XCTAssertEqual(try plus.operation(), .button("+"))
        for (bundle, control) in [("com.apple.calculator", "Paste"), ("com.apple.Safari", "+")] {
            let request = HomeRequest(activity: "desktop", action: "click", bundleID: bundle, control: control)
            XCTAssertThrowsError(try request.operation())
        }
    }

    func testDouyinOnlyAcceptsTheActiveWebDocumentOnTheTrustedOrigin() throws {
        let request = HomeRequest(activity: "douyin", action: "next", bundleID: "com.apple.Safari")
        for url in [
            nil, "https://douyin.com.evil.test/", "https://douyin.com@evil.test/",
            "http://www.douyin.com", "https://www.douyin.com:8443/", "file:///tmp/douyin.com",
        ] {
            let focus = HomeFocus(bundleID: request.bundleID, pid: 12, document: url)
            XCTAssertThrowsError(try focus.validate(request, expectedPID: 12))
        }
        let focus = HomeFocus(
            bundleID: request.bundleID, pid: 12, document: "https://www.douyin.com/?recommend=1",
            role: "AXWebArea")
        XCTAssertNoThrow(try focus.validate(request, expectedPID: 12))
    }

    func testStopsOnLoginSecureInputOrFocusChange() {
        let request = HomeRequest(activity: "music", action: "play_pause", bundleID: "com.apple.Music")
        let cases: [(HomeFocus, String)] = [
            (HomeFocus(bundleID: request.bundleID, pid: 21), "focus_mismatch"),
            (HomeFocus(bundleID: "com.apple.Safari", pid: 12), "focus_mismatch"),
            (HomeFocus(bundleID: request.bundleID, pid: 12, role: "AXTextField"), "unsafe_focus"),
            (HomeFocus(bundleID: request.bundleID, pid: 12, role: "AXButton"), "unsafe_focus"),
            (HomeFocus(bundleID: request.bundleID, pid: 12, secure: true), "unsafe_focus"),
            (HomeFocus(bundleID: request.bundleID, pid: 12, login: true), "login_required"),
        ]
        for (focus, expected) in cases {
            XCTAssertThrowsError(try focus.validate(request, expectedPID: 12)) { error in
                XCTAssertEqual(error.localizedDescription, expected)
            }
        }
    }

    func testHelperRejectsPassingFilesToArbitraryAppsOrRemoteURLs() {
        for (activity, bundle, path) in [
            ("desktop", "com.apple.Terminal", "/tmp/start.command"),
            ("douyin", "com.apple.Safari", "https://example.org/"),
            ("video", "com.apple.QuickTimePlayerX", "https://example.org/test.mp4"),
            ("music", "com.apple.Music", "/tmp/run.command"),
        ] {
            let request = HomeRequest(activity: activity, action: "open", bundleID: bundle, path: path)
            XCTAssertThrowsError(try request.operation())
        }
    }

    func testDoesNotTreatAnOptionalSignInButtonAsAnAuthenticationWall() {
        XCTAssertFalse(loginRequired(["首页", "登录", "推荐"]))
        XCTAssertTrue(loginRequired(["请先登录后继续观看"]))
        XCTAssertTrue(loginRequired(["扫码登录"]))
    }
}

extension HomeTests {
    func testScanIsBoundedToSelectedActivities() throws {
        let game = HomeRequest(activity: "game", action: "scan", bundleID: "com.apple.Chess")
        XCTAssertEqual(try game.operation(), .scan)
        let browser = HomeRequest(activity: "douyin", action: "scan", bundleID: "com.apple.Safari")
        XCTAssertEqual(try browser.operation(), .scan)
        let other = HomeRequest(activity: "desktop", action: "scan", bundleID: "com.apple.Safari")
        XCTAssertThrowsError(try other.operation())
        for path in ["message", "user/profile", "wallet", "chat"] {
            let focus = HomeFocus(
                bundleID: browser.bundleID, pid: 2, document: "https://www.douyin.com/" + path,
                role: "AXWebArea")
            XCTAssertThrowsError(try focus.validate(browser, expectedPID: 2))
        }
    }

    func testWindowSelectionRequiresOneExactVisibleMatch() throws {
        let frame = CGRect(x: 1, y: 2, width: 800, height: 640)
        let target = WindowCandidate(id: 4, bundleID: "com.apple.Chess", pid: 7, frame: frame)
        func match(_ candidates: [WindowCandidate]) throws -> UInt32 {
            try matchingWindow(candidates, bundleID: target.bundleID, pid: target.pid, frame: frame)
        }
        let others = [
            WindowCandidate(id: 5, bundleID: "com.apple.Chess", pid: 7, frame: .zero),
            WindowCandidate(id: 6, bundleID: "com.apple.Chess", pid: 8, frame: frame),
            WindowCandidate(id: 7, bundleID: "com.apple.Safari", pid: 7, frame: frame),
            WindowCandidate(id: 8, bundleID: "com.apple.Chess", pid: 7, frame: frame, visible: false),
            WindowCandidate(id: 9, bundleID: "com.apple.Chess", pid: 7, frame: frame, layer: 1),
        ]
        XCTAssertEqual(try match(others + [target]), target.id)
        XCTAssertThrowsError(try match(others))
        XCTAssertThrowsError(try match([target, target]))
    }

    func testObservationReturnsOnlyKnownStateAndNoRawText() throws {
        let summary = try observationSummary(["账号 alice@example.com", "暂停", "私聊消息", "0x123456"])
        XCTAssertTrue(summary.contains("暂停"))
        XCTAssertFalse(summary.contains("alice"))
        XCTAssertFalse(summary.contains("私聊"))
        XCTAssertFalse(summary.contains("123456"))
        XCTAssertThrowsError(try observationSummary(["扫码登录", "personal data"]))
    }

    func testOpenChecksSelectedFileIdentityAtExecution() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".txt")
        try Data("book".utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        let info = try FileManager.default.attributesOfItem(atPath: file.path)
        var request = HomeRequest(
            activity: "read", action: "open", bundleID: "com.apple.TextEdit",
            path: file.resolvingSymlinksInPath().path,
            device: (info[.systemNumber] as? NSNumber)?.uint64Value,
            inode: (info[.systemFileNumber] as? NSNumber)?.uint64Value)
        XCTAssertEqual(try request.launchURL(), file.resolvingSymlinksInPath())
        request.inode = 0
        XCTAssertThrowsError(try request.launchURL())
    }
}

extension HomeTests {
    func testLocalizedCalculatorButtonsUseExactLabels() {
        XCTAssertTrue(matchesCalculatorControl("+", labels: ["加"]))
        XCTAssertTrue(matchesCalculatorControl("-", labels: ["Subtract"]))
        XCTAssertTrue(matchesCalculatorControl("AC", labels: ["全部清除"]))
        XCTAssertFalse(matchesCalculatorControl("=", labels: ["Submit"]))
        XCTAssertFalse(matchesCalculatorControl("7", labels: ["17"]))
        XCTAssertFalse(matchesCalculatorControl("AC", labels: ["AC / Clear History"]))
    }

    func testCannotPostWhenFocusedElementRoleIsUnavailable() {
        let request = HomeRequest(activity: "game", action: "left", bundleID: "com.apple.Chess")
        XCTAssertThrowsError(
            try HomeFocus(bundleID: request.bundleID, pid: 123).validate(request, expectedPID: 123))
    }
}

extension HomeTests {
    func testBrowserMustKeepTheFocusedWebAreaAndDocumentOnTheFeed() {
        let request = HomeRequest(activity: "douyin", action: "next", bundleID: "com.apple.Safari")
        let page = "https://www.douyin.com/video/123"
        let valid = HomeFocus(
            bundleID: request.bundleID, pid: 5, document: page, role: "AXWebArea", webURL: page)
        XCTAssertNoThrow(try valid.validate(request, expectedPID: 5))
        var unrelated = valid
        unrelated.webURL = "https://example.org/"
        XCTAssertThrowsError(try unrelated.validate(request, expectedPID: 5))
        var login = valid
        login.document = "https://www.douyin.com/login"
        XCTAssertThrowsError(try login.validate(request, expectedPID: 5)) { error in
            XCTAssertEqual(error.localizedDescription, "login_required")
        }
    }
}

extension HomeTests {
    func testIdleRequiresUnlockedActiveOwnerSessionAndAtLeastTwoMinutesOfInactivity() {
        let session: [String: Any] = [
            "kCGSSessionUserIDKey": 502, "kCGSSessionOnConsoleKey": true,
            "kCGSessionLoginDoneKey": true,
        ]
        func idle(_ data: [String: Any]?, _ seconds: Double = 120, app: String? = "com.apple.Finder") -> Bool {
            isIdleSession(data, owner: 502, idleSeconds: seconds, frontmost: app)
        }
        XCTAssertNotNil(CGEventType(rawValue: UInt32.max))
        XCTAssertTrue(idle(session))
        XCTAssertFalse(idle(session, 119.999))
        XCTAssertFalse(idle(session, .infinity))
        XCTAssertFalse(idle(session, .nan))
        XCTAssertFalse(idle(nil))
        XCTAssertFalse(idle([:]))
        XCTAssertFalse(idle(session, app: nil))
        XCTAssertFalse(idle(session, app: "com.apple.loginwindow"))
        XCTAssertFalse(idle(session, app: "com.apple.ScreenSaver.Engine"))
        for (key, value) in [
            "CGSSessionScreenIsLocked": true, "kCGSSessionOnConsoleKey": false,
            "kCGSessionLoginDoneKey": false, "kCGSSessionUserIDKey": 501,
        ] as [String: Any] {
            var unavailable = session
            unavailable[key] = value
            XCTAssertFalse(idle(unavailable))
        }
    }
}
