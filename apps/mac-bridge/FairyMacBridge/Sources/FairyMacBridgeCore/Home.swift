import AppKit
import ApplicationServices
import Foundation

enum HomeOperation: Equatable {
    case open, observe, scan, point, startPlayer
    case key(CGKeyCode)
    case button(String)
}

private let denied = BridgeError(errorDescription: "mac_home_action_denied")
let mismatch = BridgeError(errorDescription: "focus_mismatch")
private let unavailable = BridgeError(errorDescription: "home_source_unavailable")
private let accessibility = BridgeError(errorDescription: "accessibility_permission_required")

struct HomeRequest: Decodable {
    let activity: String
    let action: String
    let bundleID: String
    var path: String?
    var control: String?
    var appPath: String?
    var device: UInt64?
    var inode: UInt64?
    var postID: String?
    var expectedPID: pid_t?
    var requireIdle: Bool?
    var bindWindow: Bool?
    var expectedWindow: String?
    var visualState: Bool?
    var prepareProbe: Bool?

    enum CodingKeys: String, CodingKey {
        case activity, action, path, control, device, inode
        case bundleID = "bundle_id"
        case postID = "post_id"
        case expectedPID = "expected_pid"
        case appPath = "app_path"
        case requireIdle = "require_idle"
        case bindWindow = "bind_window"
        case expectedWindow = "expected_window"
        case visualState = "visual_state"
        case prepareProbe = "prepare_probe"
    }

    var calculatorScan: Bool {
        (visualState == true && action == "scan" || action == "point") && activity == "desktop" && bundleID == "com.apple.calculator"
    }

    var scanProof: String { calculatorScan ? "calculator_controls_observed" : "window_ocr_observed" }

    // Only fixed markers and AX roles may reach stderr. Keep the public error
    // on the last line for callers, never print labels, values or identifiers.
    func calculatorDiagnostic(_ stage: StaticString, role: String? = nil, subrole: String? = nil) {
        guard calculatorScan else { return }
        let diagnostic = calculatorMarker(stage, role: role, subrole: subrole)
        FileHandle.standardError.write(Data((diagnostic + "\n").utf8))
    }

    var needsWindowToken: Bool { bindWindow == true || visualState == true }

    private func validToken(_ token: String) -> Bool {
        let parts = token.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 2,
            let pid = pid_t(parts[0]), pid > 0, let id = CGWindowID(parts[1]), id > 0
        else { return false }
        return token == "\(pid):\(id)"
    }

    func canWaitForNavigation(_ code: String, elapsed: Duration) -> Bool {
        guard activity == "douyin", action == "open" else { return false }
        return (code == "focus_mismatch" && elapsed < .seconds(1))
            || (code == "document_mismatch" && elapsed < .seconds(4))
    }

    func response(
        _ proof: String, labels: [String], postID: String? = nil, windowToken: String? = nil,
        vision: VisualState? = nil
    ) throws -> [String: Any] {
        var result: [String: Any] = [
            "activity": activity, "action": action, "bundle_id": bundleID,
            "verification": proof, "focus_verified": true,
        ]
        if visualState == true {
            guard action == "scan", proof == scanProof, let vision, vision.activity == activity
            else { throw denied }
            result["observation"] = ""
            result["visual_state"] = vision.payload
        } else {
            result["observation"] = try observationSummary(labels)
            if let postID { result["post_id"] = postID }
        }
        if requireIdle == true { result["idle_guarded"] = true }
        if needsWindowToken {
            guard let windowToken, validToken(windowToken), expectedWindow == nil || expectedWindow == windowToken
            else { throw BridgeError(errorDescription: "document_mismatch") }
            result["window_token"] = windowToken
        }
        return result
    }

    // A native board can own the key window without a first responder. This
    // exception never permits posting a key, pressing a button or reading a browser.
    func allowsWindowRead(_ error: AXError, standard: Bool, sensitive: Bool) -> Bool {
        guard standard, !sensitive, error == .noValue || error == .attributeUnsupported else {
            return false
        }
        if calculatorScan { return true }
        switch (activity, bundleID, action) {
        case ("music", "com.apple.QuickTimePlayerX", "observe"),
            ("video", "com.apple.QuickTimePlayerX", "observe"),
            ("game", "com.apple.Chess", "observe"), ("game", "com.apple.Chess", "scan"),
            ("desktop", "com.apple.calculator", "observe"):
            return true
        default:
            return false
        }
    }

