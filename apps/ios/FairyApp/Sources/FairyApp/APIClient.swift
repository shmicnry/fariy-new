import Foundation
import Security

struct ChatTurn: Codable, Identifiable {
    let id: String
    let text: String
    let reply: String?
    let status: String
    let error: String?
    let createdAt: String?
    let cloudUsed: Bool?
}

struct TurnReceipt: Decodable {
    struct Stage: Decodable {
        let status: String
    }
    struct Processing: Decodable {
        let status: String
        let understandingVerified: Bool
    }
    struct Memory: Decodable {
        struct Counts: Decodable {
            let pendingReview: Int
            let confirmed: Int
            let rejected: Int
            let unavailable: Int
        }
        let status: String
        let counts: Counts
    }

    let turnId: String
    let input: Stage
    let processing: Processing
    let memory: Memory
    let execution: Stage
}

struct TransferItem: Codable, Identifiable {
    let id: String
    let filename: String
    let size: Int
    let sha256: String
}

struct WebHit: Decodable, Hashable {
    let title: String
    let url: URL
    let snippet: String
}

struct WebResults: Decodable {
    let results: [WebHit]
    let partial: Bool
}

struct Capabilities: Codable {
    let identityPortrait: Bool?
    let webSearch: Bool?
    let primaryProvider: String?
    let reviewedMemory: Bool?
    let workerStatusEndpoint: Bool?
    let crossPageEventSync: Bool?
    let localNotificationCenter: Bool?
    let dataDirectory: String?
}

struct MemoryItem: Codable, Identifiable, Hashable {
    let id: String
    let text: String
    let revision: Int
    let subject: String?
    let sourceIds: [String]
}

struct CourseItem: Codable, Identifiable, Hashable {
    let id: String
    let title: String
    let revision: Int
    let stage: String
    let mastered: Bool
    let sourceEligible: Bool?
    let stepsVerified: Int?
    let stepsTotal: Int?
    let readChunks: Int?
    let totalChunks: Int?
    let practiceRequired: Bool?
}

struct CourseChunk: Decodable, Identifiable {
    let id: String
    let index: Int
    let text: String
}

struct CoursePractice: Decodable, Identifiable {
    let id: String
    let revision: Int
    let answer: String
    let evidenceQuote: String
    let evaluation: String
    let score: Int?
    let feedback: String?
}

struct MemoryRevision: Decodable, Identifiable {
    let id: String
    let memoryRevision: Int
    let text: String
    let changeReason: String?
    let validTo: String?
}

struct MemorySource: Decodable, Identifiable {
    let id: String
    let title: String?
    let text: String
}

struct BackupStatus: Decodable {
    let healthy: Bool?
    let completedAt: String?
}

func fairyDate(_ value: String?) -> Date? {
    guard let value else { return nil }
    let parser = ISO8601DateFormatter()
    parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = parser.date(from: value) { return date }
    parser.formatOptions = [.withInternetDateTime]
    return parser.date(from: value)
}

struct ApprovalItem: Codable, Identifiable {
    let id: String
    let revision: Int
    let title: String
    let text: String
    let decision: String?
    let digest: String
    let expiresAt: String
    var deadline: Date? { fairyDate(expiresAt) }
    func canDecide(at now: Date = Date()) -> Bool {
        guard decision == nil, let deadline else { return false }
        return deadline > now
    }
}

struct CardItem: Codable, Identifiable {
    let id: String
    let revision: Int
    let title: String
    let subtype: String
    let remindAt: String?
    let remindedAt: String?
}

struct ModelSummary: Codable {
    let ollamaModel: String?
    let cloudReady: Bool?
    let cloudContext: String?
}

struct SemanticSummary: Codable {
    let enabled: Bool
    let provider: String
    let model: String
    let cloudUsed: Bool
}

struct FairyConfig: Codable {
    var revision: Int
    var dailyMinutes: Int
    var petEnabled: Bool
    var macExecute: Bool
    var macFileWrite: Bool
    var autonomousPaid: Bool
    var macAllowedApps: [String]
    var macAllowedPaths: [String]
    var autonomyEnabled: Bool
    var autonomyDailyMinutes: Int
    var autonomyDailyItems: Int
    var autonomyTopicEnabled: Bool
    var autonomyTopics: [String]
    var petSkin: String
    var petModelUrl: String
    var sourceRefreshEnabled: Bool
    var sourceRefreshIntervalHours: Int
    var sourceRefreshDailyLimit: Int
    var sourceAllowedHosts: [String]

