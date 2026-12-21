import AppKit
import ApplicationServices
import Foundation

private let staleControl = BridgeError(errorDescription: "stale_control")
private let unsafeControl = BridgeError(errorDescription: "unsafe_focus")

struct PracticeNode: Codable, Equatable {
    let role, name, anchor, frame: String
    var selected = false
    var enabled = true
    var value = ""
    var mediaTime: Bool?

    static func hasTimeRange(_ text: String) -> Bool {
        let time = #"(?:\d{1,3}:)?[0-5]?\d:[0-5]\d"#
        return text.count <= 64 && text.range(
            of: "^" + time + #"\s*(?:of|/)\s*"# + time + "$",
            options:[.caseInsensitive,.regularExpression]
        ) != nil
    }

    static func isPlaybackToggle(role: String, subrole: String, name: String) -> Bool {
        guard role == "AXCheckBox", subrole == "AXToggleButton" else { return false }
        let label = name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return ["play", "pause", "play video", "resume", "start playback",
                "播放", "播放视频", "开始播放", "继续播放", "暂停", "暂停播放", "暂停视频"].contains(label)
    }

    // Focus is only borrowed from the current pause button. The slider value is never written.
    func sampleSource(subject: String, items: [PracticeNode]) -> PracticeNode? {
        guard role == "progress", enabled, !subject.isEmpty, !Self.sensitive(name),
              mediaTime == true || name.range(of:"播放|进度|时间|playback|elapsed|timeline|seek|scrub|position",
                         options:[.caseInsensitive,.regularExpression]) != nil,
              items.filter({ $0.role == role && $0.name == name }).count == 1,
              items.contains(where: { $0.anchor == anchor && $0.role == role && $0.name == name
                  && $0.enabled && $0.frame == frame && $0.mediaTime == mediaTime }),
              items.filter({ ($0.role == "heading" || $0.selected) &&
                  $0.name.localizedCaseInsensitiveCompare(subject) == .orderedSame }).count == 1
        else { return nil }
        let controls = items.filter {
            $0.role == "button" && ["暂停","暂停播放","暂停视频","pause","pause video","⏸"].contains($0.name.lowercased())
        }
        guard controls.count == 1, let button = controls.first, button.enabled else { return nil }
        let track = NSRectFromString(frame), key = NSRectFromString(button.frame)
        guard !track.isEmpty, !key.isEmpty, track.insetBy(dx:-120,dy:-100).intersects(key) else { return nil }
        return button
    }

    static func sensitive(_ name: String) -> Bool {
        let text = name.precomposedStringWithCompatibilityMapping.lowercased()
            .components(separatedBy: .whitespacesAndNewlines).joined()
        return ["删除","清空","发送","确认","付款","支付","购买","订阅","交易","密码","验证","登录","授权","允许","共享",
                "发布","上传","下载","安装","导出","注销","退出","保存","同意","移除","转账","提交","接受","运行",
                "delete","send","buy","pay","purchase","install","confirm","password","login","signin","authorize",
                "subscribe","remove","allow","share","submit","download","upload","export","save","publish","signout"]
            .contains(where: text.contains)
    }

    func permits(_ verb: String, query: String, source: String, current: String, live: [PracticeNode]) throws -> Bool {
        guard !source.isEmpty, source == current, !frame.isEmpty, enabled, live.contains(self),
              live.filter({ $0.role == role && $0.name == name && $0.enabled }).count == 1 else { throw staleControl }
        guard !Self.sensitive(name), !name.isEmpty else { throw unsafeControl }
        if verb == "fill" || verb == "submit" {
            guard role == "search", !query.isEmpty, query.count <= 80,
                  !query.unicodeScalars.contains(where: { [.control,.format,.lineSeparator,.paragraphSeparator].contains($0.properties.generalCategory) }),
                  verb == "fill" ? value.isEmpty : value == query else { throw unsafeControl }
        } else {
            guard verb == "press", query.isEmpty, ["tab","button","row","link","menu"].contains(role)
            else { throw unsafeControl }
        }
        return true
    }
}

func practiceProcessMatches(expected: pid_t?, actual: pid_t) -> Bool {
    actual > 0 && (expected == nil || expected == actual)
}

private struct PracticeRequest: Decodable {
    let expectedPID: pid_t?
    let bundle, path, action: String
    let window, query: String?
    let target: PracticeNode?
}