    // NSWorkspace has already verified the active PID, bundle and bundle URL.
    // Never override a conflicting system-wide answer or a missing permission.
    func acceptsAppFocus(
        _ error: AXError, pid: pid_t, owner: pid_t, frontmost: Bool?, main: Bool
    ) -> Bool {
        guard pid > 0, owner == pid else { return false }
        if error == .noValue {
            return visualState == true && action == "scan" && main && frontmost == true
        }
        guard error == .cannotComplete else { return false }
        if let frontmost { return frontmost }
        return main && (action == "observe" || action == "scan")
    }

    func operation(isGame: Bool = false) throws -> HomeOperation {
        guard !bundleID.isEmpty, control == nil || ["click", "point"].contains(action) else { throw denied }
        if prepareProbe == true {
            guard action == "observe", requireIdle == true, !needsWindowToken,
                activity == "douyin" || (activity == "desktop" && mayInspectTree(bundleID))
            else { throw denied }
        }
        if visualState == true {
            guard action == "scan", activity == "douyin" || activity == "game" || calculatorScan
            else { throw denied }
        }
        if bindWindow == true {
            guard activity == "douyin", ["open", "observe", "next"].contains(action),
                action != "next" || (expectedWindow != nil && postID != nil)
            else { throw denied }
        }
        if let expectedWindow {
            guard needsWindowToken, action != "open", validToken(expectedWindow)
            else { throw denied }
        }
        if let postID {
            guard activity == "douyin", ["open", "next"].contains(action), isPostID(postID) else { throw denied }
        }
        let extensions: [String]
        switch activity {
        case "douyin" where ["com.apple.Safari", "com.google.Chrome"].contains(bundleID):
            extensions = []
        case "read" where ["com.apple.Preview", "com.apple.iBooksX", "com.apple.TextEdit"].contains(bundleID):
            extensions = ["pdf", "epub", "txt", "md", "rtf", "docx"]
        case "music"
        where ["com.apple.Music", "com.apple.QuickTimePlayerX", "org.videolan.vlc"].contains(bundleID):
            extensions = ["mp3", "wav", "flac", "m4a", "aac", "aiff", "ogg"]
        case "video"
        where ["com.apple.QuickTimePlayerX", "com.apple.TV", "org.videolan.vlc"].contains(bundleID):
            extensions = ["mp4", "mov", "mkv", "m4v", "webm"]
        case "game" where isGame || bundleID == "com.apple.Chess":
            extensions = []
        case "desktop":
            extensions = []
        default:
            throw denied
        }
        if let path {
            guard ["open", "play_file"].contains(action), path.hasPrefix("/"),
                extensions.contains(URL(fileURLWithPath: path).pathExtension.lowercased())
            else {
                throw denied
            }
        }
        if action == "play_file" {
            guard bundleID == "com.apple.QuickTimePlayerX", ["music", "video"].contains(activity),
                appPath == nil, path != nil, device != nil, inode != nil, let expectedPID, expectedPID > 0
            else { throw denied }
            return .startPlayer
        }
        guard expectedPID == nil else { throw denied }
        switch (activity, action) {
        case (_, "open"): return .open
        case (_, "observe"): return .observe
        case ("game", "scan"), ("douyin", "scan"): return .scan
        case ("desktop", "scan") where calculatorScan: return .scan
        case ("douyin", "next"), ("game", "down"): return .key(125)
        case ("douyin", "previous"), ("game", "up"): return .key(126)
        case ("game", "left"): return .key(123)
        case ("game", "right"): return .key(124)
        case ("read", "next"): return .key(bundleID == "com.apple.iBooksX" ? 124 : 121)
        case ("read", "previous"): return .key(bundleID == "com.apple.iBooksX" ? 123 : 116)
        case ("douyin", "play_pause"), ("music", "play_pause"), ("video", "play_pause"):
            return .key(49)
        case ("desktop", "click"), ("desktop", "point"):
            guard bundleID == "com.apple.calculator", let control,
                ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", ".", "+", "-", "×", "÷", "=", "AC"].contains(
                    control)
            else { throw denied }
            if action == "point" {
                guard requireIdle == true else { throw denied }
                return .point
            }
            return .button(control)
        default: throw denied
        }
    }

    // Re-check the identity the server approved immediately before asking Launch Services.
    func launchURL() throws -> URL? {
        if activity == "douyin" {
            if let postID {
                guard isPostID(postID) else { throw denied }
                return URL(string: "https://www.douyin.com/video/" + postID)
            }
            return URL(string: "https://www.douyin.com/")
        }
        guard let path else { return nil }
        let url = URL(fileURLWithPath: path)
        guard url.resolvingSymlinksInPath().path == path,
            let info = try? FileManager.default.attributesOfItem(atPath: path),
            info[.type] as? FileAttributeType == .typeRegular,
            (info[.referenceCount] as? NSNumber)?.intValue == 1,
            let device, let inode,
            (info[.systemNumber] as? NSNumber)?.uint64Value == device,
            (info[.systemFileNumber] as? NSNumber)?.uint64Value == inode
        else { throw unavailable }
        return url
    }
}

