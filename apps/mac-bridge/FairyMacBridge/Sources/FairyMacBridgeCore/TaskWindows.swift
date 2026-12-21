import AppKit
import ApplicationServices
import CryptoKit

// Directly launched executables can lack an NSWorkspace launchDate. Use one
// source consistently even when Launch Services learns about the process later.
func processStart(_ pid: pid_t) -> Date? {
    var info = proc_bsdinfo()
    let length = Int32(MemoryLayout.size(ofValue:info))
    guard pid > 0, proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, length) == length,
          info.pbi_pid == UInt32(pid), info.pbi_uid == getuid(), info.pbi_start_tvsec > 0 else { return nil }
    return Date(timeIntervalSince1970:Double(info.pbi_start_tvsec) + Double(info.pbi_start_tvusec)/1_000_000)
}

// Only the in-memory owner of both launches can supply a pair of observations.
// A title is an extra change detector, never a locator or a returned field.
struct WindowSeal: Codable, Equatable {
    let pid: pid_t
    let bundle, path, window, stamp: String

    func require(live: WindowSeal) throws {
        guard self == live else { throw BridgeError(errorDescription:"document_mismatch") }
    }

    func matches(pid: pid_t, bundle: String, path: String, token: String?) -> Bool {
        self.pid == pid && pid > 0 && self.bundle == bundle && self.path == path &&
            window == token && window.hasPrefix("\(pid):") && stamp.count == 64
    }
}

func practiceBundle(_ id: String) -> Bool {
    mayInspectTree(id) && !["com.apple.terminal","com.apple.scripteditor2","com.apple.automator",
        "com.apple.systempreferences","com.apple.keychainaccess","com.apple.passwords"].contains(id.lowercased())
}

// A per-launch random basename supplied only for a disposable local file.
// Never accept a substring, a relative path or a remote reference as its identity.
struct TaskDocumentTag: Decodable {
    private let name: String

    init(from decoder: Decoder) throws {
        name = try decoder.singleValueContainer().decode(String.self)
        guard name.range(of:#"\AFairy-[a-f0-9]{24}\.[a-z0-9]{1,16}\z"#, options:.regularExpression) != nil
        else { throw BridgeError(errorDescription:"document_mismatch") }
    }

    func require(title: String, reference: String, handle: String?) throws {
        if !reference.isEmpty {
            guard let file = URL(string:reference), file.isFileURL, (file.host ?? "").isEmpty,
                  file.path.hasPrefix("/"), file.lastPathComponent == name,
                  file.query == nil, file.fragment == nil, handle != nil
            else { throw BridgeError(errorDescription:"document_mismatch") }
            return
        }
        // Some standard document windows expose only the title. Permit the exact
        // name or a separate title component, never a match inside a path.
        guard title == name || [" — "," – "," - "].contains(where:{ title.hasPrefix(name + $0) })
        else { throw BridgeError(errorDescription:"window_pending") }
    }
}

func requireWindowCount(_ count: Int, pinning: Bool) throws {
    if pinning && count == 0 { throw BridgeError(errorDescription:"window_pending") }
    guard count == 1 else { throw BridgeError(errorDescription:"unsafe_focus") }
}

@MainActor
func inspectTaskWindow(_ pid: pid_t, _ bundle: String, _ path: String, active: Bool,
                       pinning: Bool = false, documentTag: TaskDocumentTag? = nil)
    throws -> (NSRunningApplication, AXUIElement, WindowSeal) {
    guard desktopIdle(), pid > 0, practiceBundle(bundle),
          let app = NSRunningApplication(processIdentifier: pid), !app.isTerminated,
          app.bundleIdentifier == bundle, app.bundleURL?.resolvingSymlinksInPath().path == path,
          let launch = processStart(pid), !app.isHidden,
          !active || (app.isActive && NSWorkspace.shared.frontmostApplication?.processIdentifier == pid)
    else { throw mismatch }
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.5)
    var owner: pid_t = 0
    guard let windows = attribute(root,kAXWindowsAttribute as CFString) as? [AXUIElement]
    else { throw BridgeError(errorDescription:"unsafe_focus") }
    try requireWindowCount(windows.count,pinning:pinning)
    guard let win = windows.first, AXUIElementGetPid(win,&owner) == .success, owner == pid,
          standardDocumentWindow(win) else { throw BridgeError(errorDescription:"unsafe_focus") }
    let title = attribute(win,kAXTitleAttribute as CFString) as? String ?? ""
    if active { guard CFEqual(win,try focusedElement(root,kAXFocusedWindowAttribute)) else { throw mismatch } }
    let request = HomeRequest(activity:"desktop",action:"observe",bundleID:bundle)
    let token = try activeWindowToken(request,pid:pid,window:win)
    guard processStart(pid) == launch else { throw mismatch }
    let ref = attribute(win,kAXDocumentAttribute as CFString) as? String ?? ""
    let handle = documentHandle(ref,pid:pid,launched:launch)
    try documentTag?.require(title:title, reference:ref, handle:handle)
    guard !title.isEmpty else {
        throw BridgeError(errorDescription:pinning ? "window_pending" : "unsafe_focus")
    }
    let identity = [String(launch.timeIntervalSince1970),title,ref,handle ?? ""]
    let stamp = SHA256.hash(data:try JSONEncoder().encode(identity)).map { String(format:"%02x",$0) }.joined()
    return (app,win,WindowSeal(pid:pid,bundle:bundle,path:path,window:token,stamp:stamp))
}