private func describeControl(_ node: AXUIElement, anchor: String) throws -> PracticeNode? {
    func string(_ key: String) -> String { textValue(attribute(node, key as CFString)) ?? "" }
    func flag(_ key: String) -> Bool? { attribute(node, key as CFString) as? Bool }
    let ax = string(kAXRoleAttribute), sub = string(kAXSubroleAttribute)
    if sub == "AXSecureTextField" { throw BridgeError(errorDescription: "login_required") }
    if ["AXSheet","AXDialog","AXAlert"].contains(ax) || flag(kAXModalAttribute) == true { throw unsafeControl }
    var role: String
    switch ax {
    case "AXCheckBox" where sub == "AXToggleButton": role = "button"
    case "AXButton", "AXMenuButton", "AXDisclosureTriangle": role = "button"
    case "AXRadioButton", "AXTab": role = "tab"
    case "AXLink": role = "link"
    case "AXCell", "AXRow": role = "row"
    case "AXTextField", "AXSearchField":
        guard sub == "AXSearchField" || ax == "AXSearchField" else { return nil }
        role = "search"
    case "AXHeading": role = "heading"
    case "AXStaticText": role = "text"
    case "AXSlider", "AXProgressIndicator": role = "progress"
    case "AXMenuItem": role = "menu"
    default: return nil
    }
    guard let rect = try? bounds(node), !rect.isEmpty else { return nil }
    var name = string(kAXTitleAttribute)
    if name.isEmpty { name = string(kAXDescriptionAttribute) }
    if ax == "AXCheckBox" && !PracticeNode.isPlaybackToggle(role:ax, subrole:sub, name:name) { return nil }
    if name.isEmpty && ["text","heading"].contains(role) { name = string(kAXValueAttribute) }
    if name.isEmpty && role == "search" { name = "Search" }
    if name.isEmpty && role == "progress" { name = "Progress" }
    guard !name.isEmpty, name.count <= 120 else { return nil }
    var value = ""
    if role == "search" { value = string(kAXValueAttribute) }
    if role == "progress", let number = attribute(node, kAXValueAttribute as CFString) as? NSNumber {
        value = number.stringValue
    }
    let selected = flag(kAXSelectedAttribute) == true || (role == "tab" && flag(kAXValueAttribute) == true)
    let timed = role == "progress" && PracticeNode.hasTimeRange(string(kAXValueDescriptionAttribute))
    return PracticeNode(role:role, name:name, anchor:anchor, frame:NSStringFromRect(rect),
                        selected:selected, enabled:flag(kAXEnabledAttribute) ?? true, value:value, mediaTime:timed ? true : nil)
}

