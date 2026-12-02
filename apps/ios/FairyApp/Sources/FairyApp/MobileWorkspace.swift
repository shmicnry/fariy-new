#if os(iOS)
import SwiftUI
import AVFoundation

struct MobileLibraryView: View {
    @EnvironmentObject private var model: FairyModel
    @State private var query = ""
    @State private var files: [TransferItem] = []
    @State private var webResults: WebResults?
    @State private var searchingWeb = false
    @State private var searchError: String?
    var body: some View {
        NavigationStack {
            List {
                if query.isEmpty {
                    Section {
                        NavigationLink { PhoneMindAtlas() } label: {
                            HStack(spacing: 12) {
                                Image(systemName: "point.3.connected.trianglepath.dotted")
                                    .font(.title2).foregroundStyle(.tint)
                                VStack(alignment: .leading, spacing: 3) {
                                    Text("心智识海").font(.headline)
                                    Text("星图与四层目录").font(.caption).foregroundStyle(.secondary)
                                }
                            }.padding(.vertical, 6)
                        }
                    }
                    Section("传输") {
                        NavigationLink { FileExchangeView() } label: { Label("文件互传", systemImage: "arrow.left.arrow.right") }
                    }
                    Section("个人资料") {
                        NavigationLink { MemoryView() } label: { LabeledContent { if model.hasLoaded { Text(model.memories.count.formatted()).monospacedDigit() } } label: { Label("已确认记忆", systemImage: "bookmark") } }
                        NavigationLink { LearningView() } label: { LabeledContent { if model.hasLoaded { Text(model.courses.count.formatted()).monospacedDigit() } } label: { Label("课程", systemImage: "book.pages") } }
                    }
                }
                if model.webSearchAvailable && !query.isEmpty {
                    Section("联网搜索") {
                        Button(searchingWeb ? "正在搜索…" : "用 SearXNG 搜索公开网页") {
                            let keyword = query
                            searchingWeb = true
                            searchError = nil
                            Task {
                                defer { searchingWeb = false }
                                do {
                                    let result = try await model.connectedClient().webSearch(keyword)
                                    if query == keyword { webResults = result }
                                } catch { if query == keyword { searchError = error.localizedDescription } }
                            }
                        }.disabled(searchingWeb || query.unicodeScalars.count > 500)
                        if let searchError { Text(searchError) }
                        if let result = webResults {
                            if result.partial { Text("部分引擎暂不可用") }
                            if result.results.isEmpty { Text("没有匹配网页") }
                            ForEach(Array(result.results.enumerated()), id: \.offset) { _, hit in
                                Link(hit.title, destination: hit.url)
                            }
                        }
                    }
                }
                if !query.isEmpty {
                    let matchingFiles = files.filter { $0.filename.localizedCaseInsensitiveContains(query) }
                    let matchingTurns = model.turns.filter { ($0.text + ($0.reply ?? "")).localizedCaseInsensitiveContains(query) }
                    let matchingMemories = model.memories.filter { $0.text.localizedCaseInsensitiveContains(query) }
                    let matchingCourses = model.courses.filter { $0.title.localizedCaseInsensitiveContains(query) }
                    if !matchingFiles.isEmpty {
                        Section("文件") {
                            ForEach(matchingFiles) { file in
                                NavigationLink(file.filename) { FileExchangeView(initialFileID: file.id) }
                            }
                        }
                    }
                    if !matchingTurns.isEmpty {
                        Section("对话") {
                            ForEach(matchingTurns) { turn in
                                NavigationLink(turn.text) { ScrollView { Text(turn.reply ?? turn.text).padding() } }
                            }
                        }
                    }
                    if !matchingMemories.isEmpty {
                        Section("记忆") {
                            ForEach(matchingMemories) { memory in
                                NavigationLink(memory.text) { MemoryDetailView(memory: memory) }
                            }
                        }
                    }
                    if !matchingCourses.isEmpty {
                        Section("课程") {
                            ForEach(matchingCourses) { course in
                                NavigationLink(course.title) { CourseDetailView(course: course) }
                            }
                        }
                    }
                    if matchingFiles.isEmpty && matchingTurns.isEmpty && matchingMemories.isEmpty && matchingCourses.isEmpty {
                        ContentUnavailableView.search(text: query)
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color(uiColor: .fairyPhoneCanvas))
            .task(id: model.hasLoaded) { files = (try? await model.connectedClient().transfers()) ?? [] }.onChange(of: query) { _, _ in webResults = nil; searchError = nil }.searchable(text: $query, prompt: "搜索对话、文件、记忆和课程").navigationTitle("资料库")
            .toolbar { NavigationLink { SettingsView() } label: { Image(systemName: "gearshape") }.accessibilityLabel("设置") }
        }
    }
}

private struct PhoneTurn: View {
    @EnvironmentObject private var model: FairyModel
    let turn: ChatTurn

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(turn.text)
                .font(.subheadline)
                .padding(.horizontal, 12).padding(.vertical, 8)
                .background(.tint.opacity(0.10), in: RoundedRectangle(cornerRadius: 13))
                .frame(maxWidth: .infinity, alignment: .trailing)
            if let reply = turn.reply {
                Text(reply)
                    .font(.body).lineSpacing(3)
                    .textSelection(.enabled)
            } else if turn.status == "pending" {
                HStack {
                    ProgressView()
                    Text("正在回复").foregroundStyle(.secondary)
                    Spacer()
                    Button("中断") { Task { await model.cancelTurn(turn) } }

                }
            } else {
                Text(turn.error ?? "回合已中断").foregroundStyle(.secondary)
            }
            TurnReceiptView(turn: turn)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

extension UIColor {
    static let fairyPhoneCanvas = UIColor { traits in
        traits.userInterfaceStyle == .dark ? UIColor(red: 0.038, green: 0.073, blue: 0.14, alpha: 1) : .systemGroupedBackground
    }
}

enum PhoneAppearance {
    static let key = "fairy.phone.night"
    static let night = Color(red: 0.038, green: 0.073, blue: 0.14)
    static let panel = Color(red: 0.072, green: 0.125, blue: 0.216)
    static let action = Color(red: 0.15, green: 0.34, blue: 0.72)
}

struct ConversationView: View {
    @EnvironmentObject private var model: FairyModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    @State private var draft = ""
    @AppStorage(PhoneAppearance.key) private var night = true
    @State private var sending = false
    @State private var reading: Task<Void, Never>?
    @State private var player: AVAudioPlayer?
    @State private var level: Double = 0
    @FocusState private var editing: Bool

    private var connected: Bool { model.status == "已连接本机 Fairy" }
    private var lastReply: String? { model.turns.last(where: { $0.reply != nil })?.reply }
    private var phaseLabel: String {
        if !connected { return model.status }
        if player != nil { return "正在朗读" }
        if reading != nil { return "正在准备语音" }
        if sending || model.turns.last?.status == "pending" { return "正在回复" }
        return "已连接"
    }

    private func stopReading() {
        reading?.cancel()
        reading = nil
        player?.stop()
        player = nil
        level = 0
    }

    private func toggleReading() {
        if reading != nil { stopReading(); return }
        guard let reply = lastReply, connected else { return }
        reading = Task {
            do {
                let data = try await model.desktopSpeech(String(reply.prefix(8000)))
                try Task.checkCancellation()
                let audio = try AVAudioPlayer(data: data)
                audio.isMeteringEnabled = !reduceMotion
                guard audio.play() else { throw URLError(.cannotDecodeContentData) }
                player = audio
                while audio.isPlaying {
                    if !reduceMotion {
                        audio.updateMeters()
                        level = min(1, max(0, (Double(audio.averagePower(forChannel: 0)) + 54) / 48))
                    }
                    try await Task.sleep(for: .milliseconds(100))
                }
            } catch {
                if !Task.isCancelled { model.lastError = "无法播放服务语音。" }
            }
            if !Task.isCancelled { stopReading() }
        }
    }

    private func submit() {
        let text = draft
        guard connected, !model.isWorking, !sending,
              !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        stopReading()
        sending = true
        editing = false
        Task {
            defer { sending = false }
            if await model.send(text), draft == text { draft = "" }
        }
    }

    var body: some View {
        NavigationStack {
            GeometryReader { geometry in
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        stage(height: editing ? 100 : min(348, max(170, geometry.size.height * 0.51)))
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text("最近对话").font(.title3.weight(.semibold))
                                Spacer()
                                if !model.turns.isEmpty {
                                    NavigationLink { transcript } label: {
                                        Label("全部记录", systemImage: "clock.arrow.circlepath").font(.subheadline)
                                    }.frame(minHeight: 44)
                                }
                            }
                            Group {
                                if let turn = model.turns.last {
                                    PhoneTurn(turn: turn)
                                } else {
                                    Text("还没有对话记录").foregroundStyle(.secondary)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                            .padding(16)
                            .background(night ? PhoneAppearance.panel : Color(uiColor: .secondarySystemGroupedBackground),
                                        in: RoundedRectangle(cornerRadius: 16))
                        }
                    }
                    .padding(.horizontal, 16).padding(.bottom, 12)
                }
                .background(night ? PhoneAppearance.night : Color(uiColor: .systemGroupedBackground))
                .scrollDismissesKeyboard(.interactively)
            }
            .safeAreaInset(edge: .bottom, spacing: 0) { composer }
            .navigationTitle("对话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Text("Fairy").font(.system(.title2, design: .serif).weight(.semibold))
                        .accessibilityAddTraits(.isHeader)
                }
                ToolbarItem(placement: .principal) { Color.clear.frame(width: 1, height: 1).accessibilityHidden(true) }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    HStack(spacing: 5) {
                        Circle().fill(connected ? Color.mint : Color.secondary).frame(width: 6, height: 6)
                        Text(connected ? "已连接" : "未连接").font(.caption)
                    }.accessibilityElement(children: .combine)
                    Button { night.toggle() } label: { Image(systemName: night ? "sun.max" : "moon") }
                        .accessibilityLabel(night ? "切换浅色" : "切换深色")
                }
            }
            .toolbarBackground(night ? PhoneAppearance.night : Color(uiColor: .systemGroupedBackground), for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            .onDisappear { stopReading() }
            .onChange(of: scenePhase) { _, phase in if phase != .active { stopReading() } }
        }
    }