func loginRequired(_ labels: [String]) -> Bool {
    let prompts = [
        "扫码登录", "扫描二维码登录", "验证码登录", "密码登录", "请先登录", "登录后继续",
        "登录后观看", "请完成验证", "安全验证", "拖动滑块", "sign in to continue", "log in to continue",
    ]
    return labels.contains { label in prompts.contains { label.localizedCaseInsensitiveContains($0) } }
}

struct HomeFocus: Equatable {
    let bundleID: String
    let pid: pid_t
    var document: String?
    var role: String?
    var excludedDisplay = false
    var secure = false
    var login = false
    var webURL: String?

    func validate(_ request: HomeRequest, expectedPID: pid_t, verifiedKeypad: Bool = false) throws {
        guard bundleID == request.bundleID, pid == expectedPID else { throw mismatch }
        if request.activity == "douyin" {
            let current = try feedID(document: document, webURL: webURL)
            if let expected = request.postID, current != expected {
                throw BridgeError(errorDescription: "document_mismatch")
            }
        }
        if login { throw BridgeError(errorDescription: "login_required") }
        if secure {
            request.calculatorDiagnostic("secure")
            throw BridgeError(errorDescription: "unsafe_focus")
        }
        if !["open", "observe", "click"].contains(request.action) {
            let safe = [
                "AXWindow", "AXWebArea", "AXGroup", "AXScrollArea", "AXImage",
                "AXList", "AXTable", "AXOutline", "AXStaticText", "AXApplication",
            ]
            let boardTile = request.action == "scan" && request.activity == "game"
                && bundleID == "com.apple.Chess" && role == "AXButton"
            let calculatorRead = request.calculatorScan && (
                role == "AXButton" || excludedDisplay || (role == "AXUnknown" && verifiedKeypad))
            if !safe.contains(role ?? "") && !boardTile && !calculatorRead
                && !(request.activity == "read" && role == "AXTextArea")
            {
                request.calculatorDiagnostic("focused_role", role: role)
                throw BridgeError(errorDescription: "unsafe_focus")
            }
        }
    }
}

func focusedElement(
    _ root: AXUIElement, _ key: String, corroborate: ((AXError) -> AXUIElement?)? = nil
) throws -> AXUIElement {
    var value: CFTypeRef?
    let error = AXUIElementCopyAttributeValue(root, key as CFString, &value)
    guard error == .success, let value, CFGetTypeID(value) == AXUIElementGetTypeID() else {
        // Only the fixed attribute name and OS code, never window titles or text.
        FileHandle.standardError.write(Data("focus: \(key) \(error.rawValue)\n".utf8))
        if let fallback = corroborate?(error) { return fallback }
        throw mismatch
    }
    return value as! AXUIElement
}

func matchesCalculatorControl(_ control: String, labels: [String]) -> Bool {
    let localized = [
        "+": ["加", "加号", "Add", "Plus"],
        "-": ["−", "减", "减号", "Subtract", "Minus"],
        "×": ["乘", "乘以", "Multiply"],
        "÷": ["除", "除以", "Divide"],
        ".": ["小数点", "Decimal point"],
        "=": ["等于", "Equals"],
        "AC": ["全部清除", "全清", "All Clear"],
    ]
    let allowed = [control] + (localized[control] ?? [])
    return labels.contains { label in allowed.contains { label.caseInsensitiveCompare($0) == .orderedSame } }
}