@MainActor
public func practice(_ data: Data) async throws -> [String:Any] {
    let op = try JSONDecoder().decode(PracticeRequest.self, from:data)
    guard AXIsProcessTrusted() else { throw BridgeError(errorDescription:"accessibility_permission_required") }
    guard desktopIdle() else { throw BridgeError(errorDescription:"desktop_interrupted") }
    guard mayInspectTree(op.bundle), !["com.apple.terminal","com.apple.scripteditor2","com.apple.automator",
            "com.apple.systempreferences","com.apple.keychainaccess","com.apple.passwords"].contains(op.bundle.lowercased()),
          let app = NSWorkspace.shared.frontmostApplication, app.isActive, app.bundleIdentifier == op.bundle,
          app.bundleURL?.resolvingSymlinksInPath().path == op.path else { throw mismatch }
    let pid = app.processIdentifier
    guard practiceProcessMatches(expected:op.expectedPID, actual:pid) else { throw mismatch }
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.35)
    let win = try focusedElement(root, kAXFocusedWindowAttribute)
    let request = HomeRequest(activity:"desktop", action:"observe", bundleID:op.bundle)
    func token() throws -> String {
        guard !app.isTerminated, app.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              CFEqual(win, try focusedElement(root, kAXFocusedWindowAttribute)) else { throw mismatch }
        return try activeWindowToken(request, pid:pid, window:win)
    }
    let initial = try token()
    guard op.window == nil || op.window == initial else { throw mismatch }
    var queue: [(AXUIElement,String)] = [(win,"0")]
    var items: [PracticeNode] = [], refs = [String: AXUIElement]()
    var index = 0, truncated = false
    while index < queue.count && index < 600 && items.count < 180 {
        let (item, anchor) = queue[index]
        index += 1
        var owner: pid_t = 0
        guard AXUIElementGetPid(item,&owner) == .success, owner == pid else { throw mismatch }
        if let entry = try describeControl(item, anchor:anchor) {
            items.append(entry)
            refs[anchor] = item
        }
        let descendants = children(item)
        if descendants.count > 100 { truncated = true }
        for (n, child) in descendants.prefix(100).enumerated() { queue.append((child,anchor + "." + String(n))) }
    }
    truncated = truncated || index < queue.count
    if loginRequired(items.map(\.name)) { throw BridgeError(errorDescription:"login_required") }
    guard try token() == initial else { throw mismatch }
    if op.action == "match" {
        // A read-only exact match cannot supply either coordinates or an actionable AX node.
        guard !truncated, op.window == initial, let query = op.query,
              !items.contains(where: { $0.role == "search" && !$0.value.isEmpty }),
              !PracticeNode.sensitive(query), (2...80).contains(query.count)
        else { throw unsafeControl }
        guard CGPreflightScreenCaptureAccess() else { return ["window": initial, "matched": false] }
        let frame = try bounds(win)
        func recheck() throws {
            guard desktopIdle(), CGPreflightScreenCaptureAccess(), try token() == initial,
                  try bounds(win) == frame else { throw mismatch }
        }
        let lines = try await readWindowLines(request, pid: pid, frame: frame, liveToken: initial, recheck: recheck)
        let evidence = windowTextEvidence(lines, query: query)
        if evidence == .recheck {
            // Only resample a unique exact reading. A second weak result is never sufficient.
            let second = try await readWindowLines(request, pid: pid, frame: frame, liveToken: initial,
                                                   literalASCII: query.utf8.allSatisfy { $0 < 128 },
                                                   recheck: recheck)
            return ["window": initial, "matched": verifiedWindowText(second, query: query)]
        }
        return ["window": initial, "matched": evidence == .verified]
    }
    if op.action == "snapshot" {
        // Never export pre-existing search text, only whether it equals this task's parameter.
        let filtered = items.map { entry -> PracticeNode in
            var copy = entry
            if entry.role == "search" && !entry.value.isEmpty { copy.value = entry.value == op.query ? "match" : "occupied" }
            return copy
        }
        return ["window":initial,"nodes":try JSONSerialization.jsonObject(with: JSONEncoder().encode(filtered)),
                "truncated":truncated]
    }
    guard !truncated, var selected = op.target, let node = refs[selected.anchor], let source = op.window else { throw staleControl }
    if op.action == "sample" {
        guard source == initial, let button = selected.sampleSource(subject:op.query ?? "",items:items),
              textValue(attribute(node,kAXRoleAttribute as CFString)) == "AXSlider",
              let previous = refs[button.anchor] else { return ["window":initial] }
        func focused(_ expected: AXUIElement) throws -> Bool {
            guard desktopIdle(), try token() == initial else { throw staleControl }
            return CFEqual(try focusedElement(root,kAXFocusedUIElementAttribute),expected)
        }
        guard try focused(previous), try describeControl(previous,anchor:button.anchor) == button,
              AXUIElementSetAttributeValue(node,kAXFocusedAttribute as CFString,kCFBooleanTrue) == .success
        else { return ["window":initial] }
        try await Task.sleep(nanoseconds: 120_000_000)
        guard try focused(node) else { throw staleControl }
        let seconds = attribute(node,kAXValueAttribute as CFString) as? NSNumber
        guard AXUIElementSetAttributeValue(previous,kAXFocusedAttribute as CFString,kCFBooleanTrue) == .success
        else { throw staleControl }
        try await Task.sleep(nanoseconds: 80_000_000)
        guard try focused(previous), try describeControl(previous,anchor:button.anchor) == button,
              let fresh = try describeControl(node,anchor:selected.anchor), fresh.frame == selected.frame,
              fresh.name == selected.name, let seconds, seconds.doubleValue.isFinite, seconds.doubleValue >= 0
        else { throw staleControl }
        return ["window":initial,"position":seconds]
    }
    if selected.role == "search" && selected.value == "match" { selected.value = op.query ?? "" }
    _ = try selected.permits(op.action,query:op.query ?? "",source:source,current:initial,live:items)
    guard desktopIdle(), try token() == initial, try describeControl(node,anchor:selected.anchor) == selected
    else { throw staleControl }
    let result: AXError
    switch op.action {
    case "fill": result = AXUIElementSetAttributeValue(node,kAXValueAttribute as CFString,(op.query ?? "") as CFString)
    case "submit": result = AXUIElementPerformAction(node,kAXConfirmAction as CFString)
    default: result = AXUIElementPerformAction(node,kAXPressAction as CFString)
    }
    if result == .actionUnsupported || result == .attributeUnsupported { throw BridgeError(errorDescription:"control_unsupported") }
    guard result == .success else { throw BridgeError(errorDescription:"outcome_unknown") }
    return ["window":initial,"posted":true]
}

func verifiedWindowText(_ lines: [[String: Any]], query: String) -> Bool {
    windowTextEvidence(lines, query: query) == .verified
}

enum WindowTextEvidence { case reject, recheck, verified }

func windowTextEvidence(_ lines: [[String: Any]], query: String) -> WindowTextEvidence {
    let labels = lines.compactMap { $0["text"] as? String }
    guard !query.isEmpty, !PracticeNode.sensitive(query), labels.count == lines.count, !loginRequired(labels),
          !labels.contains(where: PracticeNode.sensitive) else { return .reject }
    let matches = lines.filter { ($0["text"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) == query }
    guard matches.count == 1, let confidence = matches[0]["confidence"] as? Float,
          (0.5...1).contains(confidence) else { return .reject }
    return confidence >= 0.92 ? .verified : .recheck
}
