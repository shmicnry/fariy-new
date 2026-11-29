#if os(macOS)
import AppKit
import SwiftUI

struct MacWorkspace: View {
    let section: MacSection
    @State private var message = ""

    var body: some View {
        NavigationStack {
            switch section {
            case .conversation: MacConversation(draft: $message)
            case .memory: MacMemories()
            case .learning: MacLearning()
            case .tasks: MacApprovals()
            case .autonomy: MacAutonomy()
            case .skills: MacSkills()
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
            VStack(alignment: .leading, spacing: 22) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(title).font(.system(size: 32, weight: .semibold))
                        .accessibilityAddTraits(.isHeader)
                    if let subtitle {
                        Text(subtitle).font(.callout).foregroundStyle(.secondary)
                    }
                }
                content
            }
            .frame(maxWidth: 840, alignment: .leading)
            .padding(.horizontal, 32)
            .padding(.top, 32)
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

private struct WorkspaceRow: View {
    let title: String
    var subtitle: String?
    var badge: String?

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.callout.weight(.semibold)).lineLimit(2)
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                }
            }
            Spacer(minLength: 8)
            if let badge { WorkspaceBadge(title: badge) }
            Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
                .accessibilityHidden(true)
        }
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }
}

private struct WorkspaceEditor: View {
    let title: String
    @Binding var text: String
    var height: CGFloat = 100

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title).font(.callout.weight(.semibold))
            TextEditor(text: $text)
                .font(.body)
                .scrollContentBackground(.hidden)
                .frame(minHeight: height)
                .padding(8)
                .background(canvas, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).strokeBorder(.primary.opacity(0.14)).allowsHitTesting(false) }
                .accessibilityLabel(title)
        }
    }
}

private extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

private func displayTime(_ value: String?) -> String {
    guard let value else { return "—" }
    let parser = ISO8601DateFormatter()
    parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = parser.date(from: value) {
        return date.formatted(date: .abbreviated, time: .shortened)
    }
    parser.formatOptions = [.withInternetDateTime]
    return parser.date(from: value)?.formatted(date: .abbreviated, time: .shortened) ?? "—"
}

private func subjectName(_ subject: String?) -> String {
    switch subject {
    case "owner": "关于你"
    case "assistant": "关于 Fairy"
    case "other": "关于他人"
    default: "主体待确认"
    }
}

private func courseStage(_ stage: String) -> String {
    switch stage {
    case "queued": "排队中"
    case "reading": "阅读中"
    case "awaiting_assessment": "待验证"
    case "needs_practice": "需练习"
    case "completed": "已完成"
    case "blocked", "invalidated": "来源不可用"
    default: "等待更新"
    }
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
    @State private var localOnly = false

    var body: some View {
        ScrollViewReader { reader in
            WorkspacePage("对话") {
                if model.turns.isEmpty {
                    ContentUnavailableView("开始对话", systemImage: "bubble.left.and.bubble.right")
                        .frame(minHeight: 210)
                }
                LazyVStack(alignment: .leading, spacing: 20) {
                    ForEach(model.turns) { turn in
                        message(turn).id(turn.id)
                    }
                }
                Color.clear.frame(height: 1).id("latest")
            }
            .onAppear { reader.scrollTo("latest", anchor: .bottom) }
            .onChange(of: model.turns.last?.reply) { _, _ in
                if reduceMotion { reader.scrollTo("latest", anchor: .bottom) }
                else { withAnimation(.easeOut(duration: 0.18)) { reader.scrollTo("latest", anchor: .bottom) } }
            }
        }
        .safeAreaInset(edge: .bottom) { composer }
        .toolbar { RefreshButton() }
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
                .padding(12)
                .background(Color.accentColor.opacity(0.09), in: RoundedRectangle(cornerRadius: 12))
                .frame(maxWidth: .infinity, alignment: .trailing)
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    Label("Fairy", systemImage: "sparkle").font(.caption.weight(.semibold)).foregroundStyle(.tint)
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
            }
            .padding(14)
            .background(surface, in: RoundedRectangle(cornerRadius: 12))
        }
    }
}

private struct MacMemories: View {
    @EnvironmentObject private var model: FairyModel
    @State private var query = ""
    @State private var subject = ""

