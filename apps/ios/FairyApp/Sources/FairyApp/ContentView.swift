import SwiftUI
import UserNotifications
import AVFoundation
import UniformTypeIdentifiers
import CryptoKit
#if os(macOS)
import AppKit
#endif

@MainActor
final class FairyModel: ObservableObject {
    @Published var turns: [ChatTurn] = []
    @Published var memories: [MemoryItem] = []
    @Published var courses: [CourseItem] = []
    @Published var approvals: [ApprovalItem] = []
    @Published var skills: [SkillItem] = []
    @Published var autonomyCandidates: [AutonomyCandidate] = []
    @Published var autonomyGoals: [AutonomyGoal] = []
    @Published var autonomyBudget: AutonomyBudget?
    @Published var workerStatus: WorkerStatus?
    @Published var modelSummary: ModelSummary?
    @Published var dataDirectory: String?
    @Published var semanticSummary: SemanticSummary?
    @Published var skillOutputs: [String: String] = [:]
    @Published var savedAddress = UserDefaults.standard.string(forKey: "fairy.base-url")
        ?? "http://127.0.0.1:8010"
    @Published var status = "未连接"
    @Published var notificationPermission = "未检查"
    @Published var isWorking = false
    @Published var isLoading = false
    @Published var hasLoaded = false
    #if os(macOS)
    @Published var showPetOnDevice = (UserDefaults.standard.object(forKey: "fairy.pet.on-device") as? Bool) ?? true {
        didSet { UserDefaults.standard.set(showPetOnDevice, forKey: "fairy.pet.on-device") }
    }
    var effectivePetVisibility: Bool { petEnabled && showPetOnDevice }
    @Published var petEnabled = UserDefaults.standard.bool(forKey: "fairy.pet.visible") {
        didSet {
            if oldValue != petEnabled { UserDefaults.standard.set(petEnabled, forKey: "fairy.pet.visible") }
        }
    }
    #else
    @Published var petEnabled = false
    #endif
    @Published var showConnection = false
    @Published var lastError: String?
    @Published private(set) var connectionID = UUID()
    private var connectAttempt = UUID()
    private let makeClient: (URL, String) -> FairyAPI
    init(makeClient: @escaping (URL, String) -> FairyAPI = { FairyAPI(baseURL: $0, password: $1) }) {
        self.makeClient = makeClient
    }
    private var api: FairyAPI?
    func connectedClient() throws -> FairyAPI {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return api
    }

    private var pollingTask: Task<Void, Never>?
    private var restoringConnection = false
    private var knownApprovalIDs: Set<String>?
    private var knownReminderIDs: Set<String>?
    @Published private(set) var cards: [CardItem] = []
    private lazy var notificationCenter: UNUserNotificationCenter? = {
        guard Bundle.main.bundleIdentifier != nil else { return nil }
        return UNUserNotificationCenter.current()
    }()

    func connect(baseURL: String, password: String, savePassword: Bool = true) async {
        guard let url = URL(string: baseURL.trimmingCharacters(in: .whitespacesAndNewlines)),
              let host = url.host?.lowercased(), url.user == nil, url.password == nil,
              url.query == nil, url.fragment == nil,
              url.scheme == "https" || (url.scheme == "http" && ["127.0.0.1", "localhost", "::1"].contains(host)) else {
            status = "地址无效"
            lastError = "本机服务可使用 HTTP，其他地址请使用 HTTPS。"
            return
        }
        let attempt = UUID()
        connectAttempt = attempt
        let client = makeClient(url, password)
        do {
            let capabilities = try await client.capabilities()
            guard attempt == connectAttempt else { return }
            if savePassword && FairyCredential.read() != password {
                try FairyCredential.save(password)
            }
            pollingTask?.cancel()
            api = client
            connectionID = UUID()
            turns = []
            memories = []
            courses = []
            approvals = []
            cards = []
            skills = []
            skillOutputs = [:]
            autonomyCandidates = []
            autonomyGoals = []
            autonomyBudget = nil
            workerStatus = nil
            modelSummary = nil
            semanticSummary = nil
            knownApprovalIDs = nil
            knownReminderIDs = nil
            petEnabled = false
            isLoading = false
            isWorking = false
            hasLoaded = false
            lastError = nil
            dataDirectory = capabilities.dataDirectory
            UserDefaults.standard.set(baseURL, forKey: "fairy.base-url")
            savedAddress = baseURL
            status = "已连接本机 Fairy"
            showConnection = false
            await refreshAll()
            if self.api === client { startPolling() }
        } catch {
            guard attempt == connectAttempt else { return }
            status = "连接失败，请检查地址与密码"
            lastError = error.localizedDescription
        }
    }

    func restoreConnection() async {
        guard api == nil, !restoringConnection else { return }
        restoringConnection = true
        defer { restoringConnection = false }
        let password = await Task.detached { FairyCredential.read() }.value
        guard api == nil, let password else { return }
        await connect(baseURL: savedAddress, password: password, savePassword: false)
    }

