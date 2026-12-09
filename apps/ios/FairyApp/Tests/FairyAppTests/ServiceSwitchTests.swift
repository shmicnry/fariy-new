import Foundation
import XCTest
@testable import FairyApp

private final class SwitchFixture: URLProtocol {
    static var onDelayedRequest: (() -> Void)?
    static var resumeRequest: (() -> Void)?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let url = request.url!
        let first = url.host == "first.invalid"
        let finish = {
            var status = 200
            var payload = "[]"
            switch url.path {
            case "/v2/capabilities", "/auth/login": payload = "{}"
            case "/v2/turns":
                if self.request.httpMethod == "POST" {
                    payload = #"{"id":"new","text":"message","status":"completed"}"#
                } else {
                    payload = first ? #"[{"id":"old","text":"first host","status":"completed"}]"# : "[]"
                }
            case "/v2/approvals":
                if first { payload = #"[{"id":"old","text":"private","title":"request","revision":1,"digest":"digest","expires_at":"2030-01-01T12:00:00Z"}]"# }
                else { status = 503 }
            default: break
            }
            self.client?.urlProtocol(self, didReceive: HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
            self.client?.urlProtocol(self, didLoad: Data(payload.utf8))
            self.client?.urlProtocolDidFinishLoading(self)
        }
        if first, url.path == "/v2/turns", let signal = Self.onDelayedRequest {
            Self.resumeRequest = finish
            Self.onDelayedRequest = nil
            signal()
        } else { finish() }
    }
    override func stopLoading() {}
}

final class ServiceSwitchTests: XCTestCase {
    @MainActor
    func testRefreshStartedBeforeSendPreservesNewTurn() async {
        let model = FairyModel { url, password in
            let config = URLSessionConfiguration.ephemeral
            config.protocolClasses = [SwitchFixture.self]
            return FairyAPI(baseURL: url, password: password, configuration: config)
        }
        defer { SwitchFixture.resumeRequest = nil }
        await model.connect(baseURL: "https://first.invalid", password: "fixture", savePassword: false)
        let waiting = expectation(description: "earlier snapshot is in flight")
        SwitchFixture.onDelayedRequest = { waiting.fulfill() }
        let refresh = Task { await model.refreshAll() }
        await fulfillment(of: [waiting], timeout: 5)
        let sent = await model.send("message")
        XCTAssertTrue(sent)
        SwitchFixture.resumeRequest?()
        await refresh.value
        XCTAssertEqual(model.turns.map(\.id), ["old", "new"])
    }

    @MainActor
    func testLateResponseAndFailedFetchAfterSwitch() async {
        let model = FairyModel { url, password in
            let config = URLSessionConfiguration.ephemeral
            config.protocolClasses = [SwitchFixture.self]
            return FairyAPI(baseURL: url, password: password, configuration: config)
        }
        let defaults = UserDefaults.standard
        let oldAddress = defaults.object(forKey: "fairy.base-url")
        defer { defaults.set(oldAddress, forKey: "fairy.base-url"); SwitchFixture.resumeRequest = nil }
        await model.connect(baseURL: "https://first.invalid", password: "fixture", savePassword: false)
        XCTAssertEqual(model.approvals.count, 1)
        let waiting = expectation(description: "old refresh awaits transport")
        SwitchFixture.onDelayedRequest = { waiting.fulfill() }
        let late = Task { await model.refreshAll() }
        await fulfillment(of: [waiting], timeout: 5)
        await model.connect(baseURL: "  https://second.invalid  ", password: "fixture", savePassword: false)
        XCTAssertTrue(model.approvals.isEmpty)
        SwitchFixture.resumeRequest?()
        await late.value
        XCTAssertTrue(model.turns.isEmpty)
        XCTAssertEqual(model.savedAddress, "https://second.invalid")
    }
}