// Keep live AX identities local to one command. Compare both the document
// and focused element since tabs and inputs can change within a single PID.
struct InputTarget<Node> {
    var window: Node
    var element: Node
    var focus: HomeFocus
    var webArea: Node?
    var button: Node?
    var token: String?
    var controls: VisualControls?

    func verify(against fresh: Self, equal: (Node, Node) -> Bool) throws {
        func same(_ left: Node?, _ right: Node?) -> Bool {
            switch (left, right) {
            case (nil, nil): return true
            case let (a?, b?): return equal(a, b)
            default: return false
            }
        }
        guard token == fresh.token, focus.document == fresh.focus.document,
            focus.webURL == fresh.focus.webURL, same(webArea, fresh.webArea)
        else { throw BridgeError(errorDescription: "document_mismatch") }
        guard equal(window, fresh.window), equal(element, fresh.element),
            focus == fresh.focus, same(button, fresh.button)
        else { throw mismatch }
        guard controls == fresh.controls else { throw BridgeError(errorDescription: "unsafe_focus") }
    }

    func dispatch(
        against fresh: Self, equal: (Node, Node) -> Bool, check: () throws -> Void, perform: () -> Bool
    ) throws {
        try verify(against: fresh, equal: equal)
        try check()
        guard perform() else { throw BridgeError(errorDescription: "outcome_unknown") }
    }
}

func calculatorButton<Node>(_ matches: [Node], complete: Bool, eligible: (Node) -> Bool) throws -> Node {
    guard complete, matches.count == 1, let button = matches.first, eligible(button)
    else { throw BridgeError(errorDescription: "mac_home_control_unavailable") }
    return button
}

private func buttonLabels(_ element: AXUIElement) -> [String] {
    [kAXTitleAttribute, kAXDescriptionAttribute].compactMap {
        textValue(attribute(element, $0 as CFString))
    }
}

private struct WindowContent {
    var target: InputTarget<AXUIElement>?
    var labels: [String] = []
    var buttons: [AXUIElement] = []
    var enabledButtons: [[String]] = []
    var chessSquares = Set<AXUIElement>()
    var calculatorDisplays: [AXUIElement] = []
    var truncated = false
    var webArea: AXUIElement?
    var ambiguousPage = false
    var sensitive = false
    var postID: String?

    // Read static labels only. Never export editable values, another browser tab,
    // the system-wide tree, or any chat content from a general-purpose app.
    mutating func inspect(_ window: AXUIElement, request: HomeRequest) throws {
        guard request.activity != "desktop" || request.bundleID == "com.apple.calculator" else { return }
        let visual = request.visualState == true || request.action == "point"
        let budget = visual ? 512 : 240
        var visited = Set<AXUIElement>()
        var queue = [(window, false)]
        var index = 0
        while index < queue.count && index < budget {
            let (element, inWebArea) = queue[index]
            index += 1
            if request.calculatorScan, !visited.insert(element).inserted { continue }
            let role = textValue(attribute(element, kAXRoleAttribute as CFString))
            if visual {
                let subrole = textValue(attribute(element, kAXSubroleAttribute as CFString))
                // A Calculator display can be an AX text control. Exclude its entire
                // subtree. This mode never captures pixels, reads values or posts input.
                if request.calculatorScan, role == "AXTextField" || role == "AXTextArea",
                    subrole == nil || subrole == "" || subrole == "AXStandardTextField",
                    let owner = attribute(element, kAXWindowAttribute as CFString), CFEqual(window, owner)
                {
                    calculatorDisplays.append(element)
                    continue
                }
                if role == "AXTextField", subrole == "AXSearchField", request.activity == "douyin", inWebArea,
                    let owner = attribute(element, kAXWindowAttribute as CFString),
                    request.maySkipSearchField(
                        inPage: inWebArea, sameWindow: CFEqual(window, owner), role: role, subrole: subrole,
                        focused: attribute(element, kAXFocusedAttribute as CFString) as? Bool,
                        characters: attribute(element, kAXNumberOfCharactersAttribute as CFString) as? Int)
                {
                    continue
                }
                guard role != nil, !unsafeVisualElement(role: role, subrole: subrole) else {
                    request.calculatorDiagnostic("blocked_role", role: role, subrole: subrole)
                    throw BridgeError(errorDescription: "unsafe_focus")
                }
            }
            if ["AXSheet", "AXDialog", "AXTextField", "AXTextArea", "AXComboBox"].contains(role) {
                sensitive = true
            }
            if ["AXTextField", "AXTextArea", "AXComboBox", "AXToolbar", "AXMenuBar"].contains(role) {
                continue
            }
            let web = inWebArea || role == "AXWebArea"
            if role == "AXWebArea" && !inWebArea {
                guard webArea == nil else {
                    ambiguousPage = true
                    continue
                }
                webArea = element
            }
            if request.activity != "douyin" || web {
                if !request.calculatorScan, role == "AXStaticText",
                    let text = textValue(attribute(element, kAXValueAttribute as CFString))
                {
                    labels.append(String(text.prefix(160)))
                } else if role == "AXButton" {
                    let names = buttonLabels(element)
                    labels += names.map { String($0.prefix(80)) }
                    if visual, attribute(element, kAXEnabledAttribute as CFString) as? Bool == true,
                        let owner = attribute(element, kAXWindowAttribute as CFString), CFEqual(owner, window)
                    {
                        enabledButtons.append(names)
                        if request.bundleID == "com.apple.Chess", request.activity == "game",
                            attribute(element, kAXSubroleAttribute as CFString) == nil
                        {
                            chessSquares.insert(element)
                        }
                    }
                    if let control = request.control, matchesCalculatorControl(control, labels: names) {
                        buttons.append(element)
                    }
                }
            }
            let items = children(element)
            let limit = min(visual ? 200 : 60, budget - queue.count)
            if items.count > limit { truncated = true }
            queue += items.prefix(limit).map { ($0, web) }
        }
    }
}