    private func startPolling() {
        pollingTask?.cancel()
        pollingTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 8_000_000_000)
                guard !Task.isCancelled, let self, self.api != nil else { return }
                await self.refreshAll()
            }
        }
    }

    func refreshAll() async {
        guard let api, !isLoading else { return }
        isLoading = true
        defer {
            if self.api === api {
                isLoading = false
                hasLoaded = true
            }
        }
        do {
            let result = try await api.turns()
            guard self.api === api else { return }
            turns = result
            status = "已连接本机 Fairy"
        } catch {
            guard self.api === api else { return }
            status = "连接中断"
        }
        if let value = try? await api.memories(), self.api === api { memories = value }
        if let value = try? await api.courses(), self.api === api { courses = value }
        if let value = try? await api.approvals(), self.api === api {
            approvals = value
            await notifyNewApprovals()
        }
        if let value = try? await api.cards(), self.api === api {
            cards = value
            await notifyDueReminders()
        }
        if let value = try? await api.skills(), self.api === api { skills = value }
        if let value = try? await api.autonomyBudget(), self.api === api { autonomyBudget = value }
        if let value = try? await api.autonomyCandidates(), self.api === api {
            autonomyCandidates = value.filter { $0.status == "proposed" }
        }
        if let value = try? await api.autonomyGoals(), self.api === api {
            autonomyGoals = value
        }
        if let value = try? await api.workerStatus(), self.api === api { workerStatus = value }
        if let value = try? await api.modelSummary(), self.api === api { modelSummary = value }
        if let value = try? await api.semanticSummary(), self.api === api { semanticSummary = value }
        if let value = try? await api.configs().first, self.api === api {
            petEnabled = value.petEnabled
        }
    }

    @discardableResult
    func send(_ text: String, routing: String = "auto") async -> Bool {
        guard let api, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, !isWorking else { return false }
        isWorking = true
        defer { if self.api === api { isWorking = false } }
        do {
            let turn = try await api.send(text, routing: routing)
            guard self.api === api else { return false }
            turns.removeAll { $0.id == turn.id }
            turns.append(turn)
            return true
        } catch {
            guard self.api === api else { return false }
            lastError = error.localizedDescription
            return false
        }
    }

    func cancelTurn(_ turn: ChatTurn) async {
        guard let api else { return }
        do {
            try await api.cancelTurn(turn.id)
            let result = try await api.turns()
            guard self.api === api else { return }
            turns = result
        } catch {
            guard self.api === api else { return }
            lastError = error.localizedDescription
        }
    }

    func memoryHistory(_ id: String) async throws -> [MemoryRevision] {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return try await api.memoryHistory(id)
    }

    func memorySource(_ id: String) async throws -> MemorySource {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return try await api.memorySource(id)
    }

    func courseChunks(_ id: String) async throws -> [CourseChunk] {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return try await api.courseChunks(id)
    }

    func practices(_ id: String) async throws -> [CoursePractice] {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return try await api.practices(id)
    }

    func addMaterial(title: String, text: String) async -> Bool {
        await perform { try await $0.addMaterial(title: title, text: text) }
    }

    func submitPractice(_ course: CourseItem, answer: String, evidence: String) async -> Bool {
        await perform { try await $0.submitPractice(course, answer: answer, evidence: evidence) }
    }

    func gradePractice(_ practice: CoursePractice, score: Int, feedback: String) async -> Bool {
        await perform { try await $0.gradePractice(practice, score: score, feedback: feedback) }
    }

    func backupStatus() async -> BackupStatus? {
        try? await api?.backupStatus()
    }

    @discardableResult
    private func perform(_ operation: (FairyAPI) async throws -> Void) async -> Bool {
        guard let api else {
            lastError = "尚未连接 Fairy 服务。"
            return false
        }
        isWorking = true
        defer { if self.api === api { isWorking = false } }
        do {
            try await operation(api)
            guard self.api === api else { return false }
            await refreshAll()
            return true
        } catch {
            guard self.api === api else { return false }
            lastError = error.localizedDescription
            return false
        }
    }

    func correctMemory(_ memory: MemoryItem, text: String, reason: String) async -> Bool {
        await perform {
            _ = try await $0.correctMemory(
                id: memory.id,
                revision: memory.revision,
                text: text,
                reason: reason
            )
        }
    }

    func forgetMemory(_ memory: MemoryItem) async -> Bool {
        await perform {
            _ = try await $0.forgetMemory(id: memory.id, revision: memory.revision)
        }
    }

    func assess(_ course: CourseItem, passed: Bool, evidence: String) async -> Bool {
        await perform {
            _ = try await $0.assessCourse(
                id: course.id,
                revision: course.revision,
                passed: passed,
                evidence: evidence
            )
        }
    }

    func chooseApproval(_ approval: ApprovalItem, choice: String) async {
        await perform {
            _ = try await $0.chooseApproval(approval, choice: choice)
        }
    }

    func installSkill(_ skill: SkillItem) async {
        await perform {
            _ = try await $0.installSkill(skill.id)
        }
    }

    func enableSkill(_ skill: SkillItem, minutes: Int = 60) async {
        await perform {
            try await $0.enableSkill(skill, minutes: minutes)
        }
    }

    func disableSkill(_ skill: SkillItem) async {
        await perform {
            try await $0.disableSkill(skill.id)
        }
    }

    func invokeSkill(
        _ skill: SkillItem,
        query: String = "",
        path: String? = nil,
        content: String? = nil
    ) async {
        guard let api else {
            lastError = "尚未连接 Fairy 服务。"
            return
        }
        isWorking = true
        defer { if self.api === api { isWorking = false } }
        do {
            let result = try await api.invokeSkill(
                skill.id,
                query: query,
                path: path,
                content: content
            )
            guard self.api === api else { return }
            skillOutputs[skill.id] = result
        } catch {
            guard self.api === api else { return }
            lastError = error.localizedDescription
        }
    }

    func refreshAutonomy() async {
        await perform {
            try await $0.refreshAutonomy()
        }
    }

    func acceptCandidate(_ candidate: AutonomyCandidate) async {
        await perform {
            try await $0.acceptCandidate(candidate)
        }
    }

    func dismissCandidate(_ candidate: AutonomyCandidate) async {
        await perform {
            try await $0.dismissCandidate(candidate)
        }
    }

    func startGoal(_ goal: AutonomyGoal) async {
        await perform { try await $0.startGoal(goal) }
    }

    func pauseGoal(_ goal: AutonomyGoal) async {
        await perform { try await $0.pauseGoal(goal) }
    }

    func completeGoal(_ goal: AutonomyGoal, summary: String) async {
        await perform { try await $0.completeGoal(goal, summary: summary) }
    }

    func cancelGoal(_ goal: AutonomyGoal) async {
        await perform { try await $0.cancelGoal(goal) }
    }

    func requestNotificationPermission() async {
        guard let notificationCenter else {
            notificationPermission = "当前运行方式不支持系统通知"
            return
        }
        do {
            let granted = try await notificationCenter.requestAuthorization(
                options: [.alert, .badge, .sound]
            )
            notificationPermission = granted ? "已授权" : "已拒绝"
            if granted {
                knownApprovalIDs = []
                knownReminderIDs = []
                await notifyNewApprovals()
                await notifyDueReminders()
            }
        } catch {
            notificationPermission = "授权失败"
            lastError = error.localizedDescription
        }
    }

    #if os(macOS)
    func desktopSpeech(_ text: String) async throws -> Data {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return try await api.speechAudio(text)
    }
    #endif

    func setPetEnabled(_ enabled: Bool) async {
        guard let api else {
            #if os(macOS)
            petEnabled = enabled
            #else
            lastError = "尚未连接 Fairy 服务。"
            #endif
            return
        }
        do {
            var config = try await api.configs().first ?? FairyConfig.defaultValue
            config.petEnabled = enabled
            let saved = try await api.updateConfig(config)
            guard self.api === api else { return }
            petEnabled = saved.petEnabled
        } catch {
            guard self.api === api else { return }
            lastError = error.localizedDescription
        }
    }

    func refreshNotificationSettings() async {
        guard let notificationCenter else {
            notificationPermission = "当前运行方式不支持系统通知"
            return
        }
        let settings = await notificationCenter.notificationSettings()
        switch settings.authorizationStatus {
        case .authorized, .provisional:
            notificationPermission = "已授权"
        #if os(iOS)
        case .ephemeral:
            notificationPermission = "已授权"
        #endif
        case .denied:
            notificationPermission = "已拒绝"
        case .notDetermined:
            notificationPermission = "未授权"
        @unknown default:
            notificationPermission = "未知"
        }
    }

    private func notifyNewApprovals() async {
        let origin = connectionID
        let current = Set(approvals.map(\.id))
        guard let previous = knownApprovalIDs else {
            knownApprovalIDs = current
            return
        }
        let newIDs = current.subtracting(previous)
        knownApprovalIDs = current
        guard !newIDs.isEmpty else { return }
        guard let notificationCenter else { return }
        let settings = await notificationCenter.notificationSettings()
        guard [.authorized, .provisional].contains(settings.authorizationStatus) else {
            return
        }
        for approval in approvals where newIDs.contains(approval.id) {
            guard origin == connectionID else { return }
            let content = UNMutableNotificationContent()
            content.title = "Fairy 有待确认操作"
            content.body = approval.title
            content.sound = .default
            content.userInfo = ["route": "approvals", "id": approval.id]
            let request = UNNotificationRequest(
                identifier: "approval-\(approval.id)-\(approval.revision)",
                content: content,
                trigger: nil
            )
            try? await notificationCenter.add(request)
        }
    }

    private func notifyDueReminders() async {
        let origin = connectionID
        let current = Set(cards.filter { $0.remindedAt != nil }.map(\.id))
        guard let previous = knownReminderIDs else {
            knownReminderIDs = current
            return
        }
        let newIDs = current.subtracting(previous)
        knownReminderIDs = current
        guard !newIDs.isEmpty else { return }
        guard let notificationCenter else { return }
        let settings = await notificationCenter.notificationSettings()
        guard [.authorized, .provisional].contains(settings.authorizationStatus) else {
            return
        }
        for card in cards where newIDs.contains(card.id) {
            guard origin == connectionID else { return }
            let content = UNMutableNotificationContent()
            content.title = "Fairy 提醒"
            content.body = card.title
            content.sound = .default
            content.userInfo = ["route": "cards", "id": card.id]
            let request = UNNotificationRequest(
                identifier: "reminder-\(card.id)",
                content: content,
                trigger: nil
            )
            try? await notificationCenter.add(request)
        }
    }
}

struct ContentView: View {
    @EnvironmentObject private var model: FairyModel
    #if os(macOS)
    @EnvironmentObject private var petController: DesktopPetController
    #endif
    @State private var tab = 0
    @State private var macSection: MacSection? = .conversation

