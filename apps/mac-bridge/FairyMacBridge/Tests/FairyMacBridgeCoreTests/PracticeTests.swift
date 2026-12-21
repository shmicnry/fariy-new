import XCTest
@testable import FairyMacBridgeCore

final class PracticeTests: XCTestCase {
    func testIsolatedPracticeMustMatchItsProcess() {
        XCTAssertTrue(practiceProcessMatches(expected:nil, actual:24))
        XCTAssertTrue(practiceProcessMatches(expected:24, actual:24))
        XCTAssertFalse(practiceProcessMatches(expected:24, actual:25))
        XCTAssertFalse(practiceProcessMatches(expected:0, actual:0))
    }

    func testWindowChangeAndAmbiguousElementsInvalidateTheAction() throws {
        let item = PracticeNode(role:"tab", name:"资源库", anchor:"0.3", frame:"5 10 50 30")
        XCTAssertTrue(try item.permits("press", query:"", source:"w", current:"w", live:[item]))
        XCTAssertThrowsError(try item.permits("press", query:"", source:"w", current:"x", live:[item]))
        XCTAssertThrowsError(try item.permits("press", query:"", source:"w", current:"w", live:[item,item]))
        let moved = PracticeNode(role:"tab", name:"资源库", anchor:"0.3", frame:"10 30 50 30")
        XCTAssertThrowsError(try item.permits("press", query:"", source:"w", current:"w", live:[moved]))
    }
    func testCannotUseOrdinaryInputsOrSensitiveActions() throws {
        for name in ["授权","确认支付","Delete","Send message","Login","安装","导出并发送","密码","允许"] {
            let item = PracticeNode(role:"button", name:name, anchor:"0.2", frame:"a")
            XCTAssertThrowsError(try item.permits("press", query:"", source:"w", current:"w", live:[item]))
        }
        for role in ["text","field","button","search"] {
            let item = PracticeNode(role:role, name:"搜索", anchor:"0", frame:"a")
            XCTAssertEqual((try? item.permits("fill", query:"月亮 2", source:"w", current:"w", live:[item])) == true, role == "search")
            XCTAssertThrowsError(try item.permits("fill", query:"a\nb", source:"w", current:"w", live:[item]))
        }
    }

    func testMediaToggleDoesNotMakeOrdinaryCheckboxesActionable() {
        for label in ["Play", "Pause", "播放", "暂停", "Play Video"] {
            XCTAssertTrue(PracticeNode.isPlaybackToggle(role:"AXCheckBox", subrole:"AXToggleButton", name:label))
            XCTAssertFalse(PracticeNode.isPlaybackToggle(role:"AXCheckBox", subrole:"", name:label))
        }
        for label in ["Play and subscribe", "PlayStation", "确认", "同意", "", "允许播放", "Autoplay"] {
            XCTAssertFalse(PracticeNode.isPlaybackToggle(role:"AXCheckBox", subrole:"AXToggleButton", name:label))
        }
    }

    func testOnlyOneBoundPlaybackTrackMayBorrowPauseFocus() {
        let slider = PracticeNode(role:"progress",name:"Seek",anchor:"0",frame:"{{10,90},{480,8}}")
        let pause = PracticeNode(role:"button",name:"Pause",anchor:"1",frame:"{{20,50},{30,30}}")
        let title = PracticeNode(role:"heading",name:"Book",anchor:"2",frame:"{{0,1},{90,20}}")
        let far = PracticeNode(role:"button",name:"Pause",anchor:"3",frame:"{{70,450},{30,30}}")
        let volume = PracticeNode(role:"progress",name:"Volume",anchor:"4",frame:slider.frame)
        let items = [slider,pause,title]
        XCTAssertEqual(slider.sampleSource(subject:"Book",items:items),pause)
        XCTAssertNil(slider.sampleSource(subject:"Book",items:[slider,far,title]))
        XCTAssertNil(slider.sampleSource(subject:"Other",items:items))
        XCTAssertNil(volume.sampleSource(subject:"Book",items:[volume,pause,title]))
        for duplicate in items { XCTAssertNil(slider.sampleSource(subject:"Book",items:items+[duplicate])) }
    }

    func testNumericSliderNeedsTimingEvidence() {
        for label in ["0:01 of 0:25", "00:09 / 10:00", "1:02:03 / 2:00:01"] {
            XCTAssertTrue(PracticeNode.hasTimeRange(label))
        }
        for label in ["70%", "Volume", "0:04", "10 of 20", "3:90 of 0:33", "Task 0:01 / 1:00"] {
            XCTAssertFalse(PracticeNode.hasTimeRange(label))
        }
    }
}

extension PracticeTests {
    func testWindowEvidenceNeverSynthesizesClickTargets() {
        let text = "Reading-" + UUID().uuidString.prefix(5)
        let lines: [[String: Any]] = [["text": text, "confidence": Float(0.98)]]
        let weak: [[String: Any]] = [["text": text, "confidence": Float(0.75)]]
        XCTAssertEqual(windowTextEvidence(weak, query: text), .recheck)
        XCTAssertEqual(windowTextEvidence(weak + weak, query: text), .reject)
        XCTAssertEqual(windowTextEvidence(weak + [["text": "请先登录"]], query: text), .reject)
        XCTAssertEqual(windowTextEvidence(weak, query: "other"), .reject)
        XCTAssertEqual(windowTextEvidence(lines, query: text), .verified)
        XCTAssertFalse(verifiedWindowText(weak, query: text))
        XCTAssertTrue(verifiedWindowText(lines, query: text))
        XCTAssertFalse(verifiedWindowText(lines + lines, query: text))
        XCTAssertFalse(verifiedWindowText(lines, query: "Reading"))
        XCTAssertFalse(verifiedWindowText([["text": text, "confidence": Float(0.4)]], query: text))
        XCTAssertFalse(verifiedWindowText(lines + [["text": "请先登录"]], query: text))
    }
}