private func checkActiveApp(_ request: HomeRequest, pid: pid_t, appURL: URL) throws {
    guard let app = NSWorkspace.shared.frontmostApplication, app.isActive,
        app.processIdentifier == pid, app.bundleIdentifier == request.bundleID,
        app.bundleURL?.resolvingSymlinksInPath() == appURL.resolvingSymlinksInPath()
    else { throw mismatch }
    if request.action != "open" || request.activity == "douyin" {
        let system = AXUIElementCreateSystemWide()
        if request.visualState == true { AXUIElementSetMessagingTimeout(system, 0.4) }
        let front = try focusedElement(system, kAXFocusedApplicationAttribute) {
            error in
            guard error == .cannotComplete || (request.visualState == true && error == .noValue)
            else { return nil }
            let target = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(target, 0.4)
            var owner: pid_t = 0
            guard let window = try? focusedElement(target, kAXFocusedWindowAttribute),
                AXUIElementGetPid(window, &owner) == .success
            else { return nil }
            let frontmost = attribute(target, kAXFrontmostAttribute as CFString) as? Bool
            let main = attribute(window, kAXMainAttribute as CFString) as? Bool == true
            guard request.acceptsAppFocus(
                error, pid: pid, owner: owner, frontmost: frontmost, main: main),
                app.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid
            else { return nil }
            return target
        }
        var activePID: pid_t = 0
        guard AXUIElementGetPid(front, &activePID) == .success, activePID == pid else { throw mismatch }
    }
}