    var body: some View {
        Group {
            #if os(macOS)
            NavigationSplitView {
                VStack(spacing: 0) {
                    HStack(spacing: 10) {
                        Image(nsImage: NSApplication.shared.applicationIconImage)
                            .resizable()
                            .interpolation(.high)
                            .frame(width: 36, height: 36)
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Fairy").font(.headline)
                            Text(model.status)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 12)

                    List(selection: $macSection) {
                        Section("工作台") {
                            Label(MacSection.conversation.title, systemImage: MacSection.conversation.symbol)
                                .tag(MacSection.conversation)
                            Label(MacSection.tasks.title, systemImage: MacSection.tasks.symbol)
                                .tag(MacSection.tasks)
                        }
                        Section("认知") {
                            Label(MacSection.memory.title, systemImage: MacSection.memory.symbol)
                                .tag(MacSection.memory)
                            Label(MacSection.learning.title, systemImage: MacSection.learning.symbol)
                                .tag(MacSection.learning)
                        }
                        Section("能力") {
                            Label(MacSection.autonomy.title, systemImage: MacSection.autonomy.symbol)
                                .tag(MacSection.autonomy)
                            Label(MacSection.skills.title, systemImage: MacSection.skills.symbol)
                                .tag(MacSection.skills)
                        }
                    }
                    .listStyle(.sidebar)
                    Divider()
                    Button {
                        macSection = .settings
                    } label: {
                        Label(MacSection.settings.title, systemImage: MacSection.settings.symbol)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(macSection == .settings ? Color.accentColor : Color.secondary)
                    .background {
                        if macSection == .settings {
                            RoundedRectangle(cornerRadius: 8)
                                .fill(Color.accentColor.opacity(0.12))
                        }
                    }
                    .padding(8)
                }
                .navigationSplitViewColumnWidth(min: 200, ideal: 228, max: 320)
            } detail: {
                macDetail
            }
            .navigationSplitViewStyle(.balanced)
            #else
            TabView(selection: $tab) {
                ConversationView().tabItem { Label("对话", systemImage: "bubble.left.and.bubble.right") }.tag(0)
                FileExchangeView().tabItem { Label("互传", systemImage: "arrow.left.arrow.right") }.tag(1)
                MobileSearchView().tabItem { Label("搜索", systemImage: "magnifyingglass") }.tag(2)
                SettingsView().tabItem { Label("设置", systemImage: "gearshape") }.tag(3)
            }
            #endif
        }
        .id(model.connectionID)
        .tint(Color(red: 0.141, green: 0.353, blue: 0.808))
        .overlay {
            if model.isLoading && !model.hasLoaded {
                FairyLoadingView()
                    .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.18), value: model.hasLoaded)
        #if os(macOS)
        .onChange(of: model.effectivePetVisibility, initial: true) { _, enabled in
            petController.setVisible(enabled, model: model)
        }
        #endif
        .task {
            await model.restoreConnection()
            await model.refreshNotificationSettings()
        }
        .sheet(isPresented: $model.showConnection) {
            ConnectionView()
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .alert(
            "操作未完成",
            isPresented: Binding(
                get: { model.lastError != nil },
                set: { if !$0 { model.lastError = nil } }
            )
        ) {
            Button("好", role: .cancel) {
                model.lastError = nil
            }
        } message: {
            Text(model.lastError ?? "")
        }
    }

    #if os(macOS)
    private var macDetail: some View {
        MacWorkspace(section: macSection ?? .conversation)
    }
    #endif
}

#if os(macOS)
@MainActor
final class DesktopPetController: ObservableObject {
    @Published private(set) var isVisible = false
    @Published private(set) var isPinned = UserDefaults.standard.object(forKey: "fairy.pet.pinned") as? Bool ?? true
    @Published private(set) var isClickThrough = false
    @Published private(set) var isSpeaking = false
    @Published private(set) var isPreparingSpeech = false
    private var speechTask: Task<Void, Never>?
    private var player: AVAudioPlayer?
    private var panel: NSPanel?
    private var recoveryPanel: NSPanel?
    private var moveObserver: NSObjectProtocol?
    private var screenObserver: NSObjectProtocol?
    private static let positionXKey = "fairy.pet.position.x"
    private static let positionYKey = "fairy.pet.position.y"
    static let stageSize = NSSize(width: 184, height: 346)

    // Position is stored as fractions of the visible frame so a screen change
    // can restore it proportionally instead of losing the panel offscreen.
    static func origin(
        normalizedX: Double?,
        normalizedY: Double?,
        in frame: NSRect,
        size: NSSize
    ) -> NSPoint {
        guard let normalizedX, let normalizedY else {
            return clamped(
                NSPoint(x: frame.maxX - size.width - 24, y: frame.minY + 26),
                in: frame,
                size: size
            )
        }
        return clamped(
            NSPoint(
                x: frame.minX + normalizedX * frame.width,
                y: frame.minY + normalizedY * frame.height
            ),
            in: frame,
            size: size
        )
    }

    static func clamped(_ point: NSPoint, in frame: NSRect, size: NSSize) -> NSPoint {
        NSPoint(
            x: min(max(point.x, frame.minX), max(frame.minX, frame.maxX - size.width)),
            y: min(max(point.y, frame.minY), max(frame.minY, frame.maxY - size.height))
        )
    }

    func setVisible(_ visible: Bool, model: FairyModel) {
        Task { @MainActor in
            if visible {
                show(model: model)
            } else {
                hide()
            }
        }
    }

    private func show(model: FairyModel) {
        if let panel {
            clampToVisibleFrame()
            panel.orderFrontRegardless()
            isVisible = true
            return
        }
        let frame = NSScreen.main?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let size = Self.stageSize
        let defaults = UserDefaults.standard
        let content = MacDesktopPetView()
            .environmentObject(model)
            .environmentObject(self)
        let surface = FairyPetPanel(
            contentRect: NSRect(
                origin: Self.origin(
                    normalizedX: defaults.object(forKey: Self.positionXKey) as? Double,
                    normalizedY: defaults.object(forKey: Self.positionYKey) as? Double,
                    in: frame,
                    size: size
                ),
                size: size
            ),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        surface.title = "Fairy 桌宠"
        surface.isOpaque = false
        surface.backgroundColor = .clear
        surface.hasShadow = false
        surface.level = isPinned ? .floating : .normal
        surface.ignoresMouseEvents = isClickThrough
        surface.acceptsMouseMovedEvents = true
        surface.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        surface.becomesKeyOnlyIfNeeded = true
        surface.hidesOnDeactivate = false
        surface.isReleasedWhenClosed = false
        surface.contentView = NSHostingView(rootView: content)
        surface.orderFrontRegardless()
        panel = surface
        isVisible = true
        moveObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didMoveNotification,
            object: surface,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.savePosition() }
        }
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.clampToVisibleFrame() }
        }
    }

    private func savePosition() {
        guard let panel,
              let frame = (panel.screen ?? NSScreen.main)?.visibleFrame,
              frame.width > 0, frame.height > 0 else { return }
        let origin = panel.frame.origin
        positionRecoveryPanel()
        UserDefaults.standard.set(
            Double((origin.x - frame.minX) / frame.width),
            forKey: Self.positionXKey
        )
        UserDefaults.standard.set(
            Double((origin.y - frame.minY) / frame.height),
            forKey: Self.positionYKey
        )
    }

    private func clampToVisibleFrame() {
        guard let panel else { return }
        let frame = (panel.screen ?? NSScreen.main)?.visibleFrame ?? panel.frame
        panel.setFrameOrigin(Self.clamped(panel.frame.origin, in: frame, size: panel.frame.size))
        positionRecoveryPanel()
    }

    func setPinned(_ enabled: Bool) {
        isPinned = enabled
        let level: NSWindow.Level = enabled ? .floating : .normal
        panel?.level = level
        recoveryPanel?.level = level
        UserDefaults.standard.set(enabled, forKey: "fairy.pet.pinned")
    }

    func setClickThrough(_ enabled: Bool) {
        if !enabled {
            panel?.ignoresMouseEvents = false
            isClickThrough = false
            recoveryPanel?.orderOut(nil)
            return
        }
        guard !isClickThrough, isVisible, let panel else { return }
        let recovery = recoveryPanel ?? makeRecoveryPanel()
        recoveryPanel = recovery
        recovery.level = panel.level
        positionRecoveryPanel()
        recovery.orderFrontRegardless()
        // The escape button must be visible before the character stops accepting input.
        guard recovery.isVisible else { return }
        panel.ignoresMouseEvents = true
        isClickThrough = true
    }

    private func makeRecoveryPanel() -> NSPanel {
        let recovery = FairyPetPanel(
            contentRect: NSRect(x: 0, y: 0, width: 138, height: 32),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        recovery.title = "Fairy 穿透控制"
        recovery.isOpaque = false
        recovery.backgroundColor = .clear
        recovery.hasShadow = false
        recovery.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        recovery.becomesKeyOnlyIfNeeded = true
        recovery.hidesOnDeactivate = false
        recovery.isReleasedWhenClosed = false
        recovery.contentView = NSHostingView(rootView:
            Button {
                [weak self] in self?.setClickThrough(false)
            } label: {
                Label("关闭穿透", systemImage: "cursorarrow")
                    .font(.callout.weight(.semibold))
                    .padding(.horizontal, 12)
                    .frame(height: 28)
                    .background(.regularMaterial, in: Capsule())
                    .overlay { Capsule().strokeBorder(.primary.opacity(0.16)).allowsHitTesting(false) }
            }
            .buttonStyle(.plain)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        )
        return recovery
    }

    private func positionRecoveryPanel() {
        guard let recovery = recoveryPanel, let panel else { return }
        let size = recovery.frame.size
        let origin = NSPoint(x: panel.frame.midX - size.width / 2, y: panel.frame.minY + 2)
        if let visibleFrame = (panel.screen ?? NSScreen.main)?.visibleFrame {
            recovery.setFrameOrigin(Self.clamped(origin, in: visibleFrame, size: size))
        } else {
            recovery.setFrameOrigin(origin)
        }
    }

    func centerOnScreen() {
        guard let panel, let screen = panel.screen ?? NSScreen.main else { return }
        let frame = screen.visibleFrame
        let size = panel.frame.size
        panel.setFrameOrigin(Self.clamped(
            NSPoint(x: frame.midX - size.width / 2, y: frame.midY - size.height / 2),
            in: frame, size: size
        ))
    }

    func speak(_ text: String, model: FairyModel) {
        stopSpeech()
        isPreparingSpeech = true
        speechTask = Task { [weak self] in
            do {
                let data = try await model.desktopSpeech(String(text.prefix(8000)))
                try Task.checkCancellation()
                guard let self else { return }
                let audio = try AVAudioPlayer(data: data)
                audio.isMeteringEnabled = true
                guard audio.play() else { throw URLError(.cannotDecodeContentData) }
                self.player = audio
                self.isPreparingSpeech = false
                self.isSpeaking = true
                while audio.isPlaying {
                    try await Task.sleep(for: .milliseconds(100))
                }
                if !Task.isCancelled { self.stopSpeech() }
            } catch {
                guard !Task.isCancelled else { return }
                self?.stopSpeech()
                model.lastError = "无法朗读，请检查本机语音服务。"
            }
        }
    }

    func stopSpeech() {
        speechTask?.cancel()
        speechTask = nil
        player?.stop()
        player = nil
        isSpeaking = false
        isPreparingSpeech = false
    }

    var mouthLevel: Double {
        guard let player, player.isPlaying else { return 0 }
        player.updateMeters()
        let db = Double(player.averagePower(forChannel: 0))
        return max(0, min(1, (db + 42) / 32))
    }

    func hide() {
        setClickThrough(false)
        panel?.orderOut(nil)
        isVisible = false
    }
}