    private var transcript: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 18) {
                ForEach(model.turns.reversed()) { turn in
                    PhoneTurn(turn: turn)
                    Divider()
                }
            }.padding()
        }
        .navigationTitle("对话记录")
    }

    private var greeting: String {
        switch Calendar.current.component(.hour, from: Date()) {
        case 5..<11: return "早上好。"
        case 11..<14: return "中午好。"
        case 14..<18: return "下午好。"
        default: return "晚上好。"
        }
    }

    private func stage(height: CGFloat) -> some View {
        ZStack(alignment: .bottomLeading) {
            GeometryReader { frame in
                ZStack {
                    LinearGradient(colors: [PhoneAppearance.panel, Color(red: 0.12, green: 0.27, blue: 0.36)],
                                   startPoint: .bottomLeading, endPoint: .topTrailing)
                    if let portrait = model.portraitData.flatMap({ UIImage(data: $0) }) ?? UIImage(named: "FairyDesktopPhonePortrait") {
                        Image(uiImage: portrait).resizable().scaledToFill()
                            .frame(width: frame.size.width, height: frame.size.height, alignment: .center)
                            .clipped()
                    } else if let figure = UIImage(named: "FairyDesktopCharacter") {
                        Image(uiImage: figure).resizable().scaledToFit()
                            .frame(maxWidth: .infinity, alignment: .trailing).padding(.trailing, 24)
                    } else {
                        Image(systemName: "sparkle").font(.system(size: min(96, height * 0.46), weight: .light))
                            .foregroundStyle(.white.opacity(0.76)).frame(maxWidth: .infinity, alignment: .trailing)
                            .padding(.trailing, 30)
                    }
                }.accessibilityHidden(true)
            }
            LinearGradient(stops: [.init(color: .clear, location: 0.15),
                                   .init(color: PhoneAppearance.night.opacity(0.55), location: 0.66),
                                   .init(color: PhoneAppearance.night.opacity(0.94), location: 1)],
                           startPoint: .top, endPoint: .bottom)
            VStack(alignment: .leading, spacing: 6) {
                if !editing { Text(greeting).font(.system(.largeTitle, design: .serif).weight(.medium)) }
                HStack(spacing: 7) {
                    if player != nil && !reduceMotion {
                        HStack(spacing: 2) {
                            ForEach([0.5, 0.8, 1.0, 0.65], id: \.self) { factor in
                                Capsule().frame(width: 3, height: 3 + 13 * level * factor)
                            }
                        }.frame(height: 16).accessibilityHidden(true)
                    }
                    if !connected { Button("连接服务") { model.showConnection = true }.buttonStyle(.bordered) }
                    else { Text(phaseLabel == "已连接" ? "可以开始对话" : phaseLabel).font(.subheadline) }
                }
            }.foregroundStyle(.white).tint(.white).padding(18)
        }
        .frame(height: height).clipShape(RoundedRectangle(cornerRadius: 19, style: .continuous))
    }

    private var composer: some View {
        HStack(alignment: .bottom, spacing: 8) {
            Button(action: toggleReading) {
                Image(systemName: reading == nil ? "speaker.wave.2" : "stop.fill")
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel(reading == nil ? "朗读最新回答" : "停止朗读")
            .disabled((lastReply == nil || !connected) && reading == nil)
            TextField("发消息…", text: $draft, axis: .vertical)
                .focused($editing).lineLimit(1...5)
                .padding(.vertical, 11).padding(.horizontal, 12)
                .background(Color(uiColor: .secondarySystemBackground), in: RoundedRectangle(cornerRadius: 16))
            Button(action: submit) {
                Image(systemName: "arrow.up").font(.headline)
                    .frame(width: 44, height: 44)
                    .background(PhoneAppearance.action, in: Circle())
                    .foregroundStyle(.white)
            }
            .accessibilityLabel("发送")
            .disabled(!connected || sending || model.isWorking || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            .keyboardShortcut(.return, modifiers: .command)
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(night ? PhoneAppearance.night : Color(uiColor: .systemBackground))
    }
}

struct MemoryView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        List(model.memories) { memory in
            NavigationLink {
                MemoryDetailView(memory: memory)
            } label: {
                VStack(alignment: .leading, spacing: 7) {
                    Text(memory.text).font(.body)
                    Text("版本 \(memory.revision) · \(["owner":"关于你", "assistant":"关于 Fairy", "other":"其他人物"][memory.subject ?? ""] ?? "主体待明确")")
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
        .scrollContentBackground(.hidden).background(Color(uiColor: .fairyPhoneCanvas))
        .navigationTitle("记忆")
        .refreshable { await model.refreshAll() }
    }
}

struct MemoryDetailView: View {
    @EnvironmentObject private var model: FairyModel
    @Environment(\.dismiss) private var dismiss
    let memory: MemoryItem
    @State private var text: String
    @State private var reason = ""
    @State private var confirmingForget = false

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
                if memory.sourceIds.isEmpty { Text("暂无关联来源").foregroundStyle(.secondary) }
                ForEach(Array(memory.sourceIds.enumerated()), id: \.element) { index, id in
                    MemoryEvidence(id: id, index: index)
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
                    confirmingForget = true
                }
            }
        }
        .confirmationDialog("遗忘这条记忆？", isPresented: $confirmingForget, titleVisibility: .visible) {
            Button("遗忘记忆", role: .destructive) { Task { if await model.forgetMemory(memory) { dismiss() } } }
            Button("取消", role: .cancel) {}
        }
        .scrollContentBackground(.hidden).background(Color(uiColor: .fairyPhoneCanvas))
        .navigationTitle("审阅记忆")
    }
}

