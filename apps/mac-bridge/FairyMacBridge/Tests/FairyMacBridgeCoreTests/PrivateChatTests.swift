import XCTest
@testable import FairyMacBridgeCore

final class PrivateChatTests: XCTestCase {
    @MainActor
    func testEmptyProbeOverLocalSocketNeverRequiresAXOrUI() async throws {
        let suffix = UUID().uuidString.prefix(16)
        let directory = URL(fileURLWithPath: "/private/tmp/fairy-ipc-" + suffix)
        try FileManager.default.createDirectory(
            at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? FileManager.default.removeItem(at: directory) }
        let endpoint = directory.appendingPathComponent("channel").path
        let server = socket(AF_UNIX, SOCK_STREAM, 0)
        guard server >= 0 else { return XCTFail("socket unavailable") }
        defer { close(server) }
        var address = sockaddr_un()
        let size = MemoryLayout<sockaddr_un>.size
        address.sun_len = UInt8(size)
        address.sun_family = sa_family_t(AF_UNIX)
        withUnsafeMutableBytes(of: &address.sun_path) {
            $0.copyBytes(from: endpoint.utf8CString.map { UInt8(bitPattern: $0) })
        }
        let result = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.bind(server, $0, socklen_t(size)) }
        }
        guard result == 0, listen(server, 1) == 0 else { return XCTFail("cannot bind test socket") }
        let response = Task.detached {
            let peer = accept(server, nil, nil)
            guard peer >= 0 else { throw CocoaError(.fileReadUnknown) }
            defer { close(peer) }
            let file = FileHandle(fileDescriptor: peer, closeOnDealloc: false)
            func frame() throws -> [String: String] {
                var message = Data()
                while message.count <= 512, let next = try file.read(upToCount: 1), !next.isEmpty {
                    if next.first == 10 { return try JSONDecoder().decode([String: String].self, from: message) }
                    message.append(next)
                }
                throw CocoaError(.fileReadCorruptFile)
            }
            let hello = try frame()
            try file.write(contentsOf: Data("{}\n".utf8))
            return (hello, try frame())
        }
        try await exchangePrivateChat(endpoint: endpoint, send: false)
        let (hello, rejection) = try await response.value
        XCTAssertEqual(hello, ["phase": "ready", "protocol": "native-v1", "command": "wechat-read"])
        XCTAssertEqual(rejection, ["error": "wechat_chat_unverified"])
    }

    func testSignedAppLocationAndShortPhaseApprovalsAreRequired() throws {
        let executable = URL(fileURLWithPath: "/tmp/Fairy Desktop.app/Contents/MacOS/FairyMacBridge")
        XCTAssertTrue(privateBundleMatches(executable))
        XCTAssertFalse(privateBundleMatches(URL(fileURLWithPath: "/tmp/FairyMacBridge")))
        XCTAssertFalse(privateBundleMatches(URL(fileURLWithPath: "/tmp/FairyMacBridge.app/Contents/MacOS/FairyMacBridge")))
        XCTAssertEqual(try permitDuration(Data(#"{"permit":"press","ms":800}"#.utf8), phase: "press"), 800)
        for raw in [#"{"permit":"write","ms":400}"#, #"{"permit":"press","ms":0}"#,
            #"{"permit":"press","ms":2001}"#, #"{"permit":"press","ms":true}"#] {
            XCTAssertThrowsError(try permitDuration(Data(raw.utf8), phase: "press"))
        }
    }

    func testEmptyProbeRejectedBeforeAuthorization() throws {
        XCTAssertThrowsError(try ChatRequest.decode(Data("{}".utf8), send: false)) { error in
            XCTAssertEqual(error.localizedDescription, "wechat_chat_unverified")
        }
    }
    func testOnlyPaneIdentifierIsAcceptedAsAContact() throws {
        XCTAssertEqual(contactID("chat:wxid_abcdef"), "wxid_abcdef")
        XCTAssertEqual(contactID("wxid_abcdef"), "wxid_abcdef")
        for id in ["message:wxid_abcdef", "row:wxid_abcdef", "wxid_abc@chatroom", "abc", "wxid_a\n"] {
            XCTAssertNil(contactID(id))
        }
        for name in ["群聊 (8)", "联系人（18）", "\u{200B}朋友", " 朋友", "朋友\n"] {
            let identity = ChatIdentity(name: name, contact: "wxid_abcdef", group: false)
            XCTAssertThrowsError(try identity.checked(name))
        }
    }

    func testPrivateIPCRejectsExtraFieldsAndControls() throws {
        XCTAssertEqual(try ChatRequest.decode(Data(#"{"target":"小荷"}"#.utf8), send: false).target, "小荷")
        for raw in [#"{"target":"小荷","token":""}"#, #"{"target":""}"#, #"{"target":"\u202e小荷"}"#] {
            XCTAssertThrowsError(try ChatRequest.decode(Data(raw.utf8), send: false))
        }
        XCTAssertThrowsError(try ChatRequest.decode(Data(#"{"target":"小荷"}"#.utf8), send: true))
    }

    func testValidateSendBeforeAccessingAnyAXElement() throws {
        let chat = String(repeating: "e", count: 64)
        let token = String(repeating: "T", count: 43)
        let body: [String: Any] = ["target": "小荷", "pid": 42, "text": "你好", "chat_id": chat, "token": token]
        let good = try JSONSerialization.data(withJSONObject: body)
        XCTAssertEqual(try ChatRequest.decode(good, send: true).chatID, chat)
        for (key, value) in ["chat_id": "wrong", "token": "bad", "text": "\n", "pid": -4] as [String: Any] {
            var invalid = body
            invalid[key] = value
            let data = try JSONSerialization.data(withJSONObject: invalid)
            XCTAssertThrowsError(try ChatRequest.decode(data, send: true))
        }
    }
}
