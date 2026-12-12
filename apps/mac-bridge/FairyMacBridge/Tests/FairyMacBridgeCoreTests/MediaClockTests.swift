import Foundation
import XCTest
@testable import FairyMacBridgeCore

final class MediaClockTests: XCTestCase {
    func testPlayOnlyTheExactQuickTimeFileAndProcess() throws {
        var request = HomeRequest(activity: "video", action: "play_file", bundleID: "com.apple.QuickTimePlayerX")
        XCTAssertThrowsError(try request.operation())
        request.path = "/Users/Test/星光.mov"
        request.expectedPID = 12
        request.device = 5
        request.inode = 24
        XCTAssertEqual(try request.operation(), .startPlayer)
        XCTAssertTrue(matchesPlayerDocument(request.path!, document: request.path, title: nil))
        XCTAssertFalse(matchesPlayerDocument(request.path!, document: "/tmp/星光.mov", title: "星光.mov"))
        XCTAssertFalse(matchesPlayerDocument(request.path!, document: "", title: "星光.mov"))
        XCTAssertTrue(matchesPlayerDocument(request.path!, document: nil, title: "星光.mov"))
        XCTAssertFalse(matchesPlayerDocument(request.path!, document: nil, title: "星光"))
        XCTAssertTrue(isPlayControl("AXCheckBox", "播放/暂停", 0))
        XCTAssertFalse(isPlayControl("AXCheckBox", "播放/暂停", 1))
        XCTAssertFalse(isPlayControl("AXButton", "暂停", nil))
        XCTAssertFalse(isPlayControl("AXCheckBox", "切换全屏幕", 0))
        XCTAssertFalse(isPlayControl("AXTextField", "Play", 0))
        XCTAssertTrue(isPlayControl("AXButton", "Play", nil))
        request.expectedPID = 0
        XCTAssertThrowsError(try request.operation())
    }

    func testElapsedClockDiscardsVolumeAndOtherLabels() {
        for raw in ["0:01", "00:01:02.345", "2:05 / 3:01", "02:06 of 3:01"] {
            XCTAssertEqual(playerClock(raw), raw)
        }
        for raw in ["0.33", "80%", "2:64", "Private 1:02", "1:02 secret", String(repeating: "1", count: 600)] {
            XCTAssertNil(playerClock(raw))
        }
    }

    func testLocalizedSpokenTimeUsesExplicitUnitsOnly() {
        XCTAssertEqual(playerClock("1 minute, 4 seconds"), "00:01:04")
        XCTAssertEqual(playerClock("2小时3分5秒"), "02:03:05")
        XCTAssertEqual(playerClock("7 秒"), "00:00:07")
        XCTAssertNil(playerClock("77秒"))
        XCTAssertNil(playerClock("1 秒，其他内容"))
    }

    func testPlayerDocumentRejectsURLsAndUnboundedOrPrivateComponents() {
        XCTAssertEqual(playerDocument("/tmp/file.mov"), "/tmp/file.mov")
        XCTAssertEqual(playerDocument("file:///tmp/a%20b.mov"), "file:///tmp/a%20b.mov")
        for raw in ["file://server/share.mov", "file:///tmp/file?private", "https://example.org/video",
                    "invalid", String(repeating: "a", count: 5000)] {
            XCTAssertEqual(playerDocument(raw), "")
        }
    }
}