private struct MemoryEvidence: View {
    @EnvironmentObject private var model: FairyModel
    let id: String
    let index: Int
    @State private var source: MemorySource?
    @State private var error: String?
    @State private var retry = 0
    @State private var expanded: Bool

    init(id: String, index: Int) {
        self.id = id
        self.index = index
        _expanded = State(initialValue: index == 0)
    }

    var body: some View {
        DisclosureGroup("原文 \(index + 1)", isExpanded: $expanded) {
            if let source { Text(source.text).textSelection(.enabled) }
            else if let error {
                Text(error).foregroundStyle(.secondary)
                Button("重新读取") { self.error = nil; retry += 1 }
            } else { ProgressView().accessibilityLabel("读取原文") }
        }
        .task(id: expanded ? retry : -1) {
            guard expanded, source == nil, error == nil else { return }
            do {
                let result = try await model.memorySource(id)
                if !Task.isCancelled { source = result }
            } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
        }
    }
}

private extension CourseItem {
    var stageTitle: String {
        if mastered { return "已掌握" }
        switch stage {
        case "queued": return "待学习"
        case "awaiting_assessment": return "待评阅"
        case "needs_practice": return "待练习"
        default: return "学习中"
        }
    }
}

struct LearningView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        List(model.courses) { course in
            NavigationLink {
                CourseDetailView(course: course)
            } label: {
                VStack(alignment: .leading, spacing: 7) {
                    Text(course.title).font(.headline)
                    Text(course.stageTitle).font(.caption).foregroundStyle(.secondary)
                    if let n = course.stepsVerified, let total = course.stepsTotal, total > 0 {
                        ProgressView(value: Double(n), total: Double(total))
                            .accessibilityValue("已验收 \(n) / \(total) 步")
                    }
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
        .scrollContentBackground(.hidden).background(Color(uiColor: .fairyPhoneCanvas))
        .navigationTitle("学习")
        .refreshable { await model.refreshAll() }
    }
}

struct CourseDetailView: View {
    @EnvironmentObject private var model: FairyModel
    let course: CourseItem
    @State private var evidence = ""

    var body: some View {
        Form {
            Section("课程") {
                LabeledContent("阶段", value: course.stageTitle)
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
                .disabled(model.isWorking || course.sourceEligible == false || !["awaiting_assessment", "needs_practice"].contains(course.stage) || evidence.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .navigationTitle(course.title)
    }
}

struct SettingsView: View {
    @EnvironmentObject private var model: FairyModel

    var body: some View {
        Form {
            Section("服务") {
                LabeledContent("当前连接", value: model.status)
                if let notice = model.credentialNotice { Text(notice).font(.caption).foregroundStyle(.secondary) }
                Button("连接设置") { model.showConnection = true }
                ServiceManagementMenu()
            }
            Section("通知") {
                LabeledContent("本地通知", value: model.notificationPermission)
                Button("请求通知权限") {
                    Task { await model.requestNotificationPermission() }
                }

            }
        }
        .navigationTitle("设置")
        .refreshable { await model.refreshAll() }
    }
}

#endif
