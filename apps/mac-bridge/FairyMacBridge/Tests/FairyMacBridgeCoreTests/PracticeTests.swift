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

extension PracticeTests {
    func testDocumentHandlesAreLocalAndVersionBound() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: file) }
        let launch = Date()
        try Data("first".utf8).write(to:file)
        let old = try XCTUnwrap(documentHandle(file.absoluteString,pid:42,launched:launch))
        XCTAssertEqual(old.count,64)
        XCTAssertEqual(old,documentHandle(file.absoluteString,pid:42,launched:launch))
        XCTAssertNotEqual(old,documentHandle(file.absoluteString,pid:43,launched:launch))
        XCTAssertNotEqual(old,documentHandle(file.absoluteString,pid:42,launched:launch.addingTimeInterval(1)))
        XCTAssertNil(documentHandle("https://example.org",pid:42,launched:launch))
        try Data("other".utf8).write(to:file,options:.atomic)
        XCTAssertNotEqual(old,documentHandle(file.absoluteString,pid:42,launched:launch))
    }
}

extension PracticeTests {
    func testWindowSealRejectsSwitchWithinSameProcess() {
        let issued = WindowSeal(pid:42, bundle:"org.example", path:"/x", window:"42:9", stamp:String(repeating:"a", count:64))
        XCTAssertTrue(issued.matches(pid:42, bundle:"org.example", path:"/x", token:"42:9"))
        XCTAssertFalse(issued.matches(pid:42, bundle:"org.example", path:"/x", token:"42:10"))
        XCTAssertFalse(issued.matches(pid:43, bundle:"org.example", path:"/x", token:"42:9"))
        XCTAssertFalse(issued.matches(pid:42, bundle:"org.example", path:"/y", token:"42:9"))
    }
}

extension PracticeTests {
    func testPairedEditorRequiresExactIndependentEvidence() {
        let subject = "Item " + UUID().uuidString.prefix(8)
        let line: [String:Any] = ["text": subject, "confidence": Float(1)]
        let ui = [["text":"Save"],["text":"Publish"]]
        let sample = [line] + ui
        XCTAssertFalse(verifiedWindowText(sample,query:subject))
        XCTAssertTrue(windowTextEvidence(sample, query:subject, editorConfirmed:true) == .verified)
        XCTAssertFalse(windowTextEvidence(sample, query:subject, editorConfirmed:false) == .verified)
        XCTAssertFalse(windowTextEvidence(sample, query:subject+"0", editorConfirmed:true) == .verified)
        XCTAssertFalse(windowTextEvidence(sample + [line], query:subject, editorConfirmed:true) == .verified)
        let weak: [[String:Any]] = [["text":subject,"confidence":Float(0.5)]]
        XCTAssertEqual(windowTextEvidence(weak+ui, query:subject, editorConfirmed:true), .recheck)
        XCTAssertEqual(windowTextEvidence(weak+weak+ui, query:subject, editorConfirmed:true), .reject)
        XCTAssertEqual(windowTextEvidence(weak+[["text":"验证码"]], query:subject, editorConfirmed:true), .reject)
    }

    func testPairedEditorCannotVerifyProtectedContentOrPrompts() {
        let line: [String:Any] = ["text":"marker","confidence":Float(1)]
        for prompt in ["密码", "Sign in to continue", "请先登录", "验证码", "Password", "安全验证", "输入口令"] {
            XCTAssertFalse(windowTextEvidence([line, ["text":prompt]], query:"marker", editorConfirmed:true) == .verified)
        }
        XCTAssertFalse(windowTextEvidence([["text":"Delete","confidence":Float(1)]],query:"Delete",editorConfirmed:true) == .verified)
    }
}

extension PracticeTests {
    @MainActor
    func testResamplingIsBoundedAndNeverOutvotesARejection() async throws {
        let trials: [([WindowTextEvidence], Bool, Int)] = [
            ([.verified], true, 1), ([.reject, .verified], false, 1),
            ([.recheck, .reject, .verified], false, 2),
            ([.recheck, .verified], true, 2),
            ([.recheck, .recheck, .verified], true, 3),
            ([.recheck, .recheck, .recheck, .verified], false, 3)
        ]
        for (evidence, expected, count) in trials {
            var scales: [CGFloat] = []
            let accepted = try await confirmWindowText { scale in
                scales.append(scale)
                return evidence[scales.count-1]
            }
            XCTAssertEqual(accepted, expected)
            XCTAssertEqual(scales.count, count)
            if count == 3 { XCTAssertNotEqual(scales[1], scales[2]) }
        }
    }
}

extension PracticeTests {
    @MainActor
    func testSpacingOnlyInvitesAReadAndRequiresIndependentExactConfirmation() async throws {
        let target = "Unit " + UUID().uuidString.prefix(6)
        let joined: [[String:Any]] = [["text":target.replacingOccurrences(of:" ", with:""),"confidence":Float(0.98)]]
        let exact: [[String:Any]] = [["text":target, "confidence":Float(0.95)]]
        let other: [[String:Any]] = [["text":target+"1","confidence":Float(0.99)]]
        XCTAssertEqual(windowTextEvidence(joined, query:target), .recheck)
        XCTAssertFalse(verifiedWindowText(joined, query:target))
        XCTAssertEqual(windowTextEvidence(joined+joined, query:target), .reject)
        XCTAssertEqual(windowTextEvidence(joined+exact, query:target), .reject)
        XCTAssertEqual(windowTextEvidence(joined+[["text":"Password"]], query:target), .reject)
        XCTAssertEqual(windowTextEvidence(other, query:target), .reject)
        for (second,expected) in [(exact,true),(other,false)] {
            var passes = 0
            let result = try await confirmWindowText { _ in
                passes += 1
                return windowTextEvidence(passes == 1 ? joined : second, query:target)
            }
            XCTAssertEqual(passes,2)
            XCTAssertEqual(result,expected)
        }
    }
}