    static let defaultValue = FairyConfig(
        revision: 0,
        dailyMinutes: 45,
        petEnabled: false,
        macExecute: false,
        macFileWrite: false,
        autonomousPaid: false,
        macAllowedApps: [],
        macAllowedPaths: [],
        autonomyEnabled: false,
        autonomyDailyMinutes: 30,
        autonomyDailyItems: 10,
        autonomyTopicEnabled: false,
        autonomyTopics: [],
        petSkin: "builtin",
        petModelUrl: "",
        sourceRefreshEnabled: false,
        sourceRefreshIntervalHours: 24,
        sourceRefreshDailyLimit: 5,
        sourceAllowedHosts: []
    )
}

extension FairyConfig {
    // Tolerate older payloads that predate topic/appearance fields so a
    // read-modify-write PUT never silently resets them to defaults.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = try c.decode(Int.self, forKey: .revision)
        dailyMinutes = try c.decode(Int.self, forKey: .dailyMinutes)
        petEnabled = try c.decode(Bool.self, forKey: .petEnabled)
        macExecute = try c.decode(Bool.self, forKey: .macExecute)
        macFileWrite = try c.decode(Bool.self, forKey: .macFileWrite)
        autonomousPaid = try c.decode(Bool.self, forKey: .autonomousPaid)
        macAllowedApps = try c.decode([String].self, forKey: .macAllowedApps)
        macAllowedPaths = try c.decode([String].self, forKey: .macAllowedPaths)
        autonomyEnabled = try c.decode(Bool.self, forKey: .autonomyEnabled)
        autonomyDailyMinutes = try c.decode(Int.self, forKey: .autonomyDailyMinutes)
        autonomyDailyItems = try c.decode(Int.self, forKey: .autonomyDailyItems)
        autonomyTopicEnabled = try c.decodeIfPresent(Bool.self, forKey: .autonomyTopicEnabled) ?? false
        autonomyTopics = try c.decodeIfPresent([String].self, forKey: .autonomyTopics) ?? []
        petSkin = try c.decodeIfPresent(String.self, forKey: .petSkin) ?? "builtin"
        petModelUrl = try c.decodeIfPresent(String.self, forKey: .petModelUrl) ?? ""
        sourceRefreshEnabled = try c.decode(Bool.self, forKey: .sourceRefreshEnabled)
        sourceRefreshIntervalHours = try c.decode(Int.self, forKey: .sourceRefreshIntervalHours)
        sourceRefreshDailyLimit = try c.decode(Int.self, forKey: .sourceRefreshDailyLimit)
        sourceAllowedHosts = try c.decode([String].self, forKey: .sourceAllowedHosts)
    }
}

struct SkillItem: Codable, Identifiable, Hashable {
    let id: String
    let revision: Int
    let name: String
    let version: String
    let purpose: String
    let permissions: [String]
    let implementation: String
    let installed: Bool
    let enabled: Bool
}

struct AutonomyBudget: Codable {
    let enabled: Bool
    let dailyMinutes: Int
    let usedMinutes: Int
    let remainingMinutes: Int
    let dailyItems: Int
    let usedItems: Int
    let remainingItems: Int
}

struct AutonomyCandidate: Codable, Identifiable {
    let id: String
    let revision: Int
    let title: String
    let reason: String
    let question: String
    let estimatedMinutes: Int
    let origin: String
    let status: String
}

struct AutonomyGoal: Codable, Identifiable {
    let id: String
    let revision: Int
    let title: String
    let reason: String
    let status: String
    let estimatedMinutes: Int
    let reservedMinutes: Int?
    let spentSeconds: Int?
    let actualMinutes: Int?
    let pauseReason: String?
    let summary: String?
}

struct WorkerStatus: Codable {
    let status: String?
    let alive: Bool?
    let heartbeatAt: String?
    let error: String?
}

private final class SameOriginSession: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

