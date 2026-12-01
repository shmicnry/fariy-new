import SwiftUI
import UniformTypeIdentifiers
import CryptoKit

struct ServiceManagementMenu: View {
    @EnvironmentObject private var model: FairyModel
    var body: some View {
        Menu {
            ForEach([("运行总览", "overview"), ("记忆审阅", "memories"), ("学习中心", "learning"),
                     ("自主与实验", "evolution"), ("技能中心", "skills"), ("形象与声音", "pet"), ("本机授权", "mac")], id: \.1) { item in
                if var components = URLComponents(string: model.savedAddress),
                   ["http", "https"].contains(components.scheme?.lowercased() ?? ""), components.host != nil {
                    let destination = { components.fragment = item.1; return components.url }()
                    if let destination { Link(item.0, destination: destination) }
                }
            }
        } label: {
            Label("服务管理后台", systemImage: "safari")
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
