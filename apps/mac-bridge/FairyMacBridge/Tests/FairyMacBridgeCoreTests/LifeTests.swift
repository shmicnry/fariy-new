import XCTest
@testable import FairyMacBridgeCore

final class LifeTests: XCTestCase {
    func testOnlyOneExplicitPublicPostIsAccepted() throws {
        let url = "https://www.douyin.com/video/321?share=discard"
        XCTAssertEqual(try feedID(document: url, webURL: nil), "321")
        XCTAssertEqual(try feedID(document: nil, webURL: "https://www.douyin.com/?modal_id=555"), "555")
        XCTAssertNil(try feedID(document: "https://www.douyin.com/", webURL: nil))
        for bad in ["https://evil.douyin.com/video/321", "https://www.douyin.com/user/Alice",
            "https://douyin.com/video/321#private", "https://www.douyin.com/?modal_id=33&modal_id=22",
            "https://www.douyin.com/video/123?modal_id=555"] {
            XCTAssertThrowsError(try feedID(document: bad, webURL: nil))
        }
        XCTAssertThrowsError(try feedID(document: url, webURL: "https://www.douyin.com/video/322"))
        var request = HomeRequest(activity: "douyin", action: "open", bundleID: "com.apple.Safari")
        request.postID = "321"
        XCTAssertEqual(try request.launchURL()?.absoluteString, "https://www.douyin.com/video/321")
        var next = HomeRequest(activity: "douyin", action: "next", bundleID: "com.apple.Safari")
        next.postID = "321"
        XCTAssertNoThrow(try next.operation())
        let other = HomeFocus(bundleID: next.bundleID, pid: 1,
            document: "https://www.douyin.com/video/998", role: "AXWindow")
        XCTAssertThrowsError(try other.validate(next, expectedPID: 1))
        XCTAssertTrue(loginRequired(["请完成验证"]))
        request.postID = "321?next=evil"
        XCTAssertThrowsError(try request.operation())
    }

    func testPrivateChatTargetMustBeStableDirectAndUnambiguous() throws {
        let chat = ChatIdentity(name: "小荷", contact: "wxid_abcdef", group: false)
        let key = try chat.checked("小荷")
        XCTAssertEqual(key.count, 64)
        XCTAssertFalse(key.contains("小荷"))
        XCTAssertNotEqual(try ChatIdentity(name: "小荷", contact: "wxid_second", group: false).checked("小荷"), key)
        XCTAssertThrowsError(try chat.checked("小"))
        XCTAssertThrowsError(try ChatIdentity(name: "小荷", contact: "wxid_abcdef", group: true).checked("小荷"))
        XCTAssertThrowsError(try ChatIdentity(name: "小荷", contact: "123@chatroom", group: false).checked("小荷"))
        XCTAssertThrowsError(try ChatIdentity(name: "小荷", contact: "", group: false).checked("小荷"))
        XCTAssertThrowsError(try ChatIdentity(name: "小荷", contact: "gh_account", group: false).checked("小荷"))
        XCTAssertThrowsError(try chat.checked("小荷\u{200B}"))
    }

    func testSendChecksTargetProcessAndInputAtThePointOfUse() throws {
        let identity = ChatIdentity(name: "小荷", contact: "wxid_abcdef", group: false)
        let id = try identity.checked("小荷")
        var request = ChatRequest(target: "小荷", chatID: id, pid: 42, text: "你好",
            token: String(repeating: "a", count: 43))
        XCTAssertEqual(try request.authorize(identity, pid: 42, input: ""), "你好")
        XCTAssertThrowsError(try request.authorize(identity, pid: 41, input: ""))
        XCTAssertThrowsError(try request.authorize(identity, pid: 42, input: "原来的草稿"))
        XCTAssertThrowsError(try request.authorize(identity, pid: 42, input: nil))
        request.text = "一\n二"
        XCTAssertThrowsError(try request.authorize(identity, pid: 42, input: ""))
        request.text = "你好"
        request.chatID = id + "x"
        XCTAssertThrowsError(try request.authorize(identity, pid: 42, input: ""))
        request.chatID = id
        request.token = ""
        XCTAssertThrowsError(try request.authorize(identity, pid: 42, input: ""))
    }

    func testWeChatCannotBeQueriedByTheGeneralTree() {
        XCTAssertFalse(mayInspectTree("com.tencent.xinWeChat"))
        XCTAssertFalse(mayInspectTree("COM.TENCENT.XINWECHAT"))
        XCTAssertTrue(mayInspectTree("com.apple.QuickTimePlayerX"))
    }
}
