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
            }.task(id: model.hasLoaded) { files = (try? await model.connectedClient().transfers()) ?? [] }.onChange(of: query) { _, _ in webResults = nil; searchError = nil }.searchable(text: $query, prompt: "搜索对话、文件、记忆和课程").navigationTitle("资料库")
            .toolbar { NavigationLink { SettingsView() } label: { Image(systemName: "gearshape") }.accessibilityLabel("设置") }
        }
    }
}

private struct ConversationStart: View {
    @EnvironmentObject private var model: FairyModel
    @ScaledMetric private var figureHeight: CGFloat = 132
    var body: some View {
        HStack(spacing: 18) {
            Group {
                if let data = model.portraitData, let image = UIImage(data: data) {
                    Image(uiImage: image).resizable().scaledToFit()
                } else if let image = UIImage(named: "FairyDesktopCharacter") {
                    Image(uiImage: image).resizable().scaledToFit()
                } else {
                    Image(systemName: "sparkle").font(.largeTitle).foregroundStyle(.tint)
                }
            }
            .frame(width: 88, height: min(figureHeight, 168))
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 8) {
                Text("Fairy").font(.title2.bold())
                Text(model.status).font(.subheadline).foregroundStyle(.secondary)
                if model.status != "已连接本机 Fairy" {
                    Button("连接服务") { model.showConnection = true }.buttonStyle(.borderedProminent)
                }
            }
            Spacer(minLength: 0)
        }
        .padding()
        .background(Color.accentColor.opacity(0.07), in: RoundedRectangle(cornerRadius: 16))
    }
}

struct ConversationView: View {
    @EnvironmentObject private var model: FairyModel
    @State private var draft = ""
    @State private var speechTask: Task<Void, Never>?
    @State private var player: AVAudioPlayer?
    private func stopReading() {
        speechTask?.cancel()
        speechTask = nil
        player?.stop()
        player = nil
    }

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(spacing: 14) {
                        if model.turns.isEmpty {
                            ConversationStart()
                        }
                        ForEach(model.turns) { turn in
                            VStack(alignment: .leading, spacing: 12) {
                                Text(turn.text)
                                    .padding(.horizontal, 12).padding(.vertical, 8)
                                    .background(Color.accentColor.opacity(0.10), in: RoundedRectangle(cornerRadius: 12))
                                    .frame(maxWidth: .infinity, alignment: .trailing)
                                if let reply = turn.reply {
                                    Text(reply).textSelection(.enabled)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                } else if turn.status == "pending" {
                                    HStack { ProgressView(); Text("正在回复").foregroundStyle(.secondary)
                                        Spacer()
                                        Button("中断") { Task { await model.cancelTurn(turn) } }
                                    }
                                } else {
                                    Text(turn.error ?? "回合已中断").foregroundStyle(.secondary)
                                }
                                TurnReceiptView(turn: turn)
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
                        Task {
                            if await model.send(text), draft == text { draft = "" }
                        }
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
                    .disabled(model.isWorking || model.status != "已连接本机 Fairy" || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .keyboardShortcut(.return, modifiers: [.command])
                }
                .padding(.horizontal)
                .padding(.vertical, 8)
                .background(.ultraThinMaterial)
            }
            .navigationTitle("对话")
            .onDisappear { stopReading() }
            .sensoryFeedback(.success, trigger: model.turns.count)
            .toolbar {
                #if os(iOS)
                ToolbarItem(placement: .topBarLeading) {
                    if let data = model.portraitData, let image = UIImage(data: data) {
                        Image(uiImage: image).resizable().scaledToFill().frame(width: 34, height: 34).clipShape(Circle()).accessibilityLabel("Fairy 肖像")
                    }
                }
                #endif
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        guard let reply = model.turns.last(where: { $0.reply != nil })?.reply else {
                            return
                        }
                        if speechTask != nil { stopReading(); return }
                        speechTask = Task {
                            do {
                                let data = try await model.desktopSpeech(String(reply.prefix(8000)))
                                try Task.checkCancellation()
                                let audio = try AVAudioPlayer(data: data)
                                guard audio.play() else { throw URLError(.cannotDecodeContentData) }
                                player = audio
                                while audio.isPlaying { try await Task.sleep(for: .milliseconds(100)) }
                            } catch {
                                if !Task.isCancelled { model.lastError = "无法播放服务语音。" }
                            }
                            if !Task.isCancelled { stopReading() }
                        }
                    } label: {
                        Image(systemName: speechTask == nil ? "speaker.wave.2" : "stop.fill")
                    }
                    .help(speechTask == nil ? "朗读最新回答" : "停止朗读")
                    .accessibilityLabel(speechTask == nil ? "朗读最新回答" : "停止朗读")
                    .disabled(!model.turns.contains(where: { $0.reply != nil }))
                }
                if model.status != "已连接本机 Fairy" && !model.turns.isEmpty {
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
