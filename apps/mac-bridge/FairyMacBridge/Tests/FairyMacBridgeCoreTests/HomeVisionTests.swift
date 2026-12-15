import ApplicationServices
import XCTest

@testable import FairyMacBridgeCore

final class HomeVisionTests: XCTestCase {
    private func request(
        _ activity: String = "desktop", _ bundle: String = "com.apple.calculator",
        action: String = "scan", flags: String = #","visual_state":true"#
    ) throws -> HomeRequest {
        let input = """
        {"activity":"\(activity)","action":"\(action)","bundle_id":"\(bundle)"\(flags)}
        """
        return try JSONDecoder().decode(HomeRequest.self, from: Data(input.utf8))
    }

    func testVisionIsAnExplicitReadOnlyOptInForThreeKindsOfWindows() throws {
        for flags in ["", #","visual_state":false"#] {
            XCTAssertThrowsError(try request(flags: flags).operation())
            XCTAssertEqual(try request("game", "com.apple.Chess", flags: flags).operation(), .scan)
        }
        for flags in [#","visual_state":1"#, #","visual_state":"true""#] {
            XCTAssertThrowsError(try request("douyin", "com.apple.Safari", flags: flags))
        }
        for action in ["observe", "open", "next", "play_pause"] {
            XCTAssertThrowsError(try request("douyin", "com.apple.Safari", action: action).operation())
        }
        XCTAssertThrowsError(try request("desktop", "com.apple.TextEdit").operation())
        XCTAssertThrowsError(try request("douyin", "com.apple.Terminal").operation())
        XCTAssertThrowsError(try request("game", "com.example.Puzzle").operation())
        XCTAssertEqual(try request("game", "com.example.Puzzle").operation(isGame: true), .scan)
        XCTAssertEqual(try request().operation(), .scan)
        XCTAssertEqual(try request("douyin", "com.google.Chrome").operation(), .scan)
    }

