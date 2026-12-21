import XCTest
@testable import FairyMacBridgeCore

final class TaskBindingTests: XCTestCase {
    let tag = "Fairy-0123456789abcdef01234567.txt"

    func request(tag: String) throws -> PracticeRequest {
        let data = try JSONSerialization.data(withJSONObject: [
            "action": "pin", "bundle": "example", "path": "/demo", "documentTag": tag
        ])
        return try JSONDecoder().decode(PracticeRequest.self, from:data)
    }

    func testPinRejectsNonDisposableNamesAtDecode() {
        XCTAssertNoThrow(try request(tag:tag))
        for value in ["", "report.txt", tag + "\n", String(tag.dropFirst()), tag.uppercased(), "../" + tag,
                      tag + ".txt", tag + "/suffix", String(tag.dropLast(5)) + ".txt"] {
            XCTAssertThrowsError(try request(tag:value))
        }
    }
}

extension TaskBindingTests {
    func testFilenameAndNoDocumentWaitOnlyAtInitialPin() throws {
        let expected = try XCTUnwrap(request(tag:tag).documentTag)
        XCTAssertNoThrow(try expected.require(title:tag, reference:"", handle:nil))
        XCTAssertNoThrow(try expected.require(title:tag + " — Test Suite", reference:"", handle:nil))
        XCTAssertNoThrow(try expected.require(title:"Snapshot", reference:"file:///tmp/" + tag, handle:"stable"))
        for title in ["private" + tag, tag + ".old", "file/" + tag, "Details " + tag, ""] {
            XCTAssertThrowsError(try expected.require(title:title, reference:"", handle:nil)) { error in
                XCTAssertEqual((error as? BridgeError)?.errorDescription, "window_pending")
            }
        }
    }

    func testURLConflictOverridesExactTitle() throws {
        let expected = try XCTUnwrap(request(tag:tag).documentTag)
        for source in ["file:///private/tmp/other.txt", "file://otherhost/tmp/" + tag,
                       "https://demo.invalid/" + tag, "/tmp/wrong.txt", "file:///tmp/" + tag + "?download"] {
            XCTAssertThrowsError(try expected.require(title:tag, reference:source, handle:"present")) { error in
                XCTAssertEqual((error as? BridgeError)?.errorDescription, "document_mismatch")
            }
        }
        XCTAssertThrowsError(try expected.require(title:tag,reference:"file:///tmp/" + tag,handle:nil))
    }

    func testControlSealMustIdentifyLiveWindowAtActionTime() throws {
        let seal = WindowSeal(pid:47,bundle:"org.demo",path:"/demo",window:"47:2",stamp:String(repeating:"a",count:64))
        XCTAssertNoThrow(try seal.require(live:seal))
        for changed in [
            WindowSeal(pid:47,bundle:"org.demo",path:"/demo",window:"47:2",stamp:String(repeating:"b",count:64)),
            WindowSeal(pid:47,bundle:"org.demo",path:"/demo",window:"47:3",stamp:seal.stamp)
        ] {
            XCTAssertThrowsError(try seal.require(live:changed))
        }
    }

    func testPendingNotAllowedAfterPinOrWhenOtherWindowsPresent() {
        XCTAssertThrowsError(try requireWindowCount(0, pinning:true)) { error in
            XCTAssertEqual((error as? BridgeError)?.errorDescription, "window_pending")
        }
        for pair in [(0,false),(2,true),(2,false)] {
            XCTAssertThrowsError(try requireWindowCount(pair.0, pinning:pair.1)) { error in
                XCTAssertEqual((error as? BridgeError)?.errorDescription, "unsafe_focus")
            }
        }
        XCTAssertNoThrow(try requireWindowCount(1,pinning:true))
    }
}

extension TaskBindingTests {
    func testBoundActionCannotSwitchIdentityOrAcceptAnotherDocument() throws {
        let seal: [String:Any] = ["pid":47, "bundle":"example", "path":"/demo", "window":"47:2",
                                  "stamp":String(repeating:"a",count:64)]
        func action(_ verb: String, _ extra: [String:Any] = [:]) throws {
            var data: [String:Any] = ["expectedPID":47,"bundle":"example","path":"/demo",
                                       "window":"47:2","action":verb,"seal":seal]
            data.merge(extra) { _,fresh in fresh }
            let request = try JSONDecoder().decode(PracticeRequest.self, from:JSONSerialization.data(withJSONObject:data))
            try request.checkControlBinding(pid:47)
        }
        for verb in ["snapshot","sample","press","submit","fill","match"] {
            XCTAssertNoThrow(try action(verb))
            for extra: [String:Any] in [["expectedPID":48], ["window":"47:7"], ["path":"/other"], ["bundle":"other"],
                                        ["peer":seal], ["document":"alternate"], ["documentTag":tag]] {
                XCTAssertThrowsError(try action(verb,extra))
            }
        }
        XCTAssertThrowsError(try action("locate"))
    }
}

extension TaskBindingTests {
    func testOnlyOneCompleteOrdinaryLineCanSupportAnotherOpticalCheck() {
        let target = "Read " + String(Int.random(in:10000...99999))
        XCTAssertTrue(supportsWindowRead("Alpha\r\n" + target + "\nOmega", target))
        XCTAssertTrue(supportsWindowRead("  " + target + "\n", target))
        for body in [target+"0", "a"+target, target+"\n"+target, "验证码\n"+target, target+"\nsign in to continue",
                     target+"\n\u{202e}x", "x\n"+target+"\nshare", target+String(repeating:"\n", count:513)] {
            XCTAssertFalse(supportsWindowRead(body, target))
        }
        XCTAssertFalse(supportsWindowRead(target, ""))
        XCTAssertFalse(supportsWindowRead("Alpha\nOmega","Alpha\nOmega"))
        XCTAssertEqual(windowTextSample([],query:target,editorConfirmed:true),.empty)
        XCTAssertEqual(windowTextSample([["text":"密码"]],query:target,editorConfirmed:true),.protected)
    }
}