    private var filtered: [MemoryItem] {
        model.memories.reversed().filter {
            (subject.isEmpty || $0.subject == subject)
                && (query.trimmed.isEmpty || $0.text.localizedCaseInsensitiveContains(query.trimmed))
        }
    }

    var body: some View {
        WorkspacePage("记忆", subtitle: "\(model.memories.count) 条已确认记忆") {
            WorkspacePanel("记忆记录", "bookmark") {
                TextField("搜索记忆", text: $query).textFieldStyle(.roundedBorder)
                Picker("主体", selection: $subject) {
                    Text("全部").tag("")
                    Text("关于你").tag("owner")
                    Text("关于 Fairy").tag("assistant")
                    Text("关于他人").tag("other")
                }
                .pickerStyle(.segmented)
                if filtered.isEmpty { Text("没有符合条件的记忆。").foregroundStyle(.secondary) }
                ForEach(filtered) { memory in
                    Divider()
                    NavigationLink(value: memory) {
                        WorkspaceRow(title: memory.text, subtitle: "\(memory.sourceIds.count) 条来源 · 第 \(memory.revision) 版",
                                     badge: subjectName(memory.subject))
                    }.buttonStyle(.plain)
                }
            }
        }
        .navigationDestination(for: MemoryItem.self) { MacMemoryDetail(memory: $0) }
        .toolbar { RefreshButton() }
    }
}

private struct MacMemoryDetail: View {
    @EnvironmentObject private var model: FairyModel
    @Environment(\.dismiss) private var dismiss
    let memory: MemoryItem
    @State private var text: String
    @State private var reason = ""
    @State private var history: [MemoryRevision] = []
    @State private var sources: [MemorySource] = []
    @State private var loadMessage: String?
    @State private var confirm = false

    init(memory: MemoryItem) {
        self.memory = memory
        _text = State(initialValue: memory.text)
    }

    var body: some View {
        WorkspacePage("审阅记忆", subtitle: "\(subjectName(memory.subject)) · 第 \(memory.revision) 版") {
            WorkspacePanel("纠正内容", "square.and.pencil") {
                WorkspaceEditor(title: "记忆正文", text: $text)
                TextField("纠正原因", text: $reason).textFieldStyle(.roundedBorder)
                HStack {
                    Button("保存纠正") {
                        Task { if await model.correctMemory(memory, text: text, reason: reason.trimmed) { dismiss() } }
                    }.buttonStyle(.borderedProminent)
                        .disabled(model.isWorking || text.trimmed.isEmpty || reason.trimmed.isEmpty || text == memory.text)
                    Spacer()
                    Button("遗忘这条记忆", role: .destructive) { confirm = true }.buttonStyle(.bordered)
                }
            }
            WorkspacePanel("原文与版本", "quote.bubble") {
                if let loadMessage { Text(loadMessage).foregroundStyle(.secondary) }
                ForEach(sources) { source in
                    DisclosureGroup(source.title ?? "原始来源") {
                        Text(source.text).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.top, 8)
                    }
                }
                ForEach(history.reversed()) { revision in
                    DisclosureGroup("第 \(revision.memoryRevision) 版" + (revision.validTo == nil ? " · 当前" : "")) {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(revision.text).textSelection(.enabled)
                            if let reason = revision.changeReason { Text(reason).foregroundStyle(.secondary) }
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(.top, 8)
                    }
                }
            }
        }
        .navigationTitle("审阅记忆")
        .task {
            loadMessage = "正在读取历史记录…"
            do {
                history = try await model.memoryHistory(memory.id)
                for id in memory.sourceIds {
                    if let source = try? await model.memorySource(id), !sources.contains(where: { $0.id == id }) {
                        sources.append(source)
                    }
                }
                loadMessage = sources.count < memory.sourceIds.count ? "部分原文已不可用。" : nil
            } catch { loadMessage = "载入历史失败，请重新打开这条记忆。" }
        }
        .alert("遗忘这条记忆？", isPresented: $confirm) {
            Button("遗忘", role: .destructive) { Task { if await model.forgetMemory(memory) { dismiss() } } }
            Button("保留", role: .cancel) {}
        } message: { Text("这条记忆及其版本将不再用于召回。") }
    }
}

private struct MacLearning: View {
    @EnvironmentObject private var model: FairyModel
    @State private var query = ""
    @State private var selection = 0
    @State private var adding = false
    @State private var title = ""
    @State private var material = ""

