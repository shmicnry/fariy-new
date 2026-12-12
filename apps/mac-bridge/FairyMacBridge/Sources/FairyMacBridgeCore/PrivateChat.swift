import AppKit
import ApplicationServices
import CryptoKit
import Foundation
import Security

private let weChatBundle = "com.tencent.xinWeChat"
private let changed = BridgeError(errorDescription: "focus_mismatch")
private let unverified = BridgeError(errorDescription: "wechat_chat_unverified")
private let unavailable = BridgeError(errorDescription: "wechat_send_unavailable")
private let unsafe = BridgeError(errorDescription: "unsafe_focus")

func privateBundleMatches(_ executable: URL) -> Bool {
    executable.resolvingSymlinksInPath().pathComponents.suffix(4)
        == ["Fairy Desktop.app", "Contents", "MacOS", "FairyMacBridge"]
}

public func supportsPrivateChat() -> Bool {
    guard let executable = Bundle.main.executableURL, privateBundleMatches(executable),
        Bundle.main.bundleURL.lastPathComponent == "Fairy Desktop.app"
    else { return false }
    var code: SecCode?
    let flags = SecCSFlags(rawValue: 0)
    guard SecCodeCopySelf(flags, &code) == errSecSuccess, let code else { return false }
    return SecCodeCheckValidity(code, flags, nil) == errSecSuccess
}

public func mayInspectTree(_ bundle: String) -> Bool {
    bundle.caseInsensitiveCompare(weChatBundle) != .orderedSame
}

private func validLine(_ value: String, max: Int) -> Bool {
    let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
    return !trimmed.isEmpty && value.unicodeScalars.count <= max && !value.unicodeScalars.contains {
        [.control, .format, .lineSeparator, .paragraphSeparator].contains($0.properties.generalCategory)
    }
}