@MainActor
private func inspect(_ request: HomeRequest, pid: pid_t, appURL: URL) throws -> WindowContent {
    try request.checkIdle(desktopIdle())
    try checkActiveApp(request, pid: pid, appURL: appURL)
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.4)
    let window = try focusedElement(root, kAXFocusedWindowAttribute)
    var windowPID: pid_t = 0
    guard AXUIElementGetPid(window, &windowPID) == .success, windowPID == pid else { throw mismatch }
    if request.calculatorScan {
        guard textValue(attribute(window, kAXSubroleAttribute as CFString)) == "AXStandardWindow",
            attribute(window, kAXModalAttribute as CFString) as? Bool == false
        else {
            request.calculatorDiagnostic("window")
            throw BridgeError(errorDescription: "unsafe_focus")
        }
    }
    var content = WindowContent()
    try content.inspect(window, request: request)
    // Re-read the focused window, element and document after traversing the tree.
    guard CFEqual(window, try focusedElement(root, kAXFocusedWindowAttribute)) else { throw mismatch }
    let focused = try focusedElement(root, kAXFocusedUIElementAttribute) { error in
        let standard =
            textValue(attribute(window, kAXRoleAttribute as CFString)) == "AXWindow"
            && textValue(attribute(window, kAXSubroleAttribute as CFString)) == "AXStandardWindow"
            && (attribute(window, kAXModalAttribute as CFString) as? Bool) == false
        return request.allowsWindowRead(error, standard: standard, sensitive: content.sensitive)
            ? window : nil
    }
    let role = textValue(attribute(focused, kAXRoleAttribute as CFString))
    let excludedDisplay = request.calculatorScan && content.calculatorDisplays.contains { CFEqual($0, focused) }
    let secure =
        textValue(attribute(focused, kAXSubroleAttribute as CFString)) == "AXSecureTextField"
        || attribute(window, kAXModalAttribute as CFString) as? Bool == true
    let rawDocument = attribute(window, kAXDocumentAttribute as CFString)
    let document = (rawDocument as? URL)?.absoluteString ?? textValue(rawDocument)
    if request.activity == "douyin", content.ambiguousPage {
        throw BridgeError(errorDescription: "document_mismatch")
    }
    var webURL: String?
    if request.activity == "douyin", let page = content.webArea {
        let url = attribute(page, kAXURLAttribute as CFString)
        webURL = (url as? URL)?.absoluteString ?? textValue(url)
        if role == "AXWebArea" && !CFEqual(page, focused) {
            throw BridgeError(errorDescription: "document_mismatch")
        }
    }
    let focus = HomeFocus(
        bundleID: request.bundleID, pid: pid, document: document,
        role: role, excludedDisplay: excludedDisplay, secure: secure, login: loginRequired(content.labels),
        webURL: webURL)
    if request.activity == "douyin" {
        content.postID = try feedID(document: document, webURL: webURL)
    }
    var controls: VisualControls?
    if request.visualState == true || request.action == "point" {
        guard !content.ambiguousPage else { throw BridgeError(errorDescription: "document_mismatch") }
        guard !content.truncated, !content.sensitive else {
            request.calculatorDiagnostic("incomplete")
            throw BridgeError(errorDescription: "unsafe_focus")
        }
        controls = try VisualControls(
            activity: request.activity, labels: content.labels, buttons: content.enabledButtons,
            chessSquares: content.chessSquares.count)
    }
    // On some SwiftUI Calculator windows the first responder is AXUnknown.
    // Allow a read of the verified keypad only. Never use this for input or pixels.
    var verifiedKeypad = false
    if request.calculatorScan, role == "AXUnknown" {
        var owner: pid_t = 0
        let subrole = textValue(attribute(focused, kAXSubroleAttribute as CFString))
        let parent = attribute(focused, kAXWindowAttribute as CFString)
        guard AXUIElementGetPid(focused, &owner) == .success, owner == pid,
            !unsafeVisualElement(role: role, subrole: subrole),
            parent.map({ CFEqual($0, window) }) ?? true,
            CFEqual(window, try focusedElement(root, kAXFocusedWindowAttribute))
        else {
            request.calculatorDiagnostic("focus_owner", role: role, subrole: subrole)
            throw mismatch
        }
        verifiedKeypad = controls?.names.contains("keypad") == true
        if !verifiedKeypad {
            let count = content.enabledButtons.count
            FileHandle.standardError.write(Data("calculator: incomplete_keypad buttons=\(count)\n".utf8))
        }
    }
    try focus.validate(request, expectedPID: pid, verifiedKeypad: verifiedKeypad)
    let token = request.needsWindowToken ? try activeWindowToken(request, pid: pid, window: window) : nil
    var button: AXUIElement?
    if let control = request.control {
        button = try calculatorButton(content.buttons, complete: !content.truncated) { item in
            guard let parent = attribute(item, kAXWindowAttribute as CFString), CFEqual(parent, window),
                textValue(attribute(item, kAXRoleAttribute as CFString)) == "AXButton",
                attribute(item, kAXEnabledAttribute as CFString) as? Bool == true
            else { return false }
            return matchesCalculatorControl(control, labels: buttonLabels(item))
        }
    }
    guard CFEqual(window, try focusedElement(root, kAXFocusedWindowAttribute)) else { throw mismatch }
    if !["open", "observe", "scan", "point"].contains(request.action) {
        guard CFEqual(focused, try focusedElement(root, kAXFocusedUIElementAttribute)) else { throw mismatch }
    }
    content.target = InputTarget(window: window, element: focused, focus: focus,
                                 webArea: content.webArea, button: button, token: token, controls: controls)
    try checkActiveApp(request, pid: pid, appURL: appURL)
    try request.checkIdle(desktopIdle())
    return content
}