private final class FairyPetPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}

private struct PetVisualState {
    let title: String
    let color: Color
    let symbol: String
}

@MainActor
private func petVisualState(for model: FairyModel) -> PetVisualState {
    let pending = model.approvals.filter { $0.decision == nil }.count
    if model.isWorking {
        return PetVisualState(title: "正在处理", color: .orange, symbol: "ellipsis")
    }
    if pending > 0 {
        return PetVisualState(
            title: "\(pending) 项等你确认",
            color: .orange,
            symbol: "hand.raised.fill"
        )
    }
    if model.workerStatus?.alive == true {
        return PetVisualState(title: "后台运行", color: .green, symbol: "waveform.path.ecg")
    }
    return PetVisualState(
        title: model.status,
        color: model.status == "已连接本机 Fairy" ? .blue : .secondary,
        symbol: "circle.dashed"
    )
}

private struct FairyPetFigure: View {
    var body: some View {
        Image(nsImage: NSImage(named: "FairyDesktopCharacter") ?? NSApplication.shared.applicationIconImage)
            .resizable()
            .interpolation(.high)
            .scaledToFit()
            .accessibilityHidden(true)
    }
}

struct FairyPetPointer: NSViewRepresentable {
    var onHover: (Double) -> Void
    var onActivate: () -> Void
    var onHide: () -> Void

    func makeNSView(context: Context) -> Surface {
        Surface(frame: .zero)
    }

    func updateNSView(_ view: Surface, context: Context) {
        view.onHover = onHover
        view.onActivate = onActivate
        view.onHide = onHide
    }

    final class Surface: NSView {
        var onHover: (Double) -> Void = { _ in }
        var onActivate: () -> Void = {}
        var onHide: () -> Void = {}
        private var area: NSTrackingArea?

        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            if let area { removeTrackingArea(area) }
            let tracking = NSTrackingArea(rect: .zero, options: [.activeAlways, .inVisibleRect,
                                                                 .mouseEnteredAndExited, .mouseMoved],
                                          owner: self, userInfo: nil)
            addTrackingArea(tracking)
            area = tracking
        }

        override func mouseMoved(with event: NSEvent) {
            guard bounds.width > 0 else { return }
            let x = convert(event.locationInWindow, from: nil).x
            onHover(max(-1, min(1, 2 * x / bounds.width - 1)))
        }

        override func mouseEntered(with event: NSEvent) { mouseMoved(with: event) }
        override func mouseExited(with event: NSEvent) { onHover(0) }

        override func mouseDown(with event: NSEvent) {
            if event.clickCount == 2 {
                onActivate()
            } else if event.clickCount == 1 {
                // Hosting gestures otherwise consume the press instead of starting a native window drag.
                window?.performDrag(with: event)
            }
        }

        override func menu(for event: NSEvent) -> NSMenu? {
            let menu = NSMenu()
            let open = NSMenuItem(title: "打开工作台", action: #selector(activate), keyEquivalent: "")
            open.target = self
            menu.addItem(open)
            let hide = NSMenuItem(title: "隐藏桌宠", action: #selector(hidePet), keyEquivalent: "")
            hide.target = self
            menu.addItem(hide)
            return menu
        }

        @objc private func activate() { onActivate() }
        @objc private func hidePet() { onHide() }
    }
}

private struct MacDesktopPetView: View {
    @EnvironmentObject private var model: FairyModel
    @EnvironmentObject private var controller: DesktopPetController
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openURL) private var openURL
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var pointer = 0.0
    @State private var showChat = false
    @State private var draft = ""
    @State private var reply = ""

    private var state: PetVisualState { petVisualState(for: model) }
    private var canChat: Bool { model.status == "已连接本机 Fairy" }
    private var latestReply: String? { model.turns.last(where: { $0.reply != nil })?.reply }
    private var motionEnabled: Bool { controller.isVisible && !reduceMotion }