extension PracticeTests {
    func testSplitObservationsAreProvisionalOnlyOnOneLineAndNeverDiscloseContent() {
        let marker = "Unit 423"
        func line(_ text: String, _ x: CGFloat, _ y: CGFloat = 0.5, _ confidence: Float = 1) -> [String:Any] {
            ["text":text, "x":x, "y":y, "width":CGFloat(0.1), "height":CGFloat(0.04), "confidence":confidence]
        }
        let pair = [line("Unit",0.1), line("423",0.22)]
        XCTAssertEqual(windowTextEvidence(pair,query:marker),.recheck)
        XCTAssertFalse(verifiedWindowText(pair,query:marker))
        XCTAssertEqual(windowTextEvidence([line("Unit",0.1),line("423",0.55)],query:marker),.reject)
        XCTAssertEqual(windowTextEvidence([line("Unit",0.1),line("423",0.22,0.1)],query:marker),.reject)
        XCTAssertEqual(windowTextEvidence([line("Unit",0.1),line("423",0.22,0.5,0.49)],query:marker),.reject)
        XCTAssertEqual(windowTextEvidence(pair + [line(marker,0.1,0.8)],query:marker),.reject)
        XCTAssertEqual(windowTextEvidence(pair+pair,query:marker),.reject)
        XCTAssertEqual(windowTextEvidence(pair+[line("密码",0.4)],query:marker),.reject)
        XCTAssertEqual(windowTextEvidence([line("Unit 424",0.1)],query:marker),.reject)
        XCTAssertEqual(windowTextEvidence([line(marker,0.1,0.5,0.91)],query:marker),.recheck)
        XCTAssertEqual(windowTextEvidence([line(marker,0.1,0.5,0.92)],query:marker),.verified)
    }
}

extension PracticeTests {
    func testObservationsExposeOnlyBoundedCategories() {
        let target = "Topic 738"
        let mark: [String:Any] = ["text": target, "confidence": Float(1)]
        let variants: [([[String:Any]], String)] = [
            ([], "empty"), ([["text":"Topic 739"]],"missing"), ([mark,mark],"ambiguous"),
            ([mark,["text":"登录"]],"protected"), ([["text":target]],"invalid"),
            ([["text":target,"confidence":Float(0.42)]],"low"),
            ([["text":target,"confidence":Float(0.79)]],"weak"),
            ([["text":"Topic738","confidence":Float(1)]],"spacing"),
            ([mark],"verified")
        ]
        for (lines,tag) in variants {
            XCTAssertEqual(windowTextSample(lines,query:target).rawValue,tag)
        }
        XCTAssertEqual(windowTextSample([mark] + Array(repeating:["text":"x"],count:499),query:target),.invalid)
    }

    func testIndependentTextOnlyReopensAMissingSampleForAnotherImage() {
        let absent = windowTextSample([["text":"not the target"]], query:"exact match")
        XCTAssertEqual(absent.withWitness(false), .missing)
        XCTAssertEqual(absent.withWitness(true).evidence, .recheck)
        for reason in [WindowTextSample.empty, .ambiguous, .protected, .invalid, .low] {
            XCTAssertEqual(reason.withWitness(true).evidence, .reject)
        }
    }

    @MainActor
    func testWitnessAloneCannotCertifyAndDoesNotRepeatAnAction() async throws {
        var samples = 0
        let outcome = try await confirmWindowText { _ in
            samples += 1
            return WindowTextSample.missing.withWitness(true).evidence
        }
        XCTAssertFalse(outcome)
        XCTAssertEqual(samples, 3)
    }
}

extension PracticeTests {
    func testOnlyIndependentWholeLineProofCanRequestAFreshImageForLowConfidence() throws {
        let value = "Row " + String(Int.random(in:10000...99999))
        let exact: [String:Any] = ["text":value,"confidence":Float(0.3)]
        let near: [String:Any] = ["text":value.replacingOccurrences(of:" ",with:""),"confidence":Float(0.9)]
        let high: [String:Any] = ["text":value,"confidence":Float(0.97)]
        func sample(_ lines:[[String:Any]],_ supported:Bool = true) -> WindowTextSample {
            witnessedSample(lines,query:value,editorConfirmed:false,witness:{supported})
        }
        XCTAssertEqual(sample([exact],false),.low)
        XCTAssertEqual(sample([exact]).evidence,.recheck)
        XCTAssertEqual(sample([exact,near]).evidence,.reject)
        XCTAssertEqual(sample([exact,high]).evidence,.reject)
        XCTAssertEqual(sample([exact,["text":"password"]]).evidence,.reject)
        XCTAssertEqual(sample([["text":value]]).evidence,.reject)
        XCTAssertEqual(sample([high]).evidence,.verified)
    }
}