@MainActor
func taskWindow(_ op: PracticeRequest) async throws -> [String:Any] {
    guard let pid = op.expectedPID, op.target == nil, op.document == nil else { throw mismatch }
    let pin = op.action == "pin"
    let switching = op.action == "resume"
    if pin {
        guard op.seal == nil, op.window == nil else { throw mismatch }
    } else {
        guard op.seal?.matches(pid:pid,bundle:op.bundle,path:op.path,token:op.window) == true else { throw mismatch }
    }
    func checked(_ seal: WindowSeal, active: Bool = true) throws -> (NSRunningApplication,AXUIElement) {
        let (app,win,current) = try inspectTaskWindow(seal.pid,seal.bundle,seal.path,active:active)
        try seal.require(live:current)
        return (app,win)
    }
    if switching {
        guard let peer = op.peer, let target = op.seal, peer.pid != pid else { throw mismatch }
        _ = try checked(peer)
        let (app,_) = try checked(target,active:false)
        _ = try checked(peer)
        guard desktopIdle(), app.activate(options:[]) else { throw mismatch }
        for _ in 0..<20 {
            guard desktopIdle(), let current = NSWorkspace.shared.frontmostApplication?.processIdentifier,
                  current == pid || current == peer.pid else { throw mismatch }
            if current == pid && app.isActive { break }
            try await Task.sleep(nanoseconds:50_000_000)
        }
    }
    let (_,win,seal) = try inspectTaskWindow(pid,op.bundle,op.path,active:true,pinning:pin,documentTag:op.documentTag)
    guard pin || op.seal == seal else { throw BridgeError(errorDescription:"document_mismatch") }
    let frame = try bounds(win)
    if op.action == "verify" {
        guard let query = op.query, (2...80).contains(query.count), !PracticeNode.sensitive(query),
              CGPreflightScreenCaptureAccess() else { throw mismatch }
        let request = HomeRequest(activity:"desktop",action:"observe",bundleID:op.bundle)
        func recheck() throws {
            guard CGPreflightScreenCaptureAccess(), CFEqual(win,try checked(seal).1),
                  try bounds(win) == frame else { throw mismatch }
        }
        let field = editorWitness(pid:pid, window:win, query:query)
        var witnessNode: WindowWitness?
        func witness() throws -> Bool {
            try recheck()
            if field != nil { return true }
            guard let item = staticWitness(pid:pid, window:win, frame:frame, query:query) else { return false }
            if let previous = witnessNode, !CFEqual(previous.node,item.node) || previous.content != item.content { throw mismatch }
            witnessNode = item
            try recheck()
            return true
        }
        var samples: [String] = []
        let matched = try await verifyVisibleText(request,pid:pid,frame:frame,token:seal.window,query:query,
                                                  recheck:recheck, editorConfirmed:field != nil,
                                                  witness:witness, report: { samples.append($0) })
        try recheck()
        if witnessNode != nil, try !witness() { throw mismatch }
        if let field {
            guard let fresh = editorWitness(pid:pid,window:win,query:query), CFEqual(field.node,fresh.node), field.content == fresh.content else { throw mismatch }
        }
        return ["window":seal.window,"matched":matched,"samples":samples]
    }
    if op.action == "resize" {
        guard let width = op.width, width > 0, abs(CGFloat(width) - frame.width) <= 96 else { throw mismatch }
        var size = CGSize(width:CGFloat(width),height:frame.height)
        guard let value = AXValueCreate(.cgSize,&size), CFEqual(win,try checked(seal).1),
              try bounds(win) == frame, desktopIdle(),
              AXUIElementSetAttributeValue(win,kAXSizeAttribute as CFString,value) == .success
        else { throw BridgeError(errorDescription:"control_unsupported") }
        try await Task.sleep(nanoseconds:250_000_000)
        guard try bounds(checked(seal).1) == CGRect(origin:frame.origin,size:size) else { throw mismatch }
    }
    let current = try bounds(checked(seal).1)
    return ["window":seal.window,"seal":try JSONSerialization.jsonObject(with:JSONEncoder().encode(seal)),
            "width":Int(current.width),"height":Int(current.height)]
}