// Account for AX waits and changes to the current foreground during the
// final round trip. A permit may expire while a focus probe is blocked.
func withLivePermit<T>(
    _ phase: String, permit: ((String) throws -> ContinuousClock.Instant)?,
    now: () -> ContinuousClock.Instant = { .now }, check: () throws -> T
) throws -> T {
    guard let permit else { return try check() }
    let expires = try permit(phase)
    let stopped = BridgeError(errorDescription: "desktop_interrupted")
    guard now() < expires else { throw stopped }
    let value = try check()
    guard now() < expires else { throw stopped }
    return value
}

@MainActor
private func launch(_ request: HomeRequest, appURL: URL, authorize: () throws -> Void) async throws -> pid_t {
    let config = NSWorkspace.OpenConfiguration()
    config.activates = true
    let url = try request.launchURL()
    let launched: NSRunningApplication
    try authorize()
    do {
        if let url {
            launched = try await NSWorkspace.shared.open(
                [url], withApplicationAt: appURL, configuration: config)
        } else {
            launched = try await NSWorkspace.shared.openApplication(at: appURL, configuration: config)
        }
    } catch {
        throw BridgeError(errorDescription: "application_launch_failed")
    }
    let deadline = ContinuousClock.now.advanced(by: .seconds(4))
    while !launched.isActive && ContinuousClock.now < deadline {
        try request.checkIdle(desktopIdle())
        try await Task.sleep(for: .milliseconds(50))
    }
    return launched.processIdentifier
}

