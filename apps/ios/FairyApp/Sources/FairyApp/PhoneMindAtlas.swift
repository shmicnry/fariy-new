#if os(iOS)
import SwiftUI
import WebKit

struct PhoneMindAtlas: View {
    @EnvironmentObject private var model: FairyModel
    @State private var loaded: AtlasContent?
    @State private var error: String?
    @State private var requestID = UUID()

    var body: some View {
        Group {
            if let loaded { LocalAtlas(content: loaded).id(requestID) }
            else if let error {
                ContentUnavailableView {
                    Label("识海暂不可用", systemImage: "sparkles")
                } description: { Text(error) } actions: {
                    Button("重新读取") { requestID = UUID() }
                }
            } else { ProgressView("正在读取识海") }
        }
        .navigationTitle("心智识海")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            Button { requestID = UUID() } label: { Label("刷新识海", systemImage: "arrow.clockwise") }
                .disabled(loaded == nil && error == nil)
        }
        .task(id: requestID) {
            loaded = nil
            error = nil
            do {
                let api = try model.connectedClient()
                let data = try await api.mindSnapshot()
                let content = try AtlasContent(data: data, api: api)
                try Task.checkCancellation()
                loaded = content
            } catch {
                guard !Task.isCancelled else { return }
                self.error = error.localizedDescription
            }
        }
    }
}

private struct AtlasContent {
    let snapshot: [String: Any]
    let sourceIDs: Set<String>
    let html: String
    let api: FairyAPI

    init(data: Data, api: FairyAPI) throws {
        guard let snapshot = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let sources = snapshot["sources"] as? [[String: Any]],
              snapshot["seeds"] is [[String: Any]], snapshot["attention"] is [String: Any] else {
            throw NSError(domain: "FairyAtlas", code: 1, userInfo: [NSLocalizedDescriptionKey: "请更新 Fairy 服务并重新读取识海。"])
        }
        self.snapshot = snapshot
        sourceIDs = Set(sources.compactMap { $0["id"] as? String })
        self.api = api
        guard let js = Bundle.main.url(forResource: "mind-atlas", withExtension: "js"),
              let css = Bundle.main.url(forResource: "mind-atlas", withExtension: "css") else {
            throw NSError(domain: "FairyAtlas", code: 2, userInfo: [NSLocalizedDescriptionKey: "安装包缺少星图资源。"])
        }
        let script = try String(contentsOf: js, encoding: .utf8)
        let style = try String(contentsOf: css, encoding: .utf8)
        html = """
        <!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'">
        <style>html,body{margin:0;background:#0a1426;color:#f1f5fb;font-family:-apple-system,sans-serif}\(style)</style></head>
        <body><main id="atlas"></main><script type="module">
        \(script)
        window.showSnapshot = snapshot => mountMindAtlas(document.getElementById('atlas'), snapshot, {
            readSource: id => window.webkit.messageHandlers.fairySource.postMessage(id)
        });
        </script></body></html>
        """
    }
}

// Only bundled rendering code runs here. The service password stays in the native client.
private struct LocalAtlas: UIViewRepresentable {
    let content: AtlasContent

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandlerWithReply {
        let content: AtlasContent
        init(_ content: AtlasContent) { self.content = content }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            webView.callAsyncJavaScript("window.showSnapshot(snapshot); return true",
                                        arguments: ["snapshot": content.snapshot], in: nil, in: .page) { result in
                if case .failure = result {
                    webView.evaluateJavaScript("document.body.textContent='星图加载失败，请点右上角刷新。'")
                }
            }
        }

        func userContentController(_ userContentController: WKUserContentController,
                                   didReceive message: WKScriptMessage,
                                   replyHandler: @escaping @MainActor (Any?, String?) -> Void) {
            guard message.frameInfo.isMainFrame, let id = message.body as? String, content.sourceIDs.contains(id) else {
                replyHandler(nil, "来源不可用"); return
            }
            Task {
                do { let source = try await content.api.memorySource(id); replyHandler(source.text, nil) }
                catch { replyHandler(nil, "来源暂不可读") }
            }
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(content) }
    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.addScriptMessageHandler(context.coordinator, contentWorld: .page, name: "fairySource")
        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.isOpaque = false
        webView.backgroundColor = .init(red: 0.04, green: 0.08, blue: 0.15, alpha: 1)
        webView.loadHTMLString(content.html, baseURL: nil)
        return webView
    }
    func updateUIView(_ webView: WKWebView, context: Context) {}
    static func dismantleUIView(_ webView: WKWebView, coordinator: Coordinator) {
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "fairySource", contentWorld: .page)
        webView.stopLoading()
        webView.navigationDelegate = nil
    }
}
#endif