    private var courses: [CourseItem] {
        model.courses.reversed().filter {
            (selection == 0 || (selection == 2 ? $0.mastered : !$0.mastered))
                && (query.trimmed.isEmpty || $0.title.localizedCaseInsensitiveContains(query.trimmed))
        }
    }

    var body: some View {
        WorkspacePage("学习", subtitle: "\(model.courses.filter(\.mastered).count) 已完成 · \(model.courses.count) 门课程") {
            WorkspacePanel("课程", "book.pages") {
                TextField("搜索课程标题", text: $query).textFieldStyle(.roundedBorder)
                Picker("状态", selection: $selection) {
                    Text("全部").tag(0)
                    Text("进行中").tag(1)
                    Text("已完成").tag(2)
                }.pickerStyle(.segmented)
                if courses.isEmpty { Text("没有符合条件的课程。").foregroundStyle(.secondary) }
                ForEach(courses) { course in
                    Divider()
                    NavigationLink(value: course) {
                        WorkspaceRow(title: course.title,
                            subtitle: "\(course.stepsVerified ?? 0) / \(course.stepsTotal ?? 3) 步已验证",
                            badge: course.sourceEligible == false ? "来源不可用" : courseStage(course.stage))
                    }.buttonStyle(.plain)
                }
            }
        }
        .navigationDestination(for: CourseItem.self) { MacCourseDetail(course: $0) }
        .toolbar {
            RefreshButton()
            Button { adding = true } label: { Label("添加材料", systemImage: "plus") }
                .disabled(model.status != "已连接本机 Fairy")
        }
        .sheet(isPresented: $adding) {
            VStack(alignment: .leading, spacing: 16) {
                Text("添加学习材料").font(.title2.weight(.semibold))
                TextField("课程标题", text: $title).textFieldStyle(.roundedBorder)
                WorkspaceEditor(title: "材料正文", text: $material, height: 160)
                HStack {
                    Button("取消") { adding = false }
                    Spacer()
                    Button("登记并排队") {
                        Task {
                            if await model.addMaterial(title: title.trimmed, text: material.trimmed) {
                                title = ""
                                material = ""
                                adding = false
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(title.trimmed.isEmpty || material.trimmed.isEmpty || model.isWorking)
                }
            }
            .padding(24)
            .frame(minWidth: 460, idealWidth: 560)
            .interactiveDismissDisabled(!material.isEmpty || !title.isEmpty)
        }
    }
}

private struct MacCourseDetail: View {
    @EnvironmentObject private var model: FairyModel
    let course: CourseItem
    @State private var chunks: [CourseChunk] = []
    @State private var practices: [CoursePractice] = []
    @State private var evidence = ""
    @State private var answer = ""
    @State private var error: String?
    @State private var isLoading = false

    private var current: CourseItem { model.courses.first(where: { $0.id == course.id }) ?? course }
    private var ready: Bool { ["awaiting_assessment", "needs_practice"].contains(current.stage) && current.sourceEligible != false }
    private var canPass: Bool {
        current.practiceRequired != true || practices.last(where: { $0.evaluation != "ungraded" })?.evaluation == "passed"
    }

    var body: some View {
        WorkspacePage(current.title, subtitle: "学习详情") {
            WorkspacePanel("学习进展", "chart.bar.xaxis") {
                HStack {
                    WorkspaceBadge(title: current.sourceEligible == false ? "来源不可用" : courseStage(current.stage))
                    Spacer()
                    Text("第 \(current.revision) 版").font(.caption).foregroundStyle(.secondary)
                }
                ProgressView(value: Double(current.stepsVerified ?? 0), total: Double(max(1, current.stepsTotal ?? 3))) {
                    Text("步骤验证")
                } currentValueLabel: {
                    Text("\(current.stepsVerified ?? 0) / \(current.stepsTotal ?? 3)").monospacedDigit()
                }
                if let total = current.totalChunks, total > 0 {
                    Text("已阅读 \(current.readChunks ?? 0) / \(total) 段").foregroundStyle(.secondary)
                }
            }
            if let error { Text(error).foregroundStyle(.orange) }
            if ready { assessment }
            sourcePanel
            if ready || !practices.isEmpty { practicePanel }
        }
        .navigationTitle("课程")
        .toolbar {
            Button { Task { await reload() } } label: { Label("刷新课程", systemImage: "arrow.clockwise") }
                .disabled(isLoading)
        }
        .task(id: current.revision) { await loadDetails() }
    }

    private var assessment: some View {
        WorkspacePanel("人工验证", "checkmark.seal") {
            WorkspaceEditor(title: "逐字原文依据", text: $evidence)
            if !canPass { Text("先在练习记录中通过一条练习，再确认掌握。").foregroundStyle(.secondary) }
            HStack(spacing: 10) {
                Button("记录为通过") {
                    Task { _ = await model.assess(current, passed: true, evidence: evidence.trimmed) }
                }.buttonStyle(.borderedProminent).disabled(!canPass)
                Button("仍需练习") {
                    Task { _ = await model.assess(current, passed: false, evidence: evidence.trimmed) }
                }.buttonStyle(.bordered)
            }
            .disabled(evidence.trimmed.isEmpty || evidence.count > 4000 || model.isWorking)
        }
    }

    private var sourcePanel: some View {
        WorkspacePanel("原文分段", "text.quote") {
            if isLoading && chunks.isEmpty { ProgressView("正在读取原文…").controlSize(.small) }
            else if chunks.isEmpty {
                Text("后台完成阅读后，原文分段会显示在这里。").foregroundStyle(.secondary)
            }
            ForEach(chunks) { chunk in
                DisclosureGroup("第 \(chunk.index + 1) 段") {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(chunk.text).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        if ready {
                            Button("将本段填入依据") { evidence = chunk.text }
                                .buttonStyle(.bordered)
                        }
                    }.padding(.vertical, 8)
                }
            }
        }
    }

    private var practicePanel: some View {
        WorkspacePanel("练习记录", "list.bullet.clipboard") {
            if ready {
                WorkspaceEditor(title: "练习回答", text: $answer, height: 72)
                Button("登记练习") {
                    Task {
                        if await model.submitPractice(current, answer: answer.trimmed, evidence: evidence.trimmed) {
                            answer = ""
                            await loadDetails()
                        }
                    }
                }
                .buttonStyle(.bordered)
                .disabled(answer.trimmed.isEmpty || answer.count > 8000 || evidence.trimmed.isEmpty
                    || evidence.count > 4000 || model.isWorking)
            }
            ForEach(practices.reversed()) { item in
                Divider()
                PracticeEntry(item: item, reload: loadDetails)
            }
        }
    }

    private func reload() async {
        await model.refreshAll()
        await loadDetails()
    }

    private func loadDetails() async {
        isLoading = true
        defer { isLoading = false }
        do {
            async let parts = model.courseChunks(course.id)
            async let entries = model.practices(course.id)
            (chunks, practices) = try await (parts, entries)
            error = nil
        } catch is CancellationError {
        } catch {
            self.error = "原文或练习暂不可用，请刷新课程。"
        }
    }
}

private struct PracticeEntry: View {
    @EnvironmentObject private var model: FairyModel
    let item: CoursePractice
    let reload: () async -> Void
    @State private var score = 4
    @State private var feedback = ""

    var body: some View {
        DisclosureGroup(item.score.map { "练习 · \($0) / 5 分" } ?? "练习 · 待评阅") {
            VStack(alignment: .leading, spacing: 8) {
                Text(item.answer).textSelection(.enabled)
                Text(item.evidenceQuote).foregroundStyle(.secondary).textSelection(.enabled)
                if let feedback = item.feedback { Text(feedback).font(.callout) }
                if item.evaluation == "ungraded" {
                    Stepper("评分 \(score) / 5", value: $score, in: 0...5)
                    TextField("评语", text: $feedback).textFieldStyle(.roundedBorder)
                    Button("提交评阅") {
                        Task {
                            if await model.gradePractice(item, score: score, feedback: feedback.trimmed) { await reload() }
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(feedback.trimmed.isEmpty || feedback.count > 2000 || model.isWorking)
                }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 8)
        }
    }
}

private struct MacApprovals: View {
    @EnvironmentObject private var model: FairyModel
    @State private var history = false
    @State private var query = ""

    private var pending: [ApprovalItem] { model.approvals.filter { $0.decision == nil } }
    private var visible: [ApprovalItem] {
        (history ? model.approvals.filter { $0.decision != nil } : pending).reversed().filter {
            query.trimmed.isEmpty || $0.title.localizedCaseInsensitiveContains(query.trimmed)
                || $0.text.localizedCaseInsensitiveContains(query.trimmed)
        }
    }

    var body: some View {
        WorkspacePage("待确认", subtitle: "\(pending.count) 项等待处理") {
            WorkspacePanel("审批记录", "checklist") {
                Picker("范围", selection: $history) {
                    Text("待处理").tag(false)
                    Text("处理历史").tag(true)
                }.pickerStyle(.segmented)
                TextField("搜索审批", text: $query).textFieldStyle(.roundedBorder)
                if visible.isEmpty { Text("没有符合条件的审批。").foregroundStyle(.secondary) }
                ForEach(visible) { item in
                    Divider()
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text(item.title).font(.headline)
                            Spacer()
                            WorkspaceBadge(title: item.decision == "allow_once" ? "已批准"
                                           : item.decision == "reject" ? "已拒绝" : item.decision == nil ? "待确认" : "已处理")
                        }
                        Text(item.text).textSelection(.enabled)
                        Text("有效至 \(displayTime(item.expiresAt))").font(.caption).foregroundStyle(.secondary)
                        if item.decision == nil {
                            HStack {
                                Button("批准一次") { Task { await model.chooseApproval(item, choice: "allow_once") } }
                                    .buttonStyle(.borderedProminent)
                                Button("拒绝", role: .destructive) { Task { await model.chooseApproval(item, choice: "reject") } }
                                    .buttonStyle(.bordered)
                            }.disabled(model.isWorking)
                        }
                    }
                }
            }
            if !model.cards.filter({ $0.remindAt != nil }).isEmpty {
                WorkspacePanel("提醒", "bell") {
                    ForEach(model.cards.filter { $0.remindAt != nil }) { card in
                        LabeledContent(card.title, value: displayTime(card.remindAt))
                    }
                }
            }
        }
        .toolbar { RefreshButton() }
    }
}

private struct MacAutonomy: View {
    @EnvironmentObject private var model: FairyModel
    @State private var showFinished = false

    private var goals: [AutonomyGoal] {
        model.autonomyGoals.reversed().filter {
            let open = ["planned", "active", "paused"].contains($0.status)
            return open != showFinished
        }
    }

    var body: some View {
        WorkspacePage("自主") {
            if let budget = model.autonomyBudget {
                WorkspacePanel("今日预算", "gauge.with.dots.needle.50percent") {
                    WorkspaceBadge(title: budget.enabled ? "已启用" : "已暂停")
                    ProgressView(value: Double(budget.usedMinutes), total: Double(max(1, budget.dailyMinutes))) {
                        Text("执行时间")
                    } currentValueLabel: { Text("\(budget.usedMinutes) / \(budget.dailyMinutes) 分钟").monospacedDigit() }
                    ProgressView(value: Double(budget.usedItems), total: Double(max(1, budget.dailyItems))) {
                        Text("候选数量")
                    } currentValueLabel: { Text("\(budget.usedItems) / \(budget.dailyItems) 项").monospacedDigit() }
                }
            }
            WorkspacePanel("执行账本", "list.bullet.rectangle") {
                Picker("目标", selection: $showFinished) {
                    Text("进行中").tag(false)
                    Text("已结束").tag(true)
                }.pickerStyle(.segmented)
                if goals.isEmpty { Text("这个范围内暂无目标。").foregroundStyle(.secondary) }
                ForEach(goals) { goal in
                    Divider()
                    AutonomyGoalRow(goal: goal)
                }
            }
            WorkspacePanel("自主候选", "arrow.triangle.branch") {
                if model.autonomyCandidates.isEmpty { Text("暂无候选。").foregroundStyle(.secondary) }
                ForEach(model.autonomyCandidates) { candidate in
                    Divider()
                    VStack(alignment: .leading, spacing: 8) {
                        Text(candidate.title).font(.headline)
                        Text(candidate.question).textSelection(.enabled)
                        Text(candidate.reason).font(.callout).foregroundStyle(.secondary)
                        HStack {
                            WorkspaceBadge(title: "预计 \(candidate.estimatedMinutes) 分钟")
                            Spacer()
                            Button("暂不处理") { Task { await model.dismissCandidate(candidate) } }
                            Button("接受并创建目标") { Task { await model.acceptCandidate(candidate) } }
                                .buttonStyle(.borderedProminent)
                        }.disabled(model.isWorking)
                    }
                }
            }
        }
        .toolbar {
            RefreshButton()
            Button { Task { await model.refreshAutonomy() } } label: {
                Label("生成候选", systemImage: "sparkle.magnifyingglass")
            }.disabled(model.isWorking || model.status != "已连接本机 Fairy")
        }
    }
}

private struct MacSkills: View {
    @EnvironmentObject private var model: FairyModel
    @State private var query = ""
    @State private var filter = 0

    private var skills: [SkillItem] {
        model.skills.filter {
            (filter == 0 || (filter == 1 ? $0.installed : $0.enabled))
                && (query.trimmed.isEmpty || $0.name.localizedCaseInsensitiveContains(query.trimmed)
                    || $0.purpose.localizedCaseInsensitiveContains(query.trimmed))
        }
    }

    var body: some View {
        WorkspacePage("技能", subtitle: "\(model.skills.filter(\.installed).count) 已安装 · \(model.skills.count) 项技能") {
            WorkspacePanel("技能目录", "puzzlepiece.extension") {
                TextField("搜索技能名称或用途", text: $query).textFieldStyle(.roundedBorder)
                Picker("范围", selection: $filter) {
                    Text("全部").tag(0)
                    Text("已安装").tag(1)
                    Text("已启用").tag(2)
                }.pickerStyle(.segmented)
                if skills.isEmpty { Text("这个范围内暂无技能。").foregroundStyle(.secondary) }
                ForEach(skills) { skill in
                    Divider()
                    NavigationLink(value: skill) {
                        WorkspaceRow(title: skill.name, subtitle: skill.purpose,
                                     badge: skill.enabled ? "已启用" : skill.installed ? "待授权" : "未安装")
                    }.buttonStyle(.plain)
                }
            }
        }
        .navigationDestination(for: SkillItem.self) { MacSkillDetail(skill: $0) }
        .toolbar { RefreshButton() }
    }
}

private struct MacSkillDetail: View {
    @EnvironmentObject private var model: FairyModel
    let skill: SkillItem
    @State private var duration = 60
    @State private var query = ""
    @State private var filePath = ""
    @State private var fileContent = ""
    @State private var confirmWrite = false

    private var current: SkillItem { model.skills.first(where: { $0.id == skill.id }) ?? skill }
    private var createsFile: Bool { current.implementation == "mac_create_file" }

    private var queryLabel: String? {
        switch current.implementation {
        case "mac_ax_tree", "mac_open_app": "应用名称或 Bundle ID"
        case "learning_search", "world_search", "world_query": "检索词"
        default: nil
        }
    }

    var body: some View {
        WorkspacePage(current.name, subtitle: "版本 \(current.version)") {
            WorkspacePanel("说明与权限", "lock.shield") {
                Text(current.purpose)
                if current.permissions.isEmpty { Text("此技能没有执行权限。").foregroundStyle(.secondary) }
                ForEach(current.permissions, id: \.self) { permission in
                    Label(permission, systemImage: "checkmark.circle").font(.callout.monospaced())
                }
            }
            WorkspacePanel("授权与启用", "clock.badge.checkmark") {
                WorkspaceBadge(title: current.enabled ? "已启用" : current.installed ? "待授权" : "未安装")
                if current.installed {
                    Picker("授权时长", selection: $duration) {
                        Text("15 分钟").tag(15)
                        Text("1 小时").tag(60)
                        Text("4 小时").tag(240)
                    }.pickerStyle(.segmented)
                    HStack {
                        Button(current.enabled ? "续授权限" : "授权并启用") {
                            Task { await model.enableSkill(current, minutes: duration) }
                        }.buttonStyle(.borderedProminent)
                        if current.enabled {
                            Button("停用并撤销授权", role: .destructive) {
                                Task { await model.disableSkill(current) }
                            }.buttonStyle(.bordered)
                        }
                    }.disabled(model.isWorking)
                } else {
                    Button("安装技能") { Task { await model.installSkill(current) } }
                        .buttonStyle(.borderedProminent).disabled(model.isWorking)
                }
            }
            if current.enabled {
                WorkspacePanel("执行一次", "play.circle") {
                    if createsFile {
                        TextField("允许目录内的新文件绝对路径", text: $filePath).textFieldStyle(.roundedBorder)
                        WorkspaceEditor(title: "文件内容", text: $fileContent)
                        Button("创建受控文件") { confirmWrite = true }
                            .buttonStyle(.borderedProminent)
                            .disabled(filePath.trimmed.isEmpty || fileContent.isEmpty || model.isWorking)
                    } else {
                        if let label = queryLabel {
                            TextField(label, text: $query).textFieldStyle(.roundedBorder)
                        }
                        Button("执行技能") { Task { await model.invokeSkill(current, query: query.trimmed) } }
                            .buttonStyle(.borderedProminent).disabled(model.isWorking)
                    }
                    if let output = model.skillOutputs[current.id] {
                        DisclosureGroup("最近一次执行结果") {
                            Text(output).font(.caption.monospaced()).textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 8)
                        }
                    }
                }
            }
        }
        .navigationTitle("技能详情")
        .alert("创建允许文件？", isPresented: $confirmWrite) {
            Button("创建并校验") {
                Task { await model.invokeSkill(current, path: filePath.trimmed, content: fileContent) }
            }
            Button("取消", role: .cancel) {}
        } message: { Text("只创建新文件。Fairy 会校验写入后的字节与 SHA-256。") }
    }
}

private struct MacSettings: View {
    @EnvironmentObject private var model: FairyModel
    @EnvironmentObject private var pet: DesktopPetController
    @State private var backup: BackupStatus?
    @State private var showingExchange = false