private func validTarget(_ value: String) -> Bool {
    validLine(value, max: 80) && value == value.trimmingCharacters(in: .whitespaces)
        && value.range(of: #"[（(][0-9]+[）)]$"#, options: .regularExpression) == nil
}

// Only an explicit direct-chat pane identifier can supply identity. Neither row
// labels, visible messages, display names nor the editor can supply a contact ID.
func contactID(_ identifier: String) -> String? {
    let raw = identifier.hasPrefix("chat:") ? String(identifier.dropFirst(5)) : identifier
    guard raw.wholeMatch(of: #/wxid_[a-zA-Z0-9_-]{4,64}/#) != nil else { return nil }
    return raw
}

struct ChatIdentity {
    let name: String
    let contact: String
    let group: Bool

    func checked(_ expected: String) throws -> String {
        guard !group else { throw BridgeError(errorDescription: "wechat_not_direct") }
        guard validTarget(name), name.utf8.elementsEqual(expected.utf8) else {
            throw BridgeError(errorDescription: "wechat_target_mismatch")
        }
        guard contactID(contact) == contact else { throw unverified }
        return SHA256.hash(data: Data(contact.utf8)).map { String(format: "%02x", $0) }.joined()
    }
}

struct ChatRequest: Decodable {
    var target: String
    var chatID: String?
    var pid: pid_t?
    var text: String?
    var token: String?

    enum CodingKeys: String, CodingKey {
        case target, pid, text, token
        case chatID = "chat_id"
    }

    static func decode(_ data: Data, send: Bool) throws -> Self {
        let keys: Set<String> = send ? ["target", "chat_id", "pid", "text", "token"] : ["target"]
        guard data.count <= 8192,
            let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            Set(body.keys) == keys, let request = try? JSONDecoder().decode(Self.self, from: data),
            validTarget(request.target)
        else { throw unverified }
        if send { _ = try request.validatedDraft() }
        return request
    }

    private func validatedDraft() throws -> String {
        guard let pid, pid > 0, let chatID, chatID.wholeMatch(of: #/[a-f0-9]{64}/#) != nil,
            let token, token.wholeMatch(of: #/[A-Za-z0-9_-]{43}/#) != nil,
            let text, validLine(text, max: 500)
        else { throw unverified }
        return text
    }

    func authorize(_ identity: ChatIdentity, pid current: pid_t, input: String?) throws -> String {
        guard current > 0, pid == current else { throw changed }
        guard try identity.checked(target) == chatID else { throw unverified }
        guard input == "" else { throw BridgeError(errorDescription: "wechat_editor_not_empty") }
        return try validatedDraft()
    }
}

private func label(_ item: AXUIElement, _ key: String) -> String? {
    textValue(attribute(item, key as CFString))
}

private func element(_ item: AXUIElement, _ key: String) throws -> AXUIElement {
    guard let value = attribute(item, key as CFString),
        CFGetTypeID(value) == AXUIElementGetTypeID() else { throw changed }
    return value as! AXUIElement
}

private func checkedPID(_ item: AXUIElement, _ expected: pid_t) throws {
    var pid: pid_t = 0
    guard AXUIElementGetPid(item, &pid) == .success, pid == expected else { throw changed }
}

@MainActor
private func activeWindow(_ pid: pid_t) throws -> AXUIElement {
    guard AXIsProcessTrusted() else {
        throw BridgeError(errorDescription: "accessibility_permission_required")
    }
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any],
        session[kCGSessionOnConsoleKey as String] as? Bool == true,
        session[kCGSessionLoginDoneKey as String] as? Bool == true,
        session[kCGSessionUserIDKey as String] as? Int == Int(getuid()),
        (session["CGSSessionScreenIsLocked"] ?? false) as? Bool == false
    else { throw unsafe }
    let workspace = NSWorkspace.shared
    guard let app = workspace.frontmostApplication, app.isActive, !app.isHidden,
        app.bundleIdentifier == weChatBundle, app.processIdentifier == pid,
        let url = workspace.urlForApplication(withBundleIdentifier: weChatBundle),
        app.bundleURL?.standardizedFileURL == url.standardizedFileURL
    else { throw changed }
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.3)
    let window = try element(root, kAXFocusedWindowAttribute)
    try checkedPID(window, pid)
    guard attribute(root, kAXFrontmostAttribute as CFString) as? Bool == true,
        label(window, kAXRoleAttribute) == "AXWindow",
        label(window, kAXSubroleAttribute) == "AXStandardWindow",
        attribute(window, kAXModalAttribute as CFString) as? Bool == false,
        attribute(window, kAXMainAttribute as CFString) as? Bool == true,
        attribute(window, kAXMinimizedAttribute as CFString) as? Bool == false,
        !children(window).contains(where: { label($0, kAXRoleAttribute) == "AXSheet" })
    else { throw unsafe }
    return window
}

// Walk only structural containers. Never descend into conversation selectors,
// rows, web areas or other lists while locating the active chat.
private func structure(_ root: AXUIElement, pid: pid_t, pane: Bool) throws -> [AXUIElement] {
    var queue = children(root)
    var index = 0
    while index < queue.count {
        guard queue.count <= 160 else { throw unverified }
        let item = queue[index]
        index += 1
        try checkedPID(item, pid)
        guard let role = label(item, kAXRoleAttribute) else { throw unverified }
        if ["AXSheet", "AXDialog", "AXPopover", "AXMenu"].contains(role)
            || label(item, kAXSubroleAttribute) == "AXSecureTextField" { throw unsafe }
        if ["AXGroup", "AXSplitGroup"].contains(role) {
            if contactID(label(item, kAXIdentifierAttribute) ?? "") != nil {
                if pane { throw unverified }
                continue
            }
            queue += children(item)
        } else if pane && role == "AXScrollArea" {
            queue += children(item)
        }
    }
    return queue
}

@MainActor
private struct ChatWindow {
    let pid: pid_t
    let window: AXUIElement
    let pane: AXUIElement
    let identity: ChatIdentity
    let list: AXUIElement
    let editor: AXUIElement?
    let button: AXUIElement?

    init(pid: pid_t, expected: String) throws {
        self.pid = pid
        window = try activeWindow(pid)
        let panes = try structure(window, pid: pid, pane: false).filter {
            ["AXGroup", "AXSplitGroup"].contains(label($0, kAXRoleAttribute))
                && contactID(label($0, kAXIdentifierAttribute) ?? "") != nil
        }
        guard panes.count == 1, let pane = panes.first,
            let id = contactID(label(pane, kAXIdentifierAttribute) ?? ""),
            let title = label(pane, kAXTitleAttribute)
        else { throw unverified }
        self.pane = pane
        let controls = try structure(pane, pid: pid, pane: true)
        let group = controls.contains {
            label($0, kAXRoleAttribute) == "AXButton"
                && ["群聊信息", "群成员", "Group Members", "Group Info"].contains(label($0, kAXTitleAttribute))
        }
        identity = ChatIdentity(name: title, contact: id, group: group)
        _ = try identity.checked(expected)
        let messages = controls.filter {
            ["AXList", "AXTable"].contains(label($0, kAXRoleAttribute))
                && (["消息", "消息列表", "Messages", "Message List"].contains(label($0, kAXTitleAttribute))
                    || ["messages", "messageList"].contains(label($0, kAXIdentifierAttribute)))
        }
        guard messages.count == 1 else { throw unverified }
        list = messages[0]
        let editors = controls.filter { label($0, kAXRoleAttribute) == "AXTextArea" }
        let buttons = controls.filter {
            label($0, kAXRoleAttribute) == "AXButton"
                && ["发送", "Send"].contains(label($0, kAXTitleAttribute))
        }
        editor = editors.count == 1 ? editors.first : nil
        button = buttons.count == 1 ? buttons.first : nil
        guard CFEqual(window, try activeWindow(pid)) else { throw changed }
    }

    func recent() throws -> [String] {
        guard let visible = attribute(list, kAXVisibleRowsAttribute as CFString) as? [AXUIElement]
            ?? attribute(list, kAXVisibleChildrenAttribute as CFString) as? [AXUIElement]
        else { throw unverified }
        var lines: [String] = []
        for row in visible.suffix(6) {
            var pending = [row]
            var index = 0
            var parts: [String] = []
            while index < pending.count && pending.count <= 32 {
                let item = pending[index]
                index += 1
                try checkedPID(item, pid)
                let role = label(item, kAXRoleAttribute)
                if role == "AXStaticText", let text = label(item, kAXValueAttribute), !text.isEmpty {
                    parts.append(String(text.unicodeScalars.prefix(500)))
                } else if ["AXRow", "AXGroup", "AXCell"].contains(role) {
                    pending += children(item)
                }
            }
            let line = parts.joined(separator: " ")
            if !line.isEmpty { lines.append(String(line.unicodeScalars.prefix(500))) }
        }
        return lines
    }

    func recheck(_ target: String, forSend: Bool) throws {
        let current = try ChatWindow(pid: pid, expected: target)
        guard CFEqual(window, current.window), CFEqual(pane, current.pane),
            CFEqual(list, current.list), current.identity.contact == identity.contact
        else { throw changed }
        if forSend {
            guard let editor, let button, let currentEditor = current.editor,
                let currentButton = current.button, CFEqual(editor, currentEditor),
                CFEqual(button, currentButton), attribute(editor, kAXEnabledAttribute as CFString) as? Bool == true,
                CFEqual(try element(AXUIElementCreateApplication(pid), kAXFocusedUIElementAttribute), editor)
            else { throw unsafe }
        }
    }

    // Window focus alone does not distinguish two chats in the same window.
    func validatePoint(target: String, value: String) throws {
        guard let editor, let button, CFEqual(window, try activeWindow(pid)),
            CFEqual(try element(AXUIElementCreateApplication(pid), kAXFocusedUIElementAttribute), editor),
            attribute(editor, kAXEnabledAttribute as CFString) as? Bool == true,
            value.isEmpty || attribute(button, kAXEnabledAttribute as CFString) as? Bool == true,
            label(editor, kAXValueAttribute)?.utf8.elementsEqual(value.utf8) == true,
            label(pane, kAXTitleAttribute)?.utf8.elementsEqual(target.utf8) == true,
            contactID(label(pane, kAXIdentifierAttribute) ?? "") == identity.contact
        else { throw unsafe }
    }
}

// The local OS user must approve even a request from another same-UID process.
// This happens before reading any chat title, message, or editable value.
@MainActor
private func askOnMac(_ request: ChatRequest, send: Bool) async throws {
    let application = NSApplication.shared
    let alert = NSAlert()
    alert.alertStyle = .warning
    alert.messageText = send ? "允许向微信联系人发送这条消息？" : "允许读取微信单聊？"
    let action = send ? "只尝试发送一次。" : "最多将 6 条可见消息返回给请求方。"
    alert.informativeText = "仅当你刚在 Fairy 管理页发起操作时才允许。请核对当前单聊。" + action + "20 秒后自动取消。"
    var content = "微信联系人　" + request.target
    if let text = request.text { content += "\n\n发送正文\n" + text }
    let details = NSTextField(wrappingLabelWithString: content)
    details.preferredMaxLayoutWidth = 420
    details.maximumNumberOfLines = 0
    details.lineBreakMode = .byCharWrapping
    details.frame.size = NSSize(width: 420, height: max(40, details.fittingSize.height))
    alert.accessoryView = details
    alert.addButton(withTitle: "取消").keyEquivalent = "\r"
    alert.addButton(withTitle: send ? "允许本次发送" : "允许本次读取").keyEquivalent = ""
    let limit = ContinuousClock.now.advanced(by: .seconds(20))
    let timer = Timer(timeInterval: 20, repeats: false) { _ in
        MainActor.assumeIsolated { NSApplication.shared.abortModal() }
    }
    RunLoop.main.add(timer, forMode: .modalPanel)
    defer { timer.invalidate() }
    application.setActivationPolicy(.accessory)
    application.activate()
    let choice = alert.runModal()
    alert.window.orderOut(nil)
    if application.isActive { application.hide(nil) }
    guard choice == .alertSecondButtonReturn, ContinuousClock.now < limit else {
        throw BridgeError(errorDescription: "wechat_native_declined")
    }
    // Never activate WeChat on the user's behalf. A different front app or
    // window after dismissing the prompt invalidates the request.
    let ownPID = ProcessInfo.processInfo.processIdentifier
    for _ in 0..<20 {
        if NSWorkspace.shared.frontmostApplication?.processIdentifier != ownPID { break }
        try await Task.sleep(nanoseconds: 40_000_000)
    }
}

@MainActor
func privateChat(
    _ data: Data, send: Bool, permit: (String) throws -> ContinuousClock.Instant
) async throws -> [String: Any] {
    // The empty IPC probe stops here, before AX, application activation or UI.
    let request = try ChatRequest.decode(data, send: send)
    guard let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier,
        !send || request.pid == pid else { throw changed }
    let window = try activeWindow(pid)
    try await askOnMac(request, send: send)
    let checkBy = try permit("check")
    guard CFEqual(window, try activeWindow(pid)), ContinuousClock.now < checkBy else { throw changed }
    let chat = try ChatWindow(pid: pid, expected: request.target)
    guard CFEqual(window, chat.window), ContinuousClock.now < checkBy else { throw changed }
    let key = try chat.identity.checked(request.target)
    if !send {
        let lines = try chat.recent()
        try chat.recheck(request.target, forSend: false)
        return ["bundle_id": weChatBundle, "pid": Int(pid), "target": request.target,
            "direct": true, "chat_id": chat.editor != nil && chat.button != nil ? key : "",
            "messages": lines]
    }
    guard key == request.chatID else { throw unverified }
    guard let editor = chat.editor, let button = chat.button else { throw unavailable }
    try chat.recheck(request.target, forSend: true)
    let text = try request.authorize(chat.identity, pid: pid, input: label(editor, kAXValueAttribute))
    let writeBy = try permit("write")
    try chat.validatePoint(target: request.target, value: "")
    guard ContinuousClock.now < writeBy, !Task.isCancelled else { throw unsafe }
    // A failed AX reply can leave an unsent draft. Never erase the user's
    // contents or modify another chat when focus has changed.
    let remaining = BridgeError(errorDescription: "wechat_draft_remaining")
    guard AXUIElementSetAttributeValue(editor, kAXValueAttribute as CFString, text as CFString) == .success
    else { throw remaining }
    do {
        try chat.recheck(request.target, forSend: true)
        let pressBy = try permit("press")
        try chat.validatePoint(target: request.target, value: text)
        guard ContinuousClock.now < pressBy, !Task.isCancelled else { throw remaining }
    } catch { throw remaining }
    // AXPress cannot prove outgoing direction or delivery. Never infer
    // success from a matching incoming message and never retry.
    _ = AXUIElementPerformAction(button, kAXPressAction as CFString)
    return ["verification": "outcome_unknown"]
}
