#if os(macOS)
import AppKit
import SwiftUI

struct WorkspaceNavigationCommands: Commands {
    @Environment(\.openWindow) private var openWindow
    @Binding var selection: MacSection?

    var body: some Commands {
        CommandMenu("工作台") {
            destination(.conversation, shortcut: "1")
            destination(.tasks, shortcut: "2")
            destination(.files, shortcut: "3")
        }
        CommandGroup(replacing: .appSettings) {
            destination(.settings, shortcut: ",")
        }
    }

    private func destination(_ section: MacSection, shortcut: KeyEquivalent) -> some View {
        Button(section.title) {
            selection = section
            openWindow(id: "main")
        }
        .keyboardShortcut(shortcut, modifiers: .command)
    }
}

struct MacWorkspace: View {
    let section: MacSection
    let selectSection: (MacSection) -> Void
    @State private var message = ""

    var body: some View {
        NavigationStack {
            switch section {
            case .conversation: MacConversation(draft: $message, openInbox: { selectSection(.tasks) })
            case .tasks: RequestInbox()
            case .files: FileExchangeView()
            case .settings: MacSettings()
            }
        }
        .id(section)
    }
}

private let canvas = Color(nsColor: .windowBackgroundColor)
private let surface = Color(nsColor: .controlBackgroundColor)

private struct WorkspacePage<Content: View>: View {
    let title: String
    let subtitle: String?
    let content: Content

    init(_ title: String, subtitle: String? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.subtitle = subtitle
        self.content = content()
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(title).font(.system(size: 26, weight: .semibold))
                        .accessibilityAddTraits(.isHeader)
                    if let subtitle {
                        Text(subtitle).font(.callout).foregroundStyle(.secondary)
                    }
                }
                content
            }
            .frame(maxWidth: 840, alignment: .leading)
            .padding(.horizontal, 32)
            .padding(.top, 18)
            .padding(.bottom, 38)
            .frame(maxWidth: .infinity)
        }
        .background(canvas)
    }
}

private struct WorkspacePanel<Content: View>: View {
    let title: String
    let symbol: String
    let content: Content

    init(_ title: String, _ symbol: String, @ViewBuilder content: () -> Content) {
        self.title = title
        self.symbol = symbol
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 8) {
                Image(systemName: symbol).foregroundStyle(.tint).accessibilityHidden(true)
                Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(18)
        .background(surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(.primary.opacity(0.09))
                .allowsHitTesting(false)
        }
    }
}

private struct WorkspaceBadge: View {
    let title: String
    var color: Color = .accentColor

    var body: some View {
        Text(title)
            .font(.caption.weight(.semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(color.opacity(0.12), in: Capsule())
            .fixedSize(horizontal: true, vertical: false)
    }
}

private extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

private func displayTime(_ value: String?) -> String {
    fairyDate(value)?.formatted(date: .abbreviated, time: .shortened) ?? "—"
}

private struct RefreshButton: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        Button {
            Task { await model.refreshAll() }
        } label: { Label("刷新", systemImage: "arrow.clockwise") }
        .help("刷新当前服务数据")
        .disabled(model.isLoading)
    }
}

private struct MacConversation: View {
    @EnvironmentObject private var model: FairyModel
    @EnvironmentObject private var pet: DesktopPetController
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Binding var draft: String
    let openInbox: () -> Void
    @State private var localOnly = false
    @State private var query = ""

