import XCTest

@testable import FairyMacBridgeCore

final class HomePrepareTests: XCTestCase {
    private func request(
        _ activity: String = "desktop", _ bundle: String = "com.apple.calculator",
        action: String = "observe", flags: String = #","prepare_probe":true,"require_idle":true"#
    ) throws -> HomeRequest {
        let input = """
        {"activity":"\(activity)","action":"\(action)","bundle_id":"\(bundle)"\(flags)}
        """
        return try JSONDecoder().decode(HomeRequest.self, from: Data(input.utf8))
    }

    func testPrepareProbeIsStrictlyReadOnlyAndAlwaysRequiresIdle() throws {
        XCTAssertEqual(try request().operation(), .observe)
        XCTAssertEqual(try request("douyin", "com.apple.Safari").operation(), .observe)
        XCTAssertEqual(try request("desktop", "org.example.Reader").operation(), .observe)
        XCTAssertThrowsError(try request().checkIdle(false))
        for flags in [
            #","prepare_probe":true"#, #","prepare_probe":true,"require_idle":false"#,
            #","prepare_probe":"true","require_idle":true"#, #","prepare_probe":1,"require_idle":true"#,
        ] {
            XCTAssertThrowsError(try request(flags: flags).operation())
        }
        for app in ["com.tencent.xinWeChat", "COM.TENCENT.XINWECHAT"] {
            XCTAssertThrowsError(try request("desktop", app).operation())
        }
        XCTAssertThrowsError(try request("game", "com.apple.Chess").operation())
        XCTAssertThrowsError(try request("music", "com.apple.Music").operation())
        XCTAssertThrowsError(try request("douyin", "com.apple.Safari", action: "open").operation())
        XCTAssertThrowsError(try request("douyin", "com.apple.Safari", action: "scan").operation())
        XCTAssertThrowsError(try request("douyin", "com.apple.Safari", action: "next").operation())
        XCTAssertThrowsError(try request("douyin", "com.apple.Safari",
            flags: #","prepare_probe":true,"bind_window":true,"require_idle":true"#).operation())
        XCTAssertThrowsError(try request(action: "open").operation())
        XCTAssertEqual(try request(action: "open", flags: #","prepare_probe":false"#).operation(), .open)
    }

    func testOnlyStableOrdinaryOtherAppCanRequestPreparation() throws {
        let probe = try request()
        let first = PreparationFocus(
            bundleID: "com.apple.finder", pid: 42, window: 5, element: 6, modal: false, role: "AXGroup")
        func code(_ next: PreparationFocus<Int>, _ request: HomeRequest = probe) -> String {
            request.initialAbsence(first, next, equal: ==).localizedDescription
        }
        XCTAssertEqual(code(first), "target_not_frontmost")
        XCTAssertEqual(code(first, try request(flags: "")), "focus_mismatch")
        XCTAssertEqual(code(first, try request("desktop", "com.apple.finder")), "focus_mismatch")
        var changed = first
        changed.bundleID = "com.apple.Preview"
        XCTAssertEqual(code(changed), "focus_mismatch")
        changed = first
        changed.pid += 1
        XCTAssertEqual(code(changed), "focus_mismatch")
        changed = first
        changed.element += 1
        XCTAssertEqual(code(changed), "focus_mismatch")
        changed = first
        changed.window += 1
        XCTAssertEqual(code(changed), "focus_mismatch")
        for modal in [true, nil] {
            changed = first
            changed.modal = modal
            XCTAssertEqual(code(changed), "focus_mismatch")
        }
        for role in ["AXTextField", "AXSheet", "AXComboBox", nil] {
            changed = first
            changed.role = role
            XCTAssertEqual(probe.initialAbsence(changed, changed, equal: ==).localizedDescription, "focus_mismatch")
        }
        changed = first
        changed.subrole = "AXSecureTextField"
        XCTAssertEqual(probe.initialAbsence(changed, changed, equal: ==).localizedDescription, "focus_mismatch")
    }

    func testSensitiveAndUnknownFrontAppsAreNeverEligibleForPreparation() throws {
        let probe = try request()
        XCTAssertTrue(probe.canCheckOtherFocus("com.apple.Safari"))
        for bundle in [
            "", probe.bundleID, "com.tencent.xinWeChat", "com.apple.loginwindow",
            "com.apple.ScreenSaver.Engine", "com.apple.systempreferences", "com.apple.SecurityAgent",
            "com.apple.Passwords", "com.apple.keychainaccess", "com.apple.systemuiserver",
        ] {
            XCTAssertFalse(probe.canCheckOtherFocus(bundle), bundle)
        }
    }

    func testOnlyEmptyUnfocusedSearchSubrolesInTheCurrentWebPageMayBeSkipped() throws {
        let scan = try request("douyin", "com.apple.Safari", action: "scan", flags: #","visual_state":true"#)
        func skip(
            _ value: HomeRequest = scan, inPage: Bool = true, sameWindow: Bool = true,
            role: String = "AXTextField", subrole: String = "AXSearchField", focused: Bool? = false,
            characters: Int? = 0
        ) -> Bool {
            value.maySkipSearchField(
                inPage: inPage, sameWindow: sameWindow, role: role, subrole: subrole,
                focused: focused, characters: characters)
        }
        XCTAssertTrue(skip())
        XCTAssertFalse(skip(try request()))
        XCTAssertFalse(skip(inPage: false))
        XCTAssertFalse(skip(sameWindow: false))
        XCTAssertFalse(skip(role: "AXComboBox"))
        XCTAssertFalse(skip(subrole: "AXSecureTextField"))
        XCTAssertFalse(skip(subrole: ""))
        XCTAssertFalse(skip(focused: true))
        XCTAssertFalse(skip(focused: nil))
        XCTAssertFalse(skip(characters: 1))
        XCTAssertFalse(skip(characters: nil))
    }
}