actor FairyAPI {
    private let baseURL: URL
    private let origin: String
    private let password: String
    private let session: URLSession
    private var authenticatedUntil = Date.distantPast
    private var loginTask: Task<Void, Error>?

    init(baseURL: URL, password: String, configuration: URLSessionConfiguration = .ephemeral) {
        self.baseURL = baseURL
        self.password = password
        var address = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)
        address?.path = ""
        address?.query = nil
        address?.fragment = nil
        origin = address?.string ?? baseURL.absoluteString
        configuration.timeoutIntervalForRequest = 330
        configuration.timeoutIntervalForResource = 360
        self.session = URLSession(configuration: configuration, delegate: SameOriginSession(), delegateQueue: nil)
    }

    private func authenticate() async throws {
        if authenticatedUntil > Date() { return }
        if let loginTask { return try await loginTask.value }
        var request = URLRequest(url: baseURL.appending(path: "auth/login"), timeoutInterval: 12)
        request.httpMethod = "POST"
        request.setValue(origin, forHTTPHeaderField: "Origin")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encode(["password": password])
        let task = Task<Void, Error> {
            let (_, response) = try await session.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let message: String
            switch status {
            case 200:
                authenticatedUntil = Date().addingTimeInterval(42_900)
                return
            case 401: message = "密码有误。"
            case 429: message = "尝试次数过多，请一分钟后再试。"
            case 503: message = "请先在服务所在的 Mac 上设置登录密码。"
            default: message = "无法登录，请检查服务地址。"
            }
            throw NSError(domain: "FairyAPI", code: status, userInfo: [NSLocalizedDescriptionKey: message])
        }
        loginTask = task
        defer { loginTask = nil }
        try await task.value
    }

    private func request(_ path: String, method: String = "GET", body: Data? = nil) async throws -> Data {
        let components = path.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        var url = baseURL.appending(path: "v2")
        for component in components[0].split(separator: "/") {
            url.append(path: String(component))
        }
        if components.count > 1, var urlComponents = URLComponents(url: url, resolvingAgainstBaseURL: false) {
            urlComponents.percentEncodedQuery = String(components[1])
            if let resolved = urlComponents.url { url = resolved }
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.httpBody = body
        if method != "GET" { request.setValue(origin, forHTTPHeaderField: "Origin") }
        if body != nil {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(UUID().uuidString, forHTTPHeaderField: "Idempotency-Key")
        }
        try await authenticate()
        let usedSession = authenticatedUntil
        var (data, response) = try await session.data(for: request)
        if (response as? HTTPURLResponse)?.statusCode == 401 {
            if authenticatedUntil == usedSession { authenticatedUntil = .distantPast }
            try await authenticate()
            (data, response) = try await session.data(for: request)
        }
        guard let http = response as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        guard (200..<300).contains(http.statusCode) else {
            let payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            let code = payload?["detail"] as? String
            let descriptions = [
                "revision_conflict": "记录已有更新，请刷新后再提交。",
                "exact_source_quote_required": "请填写逐字的原文引用。",
                "reviewed_practice_required": "请先记录一条已通过的练习。",
                "scope_has_pending_turn": "当前还有未完成的回合，可先中断它。",
                "source_invalidated": "来源已失效，无法继续这项操作。",
                "skill_grant_required": "技能授权已失效，请重新授权。",
            ]
            let detail = code.flatMap { descriptions[$0] } ?? "操作未完成（HTTP \(http.statusCode)）。"
            throw NSError(
                domain: "FairyAPI",
                code: http.statusCode,
                userInfo: [NSLocalizedDescriptionKey: detail]
            )
        }
        return data
    }

    private func encode(_ dictionary: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: dictionary)
    }

    private var decoder: JSONDecoder {
        let value = JSONDecoder()
        value.keyDecodingStrategy = .convertFromSnakeCase
        return value
    }

    func transfers() async throws -> [TransferItem] {
        try decoder.decode([TransferItem].self, from: await request("transfers"))
    }

    func sendFile(name: String, data: Data) async throws {
        _ = try await request("transfers", method: "POST", body: encode([
            "filename": name, "content_base64": data.base64EncodedString()
        ]))
    }

    func receiveFile(_ item: TransferItem) async throws -> Data {
        try await request("transfers/" + item.id)
    }

    func capabilities() async throws -> Capabilities {
        return try decoder.decode(Capabilities.self, from: await request("capabilities"))
    }

    func mindSnapshot() async throws -> Data {
        try await request("cognition/snapshot")
    }

    func speechAudio(_ text: String) async throws -> Data {
        try await request("voice/speak", method: "POST", body: encode(["text": text]))
    }
    func portrait() async throws -> Data { try await request("identity/portrait") }

    func webSearch(_ text: String) async throws -> WebResults {
        try decoder.decode(WebResults.self, from: await request("search/web", method: "POST", body: encode(["query": text])))
    }

    func turns() async throws -> [ChatTurn] {
        return try decoder.decode([ChatTurn].self, from: await request("turns"))
    }

    func turnReceipt(_ id: String) async throws -> TurnReceipt {
        let receipt = try decoder.decode(TurnReceipt.self, from: await request("turns/\(id)/receipt"))
        guard receipt.turnId == id else { throw URLError(.badServerResponse) }
        return receipt
    }

    func send(_ text: String, routing: String = "auto") async throws -> ChatTurn {
        let body = try JSONEncoder().encode(["text": text, "routing": routing])
        return try decoder.decode(ChatTurn.self, from: await request("turns", method: "POST", body: body))
    }

    func memories() async throws -> [MemoryItem] {
        return try decoder.decode([MemoryItem].self, from: await request("memories"))
    }

    func courses() async throws -> [CourseItem] {
        return try decoder.decode([CourseItem].self, from: await request("learning/courses"))
    }

    func cancelTurn(_ id: String) async throws {
        _ = try await request("turns/\(id)/cancel", method: "POST")
    }

    func memoryHistory(_ id: String) async throws -> [MemoryRevision] {
        try decoder.decode([MemoryRevision].self, from: await request("memories/\(id)/history"))
    }

    func memorySource(_ id: String) async throws -> MemorySource {
        try decoder.decode(MemorySource.self, from: await request("sources/\(id)"))
    }

    func courseChunks(_ id: String) async throws -> [CourseChunk] {
        try decoder.decode([CourseChunk].self, from: await request("learning/courses/\(id)/chunks"))
    }

    func practices(_ id: String) async throws -> [CoursePractice] {
        try decoder.decode([CoursePractice].self, from: await request("learning/courses/\(id)/practice"))
    }

    func addMaterial(title: String, text: String) async throws {
        let body = try encode(["title": title, "text": text])
        _ = try await request("learning/materials", method: "POST", body: body)
    }

    func submitPractice(_ course: CourseItem, answer: String, evidence: String) async throws {
        let body = try encode(["revision": course.revision, "answer": answer, "evidence": evidence])
        _ = try await request("learning/courses/\(course.id)/practice", method: "POST", body: body)
    }

    func gradePractice(_ practice: CoursePractice, score: Int, feedback: String) async throws {
        let body = try encode(["revision": practice.revision, "score": score, "feedback": feedback])
        _ = try await request("learning/practice/\(practice.id)", method: "PATCH", body: body)
    }

    func backupStatus() async throws -> BackupStatus {
        try decoder.decode(BackupStatus.self, from: await request("maintenance/backup/status"))
    }

    func approvals() async throws -> [ApprovalItem] {
        return try decoder.decode([ApprovalItem].self, from: await request("approvals"))
    }

    func cards() async throws -> [CardItem] {
        return try decoder.decode([CardItem].self, from: await request("cards"))
    }

    func modelSummary() async throws -> ModelSummary {
        return try decoder.decode(ModelSummary.self, from: await request("models/config"))
    }

    func semanticSummary() async throws -> SemanticSummary {
        return try decoder.decode(SemanticSummary.self, from: await request("semantic/status"))
    }

    func configs() async throws -> [FairyConfig] {
        try decoder.decode([FairyConfig].self, from: await request("config"))
    }

    func updateConfig(_ config: FairyConfig) async throws -> FairyConfig {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        return try decoder.decode(
            FairyConfig.self,
            from: await request("config", method: "PUT", body: encoder.encode(config))
        )
    }

    func correctMemory(id: String, revision: Int, text: String, reason: String) async throws -> MemoryItem {
        let body = try encode(["revision": revision, "text": text, "reason": reason])
        return try decoder.decode(
            MemoryItem.self,
            from: await request("memories/\(id)", method: "PATCH", body: body)
        )
    }

    func forgetMemory(id: String, revision: Int) async throws -> MemoryItem {
        try decoder.decode(
            MemoryItem.self,
            from: await request("memories/\(id)?revision=\(revision)", method: "DELETE")
        )
    }

    func assessCourse(id: String, revision: Int, passed: Bool, evidence: String) async throws -> CourseItem {
        let body = try encode(["revision": revision, "passed": passed, "evidence": evidence])
        return try decoder.decode(
            CourseItem.self,
            from: await request("learning/courses/\(id)/assess", method: "POST", body: body)
        )
    }

    func chooseApproval(_ approval: ApprovalItem, choice: String) async throws -> ApprovalItem {
        let body = try encode([
            "revision": approval.revision,
            "action_digest": approval.digest,
            "choice": choice,
        ])
        return try decoder.decode(
            ApprovalItem.self,
            from: await request("approvals/\(approval.id)/choices", method: "POST", body: body)
        )
    }

    func skills() async throws -> [SkillItem] {
        try decoder.decode([SkillItem].self, from: await request("skills/registry"))
    }

    func installSkill(_ id: String) async throws -> SkillItem {
        try decoder.decode(
            SkillItem.self,
            from: await request("skills/registry/\(id)/install", method: "POST", body: try encode([:]))
        )
    }

    func enableSkill(_ skill: SkillItem, minutes: Int = 60) async throws {
        let body = try encode([
            "revision": skill.revision,
            "permissions": skill.permissions,
            "expires_minutes": minutes,
        ])
        _ = try await request("skills/registry/\(skill.id)/grant", method: "POST", body: body)
    }

    func disableSkill(_ id: String) async throws {
        _ = try await request("skills/registry/\(id)/disable", method: "POST", body: try encode([:]))
    }

    func invokeSkill(
        _ id: String,
        query: String = "",
        path: String? = nil,
        content: String? = nil
    ) async throws -> String {
        let pathValue: Any = path.map { $0 as Any } ?? NSNull()
        let contentValue: Any = content.map { $0 as Any } ?? NSNull()
        let body = try encode([
            "query": query,
            "path": pathValue,
            "content": contentValue,
        ])
        let data = try await request(
            "skills/registry/\(id)/invoke",
            method: "POST",
            body: body
        )
        let object = try JSONSerialization.jsonObject(with: data)
        let formatted = try JSONSerialization.data(
            withJSONObject: object,
            options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        )
        return String(data: formatted, encoding: .utf8) ?? "{}"
    }

    func autonomyBudget() async throws -> AutonomyBudget {
        try decoder.decode(AutonomyBudget.self, from: await request("autonomy/budget"))
    }

    func autonomyCandidates() async throws -> [AutonomyCandidate] {
        try decoder.decode([AutonomyCandidate].self, from: await request("autonomy/candidates"))
    }

    func autonomyGoals() async throws -> [AutonomyGoal] {
        try decoder.decode([AutonomyGoal].self, from: await request("autonomy/goals"))
    }

    func refreshAutonomy() async throws {
        _ = try await request("autonomy/refresh", method: "POST", body: try encode([:]))
    }

    func acceptCandidate(_ candidate: AutonomyCandidate) async throws {
        _ = try await request(
            "autonomy/candidates/\(candidate.id)/accept",
            method: "POST",
            body: encode(["revision": candidate.revision])
        )
    }

    func dismissCandidate(_ candidate: AutonomyCandidate) async throws {
        _ = try await request(
            "autonomy/candidates/\(candidate.id)/dismiss",
            method: "POST",
            body: encode(["revision": candidate.revision])
        )
    }

    func startGoal(_ goal: AutonomyGoal) async throws {
        _ = try await request(
            "autonomy/goals/\(goal.id)/start",
            method: "POST",
            body: encode(["revision": goal.revision])
        )
    }

    func pauseGoal(_ goal: AutonomyGoal) async throws {
        _ = try await request(
            "autonomy/goals/\(goal.id)/pause",
            method: "POST",
            body: encode(["revision": goal.revision])
        )
    }

    func completeGoal(_ goal: AutonomyGoal, summary: String) async throws {
        _ = try await request(
            "autonomy/goals/\(goal.id)/complete",
            method: "POST",
            body: encode(["revision": goal.revision, "summary": summary])
        )
    }

    func cancelGoal(_ goal: AutonomyGoal) async throws {
        _ = try await request(
            "autonomy/goals/\(goal.id)/cancel",
            method: "POST",
            body: encode(["revision": goal.revision])
        )
    }

    func workerStatus() async throws -> WorkerStatus {
        try decoder.decode(WorkerStatus.self, from: await request("worker/status"))
    }
}

enum FairyCredential {
    private static let service = "io.fairy.owner"
    private static let account = "local-api-password"

    static func save(_ password: String) throws {
        let data = Data(password.utf8)
        var query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account
        ]
        var status = SecItemUpdate(query as CFDictionary, [kSecValueData: data] as CFDictionary)
        if status == errSecItemNotFound {
            query[kSecValueData] = data
            query[kSecAttrAccessible] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            status = SecItemAdd(query as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw URLError(.cannotCreateFile) }
    }

    static func read() -> String? {
        var result: CFTypeRef?
        let status = SecItemCopyMatching([
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
            kSecReturnData: true,
            kSecMatchLimit: kSecMatchLimitOne,
        ] as CFDictionary, &result)
        guard status == errSecSuccess, let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }
}