    var body: some View {
        VStack(spacing: 9) {
            ZStack(alignment: .bottom) {
                Ellipse()
                    .fill(.black.opacity(0.18))
                    .frame(width: 68, height: 9)
                    .blur(radius: 5)
                TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !motionEnabled)) { time in
                    let seconds = time.date.timeIntervalSinceReferenceDate
                    let blinkOffset = seconds.truncatingRemainder(dividingBy: 4.7)
                    let blink = motionEnabled ? max(0, 1 - abs(blinkOffset - 0.11) / 0.105) : 0
                    let mouth = motionEnabled && controller.isSpeaking ? controller.mouthLevel : 0
                    ZStack {
                        FairyPetFigure()
                        faceLayer("FairyDesktopBlink", strength: blink)
                        faceLayer("FairyDesktopSpeak", strength: mouth)
                    }
                    .scaleEffect(y: motionEnabled ? 1 + sin(seconds * 1.8) * 0.006 : 1, anchor: .bottom)
                    .rotationEffect(.degrees(motionEnabled ? pointer * 3.2 : 0), anchor: .bottom)
                }
                .frame(width: 148, height: 294)
                .padding(.bottom, 3)
                FairyPetPointer(onHover: aim, onActivate: showWorkspace, onHide: hidePet)
                    .frame(width: 148, height: 300)
                    .help("按住人物拖动，双击打开工作台")
            }
            HStack(spacing: 4) {
                Button {
                    showChat.toggle()
                } label: {
                    Image(systemName: "bubble.left").frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
                .help("快速对话")
                .accessibilityLabel("快速对话")
                .disabled(!canChat)
                .popover(isPresented: $showChat, arrowEdge: .bottom) { quickChat }

                Menu {
                    Button("打开工作台", systemImage: "macwindow", action: showWorkspace)
                    Button("语音对话", systemImage: "waveform", action: showVoicePage).disabled(!canChat)
                    if controller.isSpeaking || controller.isPreparingSpeech {
                        Button("停止朗读", systemImage: "stop.circle", action: controller.stopSpeech)
                    } else {
                        Button("朗读最近回复", systemImage: "speaker.wave.2") {
                            if let latestReply { controller.speak(latestReply, model: model) }
                        }.disabled(latestReply == nil || !canChat)
                    }
                    Divider()
                    Toggle("保持置顶", isOn: Binding(get: { controller.isPinned }, set: controller.setPinned))
                    Button("启用鼠标穿透", systemImage: "cursorarrow.slash") {
                        showChat = false
                        controller.setClickThrough(true)
                    }
                    Button("移到屏幕中央", systemImage: "scope", action: controller.centerOnScreen)
                    Button("刷新状态", systemImage: "arrow.clockwise") {
                        Task { await model.refreshAll() }
                    }.disabled(model.isWorking || !canChat)
                    Button("隐藏桌宠", systemImage: "eye.slash", action: hidePet)
                } label: {
                    Label(controller.isSpeaking ? "正在朗读" : state.title,
                          systemImage: controller.isSpeaking ? "waveform" : state.symbol)
                        .font(.caption)
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
                .accessibilityLabel("Fairy，\(controller.isSpeaking ? "正在朗读" : state.title)，桌宠操作")
            }
            .padding(.horizontal, 6)
            .frame(height: 27)
            .background(.regularMaterial, in: Capsule())
            .overlay { Capsule().strokeBorder(.primary.opacity(0.10)).allowsHitTesting(false) }
            .opacity(controller.isClickThrough ? 0 : 1)
            .accessibilityHidden(controller.isClickThrough)
        }
        .padding(.bottom, 4)
        .frame(width: DesktopPetController.stageSize.width, height: DesktopPetController.stageSize.height, alignment: .bottom)
        .onExitCommand(perform: hidePet)
        .onChange(of: controller.isClickThrough) { _, enabled in
            if enabled { showChat = false; aim(0) }
        }
    }

    private func faceLayer(_ asset: String, strength: Double) -> some View {
        Image(asset).resizable().interpolation(.high).scaledToFit()
            .opacity(strength)
            .accessibilityHidden(true)
    }

    private func aim(_ value: Double) {
        guard motionEnabled else { return }
        withAnimation(.easeOut(duration: 0.18)) { pointer = value }
    }

    private var quickChat: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("和 Fairy 对话").font(.headline)
            if !reply.isEmpty {
                ScrollView {
                    Text(reply).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }.frame(maxHeight: 120)
            }
            TextField("发消息给 Fairy", text: $draft)
                .textFieldStyle(.roundedBorder)
                .onSubmit(send)
            HStack {
                Button("打开工作台", action: showWorkspace)
                Spacer()
                Button("发送", action: send)
                    .buttonStyle(.borderedProminent)
                    .disabled(model.isWorking || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }.padding(14).frame(width: 276)
    }

    private func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !model.isWorking else { return }
        Task {
            if await model.send(text), let turn = model.turns.last {
                reply = turn.reply ?? turn.error ?? "这轮尚无回答"
                if draft.trimmingCharacters(in: .whitespacesAndNewlines) == text { draft = "" }
            }
        }
    }

    private func showWorkspace() {
        showChat = false
        openWindow(id: "main")
        NSApp.activate(ignoringOtherApps: true)
    }

    private func showVoicePage() {
        if var components = URLComponents(string: model.savedAddress) {
            components.fragment = "duplex"
            if let url = components.url { openURL(url) }
        }
    }

    private func hidePet() {
        model.showPetOnDevice = false
    }
}

struct FairyMenuBarView: View {
    @EnvironmentObject private var model: FairyModel
    @EnvironmentObject private var petController: DesktopPetController
    @Environment(\.openWindow) private var openWindow

    private var state: PetVisualState { petVisualState(for: model) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                FairyPetFigure()
                    .frame(width: 34, height: 62)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Fairy")
                        .font(.headline)
                    Label(state.title, systemImage: state.symbol)
                        .font(.caption)
                        .foregroundStyle(state.color)
                }
            }
            Divider()
            HStack {
                petMetric("待确认", model.approvals.filter { $0.decision == nil }.count)
                petMetric("自主候选", model.autonomyCandidates.count)
                petMetric("技能", model.skills.filter(\.enabled).count)
            }
            Toggle("在此 Mac 显示桌宠", isOn: $model.showPetOnDevice)
                .toggleStyle(.switch)
            if !model.petEnabled { Text("请在工作台设置中允许桌宠。").font(.caption) }
            if petController.isVisible {
                Toggle("保持桌宠置顶", isOn: Binding(
                    get: { petController.isPinned }, set: petController.setPinned
                ))
                Toggle("鼠标穿透", isOn: Binding(
                    get: { petController.isClickThrough }, set: petController.setClickThrough
                ))
                Button("将桌宠移到屏幕中央", action: petController.centerOnScreen)
            }
            HStack {
                Button("打开控制台") {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                }
                .buttonStyle(.borderedProminent)
                Spacer()
                Button {
                    Task { await model.refreshAll() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.bordered)
                .disabled(model.isWorking || model.status != "已连接本机 Fairy")
                .accessibilityLabel("刷新 Fairy 状态")
            }
        }
        .padding(16)
        .frame(width: 320)
        .onChange(of: model.effectivePetVisibility) { _, enabled in
            petController.setVisible(enabled, model: model)
        }
    }

    private func petMetric(_ title: String, _ value: Int) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(String(value))
                .font(.title3.monospacedDigit().weight(.semibold))
            Text(title)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
#endif

private struct FairyLoadingView: View {
    var body: some View {
        ZStack {
            Rectangle()
                .fill(.regularMaterial)
                .ignoresSafeArea()
            VStack(alignment: .leading, spacing: 14) {
                Text("正在读取真实状态")
                    .font(.headline)
                ForEach(0..<3, id: \.self) { index in
                    FairySkeletonCard(index: index)
                }
                Spacer()
            }
            .padding(24)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("正在读取 Fairy 的真实状态")
    }
}

private struct FairySkeletonCard: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var sweep = false
    let index: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(.quaternary)
                .frame(width: index == 0 ? 148 : 210, height: index == 0 ? 18 : 11)
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(.quaternary)
                .frame(maxWidth: .infinity)
                .frame(height: 11)
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(.quaternary)
                .frame(maxWidth: 320)
                .frame(height: 11)
        }
        .padding(20)
        .frame(maxWidth: .infinity, minHeight: 132, alignment: .leading)
        .background(.background, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay {
            GeometryReader { proxy in
                if !reduceMotion {
                    LinearGradient(
                        colors: [.clear, .white.opacity(0.22), .clear],
                        startPoint: .leading,
                        endPoint: .trailing
                    )
                    .frame(width: proxy.size.width * 0.55)
                    .offset(x: sweep ? proxy.size.width * 1.05 : -proxy.size.width * 0.75)
                }
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(.quaternary, lineWidth: 1)
        }
        .onAppear {
            guard !reduceMotion else { return }
            withAnimation(.linear(duration: 1.4).repeatForever(autoreverses: false)) {
                sweep = true
            }
        }
    }
}

enum MacSection: String, CaseIterable, Identifiable {
    case conversation, memory, learning, tasks, autonomy, skills, settings

    var id: String { rawValue }

    var title: String {
        switch self {
        case .conversation: "对话"
        case .memory: "记忆"
        case .learning: "学习"
        case .tasks: "待确认"
        case .autonomy: "自主"
        case .skills: "技能"
        case .settings: "设置"
        }
    }