// Only inspect the pinned window. No control names, values or frames leave the bridge.
private typealias WindowWitness = (node: AXUIElement, content: String)
private func staticWitness(pid: pid_t, window: AXUIElement, frame: CGRect, query: String) -> WindowWitness? {
    var queue = [window]
    var found: WindowWitness?
    let start = ProcessInfo.processInfo.systemUptime
    var visited = 0
    while let element = queue.popLast() {
        visited += 1
        guard visited <= 180, ProcessInfo.processInfo.systemUptime - start < 0.8,
              let role = attribute(element,kAXRoleAttribute as CFString) as? String,
              !["AXSheet","AXDialog","AXAlert"].contains(role),
              attribute(element,kAXModalAttribute as CFString) as? Bool != true,
              attribute(element,kAXSubroleAttribute as CFString) as? String != kAXSecureTextFieldSubrole
        else { return nil }
        if role == kAXStaticTextRole, let value = attribute(element,kAXValueAttribute as CFString) as? String {
            guard !loginRequired([value]), !PracticeNode.sensitive(value) else { return nil }
            if supportsWindowRead(value,query) {
                var owner: pid_t = 0
                guard found == nil, AXUIElementGetPid(element,&owner) == .success, owner == pid,
                      let box = try? bounds(element), !box.isEmpty, frame.contains(box)
                else { return nil }
                found = (element,value)
            }
        }
        let descendants = children(element)
        guard descendants.count <= 100, queue.count + descendants.count <= 180 else { return nil }
        queue.append(contentsOf:descendants)
    }
    return found
}

// An AX witness only permits an optical reread of the same bound surface.
// The whole short buffer must stay unchanged and free of protected content.
func supportsWindowRead(_ content: String, _ query: String) -> Bool {
    guard !query.isEmpty, content.utf8.count <= 512, !query.contains(where: \.isNewline),
          !content.unicodeScalars.contains(where: {
              $0.properties.generalCategory == .format ||
              ($0.properties.generalCategory == .control && ![9, 10, 13].contains($0.value))
          }), !PracticeNode.sensitive(content), !loginRequired([content]) else { return false }
    return content.split(whereSeparator: \.isNewline)
        .filter { $0.trimmingCharacters(in:.whitespaces) == query }.count == 1
}

private func editorWitness(pid: pid_t, window: AXUIElement, query: String) -> WindowWitness? {
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root,0.5)
    var owner: pid_t = 0
    guard let field = try? focusedElement(root,kAXFocusedUIElementAttribute),
          AXUIElementGetPid(field,&owner) == .success, owner == pid,
          attribute(field,kAXRoleAttribute as CFString) as? String == kAXTextAreaRole,
          attribute(field,kAXSubroleAttribute as CFString) as? String != kAXSecureTextFieldSubrole,
          let parent = try? focusedElement(field,kAXWindowAttribute), CFEqual(parent,window),
          let content = attribute(field,kAXValueAttribute as CFString) as? String,
          supportsWindowRead(content,query) else { return nil }
    return (field,content)
}
