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

struct PracticeRequest: Decodable {
    let seal, peer: WindowSeal?
    let width: Int?
    let expectedPID: pid_t?
    let document: String?
    let documentTag: TaskDocumentTag?
    let bundle, path, action: String
    let window, query: String?
    let target: PracticeNode?

    func checkControlBinding(pid: pid_t) throws {
        guard practiceProcessMatches(expected:expectedPID, actual:pid), documentTag == nil else { throw mismatch }
        if let seal {
            guard peer == nil, document == nil, expectedPID == pid,
                  seal.matches(pid:pid,bundle:bundle,path:path,token:window),
                  ["snapshot","fill","submit","press","sample","match"].contains(action)
            else { throw mismatch }
        }
    }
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
    guard practiceBundle(op.bundle), op.documentTag == nil || op.action == "pin" else { throw mismatch }
    if ["pin","resume","resize","inspect","verify"].contains(op.action) { return try await taskWindow(op) }
    guard let app = NSWorkspace.shared.frontmostApplication, app.isActive, app.bundleIdentifier == op.bundle,
          app.bundleURL?.resolvingSymlinksInPath().path == op.path else { throw mismatch }
    let pid = app.processIdentifier
    try op.checkControlBinding(pid:pid)
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.35)
    let win: AXUIElement
    if op.action == "locate" {
        guard let key = op.document, op.expectedPID == pid,
              op.window?.hasPrefix("\(pid):") == true, op.target == nil else { throw mismatch }
        win = try await locateDocument(key, root:root, app:app)
    } else {
        win = try focusedElement(root, kAXFocusedWindowAttribute)
    }
    let doc = op.document ?? (op.seal == nil && standardDocumentWindow(win) ? documentHandle(win, app) : nil)
    let request = HomeRequest(activity:"desktop", action:"observe", bundleID:op.bundle)
    func token() throws -> String {
        guard !app.isTerminated, app.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              CFEqual(win, try focusedElement(root, kAXFocusedWindowAttribute)) else { throw mismatch }
        if let seal = op.seal {
            let (_,liveWindow,current) = try inspectTaskWindow(pid,op.bundle,op.path,active:true)
            try seal.require(live:current)
            guard CFEqual(win,liveWindow) else { throw mismatch }
            return current.window
        }
        if let doc {
            guard standardDocumentWindow(win), documentHandle(win, app) == doc else { throw mismatch }
        }
        return try activeWindowToken(request, pid:pid, window:win)
    }
    let initial = try token()
    if op.action == "locate", let doc { return ["window":initial,"document":doc] }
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
        return ["window":initial,"matched":try await verifyVisibleText(request,pid:pid,frame:frame,token:initial,
                                                                         query:query,recheck:recheck)]
    }
    if op.action == "snapshot" {
        // Never export pre-existing search text, only whether it equals this task's parameter.
        let filtered = items.map { entry -> PracticeNode in
            var copy = entry
            if entry.role == "search" && !entry.value.isEmpty { copy.value = entry.value == op.query ? "match" : "occupied" }
            return copy
        }
        var snapshot: [String:Any] = ["window":initial, "truncated":truncated,
            "nodes":try JSONSerialization.jsonObject(with: JSONEncoder().encode(filtered))]
        if let doc { snapshot["document"] = doc }
        return snapshot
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
        guard try describeControl(previous,anchor:button.anchor) == button, try focused(previous),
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
    guard desktopIdle(), try describeControl(node,anchor:selected.anchor) == selected, try token() == initial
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

// Only these opaque categories may reach the caller. A segmentation hint
// can request another capture but can never authorize a successful match.
enum WindowTextSample: String {
    case verified, weak, spacing, split, empty, missing, witnessedMiss, witnessedLow, ambiguous, protected, invalid, low

    func withWitness(_ exact: Bool) -> Self {
        self == .missing && exact ? .witnessedMiss : self
    }

    var evidence: WindowTextEvidence {
        switch self {
        case .verified: return .verified
        case .weak, .spacing, .split, .witnessedMiss, .witnessedLow: return .recheck
        default: return .reject
        }
    }
}

private func neighbours(_ left: [String:Any], _ right: [String:Any]) -> Bool {
    func box(_ item: [String:Any]) -> CGRect? {
        guard let x = item["x"] as? CGFloat, let y = item["y"] as? CGFloat,
              let w = item["width"] as? CGFloat, let h = item["height"] as? CGFloat,
              x >= 0, y >= 0, w > 0, h > 0, x+w <= 1, y+h <= 1 else { return nil }
        return CGRect(x:x, y:y, width:w, height:h)
    }
    guard let a = box(left), let b = box(right) else { return false }
    let gap = b.minX - a.maxX
    let height = min(a.height, b.height)
    return gap >= 0 && gap <= min(0.04,height) && abs(a.midY-b.midY) < height/3
}

func windowTextSample(_ lines: [[String: Any]], query: String, editorConfirmed: Bool = false) -> WindowTextSample {
    let labels = lines.compactMap { ($0["text"] as? String)?.trimmingCharacters(in:.whitespacesAndNewlines) }
    guard labels.count == lines.count, !query.isEmpty, lines.count < 500 else { return .invalid }
    guard !PracticeNode.sensitive(query), !loginRequired(labels) else { return .protected }
    // Passive toolbar verbs alone do not veto a read-only match in a pinned,
    // independently confirmed editor. Authentication prompts always stop it.
    if editorConfirmed {
        if labels.contains(where: {
            $0.range(of: #"密码|口令|验证码|授权|安全验证|password|passcode|verification code|one.time code"#,
                     options:[.caseInsensitive,.regularExpression]) != nil
        }) { return .protected }
    } else if labels.contains(where: PracticeNode.sensitive) { return .protected }

    let compact = query.replacingOccurrences(of:" ", with:"")
    guard !compact.isEmpty else { return .invalid }
    var result: WindowTextSample?
    for i in labels.indices {
        let value = labels[i]
        guard !value.isEmpty else { continue }
        let exact = value == query
        let spacing = !exact && value.replacingOccurrences(of:" ", with:"") == compact
        let split = i+1 < labels.count && !labels[i+1].isEmpty &&
            value + " " + labels[i+1] == query && neighbours(lines[i],lines[i+1])
        guard exact || spacing || split else { continue }
        guard result == nil else { return .ambiguous }
        guard let confidence = lines[i]["confidence"] as? Float, (0...1).contains(confidence) else { return .invalid }
        // Keep scanning after low confidence. A later duplicate invalidates both observations.
        if confidence < 0.5 { result = .low; continue }
        if split {
            guard let second = lines[i+1]["confidence"] as? Float, (0...1).contains(second) else { return .invalid }
            if second < 0.5 { result = .low; continue }
            result = .split
        } else if spacing {
            result = .spacing
        } else {
            result = confidence >= 0.92 ? .verified : .weak
        }
    }
    return result ?? (labels.allSatisfy(\.isEmpty) ? .empty : .missing)
}

func windowTextEvidence(_ lines: [[String: Any]], query: String, editorConfirmed: Bool = false) -> WindowTextEvidence {
    windowTextSample(lines,query:query,editorConfirmed:editorConfirmed).evidence
}

@MainActor
func confirmWindowText(_ sample: (CGFloat) async throws -> WindowTextEvidence) async throws -> Bool {
    for scale: CGFloat in [1, 1, 0.75] {
        switch try await sample(scale) {
        case .verified: return true
        case .reject: return false
        case .recheck: continue
        }
    }
    return false
}

func witnessedSample(_ lines: [[String:Any]], query: String, editorConfirmed: Bool,
                     witness: () throws -> Bool) rethrows -> WindowTextSample {
    let sample = windowTextSample(lines, query:query, editorConfirmed:editorConfirmed)
    if sample == .missing { return sample.withWitness(try witness()) }
    // Require agreement on a unique unmodified line. Spacing and split fragments
    // cannot recover a low score. Success still requires a new verified image.
    if sample == .low, lines.contains(where: { $0["text"] as? String == query }), try witness() {
        return .witnessedLow
    }
    return sample
}

@MainActor
func verifyVisibleText(_ request: HomeRequest, pid: pid_t, frame: CGRect, token: String,
                       query: String, recheck: () throws -> Void, editorConfirmed: Bool = false,
                       witness: () throws -> Bool = { false },
                       report: (String) -> Void = { _ in }) async throws -> Bool {
    var literal = false
    return try await confirmWindowText { scale in
        let lines = try await readWindowLines(request, pid: pid, frame: frame, liveToken: token,
                                              literalASCII: literal, relativeScale: scale, recheck: recheck)
        let sample = try witnessedSample(lines, query:query, editorConfirmed:editorConfirmed, witness:witness)
        report(sample.rawValue)
        literal = query.utf8.allSatisfy { $0 < 128 }
        return sample.evidence
    }
}
