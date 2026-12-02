import SwiftUI
import UniformTypeIdentifiers
import CryptoKit

struct ServiceManagementMenu: View {
    @Environment(\.openURL) private var openURL
    @EnvironmentObject private var model: FairyModel
    private static let destinations: [(String, String)] = {
        var pages = [("运行总览", "overview")]
        #if os(macOS)
        pages.append(("心智识海", "mind"))
        #endif
        return pages + [("记忆审阅", "memories"), ("学习中心", "learning"),
                        ("自主与实验", "evolution"), ("技能中心", "skills"),
                        ("形象与声音", "pet"), ("本机授权", "mac")]
    }()

    @ViewBuilder private var links: some View {
        ForEach(Self.destinations, id: \.1) { item in
            Button(item.0) {
                guard var url = URLComponents(string: model.savedAddress),
                      ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
                      url.host != nil else { return }
                url.fragment = item.1
                if let destination = url.url { openURL(destination) }
            }
        }
    }

    #if os(iOS)
    @State private var showingLinks = false
    #endif
    var body: some View {
        #if os(iOS)
        Button { showingLinks = true } label: {
            Label("服务管理后台", systemImage: "safari")
        }
        .confirmationDialog("服务管理后台", isPresented: $showingLinks) {
            links
            Button("取消", role: .cancel) {}
        }
        #else
        Menu { links } label: { Label("服务管理后台", systemImage: "safari") }
        #endif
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
        List {
            Section("发送文件") {
                Button { selecting = true } label: { Label("选择文件", systemImage: "doc.badge.plus") }
                    .disabled(model.status != "已连接本机 Fairy")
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
                if !items.contains(where: { initialFileID == nil || $0.id == initialFileID }) {
                    Text(initialFileID == nil ? "暂无可接收文件" : "该文件已不可用").foregroundStyle(.secondary)
                }
                ForEach(items.filter { initialFileID == nil || $0.id == initialFileID }) { item in
                    Button {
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
                    } label: {
                        HStack {
                            Label(item.filename, systemImage: "doc").lineLimit(2)
                            Spacer()
                            Text(ByteCountFormatter.string(fromByteCount: Int64(item.size), countStyle: .file))
                                .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            Image(systemName: "square.and.arrow.down")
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


private enum InboxScope: String, CaseIterable {
    case pending = "待处理", reminders = "提醒", history = "历史"
}

struct RequestInbox: View {
    @EnvironmentObject private var model: FairyModel
    @State private var scope = InboxScope.pending
    @State private var query = ""

    var body: some View {
        TimelineView(.explicit([Date()] + model.approvals.compactMap(\.deadline).filter { $0 > Date() }.sorted())) { timeline in
            List {
                Picker("查看范围", selection: $scope) {
                    ForEach(InboxScope.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)

                if scope == .reminders {
                    let cards = model.cards.filter { $0.remindAt != nil && matches($0.title) }
                        .sorted { (fairyDate($0.remindAt) ?? .distantFuture) < (fairyDate($1.remindAt) ?? .distantFuture) }
                    if cards.isEmpty { empty(query.isEmpty ? "暂无提醒" : "没有匹配的提醒") }
                    ForEach(cards) { card in
                        Label {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(card.title).font(.headline)
                                if let date = fairyDate(card.remindAt) {
                                    Text(date.formatted(date: .abbreviated, time: .shortened)).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        } icon: { Image(systemName: "bell") }
                    }
                } else {
                    let rows = model.approvals.reversed().filter { item in
                        item.canDecide(at: timeline.date) == (scope == .pending) && matches(item.title + item.text)
                    }
                    if rows.isEmpty { empty(query.isEmpty ? (scope == .pending ? "待处理请求已清空" : "暂无历史请求") : "没有匹配的请求") }
                    ForEach(rows) { item in
                        NavigationLink {
                            ApprovalReview(id: item.id)
                        } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                HStack {
                                    Text(item.title).font(.headline)
                                    Spacer()
                                    Text(item.inboxStatus(at: timeline.date)).font(.caption).foregroundStyle(.secondary)
                                }
                                Text(item.text).font(.callout).foregroundStyle(.secondary).lineLimit(2)
                            }
                            .padding(.vertical, 4)
                        }
                    }
                }
            }
        }
        .navigationTitle("收件箱")
        .searchable(text: $query, prompt: "搜索收件箱")
        .refreshable { await model.refreshAll() }
    }

    private func matches(_ text: String) -> Bool {
        query.isEmpty || text.localizedCaseInsensitiveContains(query)
    }

    private func empty(_ title: String) -> some View {
        Label(title, systemImage: scope == .reminders ? "bell" : "tray")
            .foregroundStyle(.secondary).padding(.vertical, 8)
    }
}

private extension ApprovalItem {
    func inboxStatus(at date: Date) -> String {
        if let decision { return decision == "allow_once" ? "已批准" : "已拒绝" }
        return canDecide(at: date) ? "待确认" : "已过期"
    }
}

private struct ApprovalReview: View {
    @EnvironmentObject private var model: FairyModel
    let id: String
    var body: some View {
        Group {
            if let item = model.approvals.first(where: { $0.id == id }) {
                TimelineView(.explicit([Date()] + [item.deadline].compactMap { $0 }.filter { $0 > Date() })) { timeline in
                    Form {
                        Section {
                            Text(item.title).font(.title3.weight(.semibold))
                            Text(item.text).textSelection(.enabled)
                        }
                        Section {
                            LabeledContent("状态", value: item.inboxStatus(at: timeline.date))
                            if let date = item.deadline {
                                LabeledContent("有效至", value: date.formatted(date: .abbreviated, time: .shortened))
                            }
                        }
                        if item.canDecide(at: timeline.date) {
                            Section {
                                HStack {
                                    Button("批准一次") { Task { await model.chooseApproval(item, choice: "allow_once") } }
                                        .buttonStyle(.borderedProminent)
                                    Button("拒绝", role: .destructive) { Task { await model.chooseApproval(item, choice: "reject") } }
                                        .buttonStyle(.bordered)
                                }.disabled(model.isWorking)
                            }
                        }
                    }.formStyle(.grouped)
                }
            } else {
                ContentUnavailableView("请求已不可用", systemImage: "tray")
            }
        }
        .navigationTitle("请求详情")
    }
}

struct TurnReceiptView: View {
    @EnvironmentObject private var model: FairyModel
    let turn: ChatTurn
    @State private var expanded = false
    @State private var revision = 0
    @State private var content: Content = .loading

    private enum Content {
        case loading
        case ready(TurnReceipt)
        case failed(String)
    }

    private struct RequestKey: Equatable {
        let expanded: Bool
        let turnID: String
        let status: String
        let revision: Int
        let connectionID: UUID
    }

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            if expanded {
                VStack(alignment: .leading, spacing: 8) {
                    switch content {
                    case .loading:
                        ProgressView("读取回执…")
                    case .ready(let receipt):
                        LabeledContent("输入", value: receipt.input.status == "received" ? "已记录" : "未核实")
                        LabeledContent("处理", value: receipt.processing.summary)
                        LabeledContent("记忆", value: receipt.memory.summary)
                        LabeledContent("执行", value: receipt.execution.status == "no_receipt" ? "暂无执行回执" : "未核实")
                        Button("刷新回执") { revision += 1 }
                    case .failed(let message):
                        Text(message).foregroundStyle(.secondary)
                        Button("重新读取") { revision += 1 }
                    }
                }
                .font(.callout)
                .buttonStyle(.borderless)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, 4)
            }
        } label: {
            Label("本轮回执", systemImage: "checklist").font(.caption.weight(.medium))
        }
        .task(id: RequestKey(expanded: expanded, turnID: turn.id, status: turn.status,
                            revision: revision, connectionID: model.connectionID)) {
            guard expanded else { return }
            content = .loading
            do {
                let value = try await model.connectedClient().turnReceipt(turn.id)
                if !Task.isCancelled { content = .ready(value) }
            } catch {
                guard !Task.isCancelled else { return }
                let failure = error as NSError
                let message = failure.domain == "FairyAPI" && failure.code == 404
                    ? "此回执当前不可用，请检查服务版本或刷新本轮记录。"
                    : failure.localizedDescription
                content = .failed(message)
            }
        }
    }
}

extension TurnReceipt.Processing {
    var summary: String {
        let progress = ["pending": "正在处理", "processed": "已处理",
                        "failed": "处理失败", "interrupted": "已中断"][status] ?? "状态未核实"
        return progress + (understandingVerified ? " · 理解已核实" : " · 理解未核实")
    }
}

extension TurnReceipt.Memory {
    var summary: String {
        if status == "not_written" { return "无记忆写入" }
        let labels = [("待审阅", counts.pendingReview), ("已确认", counts.confirmed),
                      ("已拒绝", counts.rejected), ("记录不可用", counts.unavailable)]
        let details = labels.filter { $0.1 > 0 }.map { "\($0.0) \($0.1)" }
        return details.isEmpty ? "状态未核实" : details.joined(separator: " · ")
    }
}