    var body: some View {
        WorkspacePage("设置") {
            WorkspacePanel("连接与存储", "externaldrive") {
                LabeledContent("连接状态", value: model.status)
                LabeledContent("服务地址", value: model.savedAddress).textSelection(.enabled)
                LabeledContent("数据目录") {
                    Text(model.dataDirectory ?? "服务未报告目录")
                        .foregroundStyle(.secondary).textSelection(.enabled).multilineTextAlignment(.trailing)
                }
                LabeledContent("最近健康备份", value: backup?.healthy == true ? displayTime(backup?.completedAt) : "暂无")
                HStack {
                    Button("文件互传") { showingExchange = true }
                        .sheet(isPresented: $showingExchange) { FileExchangeView().environmentObject(model).frame(minWidth: 460, minHeight: 400) }
                    Button("连接设置") { model.showConnection = true }.buttonStyle(.borderedProminent)
                    if let path = model.dataDirectory {
                        Button("在访达显示") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
                            .buttonStyle(.bordered)
                    }
                    if let url = URL(string: model.savedAddress) { Link("打开网页工作台", destination: url) }
                }
            }
            WorkspacePanel("模型与后台", "cpu") {
                LabeledContent("本地主模型", value: model.modelSummary?.ollamaModel ?? "未配置")
                LabeledContent("云副模型", value: model.modelSummary?.cloudReady == true ? "已就绪" : "未启用")
                LabeledContent("语义嵌入", value: model.semanticSummary?.enabled == true ? model.semanticSummary?.model ?? "已启用" : "未启用")
                LabeledContent("后台任务", value: model.workerStatus?.alive == true ? "运行中" : "未运行")
                LabeledContent("最后心跳", value: displayTime(model.workerStatus?.heartbeatAt))
            }
            WorkspacePanel("桌宠与通知", "bell") {
                Toggle("在此 Mac 显示桌宠", isOn: $model.showPetOnDevice)
                Toggle("全局允许桌宠", isOn: Binding(
                    get: { model.petEnabled },
                    set: { enabled in Task { await model.setPetEnabled(enabled) } }
                ))
                Toggle("鼠标穿透", isOn: Binding(get: { pet.isClickThrough }, set: pet.setClickThrough))
                    .disabled(!pet.isVisible)
                LabeledContent("本地通知", value: model.notificationPermission)
                Button("请求通知权限") { Task { await model.requestNotificationPermission() } }.buttonStyle(.bordered)
            }
        }
        .toolbar {
            Button { Task { await refresh() } } label: { Label("刷新状态", systemImage: "arrow.clockwise") }
        }
        .task(id: model.status) { backup = await model.backupStatus() }
    }

    private func refresh() async {
        await model.refreshAll()
        backup = await model.backupStatus()
    }
}
#endif
