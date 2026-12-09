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
    @Published var workerStatus: WorkerStatus?
    @Published var dataDirectory: String?
    @Published private(set) var portraitData: Data?
    @Published private(set) var webSearchAvailable = false
    @Published var savedAddress = UserDefaults.standard.string(forKey: "fairy.base-url")
        ?? "http://127.0.0.1:8010"
    @Published var status = "未连接"
    @Published private(set) var credentialNotice: String?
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
    private var latestTurnsUpdate = UUID()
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
        let address = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: address),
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
            credentialNotice = nil
            if savePassword {
                do {
                    if FairyCredential.read(for: address) != password {
                        try FairyCredential.save(password, for: address)
                    }
                    UserDefaults.standard.set(address, forKey: "fairy.base-url")
                } catch {
                    credentialNotice = "本次已连接。钥匙串未能保存密码，下次连接此服务时请重新输入。"
                }
            }
            pollingTask?.cancel()
            api = client
            connectionID = UUID()
            turns = []
            memories = []
            courses = []
            approvals = []
            cards = []
            workerStatus = nil
            knownApprovalIDs = nil
            knownReminderIDs = nil
            petEnabled = false
            isLoading = false
            isWorking = false
            hasLoaded = false
            lastError = nil
            portraitData = nil
            webSearchAvailable = capabilities.webSearch == true
            dataDirectory = capabilities.dataDirectory
            savedAddress = address
            status = "已连接本机 Fairy"
            showConnection = false
            if capabilities.identityPortrait == true {
                let bytes = try? await client.portrait()
                guard self.api === client else { return }
                portraitData = bytes
            }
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
        let address = savedAddress
        let attempt = connectAttempt
        let password = await Task.detached { FairyCredential.read(for: address) }.value
        guard api == nil, attempt == connectAttempt, let password else { return }
        await connect(baseURL: address, password: password, savePassword: false)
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

    private func reloadTurns(from client: FairyAPI) async throws {
        let requestID = UUID()
        latestTurnsUpdate = requestID
        let result = try await client.turns()
        guard self.api === client, latestTurnsUpdate == requestID else { return }
        turns = result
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
            try await reloadTurns(from: api)
            guard self.api === api else { return }
            status = "已连接本机 Fairy"
        } catch {
            guard self.api === api else { return }
            status = "连接中断"
        }
        #if os(iOS)
        if let value = try? await api.memories(), self.api === api { memories = value }
        if let value = try? await api.courses(), self.api === api { courses = value }
        #endif
        if let value = try? await api.approvals(), self.api === api {
            approvals = value
            await notifyNewApprovals()
        }
        if let value = try? await api.cards(), self.api === api {
            cards = value
            await notifyDueReminders()
        }
        #if os(macOS)
        if let value = try? await api.workerStatus(), self.api === api { workerStatus = value }
        if let value = try? await api.configs().first, self.api === api {
            petEnabled = value.petEnabled
        }
        #endif
    }

    @discardableResult
    func send(_ text: String, routing: String = "auto") async -> Bool {
        guard let api, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, !isWorking else { return false }
        isWorking = true
        defer { if self.api === api { isWorking = false } }
        do {
            let turn = try await api.send(text, routing: routing)
            guard self.api === api else { return false }
            latestTurnsUpdate = UUID()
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
            guard self.api === api else { return }
            try await reloadTurns(from: api)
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

    func desktopSpeech(_ text: String) async throws -> Data {
        guard let api else { throw URLError(.notConnectedToInternet) }
        return try await api.speechAudio(text)
    }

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
        for approval in approvals where newIDs.contains(approval.id) && approval.canDecide() {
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
    @Environment(\.colorScheme) private var colorScheme
    #if os(iOS)
    @AppStorage(PhoneAppearance.key) private var phoneNight = true
    #endif
    @State private var tab = 0
    #if os(macOS)
    @Binding var macSection: MacSection?
    #endif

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
                        ForEach([MacSection.conversation, .tasks, .files]) { section in
                            Label(section.title, systemImage: section.symbol)
                                .badge(section == .tasks ? model.approvals.filter { $0.canDecide() }.count : 0)
                                .tag(section)
                        }
                    }
                    .listStyle(.sidebar)
                    ServiceManagementMenu()
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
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
                NavigationStack { RequestInbox() }.tabItem { Label("收件箱", systemImage: "tray") }.tag(1)
                    .badge(model.approvals.filter { $0.canDecide() }.count)
                MobileLibraryView().tabItem { Label("资料库", systemImage: "books.vertical") }.tag(2)
            }
            .preferredColorScheme(phoneNight ? .dark : .light)
            .tint(phoneNight ? Color(red: 0.61, green: 0.77, blue: 1.0) : PhoneAppearance.action)
            #endif
        }
        .id(model.connectionID)
        .tint(colorScheme == .dark ? Color(red: 0.54, green: 0.85, blue: 0.79) : Color(red: 0.067, green: 0.43, blue: 0.39))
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
        MacWorkspace(section: macSection ?? .conversation, selectSection: { macSection = $0 })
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
    let pending = model.approvals.filter { $0.canDecide() }.count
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

struct FairyPetFigure: View {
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
                Group {
                    if let data = model.portraitData, let image = NSImage(data: data) {
                        Image(nsImage: image).resizable().scaledToFit()
                    } else { FairyPetFigure() }
                }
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
    case conversation, tasks, files, settings
    var id: Self { self }
    var title: String {
        switch self {
        case .conversation: "对话"
        case .tasks: "收件箱"
        case .files: "文件互传"
        case .settings: "本机设置"
        }
    }
    var symbol: String {
        switch self {
        case .conversation: "bubble.left.and.bubble.right"
        case .tasks: "tray"
        case .files: "arrow.left.arrow.right"
        case .settings: "gearshape"
        }
    }
}