    private var matchingTurns: [ChatTurn] {
        let term = query.trimmed
        if term.isEmpty { return model.turns }
        return model.turns.filter {
            $0.text.localizedCaseInsensitiveContains(term) || ($0.reply ?? "").localizedCaseInsensitiveContains(term)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            identity
                .frame(maxWidth: 840)
                .padding(.horizontal, 24)
                .padding(.vertical, 10)
            Divider()
            ScrollViewReader { reader in
                ScrollView {
                    if query.trimmed.isEmpty || !matchingTurns.isEmpty {
                        LazyVStack(alignment: .leading, spacing: 16) {
                            ForEach(matchingTurns) { turn in
                                message(turn).id(turn.id)
                            }
                            Color.clear.frame(height: 1).id("latest")
                        }
                        .padding(.vertical, 12)
                        .frame(maxWidth: 840, alignment: .leading)
                        .padding(.horizontal, 24)
                        .frame(maxWidth: .infinity)
                    } else {
                        ContentUnavailableView.search(text: query)
                    }
                }
                .onAppear {
                    if !model.turns.isEmpty && query.trimmed.isEmpty { reader.scrollTo("latest", anchor: .bottom) }
                }
                .onChange(of: model.turns.last?.id) { _, _ in
                    if query.trimmed.isEmpty { reader.scrollTo("latest", anchor: .bottom) }
                }
                .onChange(of: model.turns.last?.reply) { _, _ in
                    guard query.trimmed.isEmpty else { return }
                    if reduceMotion { reader.scrollTo("latest", anchor: .bottom) }
                    else { withAnimation(.easeOut(duration: 0.18)) { reader.scrollTo("latest", anchor: .bottom) } }
                }
            }
        }
        .background(canvas)
        .safeAreaInset(edge: .bottom) { composer }
        .navigationTitle("对话")
        .searchable(text: $query, placement: .toolbar, prompt: "搜索消息和回复")
        .toolbar {
            if pet.isSpeaking || pet.isPreparingSpeech {
                Button(action: pet.stopSpeech) { Label("停止朗读", systemImage: "stop.circle") }
            }
            RefreshButton()
        }
    }

    private var identity: some View {
        let compact = !model.turns.isEmpty
        return HStack(spacing: compact ? 12 : 22) {
            Group {
                if let data = model.portraitData, let portrait = NSImage(data: data) {
                    Image(nsImage: portrait).resizable().scaledToFit()
                } else {
                    FairyPetFigure()
                }
            }
            .frame(width: compact ? 48 : 88, height: compact ? 52 : 106)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 5) {
                Text("Fairy").font(compact ? .headline : .title2.weight(.semibold))
                if query.trimmed.isEmpty {
                    Text(model.isWorking ? "正在回应" : model.status).font(.callout).foregroundStyle(.secondary)
                } else {
                    Text("匹配 \(matchingTurns.count) 轮对话").font(.callout.monospacedDigit()).foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 0)
            if model.status != "已连接本机 Fairy" {
                Button("连接服务") { model.showConnection = true }.buttonStyle(.borderedProminent)
            } else if model.approvals.contains(where: { $0.canDecide() }) {
                Button("查看待确认请求", action: openInbox).buttonStyle(.bordered)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(LinearGradient(colors: [Color.accentColor.opacity(0.13), surface],
                                   startPoint: .leading, endPoint: .trailing),
                    in: RoundedRectangle(cornerRadius: 10))
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .bottom, spacing: 14) {
                TextField("发消息给 Fairy", text: $draft, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...5)
                    .accessibilityLabel("消息")
                Button {
                    let text = draft
                    Task {
                        if await model.send(text, routing: localOnly ? "local_only" : "auto"), draft == text {
                            draft = ""
                        }
                    }
                } label: { Label("发送", systemImage: "arrow.up") }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(draft.trimmed.isEmpty || model.isWorking || model.status != "已连接本机 Fairy")
            }
            HStack {
                Toggle("仅用本地模型", isOn: $localOnly).toggleStyle(.checkbox)
                Spacer()
                if model.isWorking { ProgressView().controlSize(.small).accessibilityLabel("正在请求") }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
        .padding(14)
        .background(surface, in: RoundedRectangle(cornerRadius: 14))
        .overlay { RoundedRectangle(cornerRadius: 14).strokeBorder(.primary.opacity(0.12)).allowsHitTesting(false) }
        .frame(maxWidth: 840)
        .padding(.horizontal, 32)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity)
        .background(canvas)
    }

    private func message(_ turn: ChatTurn) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(turn.text)
                .textSelection(.enabled)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Color.accentColor.opacity(0.09), in: RoundedRectangle(cornerRadius: 12))
                .frame(maxWidth: .infinity, alignment: .trailing)
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    Label {
                        Text("Fairy")
                    } icon: {
                        Image(nsImage: NSApplication.shared.applicationIconImage)
                            .resizable()
                            .frame(width: 14, height: 14)
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.tint)
                    if let cloud = turn.cloudUsed { WorkspaceBadge(title: cloud ? "云端辅助" : "本机") }
                    Spacer()
                    Text(displayTime(turn.createdAt)).font(.caption).foregroundStyle(.secondary)
                }
                if let reply = turn.reply {
                    Text(reply).textSelection(.enabled)
                    Button {
                        pet.speak(reply, model: model)
                    } label: { Label("朗读", systemImage: "speaker.wave.2") }
                    .buttonStyle(.borderless)
                } else if turn.status == "pending" {
                    Button("中断回合") { Task { await model.cancelTurn(turn) } }.buttonStyle(.bordered)
                } else {
                    Text(turn.status == "interrupted" ? "已中断" : "本轮没有返回回答")
                        .foregroundStyle(.secondary)
                }
                TurnReceiptView(turn: turn)
            }
            .padding(.leading, 12)
            .overlay(alignment: .leading) { Rectangle().fill(Color.accentColor.opacity(0.4)).frame(width: 2) }
        }
    }
}

