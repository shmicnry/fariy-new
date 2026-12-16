import Darwin
import Foundation

private let wrongPage = BridgeError(errorDescription: "document_mismatch")

func isPostID(_ value: String) -> Bool {
    (1...32).contains(value.utf8.count) && value.utf8.allSatisfy { (48...57).contains($0) }
}

// The wrapper exports a public work number, never the raw URL, query, labels
// or page. A disagreement between the focused document and web view is fatal.
func feedID(document: String?, webURL: String?) throws -> String? {
    let locations = [document, webURL].compactMap { $0 }.filter { !$0.isEmpty }
    guard !locations.isEmpty else { throw wrongPage }
    var ids = Set<String>()
    for raw in locations {
        guard raw.utf8.count <= 4096, let url = URLComponents(string: raw),
            url.scheme == "https", ["www.douyin.com", "douyin.com"].contains(url.host ?? ""),
            url.user == nil, url.password == nil, url.port == nil || url.port == 443,
            url.fragment == nil
        else { throw wrongPage }
        let path = url.percentEncodedPath
        if path == "/login" { throw BridgeError(errorDescription: "login_required") }
        if !["", "/", "/recommend"].contains(path) {
            guard path.hasPrefix("/video/") else { throw wrongPage }
            var id = String(path.dropFirst("/video/".count))
            if id.hasSuffix("/") { id.removeLast() }
            guard isPostID(id) else { throw wrongPage }
            ids.insert(id)
        }
        let modal = (url.queryItems ?? []).filter { $0.name == "modal_id" }
        if !modal.isEmpty {
            guard modal.count == 1, let id = modal[0].value, isPostID(id) else { throw wrongPage }
            ids.insert(id)
        }
    }
    guard ids.count <= 1 else { throw wrongPage }
    return ids.first
}

private let channelFailure = BridgeError(errorDescription: "private_channel_unavailable")

func permitDuration(_ data: Data, phase: String) throws -> Int {
    struct Grant: Decodable {
        let permit: String
        let ms: Int
    }
    guard let grant = try? JSONDecoder().decode(Grant.self, from: data),
        grant.permit == phase, (1...2000).contains(grant.ms)
    else { throw channelFailure }
    return grant.ms
}

// Both ends speak one bounded JSON line at a time. The backend verifies the
// bridge executable. Same UID alone never grants a read or a send.
private struct PrivateChannel {
    let file: FileHandle

    func write(_ frame: [String: Any], maximum: Int = 32768) throws {
        var encoded = try JSONSerialization.data(withJSONObject: frame, options: [.withoutEscapingSlashes])
        guard encoded.count <= maximum else { throw channelFailure }
        encoded.append(10)
        try file.write(contentsOf: encoded)
    }

    func receive(maximum: Int) throws -> Data {
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 1024)
        while data.count <= maximum {
            let size = recv(file.fileDescriptor, &buffer, 1024, 0)
            guard size > 0 else { throw channelFailure }
            data.append(contentsOf: buffer.prefix(size))
            if let newline = data.firstIndex(of: 10) {
                guard newline == data.count - 1, newline <= maximum else { throw channelFailure }
                return data.dropLast()
            }
        }
        throw channelFailure
    }

    func permit(_ phase: String) throws -> ContinuousClock.Instant {
        // Count the round trip against the grant, including sleep and socket delays.
        let start = ContinuousClock.now
        try write(["phase": phase])
        let milliseconds = try permitDuration(receive(maximum: 256), phase: phase)
        let expiry = start.advanced(by: .milliseconds(milliseconds))
        guard ContinuousClock.now < expiry else { throw channelFailure }
        return expiry
    }
}
@MainActor
private func connectPrivate(endpoint: String) throws -> PrivateChannel {
    guard endpoint.range(
        of: #"^/private/tmp/fairy-ipc-[a-zA-Z0-9_-]{6,24}/channel$"#,
        options: .regularExpression) != nil, !endpoint.contains("\n")
    else { throw channelFailure }
    var address = sockaddr_un()
    let size = MemoryLayout<sockaddr_un>.size
    address.sun_len = UInt8(size)
    address.sun_family = sa_family_t(AF_UNIX)
    let capacity = MemoryLayout.size(ofValue: address.sun_path)
    guard endpoint.utf8.count < capacity else { throw channelFailure }
    withUnsafeMutableBytes(of: &address.sun_path) { buffer in
        buffer.copyBytes(from: endpoint.utf8CString.map { UInt8(bitPattern: $0) })
    }
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { throw channelFailure }
    let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var timeout = timeval(tv_sec: 4, tv_usec: 0)
    var noSignal: Int32 = 1
    let length = socklen_t(MemoryLayout<timeval>.size)
    guard setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, length) == 0,
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, length) == 0,
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSignal, socklen_t(MemoryLayout<Int32>.size)) == 0
    else { throw channelFailure }
    let connected = withUnsafePointer(to: &address) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(size)) }
    }
    var uid: uid_t = 0
    var gid: gid_t = 0
    guard connected == 0, getpeereid(fd, &uid, &gid) == 0, uid == geteuid() else { throw channelFailure }
    return PrivateChannel(file: file)
}

let liveProtocol = "fairy-live-v1"

@MainActor
public func exchangeLive(endpoint: String, command: String) async throws {
    guard command == "camera-once" || command == "home-live" else { throw channelFailure }
    let channel = try connectPrivate(endpoint: endpoint)
    defer { try? channel.file.close() }
    try channel.write(["phase": "ready", "protocol": liveProtocol, "command": command])
    let data = try channel.receive(maximum: 32768)
    let response: [String: Any]
    do {
        if command == "camera-once" {
            response = try captureExternal(data, permit: channel.permit)
        } else {
            response = try await homeAction(data, permit: channel.permit)
        }
    } catch let error as BridgeError {
        response = ["error": error.errorDescription ?? "outcome_unknown"]
    } catch {
        response = ["error": "outcome_unknown"]
    }
    try channel.write(response, maximum: command == "camera-once" ? 401000 : 32768)
}

@MainActor
public func exchangePrivateChat(endpoint: String, send: Bool) async throws {
    let channel = try connectPrivate(endpoint: endpoint)
    defer { try? channel.file.close() }
    try channel.write(["phase": "ready", "protocol": "native-v1", "command": send ? "wechat-send" : "wechat-read"])
    let data = try channel.receive(maximum: 8192)
    let response: [String: Any]
    do {
        response = try await privateChat(data, send: send, permit: channel.permit)
    } catch let error as BridgeError {
        response = ["error": error.errorDescription ?? "outcome_unknown"]
    } catch {
        response = ["error": "outcome_unknown"]
    }
    try channel.write(response)
}