    var symbol: String {
        switch self {
        case .conversation: "bubble.left.and.bubble.right"
        case .memory: "sparkles"
        case .learning: "book.pages"
        case .tasks: "checklist"
        case .autonomy: "arrow.triangle.branch"
        case .skills: "puzzlepiece.extension"
        case .settings: "gearshape"
        }
    }
}

private struct TransferDocument: FileDocument {
    static let readableContentTypes = [UTType.data]
    var data: Data
    init(data: Data) { self.data = data }
    init(configuration: ReadConfiguration) throws { data = configuration.file.regularFileContents ?? Data() }
    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper { FileWrapper(regularFileWithContents: data) }
}

struct FileExchangeView: View {
    @EnvironmentObject private var model: FairyModel
    var initialFileID: String? = nil
    @State private var items: [TransferItem] = []
    @State private var picked: TransferDocument?
    @State private var name = ""
    @State private var selecting = false
    @State private var exporting = false
    @State private var output: TransferDocument?
    @State private var outputName = ""
    @State private var busy = false

    private func reload() async {
        do { items = try await model.connectedClient().transfers().reversed() }
        catch { model.lastError = error.localizedDescription }
    }

    var body: some View {
        NavigationStack {
            List {
                Section("发送文件") {
                    Button("选择文件") { selecting = true }
                    if let picked {
                        Text(name)
                        Text(ByteCountFormatter.string(fromByteCount: Int64(picked.data.count), countStyle: .file))
                        Button("确认发送到 Fairy") {
                            busy = true
                            Task {
                                defer { busy = false }
                                do {
                                    try await model.connectedClient().sendFile(name: name, data: picked.data)
                                    self.picked = nil
                                    await reload()
                                } catch { model.lastError = error.localizedDescription }
                            }
                        }
                        Button("取消选择") { self.picked = nil }
                    }
                }
                Section("可接收文件") {
                    if items.isEmpty { Text("暂无已接收的文件").foregroundStyle(.secondary) }
                    ForEach(items.filter { initialFileID == nil || $0.id == initialFileID }) { item in
                        Button(item.filename) {
                            busy = true
                            Task {
                                defer { busy = false }
                                do {
                                    let bytes = try await model.connectedClient().receiveFile(item)
                                    let digest = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
                                    guard bytes.count == item.size, digest == item.sha256 else { throw CocoaError(.fileReadCorruptFile) }
                                    output = TransferDocument(data: bytes)
                                    outputName = item.filename
                                    exporting = true
                                } catch { model.lastError = error.localizedDescription }
                            }
                        }
                    }
                }
            }
            .disabled(busy)
            .navigationTitle("互传")
            .refreshable { await reload() }
            .task(id: model.hasLoaded) { if model.hasLoaded { await reload() } }
            .toolbar { Button("刷新") { Task { await reload() } } }
            .fileImporter(isPresented: $selecting, allowedContentTypes: [.data]) { result in
                do {
                    let url = try result.get()
                    let scoped = url.startAccessingSecurityScopedResource()
                    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                    let handle = try FileHandle(forReadingFrom: url)
                    defer { try? handle.close() }
                    let data = try handle.read(upToCount: 1048577) ?? Data()
                    guard !data.isEmpty, data.count <= 1048576 else {
                        model.lastError = "请选择非空且不超过 1 MiB 的文件。"
                        return
                    }
                    name = url.lastPathComponent
                    picked = TransferDocument(data: data)
                } catch { model.lastError = error.localizedDescription }
            }
            .fileExporter(isPresented: $exporting, document: output, contentType: .data, defaultFilename: outputName) {
                if case let .failure(error) = $0 { model.lastError = error.localizedDescription }
            }
        }
    }
}

#if os(iOS)
private struct MobileSearchView: View {
    @EnvironmentObject private var model: FairyModel
    @State private var query = ""
    @State private var files: [TransferItem] = []
    var body: some View {
        NavigationStack {
            List {
                Section("工作区") {
                    NavigationLink("待确认操作") { TasksView() }
                    NavigationLink("记忆审阅") { MemoryView() }
                    NavigationLink("学习中心") { LearningView() }
                }
                if !query.isEmpty {
                    Section("文件") {
                        ForEach(files.filter { $0.filename.localizedCaseInsensitiveContains(query) }) { file in
                            NavigationLink(file.filename) { FileExchangeView(initialFileID: file.id) }
                        }
                    }
                    Section("对话") {
                        ForEach(model.turns.filter { ($0.text + ($0.reply ?? "")).localizedCaseInsensitiveContains(query) }) { turn in
                            NavigationLink(turn.text) { ScrollView { Text(turn.reply ?? turn.text).padding() } }
                        }
                    }
                    Section("记忆") {
                        ForEach(model.memories.filter { $0.text.localizedCaseInsensitiveContains(query) }) { memory in
                            NavigationLink(memory.text) { MemoryDetailView(memory: memory) }
                        }
                    }
                    Section("课程") {
                        ForEach(model.courses.filter { $0.title.localizedCaseInsensitiveContains(query) }) { course in
                            NavigationLink(course.title) { CourseDetailView(course: course) }
                        }
                    }
                }
            }.task(id: model.hasLoaded) { files = (try? await model.connectedClient().transfers()) ?? [] }.searchable(text: $query, prompt: "搜索对话、文件、记忆和课程").navigationTitle("搜索")
        }
    }
}
#endif

struct ConversationView: View {
    @EnvironmentObject private var model: FairyModel
    @State private var draft = ""
    @State private var speechSynthesizer = AVSpeechSynthesizer()

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(spacing: 14) {
                        if model.turns.isEmpty {
                            ContentUnavailableView(
                                "和 Fairy 开始对话",
                                systemImage: "sparkles",
                                description: Text("所有长期记忆写入都会先经过你的审阅。")
                            )
                            .frame(minHeight: 320)
                        }
                        ForEach(model.turns) { turn in
                            VStack(alignment: .leading, spacing: 12) {
                                Text(turn.text)
                                    .font(.callout)
                                    .foregroundStyle(.secondary)
                                    .frame(maxWidth: .infinity, alignment: .trailing)
                                Text(turn.reply ?? turn.error ?? "正在处理…")
                                    .padding(14)
                                    .background(
                                        .regularMaterial,
                                        in: RoundedRectangle(cornerRadius: 18, style: .continuous)
                                    )
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .id(turn.id)
                        }
                    }
                    .padding()
                }
                .onChange(of: model.turns.count) { _, _ in
                    if let id = model.turns.last?.id {
                        withAnimation(.snappy) { proxy.scrollTo(id, anchor: .bottom) }
                    }
                }
            }
            .safeAreaInset(edge: .bottom) {
                HStack(alignment: .bottom, spacing: 10) {
                    TextField("发消息…", text: $draft, axis: .vertical)
                        .padding(12)
                        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                    Button {
                        let text = draft
                        draft = ""
                        Task { await model.send(text) }
                    } label: {
                        Group {
                            if model.isWorking {
                                ProgressView()
                                    .controlSize(.small)
                                    .tint(.white)
                            } else {
                                Image(systemName: "arrow.up")
                                    .font(.headline)
                            }
                        }
                        .frame(width: 44, height: 44)
                        .background(.tint, in: Circle())
                        .foregroundStyle(.white)
                    }
                    .disabled(model.isWorking)
                    .keyboardShortcut(.return, modifiers: [.command])
                }
                .padding(.horizontal)
                .padding(.vertical, 8)
                .background(.ultraThinMaterial)
            }
            .navigationTitle("Fairy")
            .sensoryFeedback(.success, trigger: model.turns.count)
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        guard let reply = model.turns.last(where: { $0.reply != nil })?.reply else {
                            return
                        }
                        speechSynthesizer.stopSpeaking(at: .immediate)
                        let utterance = AVSpeechUtterance(string: reply)
                        utterance.voice = AVSpeechSynthesisVoice(language: "zh-CN")
                        speechSynthesizer.speak(utterance)
                    } label: {
                        Image(systemName: "speaker.wave.2")
                    }
                    .help("朗读最新回答")
                    .accessibilityLabel("朗读最新回答")
                    .disabled(!model.turns.contains(where: { $0.reply != nil }))
                }
                ToolbarItem(placement: .primaryAction) {
                    Button { model.showConnection = true } label: {
                        Image(systemName: "link")
                    }
                    .help("连接设置")
                }
            }
        }
    }
}