private struct MacSettings: View {
    @EnvironmentObject private var model: FairyModel
    @EnvironmentObject private var pet: DesktopPetController
    @State private var backup: BackupStatus?

    var body: some View {
        WorkspacePage("本机设置") {
            WorkspacePanel("服务连接", "externaldrive.connected.to.line.below") {
                LabeledContent("当前服务", value: model.savedAddress).textSelection(.enabled)
                HStack {
                    Label(model.status, systemImage: "link")
                        .font(.callout).foregroundStyle(.secondary)
                    Spacer()
                    if let notice = model.credentialNotice { Text(notice).font(.caption).foregroundStyle(.secondary) }
                Button("连接设置") { model.showConnection = true }.buttonStyle(.bordered)
                }
                Divider()
                LabeledContent("数据目录") {
                    Text(model.dataDirectory ?? "服务未报告目录")
                        .foregroundStyle(.secondary).textSelection(.enabled).multilineTextAlignment(.trailing)
                }
                if let path = model.dataDirectory, isLocalService {
                    Button("在访达显示") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
                        .buttonStyle(.borderless)
                }
                LabeledContent("最近健康备份", value: backup?.healthy == true ? displayTime(backup?.completedAt) : "暂无")
            }
            WorkspacePanel("桌面伙伴", "sparkles") {
                Toggle("服务允许显示桌宠", isOn: Binding(
                    get: { model.petEnabled },
                    set: { enabled in Task { await model.setPetEnabled(enabled) } }
                ))
                .disabled(model.status != "已连接本机 Fairy")
                Toggle("在此 Mac 显示", isOn: $model.showPetOnDevice)
                Toggle("鼠标穿透", isOn: Binding(get: { pet.isClickThrough }, set: pet.setClickThrough))
                    .disabled(!pet.isVisible && !pet.isClickThrough)
            }
            .toggleStyle(.switch)
            WorkspacePanel("本地通知", "bell") {
                HStack {
                    Text(model.notificationPermission).foregroundStyle(.secondary)
                    Spacer()
                    Button("请求通知权限") { Task { await model.requestNotificationPermission() } }
                        .disabled(model.notificationPermission == "已授权")
                }
            }
        }
        .toolbar {
            Button { Task { await refresh() } } label: { Label("刷新状态", systemImage: "arrow.clockwise") }
                .disabled(model.isLoading)
        }
        .task(id: model.connectionID) { await refreshBackup() }
    }

    private var isLocalService: Bool {
        guard let host = URL(string: model.savedAddress)?.host?.lowercased() else { return false }
        return ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host)
    }

    private func refreshBackup() async {
        let connection = model.connectionID
        let result = await model.backupStatus()
        if connection == model.connectionID { backup = result }
    }

    private func refresh() async {
        await model.refreshAll()
        await refreshBackup()
    }
}
#endif