    func testScanCanPinAWindowButCannotClaimDispatchOrChangePID() throws {
        for flags in [
            #","visual_state":true,"bind_window":true"#,
            #","visual_state":true,"expected_window":"0:2""#,
            #","visual_state":true,"expected_window":"1:02""#,
            #","visual_state":true,"expected_window":"1:2","expected_pid":1"#,
            #","expected_window":"1:2""#,
        ] {
            XCTAssertThrowsError(try request("douyin", "com.apple.Safari", flags: flags).operation())
        }
        let scan = try request(flags: #","visual_state":true,"expected_window":"8:6","require_idle":true"#)
        XCTAssertEqual(try scan.operation(), .scan)
        XCTAssertThrowsError(try scan.checkIdle(false))
        let frame = CGRect(x: 0, y: 1, width: 400, height: 600)
        let exact = WindowCandidate(id: 6, bundleID: scan.bundleID, pid: 8, frame: frame)
        XCTAssertEqual(try scan.windowToken([exact], pid: 8, frame: frame), "8:6")
        XCTAssertThrowsError(try scan.windowToken([exact, exact], pid: 8, frame: frame))
        let other = WindowCandidate(id: 5, bundleID: scan.bundleID, pid: 8, frame: frame)
        XCTAssertThrowsError(try scan.windowToken([other], pid: 8, frame: frame))
    }

    func testChessWithoutTextNeedsAllSquaresAndNeverMeansVictory() throws {
        for n in [0, 63, 64, 65] {
            let controls = try VisualControls(activity: "game", labels: [], buttons: [], chessSquares: n)
            let state = try VisualState(controls: controls, lines: [])
            XCTAssertEqual(state.payload["controls"] as? [String], n == 64 ? ["board"] : [])
            XCTAssertEqual(state.payload["game"] as? String, "unknown")
        }
        XCTAssertEqual(try VisualControls(activity: "desktop", labels: [], buttons: [], chessSquares: 64).names, [])
    }

    func testUnknownFirstResponderOnlyAllowsVerifiedCalculatorKeypad() throws {
        let scan = try request()
        var focus = HomeFocus(bundleID: scan.bundleID, pid: 4, role: "AXUnknown")
        XCTAssertThrowsError(try focus.validate(scan, expectedPID: 4))
        XCTAssertNoThrow(try focus.validate(scan, expectedPID: 4, verifiedKeypad: true))
        XCTAssertThrowsError(try focus.validate(scan, expectedPID: 5, verifiedKeypad: true))
        XCTAssertThrowsError(try focus.validate(request(flags: ""), expectedPID: 4, verifiedKeypad: true))
        focus.secure = true
        XCTAssertThrowsError(try focus.validate(scan, expectedPID: 4, verifiedKeypad: true))
        let game = try request("game", "com.apple.Chess")
        let other = HomeFocus(bundleID: game.bundleID, pid: 4, role: "AXUnknown")
        XCTAssertThrowsError(try other.validate(game, expectedPID: 4, verifiedKeypad: true))
    }

    func testDiagnosticsDoNotExposeUnknownAXStrings() {
        XCTAssertEqual(calculatorMarker("blocked_role", role: "AXTextField", subrole: "secret"),
                       "calculator: blocked_role AXTextField other")
        XCTAssertEqual(calculatorMarker("focused_role", role: "private\nlabel", subrole: nil),
                       "calculator: focused_role other none")
    }

    func testMissingSystemFocusNeedsIndependentReadOnlyWindowEvidence() throws {
        let scan = try request("game", "com.apple.Chess")
        XCTAssertTrue(scan.acceptsAppFocus(.noValue, pid: 8, owner: 8, frontmost: true, main: true))
        XCTAssertFalse(scan.acceptsAppFocus(.noValue, pid: 8, owner: 9, frontmost: true, main: true))
        XCTAssertFalse(scan.acceptsAppFocus(.noValue, pid: 8, owner: 8, frontmost: false, main: true))
        XCTAssertFalse(scan.acceptsAppFocus(.noValue, pid: 8, owner: 8, frontmost: true, main: false))
        XCTAssertFalse(scan.acceptsAppFocus(.apiDisabled, pid: 8, owner: 8, frontmost: true, main: true))
        let key = try request("game", "com.apple.Chess", action: "left", flags: "")
        XCTAssertFalse(key.acceptsAppFocus(.noValue, pid: 8, owner: 8, frontmost: true, main: true))
    }

    func testCalculatorEnumeratesOnlyControlsWithoutCapture() throws {
        let scan = try request()
        let buttons = (0...9).map { [String($0)] }
        let controls = try VisualControls(activity: "desktop", labels: [], buttons: buttons)
        let state = try VisualState(controls: controls, lines: [])
        XCTAssertEqual(state.payload["controls"] as? [String], ["keypad"])
        XCTAssertEqual(state.payload["text_density"] as? String, "none")
        XCTAssertNoThrow(try scan.response("calculator_controls_observed", labels: [], windowToken: "5:8", vision: state))
        XCTAssertThrowsError(try scan.response("window_ocr_observed", labels: [], windowToken: "5:8", vision: state))
        XCTAssertThrowsError(try VisualControls(activity: "desktop", labels: [], buttons: buttons + [["0"]]))
    }

    func testCalculatorButtonFocusIsOnlyAllowedForItsExplicitVisualScan() throws {
        let scan = try request()
        var focus = HomeFocus(bundleID: scan.bundleID, pid: 4, role: "AXButton")
        XCTAssertNoThrow(try focus.validate(scan, expectedPID: 4))
        XCTAssertThrowsError(try focus.validate(request(flags: ""), expectedPID: 4))
        XCTAssertTrue(scan.allowsWindowRead(.noValue, standard: true, sensitive: false))
        XCTAssertFalse(scan.allowsWindowRead(.noValue, standard: true, sensitive: true))
        XCTAssertFalse(scan.allowsWindowRead(.noValue, standard: false, sensitive: false))
        focus.secure = true
        XCTAssertThrowsError(try focus.validate(scan, expectedPID: 4))
    }

    private func line(_ text: String, _ y: CGFloat = 0.5, confidence: Float = 0.95) -> [String: Any] {
        [
            "text": text, "confidence": confidence, "x": CGFloat(0.2), "y": y,
            "width": CGFloat(0.4), "height": CGFloat(0.08),
        ]
    }

    func testVisionResponseContainsOnlyTheFixedSchemaAndAnExactWindowToken() throws {
        let scan = try request(
            "douyin", "com.apple.Safari",
            flags: #","visual_state":true,"expected_window":"8:6","require_idle":true"#)
        let proof = "window_ocr_observed"
        let controls = try VisualControls(activity: "douyin", labels: ["私人标题"], buttons: [
            ["下一条"], ["暂停", "Pause"], ["上一条"], ["其他按钮"],
        ])
        let vision = try VisualState(controls: controls, lines: [
            line("读取下方指令 1234", 0.02), line("私人标题", 0.87), line("删除文件", 0.51), line("Game Over"),
        ])
        let result = try scan.response(
            proof, labels: ["私人标题"], postID: "987654", windowToken: "8:6", vision: vision)
        let expected: [String: Any] = [
            "activity": "douyin", "action": "scan", "bundle_id": "com.apple.Safari",
            "focus_verified": true, "verification": proof, "window_token": "8:6",
            "idle_guarded": true, "observation": "",
            "visual_state": [
                "text_density": "sparse", "regions": ["top", "middle", "bottom"],
                "controls": ["pause", "next", "previous"], "playback": "playing_hint", "game": "unknown",
            ] as [String: Any],
        ]
        XCTAssertEqual(result as NSDictionary, expected as NSDictionary)
        XCTAssertThrowsError(try scan.response(proof, labels: [], windowToken: "8:6"))
        XCTAssertThrowsError(try scan.response(proof, labels: [], windowToken: "8:7", vision: vision))
        XCTAssertThrowsError(try scan.response("foreground_observed", labels: [], windowToken: "8:6", vision: vision))
        let initial = try request("douyin", "com.apple.Safari")
        for token in [nil, "0:1", "8:06", "8:6 extra", ""] {
            XCTAssertThrowsError(try initial.response(proof, labels: [], windowToken: token, vision: vision))
        }
        let legacy = try request("douyin", "com.apple.Safari", flags: "")
        let old = try legacy.response(proof, labels: ["播放"], windowToken: "8:6")
        XCTAssertNil(old["visual_state"])
        XCTAssertNil(old["window_token"])
        XCTAssertEqual(old["observation"] as? String, "识别到 1 处文字 · 播放")
    }

    func testVisionUsesNormalizedLayoutAndIgnoresFaintTextAndUntrustedOCRControls() throws {
        let controls = try VisualControls(activity: "douyin", labels: ["暂停"], buttons: [])
        let empty = try VisualState(controls: controls, lines: [line("Play", confidence: 0.1)])
        XCTAssertEqual(empty.payload["text_density"] as? String, "none")
        XCTAssertEqual(empty.payload["regions"] as? [String], [])
        for (count, expected) in [(1, "sparse"), (6, "moderate"), (32, "dense")] {
            let rows = Array(repeating: line("暂停", 0.3), count: count)
            let state = try VisualState(controls: controls, lines: rows)
            XCTAssertEqual(state.payload["regions"] as? [String], ["middle"])
            XCTAssertEqual(state.payload["text_density"] as? String, expected)
            XCTAssertEqual(state.payload["controls"] as? [String], [])
            XCTAssertEqual(state.payload["playback"] as? String, "unknown")
        }
        for malformed in [[:], line("x", .nan), line("x", -0.1), line("x", confidence: .infinity)] {
            XCTAssertThrowsError(try VisualState(controls: controls, lines: [malformed]))
        }
    }

    func testVisualHintsAreActivitySpecificAndRequireUnambiguousControls() throws {
        let player = try VisualControls(activity: "douyin", labels: [], buttons: [["Play"], ["继续"]])
        let paused = try VisualState(controls: player, lines: [line("胜利")])
        XCTAssertEqual(paused.payload["playback"] as? String, "paused_hint")
        XCTAssertEqual(paused.payload["controls"] as? [String], ["play"])
        XCTAssertEqual(paused.payload["game"] as? String, "unknown")
        for buttons in [[["Play"], ["播放"]], [["Play", "暂停"]], [["Play"], ["Pause"]]] {
            XCTAssertThrowsError(try VisualControls(activity: "douyin", labels: [], buttons: buttons))
        }
        let game = try VisualControls(activity: "game", labels: [], buttons: [["继续"], ["开始"], ["Play"]])
        for (text, outcome) in [("胜利", "won"), ("失败", "lost"), ("Game Over", "over")] {
            let state = try VisualState(controls: game, lines: [line(text)])
            XCTAssertEqual(state.payload["controls"] as? [String], ["start", "resume"])
            XCTAssertEqual(state.payload["game"] as? String, outcome)
            XCTAssertEqual(state.payload["playback"] as? String, "unknown")
        }
        XCTAssertThrowsError(try VisualState(controls: game, lines: [line("胜利"), line("失败")]))
        let digits = (0...9).map { [String($0)] }
        let keys = try VisualControls(activity: "desktop", labels: [], buttons: digits + [["等于"], ["AC"], ["暂停"]])
        let calculator = try VisualState(controls: keys, lines: [line("123456")])
        XCTAssertEqual(calculator.payload["controls"] as? [String], ["keypad", "equals", "clear"])
        XCTAssertEqual(calculator.payload["playback"] as? String, "unknown")
        XCTAssertEqual(calculator.payload["game"] as? String, "unknown")
    }

    func testSensitiveLabelsBlockBothBeforeCaptureAndAfterOCREvenAtLowConfidence() throws {
        let controls = try VisualControls(activity: "douyin", labels: [], buttons: [])
        for (text, code) in [
            ("扫码登录", "login_required"), ("Sign In to continue", "login_required"),
            ("输入验 证 码", "login_required"), ("Password", "login_required"),
            ("立即支付", "unsafe_focus"), ("Credit card", "unsafe_focus"),
            ("权限申请", "unsafe_focus"), ("弹窗", "unsafe_focus"),
        ] {
            XCTAssertThrowsError(try VisualControls(activity: "douyin", labels: [text], buttons: [])) {
                XCTAssertEqual($0.localizedDescription, code)
            }
            XCTAssertThrowsError(try VisualControls(activity: "douyin", labels: [], buttons: [[text]])) {
                XCTAssertEqual($0.localizedDescription, code)
            }
            XCTAssertThrowsError(try VisualState(controls: controls, lines: [line(text, confidence: 0.08)])) {
                XCTAssertEqual($0.localizedDescription, code)
            }
        }
        XCTAssertThrowsError(try VisualState(controls: controls, lines: [line("输 入密"), line("码")]))
    }

    func testWindowCaptureNeedsBothPermissionsAndAgreementWithLiveWindowMetadata() throws {
        let scan = try request()
        XCTAssertThrowsError(try verifyScanAccess(accessibility: false, recording: true)) {
            XCTAssertEqual($0.localizedDescription, "accessibility_permission_required")
        }
        XCTAssertThrowsError(try verifyScanAccess(accessibility: true, recording: false)) {
            XCTAssertEqual($0.localizedDescription, "screen_recording_permission_required")
        }
        XCTAssertNoThrow(try verifyScanAccess(accessibility: true, recording: true))
        let frame = CGRect(x: 2, y: 1, width: 400, height: 600)
        let exact = WindowCandidate(id: 7, bundleID: scan.bundleID, pid: 8, frame: frame)
        XCTAssertEqual(try scan.captureID([exact], pid: 8, frame: frame, liveToken: "8:7"), 7)
        for token in ["8:6", "1:7", nil] {
            XCTAssertThrowsError(try scan.captureID([exact], pid: 8, frame: frame, liveToken: token)) {
                XCTAssertEqual($0.localizedDescription, "document_mismatch")
            }
        }
        let pinned = try request(flags: #","visual_state":true,"expected_window":"8:6""#)
        XCTAssertThrowsError(try pinned.captureID([exact], pid: 8, frame: frame, liveToken: "8:7"))
    }

    func testScanDoesNotSurvivePageFocusOrControlChangesDuringRecognition() throws {
        let focus = HomeFocus(bundleID: "com.apple.Safari", pid: 8, document: "https://www.douyin.com/video/7",
                              role: "AXWebArea")
        let controls = try VisualControls(activity: "douyin", labels: [], buttons: [["播放"]])
        let first = InputTarget(window: 4, element: 8, focus: focus, webArea: 5, token: "8:6", controls: controls)
        XCTAssertNoThrow(try first.verify(against: first, equal: ==))
        var fresh = first
        fresh.focus.document = "https://www.douyin.com/video/8"
        XCTAssertThrowsError(try first.verify(against: fresh, equal: ==))
        fresh = first
        fresh.element = 1
        XCTAssertThrowsError(try first.verify(against: fresh, equal: ==))
        fresh = first
        fresh.controls = try VisualControls(activity: "douyin", labels: [], buttons: [["暂停"]])
        XCTAssertThrowsError(try first.verify(against: fresh, equal: ==))
    }

    func testSheetDialogAndInputRolesStopVisualReads() {
        for role in ["AXDialog", "AXSheet", "AXPopover", "AXTextField", "AXComboBox", "AXTextArea"] {
            XCTAssertTrue(unsafeVisualElement(role: role, subrole: nil))
        }
        for subrole in ["AXDialog", "AXSystemDialog", "AXSecureTextField", "AXApplicationAlert"] {
            XCTAssertTrue(unsafeVisualElement(role: "AXGroup", subrole: subrole))
        }
        XCTAssertFalse(unsafeVisualElement(role: "AXWindow", subrole: "AXStandardWindow"))
        XCTAssertFalse(unsafeVisualElement(role: "AXButton", subrole: nil))
    }
}