struct ConnectionView: View {
    @EnvironmentObject private var model: FairyModel
    @Environment(\.dismiss) private var dismiss
    @State private var address = ""
    @State private var password = ""

    var body: some View {
        NavigationStack {
            Form {
                Section("Fairy 服务") {
                    TextField("服务地址", text: $address)
                        .textContentType(.URL)
                    SecureField("密码", text: $password)
                        .textContentType(.password)
                }
                Section {
                    Button("连接") {
                        Task { await model.connect(baseURL: address, password: password) }
                    }
                    .disabled(password.isEmpty)
                } footer: {
                    Text("使用和网页相同的密码，保存在这台设备的钥匙串。")
                }
            }
            .navigationTitle("连接 Fairy")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
            .onAppear {
                if address.isEmpty { address = model.savedAddress }
            }
        }
    }
}

struct MemoryView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        NavigationStack {
            List(model.memories) { memory in
                NavigationLink {
                    MemoryDetailView(memory: memory)
                } label: {
                    VStack(alignment: .leading, spacing: 7) {
                        Text(memory.text).font(.body)
                        Text("版本 \(memory.revision) · \(memory.subject ?? "主体待明确")")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .padding(.vertical, 4)
                }
            }
            .overlay {
                if model.memories.isEmpty {
                    ContentUnavailableView("还没有已确认记忆", systemImage: "sparkles")
                }
            }
            .navigationTitle("记忆")
            .refreshable { await model.refreshAll() }
        }
    }
}

struct MemoryDetailView: View {
    @EnvironmentObject private var model: FairyModel
    @Environment(\.dismiss) private var dismiss
    let memory: MemoryItem
    @State private var text: String
    @State private var reason = ""

    init(memory: MemoryItem) {
        self.memory = memory
        _text = State(initialValue: memory.text)
    }

    var body: some View {
        Form {
            Section("当前记忆") {
                TextEditor(text: $text)
                    .frame(minHeight: 130)
                TextField("纠正原因", text: $reason, axis: .vertical)
            }
            Section("来源") {
                ForEach(memory.sourceIds, id: \.self) { id in
                    Text(id).font(.caption.monospaced()).textSelection(.enabled)
                }
            }
            Section {
                Button("保存纠正") {
                    Task {
                        if await model.correctMemory(memory, text: text, reason: reason) {
                            dismiss()
                        }
                    }
                }
                .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || reason.isEmpty)
                Button("遗忘这条记忆", role: .destructive) {
                    Task {
                        if await model.forgetMemory(memory) { dismiss() }
                    }
                }
            }
        }
        .navigationTitle("审阅记忆")
    }
}

struct LearningView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        NavigationStack {
            List(model.courses) { course in
                NavigationLink {
                    CourseDetailView(course: course)
                } label: {
                    VStack(alignment: .leading, spacing: 7) {
                        Text(course.title).font(.headline)
                        Text(course.stage).font(.caption).foregroundStyle(.secondary)
                        if course.mastered {
                            Label("已人工确认", systemImage: "checkmark.seal").font(.caption)
                        }
                    }
                    .padding(.vertical, 4)
                }
            }
            .overlay {
                if model.courses.isEmpty {
                    ContentUnavailableView("还没有学习课程", systemImage: "book.pages")
                }
            }
            .navigationTitle("学习")
            .refreshable { await model.refreshAll() }
        }
    }
}

struct CourseDetailView: View {
    @EnvironmentObject private var model: FairyModel
    let course: CourseItem
    @State private var evidence = ""