@MainActor
public func homeAction(
    _ input: Data, permit: ((String) throws -> ContinuousClock.Instant)? = nil
) async throws -> [String: Any] {
    guard input.count <= 32768, let request = try? JSONDecoder().decode(HomeRequest.self, from: input)
    else { throw denied }
    guard request.action != "point" || permit != nil else { throw denied }
    try withLivePermit("read", permit: permit) {}
    let explicit = request.appPath.map { URL(fileURLWithPath: $0, isDirectory: true) }
    guard let url = explicit ?? NSWorkspace.shared.urlForApplication(withBundleIdentifier: request.bundleID),
        let bundle = Bundle(url: url), bundle.bundleIdentifier == request.bundleID
    else { throw BridgeError(errorDescription: "application_not_found") }
    if request.calculatorScan,
        url.resolvingSymlinksInPath().path != "/System/Applications/Calculator.app"
    { throw denied }
    let category = bundle.object(forInfoDictionaryKey: "LSApplicationCategoryType") as? String ?? ""
    let operation = try request.operation(
        isGame: category.hasPrefix("public.app-category.")
            && (category.hasSuffix("-games") || category == "public.app-category.games"))
    try connectWindowServer()
    // Preserve the very first foreground identity. A later loss of focus
    // during normal observation must never authorize a launch.
    let initial = request.prepareProbe == true ? NSWorkspace.shared.frontmostApplication : nil
    try request.checkIdle(desktopIdle())
    if operation != .open || request.activity == "douyin" {
        guard AXIsProcessTrusted() else { throw accessibility }
    }
    let pid: pid_t
    if operation == .open {
        pid = try await launch(request, appURL: url) {
            try withLivePermit("dispatch", permit: permit) { try request.checkIdle(desktopIdle()) }
        }
    } else {
        guard let active = NSWorkspace.shared.frontmostApplication else { throw mismatch }
        if request.prepareProbe == true {
            guard let initial, initial.processIdentifier == active.processIdentifier,
                initial.bundleIdentifier == active.bundleIdentifier, initial.isActive
            else { throw mismatch }
            if active.bundleIdentifier != request.bundleID {
                try await request.confirmOtherApp(active)
            }
        }
        pid = active.processIdentifier
    }
    var content = WindowContent()
    if operation == .open && request.activity == "douyin" {
        // Launch only once. AX can lag behind activation or still show the
        // previous tab. Only read again, never try to reclaim focus.
        let start = ContinuousClock.now
        while true {
            do {
                content = try withLivePermit("read", permit: permit) {
                    try inspect(request, pid: pid, appURL: url)
                }
                break
            } catch where request.canWaitForNavigation(
                error.localizedDescription, elapsed: start.duration(to: .now))
            {
                try await Task.sleep(for: .milliseconds(200))
            }
        }
    } else if operation == .open || operation == .scan || operation == .startPlayer {
        try checkActiveApp(request, pid: pid, appURL: url)
    } else {
        content = try inspect(request, pid: pid, appURL: url)
    }
    func dispatch(_ perform: (InputTarget<AXUIElement>) -> Bool) throws {
        guard let initial = content.target,
            let fresh = try inspect(request, pid: pid, appURL: url).target
        else { throw mismatch }
        try initial.dispatch(against: fresh, equal: { CFEqual($0, $1) }, check: {
            try withLivePermit("dispatch", permit: permit) {
                try checkActiveApp(request, pid: pid, appURL: url)
                try request.checkIdle(desktopIdle())
            }
        }) { perform(fresh) }
    }
    let proof: String
    switch operation {
    case .startPlayer:
        guard let path = request.path, request.expectedPID == pid else { throw mismatch }
        try pressPlay(pid: pid, path: path) {
            try checkActiveApp(request, pid: pid, appURL: url)
            _ = try request.launchURL()
            try withLivePermit("dispatch", permit: permit) {
                try request.checkIdle(desktopIdle())
            }
        }
        proof = "button_pressed"
    case .open: proof = "foreground_verified"
    case .observe: proof = "foreground_observed"
    case .scan:
        let scan = try await scanWindow(request, pid: pid) {
            try withLivePermit("read", permit: permit) {
                guard let target = try inspect(request, pid: pid, appURL: url).target else { throw mismatch }
                return target
            }
        }
        try request.checkIdle(desktopIdle())
        return try request.response(
            request.scanProof, labels: scan.labels, windowToken: scan.token, vision: scan.vision)
    case .point:
        guard let initial = content.target else { throw mismatch }
        try await showMarker(initial) {
            try withLivePermit("read", permit: permit) {
                guard let target = try inspect(request, pid: pid, appURL: url).target else { throw mismatch }
                return target
            }
        }
        try withLivePermit("read", permit: permit) {}
        return try request.response("button_highlighted", labels: [])
    case .button:
        try dispatch { target in
            guard let button = target.button else { return false }
            return AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
        }
        proof = "button_pressed"
    case .key(let key):
        guard CGPreflightPostEventAccess() else { throw accessibility }
        guard let down = CGEvent(keyboardEventSource: nil, virtualKey: key, keyDown: true),
            let up = CGEvent(keyboardEventSource: nil, virtualKey: key, keyDown: false)
        else { throw BridgeError(errorDescription: "mac_home_input_failed") }
        down.flags = []
        up.flags = []
        try dispatch { _ in
            down.postToPid(pid)
            up.postToPid(pid)
            return true
        }
        proof = "input_posted_effect_unverified"
    }
    if operation != .open && operation != .observe && operation != .scan && operation != .startPlayer {
        do {
            try await Task.sleep(for: .milliseconds(250))
            // A guarded "next" requires the old post before input. The new ID
            // is sampled separately by the caller, never inferred from a key.
            try withLivePermit("read", permit: permit) {}
            var afterRequest = request
            afterRequest.postID = nil
            afterRequest.control = nil
            let after = try inspect(afterRequest, pid: pid, appURL: url)
            guard let beforeWindow = content.target, let afterWindow = after.target,
                CFEqual(beforeWindow.window, afterWindow.window), beforeWindow.token == afterWindow.token
            else { throw mismatch }
            content = after
        } catch {
            // An event already left this process. Do not signal a safe retry.
            throw BridgeError(errorDescription: "outcome_unknown")
        }
    }
    let dispatched = operation != .open && operation != .observe && operation != .scan
    try request.checkIdle(desktopIdle(), dispatched: dispatched)
    return try request.response(proof, labels: content.labels, postID: content.postID, windowToken: content.target?.token)
}