    var body: some View {
        Form {
            Section("课程") {
                LabeledContent("阶段", value: course.stage)
                LabeledContent("版本", value: String(course.revision))
                if course.sourceEligible == false {
                    Label("来源当前不可用", systemImage: "exclamationmark.triangle")
                        .foregroundStyle(.orange)
                }
            }
            Section("人工验证") {
                TextField("逐字原文依据", text: $evidence, axis: .vertical)
                    .lineLimit(3...8)
                HStack {
                    Button("记录为通过") {
                        Task { _ = await model.assess(course, passed: true, evidence: evidence) }
                    }
                    Button("仍需练习") {
                        Task { _ = await model.assess(course, passed: false, evidence: evidence) }
                    }
                }
                .disabled(evidence.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .navigationTitle(course.title)
    }
}

struct AutonomyGoalRow: View {
    @EnvironmentObject private var model: FairyModel
    let goal: AutonomyGoal
    @State private var completionSummary = ""
    @State private var confirmCancellation = false

    private var reservedMinutes: Int {
        goal.reservedMinutes ?? goal.estimatedMinutes
    }

    private var canComplete: Bool {
        ["active", "paused"].contains(goal.status)
            && !completionSummary.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(goal.title).font(.headline)
            Text(goal.reason).font(.callout).foregroundStyle(.secondary)
            LabeledContent(
                "账本",
                value: "预留 \(reservedMinutes) 分钟 · 已执行 \(goal.actualMinutes ?? 0) 分钟"
            )
            .font(.caption)
            if let pauseReason = goal.pauseReason {
                Text(
                    pauseReason == "budget_exhausted"
                        ? "已达到预留预算并自动暂停。"
                        : "已暂停，预留仍保留。"
                )
                .font(.caption)
                .foregroundStyle(.orange)
            }
            if let summary = goal.summary {
                Text(summary).font(.callout)
            }
            HStack {
                if goal.status == "planned" {
                    Button("开始执行") {
                        Task { await model.startGoal(goal) }
                    }
                    .buttonStyle(.borderedProminent)
                } else if goal.status == "active" {
                    Button("暂停") {
                        Task { await model.pauseGoal(goal) }
                    }
                    .buttonStyle(.bordered)
                } else if goal.status == "paused" {
                    Button("继续执行") {
                        Task { await model.startGoal(goal) }
                    }
                    .buttonStyle(.borderedProminent)
                }
                if ["planned", "active", "paused"].contains(goal.status) {
                    Button("取消目标", role: .destructive) {
                        confirmCancellation = true
                    }
                    .buttonStyle(.bordered)
                }
            }
            .disabled(model.isWorking)
            if ["active", "paused"].contains(goal.status) {
                TextField("完成结果与验证依据", text: $completionSummary, axis: .vertical)
                    .lineLimit(2...6)
                Button("完成并结算") {
                    Task { await model.completeGoal(goal, summary: completionSummary) }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canComplete || model.isWorking)
            }
        }
        .padding(.vertical, 4)
        .confirmationDialog(
            "取消自主目标？",
            isPresented: $confirmCancellation,
            titleVisibility: .visible
        ) {
            Button("取消目标并释放预留", role: .destructive) {
                Task { await model.cancelGoal(goal) }
            }
            Button("保留目标", role: .cancel) {}
        } message: {
            Text("已执行时间仍会保留在当日账本，剩余预留会释放。")
        }
    }
}

struct TasksView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        NavigationStack {
            List {
                Section("待确认") {
                    if model.approvals.filter({ $0.decision == nil }).isEmpty {
                        Text("没有待处理操作").foregroundStyle(.secondary)
                    }
                    ForEach(model.approvals.filter { $0.decision == nil }) { approval in
                        VStack(alignment: .leading, spacing: 8) {
                            Text(approval.title).font(.headline)
                            Text(approval.text).font(.callout).foregroundStyle(.secondary)
                            HStack {
                                Button("批准一次") {
                                    Task { await model.chooseApproval(approval, choice: "allow_once") }
                                }
                                .buttonStyle(.borderedProminent)
                                Button("拒绝", role: .destructive) {
                                    Task { await model.chooseApproval(approval, choice: "reject") }
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                        .padding(.vertical, 4)
                    }
                }
                Section("执行账本") {
                    if model.autonomyGoals.isEmpty {
                        Text("接受自主候选后可启动受预算约束的目标")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(model.autonomyGoals) { goal in
                        AutonomyGoalRow(goal: goal)
                    }
                }
                Section("自主候选") {
                    if let budget = model.autonomyBudget {
                        Text("今日已用 \(budget.usedMinutes) / \(budget.dailyMinutes) 分钟，候选 \(budget.usedItems) / \(budget.dailyItems)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    if model.autonomyCandidates.isEmpty {
                        Text("没有待处理候选").foregroundStyle(.secondary)
                    }
                    ForEach(model.autonomyCandidates) { candidate in
                        VStack(alignment: .leading, spacing: 7) {
                            Text(candidate.title).font(.headline)
                            Text(candidate.reason).font(.callout).foregroundStyle(.secondary)
                            Text("\(candidate.estimatedMinutes) 分钟 · \(candidate.origin)")
                                .font(.caption)
                            HStack {
                                Button("接受") {
                                    Task { await model.acceptCandidate(candidate) }
                                }
                                .buttonStyle(.borderedProminent)
                                Button("暂不处理") {
                                    Task { await model.dismissCandidate(candidate) }
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                    Button("刷新候选") {
                        Task { await model.refreshAutonomy() }
                    }
                }
                Section("技能") {
                    ForEach(model.skills.prefix(5)) { skill in
                        VStack(alignment: .leading, spacing: 7) {
                            Text(skill.name).font(.headline)
                            Text(skill.purpose).font(.callout).foregroundStyle(.secondary)
                            Text(skill.version + " · " + skill.permissions.joined(separator: "、"))
                                .font(.caption)
                            HStack {
                                if !skill.installed {
                                    Button("安装") { Task { await model.installSkill(skill) } }
                                } else if !skill.enabled {
                                    Button("授权并启用") { Task { await model.enableSkill(skill) } }
                                } else {
                                    Button("停用", role: .destructive) {
                                        Task { await model.disableSkill(skill) }
                                    }
                                }
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                }
            }
            .navigationTitle("任务")
            .refreshable { await model.refreshAll() }
        }
    }
}

struct AutonomyView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        NavigationStack {
            List {
                if let budget = model.autonomyBudget {
                    Section("预算") {
                        LabeledContent("状态", value: budget.enabled ? "已启用" : "已暂停")
                        LabeledContent("分钟", value: "\(budget.usedMinutes) / \(budget.dailyMinutes)")
                        LabeledContent("候选", value: "\(budget.usedItems) / \(budget.dailyItems)")
                    }
                }
                Section("执行账本") {
                    if model.autonomyGoals.isEmpty {
                        Text("接受候选后会在这里生成可启动目标")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(model.autonomyGoals) { goal in
                        AutonomyGoalRow(goal: goal)
                    }
                }
                Section("候选") {
                    ForEach(model.autonomyCandidates) { candidate in
                        VStack(alignment: .leading, spacing: 7) {
                            Text(candidate.title).font(.headline)
                            Text(candidate.reason).font(.callout)
                            HStack {
                                Button("接受") { Task { await model.acceptCandidate(candidate) } }
                                    .buttonStyle(.borderedProminent)
                                Button("暂不处理") { Task { await model.dismissCandidate(candidate) } }
                                    .buttonStyle(.bordered)
                            }
                        }
                    }
                    Button("刷新候选") { Task { await model.refreshAutonomy() } }
                }
            }
            .navigationTitle("自主")
            .refreshable { await model.refreshAll() }
        }
    }
}

struct SkillsView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        NavigationStack {
            List(model.skills) { skill in
                NavigationLink {
                    SkillDetailView(skill: skill)
                } label: {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(skill.name).font(.headline)
                        Text(skill.purpose).font(.callout).foregroundStyle(.secondary)
                        Text(skill.version + " · " + skill.permissions.joined(separator: "、"))
                            .font(.caption)
                    }
                    .padding(.vertical, 4)
                }
            }
            .navigationTitle("技能")
            .refreshable { await model.refreshAll() }
        }
    }
}

struct SkillDetailView: View {
    @EnvironmentObject private var model: FairyModel
    let skill: SkillItem
    @State private var query = ""
    @State private var filePath = ""
    @State private var fileContent = ""
    @State private var confirmFileCreate = false

    private var currentSkill: SkillItem {
        model.skills.first(where: { $0.id == skill.id }) ?? skill
    }

    var body: some View {
        Form {
            Section("说明") {
                Text(currentSkill.purpose)
                LabeledContent("版本", value: currentSkill.version)
                LabeledContent("权限", value: currentSkill.permissions.joined(separator: "、"))
            }
            Section("生命周期") {
                if !currentSkill.installed {
                    Button("安装") { Task { await model.installSkill(currentSkill) } }
                } else if !currentSkill.enabled {
                    Button("授权并启用") { Task { await model.enableSkill(currentSkill) } }
                } else {
                    Button("停用并撤销授权", role: .destructive) {
                        Task { await model.disableSkill(currentSkill) }
                    }
                }
            }
            if currentSkill.enabled {
                Section("执行一次") {
                    if currentSkill.implementation == "mac_create_file" {
                        TextField("允许目录内的新文件绝对路径", text: $filePath)
                        TextEditor(text: $fileContent)
                            .frame(minHeight: 120)
                            .overlay {
                                if fileContent.isEmpty {
                                    Text("写入新文件的文字内容")
                                        .foregroundStyle(.tertiary)
                                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                                        .padding(8)
                                        .allowsHitTesting(false)
                                }
                            }
                        Button("创建受控文件") {
                            confirmFileCreate = true
                        }
                        .disabled(
                            filePath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                || fileContent.isEmpty
                                || model.isWorking
                        )
                    } else {
                        TextField("Bundle ID、检索词或留空", text: $query)
                        Button("执行") {
                            Task { await model.invokeSkill(currentSkill, query: query) }
                        }
                    }
                    if let output = model.skillOutputs[currentSkill.id] {
                        ScrollView {
                            Text(output)
                                .font(.caption.monospaced())
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 280)
                    }
                }
            }
        }
        .navigationTitle(skill.name)
        .confirmationDialog(
            "创建允许文件？",
            isPresented: $confirmFileCreate,
            titleVisibility: .visible
        ) {
            Button("创建并校验 SHA-256") {
                Task {
                    await model.invokeSkill(
                        currentSkill,
                        path: filePath.trimmingCharacters(in: .whitespacesAndNewlines),
                        content: fileContent
                    )
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("仅在允许目录中创建新文件，不覆盖已有文件；写入后会回读字节与哈希。")
        }
    }
}

struct SettingsView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        NavigationStack {
            Form {
                Section("模型") {
                    LabeledContent("本地主模型", value: model.modelSummary?.ollamaModel ?? "未配置")
                    LabeledContent("云副模型", value: model.modelSummary?.cloudReady == true ? "已就绪" : "未启用")
                    LabeledContent(
                        "本地语义嵌入",
                        value: model.semanticSummary?.enabled == true
                            ? model.semanticSummary?.model ?? "已启用"
                            : "未启用"
                    )
                }
                Section("后台") {
                    LabeledContent("Worker", value: model.workerStatus?.status ?? "状态未知")
                    if let heartbeat = model.workerStatus?.heartbeatAt {
                        LabeledContent("最后心跳", value: heartbeat)
                    }
                }
                Section("桌宠") {
                    Toggle(
                        "显示 Fairy 桌面桌宠",
                        isOn: Binding(
                            get: { model.petEnabled },
                            set: { enabled in
                                Task { await model.setPetEnabled(enabled) }
                            }
                        )
                    )
                    .disabled(model.status != "已连接本机 Fairy")
                    #if os(macOS)
                    Text("桌宠是置顶、可拖动的原生面板；也可从菜单栏 Fairy 入口控制。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    #else
                    Text("此偏好会同步到同一所有者连接的 macOS Fairy。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    #endif
                }
                Section("通知") {
                    LabeledContent("本地通知", value: model.notificationPermission)
                    Button("请求通知权限") {
                        Task { await model.requestNotificationPermission() }
                    }
                    Text("APNs 推送仍需 Apple 签名、推送凭据和真实设备。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Section("隐私") {
                    Text("记忆写入需要人工审阅；云端默认只发送当前问题。")
                }
                Section("设备") {
                    LabeledContent("当前连接", value: model.status)
                    Button("重新加载") { Task { await model.refreshAll() } }
                    Button("连接设置") { model.showConnection = true }
                }
            }
            .navigationTitle("设置")
            .refreshable { await model.refreshAll() }
        }
    }
}
