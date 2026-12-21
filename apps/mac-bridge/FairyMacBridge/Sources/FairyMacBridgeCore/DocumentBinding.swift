import AppKit
import ApplicationServices
import CryptoKit

// Re-read file metadata instead of trusting a cached URL, window title or position.
// This handle never leaves the current practice session. Never read file contents.
func documentHandle(_ reference: String?, pid: pid_t, launched: Date?) -> String? {
    guard let reference, let url = URL(string: reference), url.isFileURL,
          (url.host ?? "").isEmpty, url.query == nil, url.fragment == nil, let launched else { return nil }
    var info = stat()
    guard lstat(url.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG else { return nil }
    let fields = [String(pid),String(launched.timeIntervalSince1970),String(info.st_dev),
                  String(info.st_ino),String(info.st_birthtimespec.tv_sec),String(info.st_birthtimespec.tv_nsec),
                  String(info.st_mtimespec.tv_sec),String(info.st_mtimespec.tv_nsec),String(info.st_size),url.path]
    return SHA256.hash(data: Data(fields.joined(separator:"\u{0}").utf8)).map { String(format:"%02x",$0) }.joined()
}

func standardDocumentWindow(_ win: AXUIElement) -> Bool {
    attribute(win,kAXSubroleAttribute as CFString) as? String == kAXStandardWindowSubrole &&
        attribute(win,kAXModalAttribute as CFString) as? Bool != true &&
        attribute(win,kAXMinimizedAttribute as CFString) as? Bool != true &&
        !children(win).contains { attribute($0,kAXRoleAttribute as CFString) as? String == kAXSheetRole }
}

func documentHandle(_ win: AXUIElement, _ app: NSRunningApplication) -> String? {
    var owner: pid_t = 0
    guard AXUIElementGetPid(win,&owner) == .success, owner == app.processIdentifier else { return nil }
    return documentHandle(attribute(win,kAXDocumentAttribute as CFString) as? String,
                          pid:owner, launched:processStart(owner) ?? app.launchDate)
}

@MainActor
func locateDocument(_ key: String, root: AXUIElement, app: NSRunningApplication) async throws -> AXUIElement {
    func unique() throws -> AXUIElement {
        guard desktopIdle(), app.isActive, !app.isTerminated,
              NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier,
              standardDocumentWindow(try focusedElement(root,kAXFocusedWindowAttribute)),
              let windows = attribute(root,kAXWindowsAttribute as CFString) as? [AXUIElement],
              windows.count <= 32 else { throw mismatch }
        let matches = windows.filter { documentHandle($0,app) == key }
        guard matches.count == 1, standardDocumentWindow(matches[0]) else { throw mismatch }
        return matches[0]
    }
    let win = try unique()
    if !CFEqual(win,try focusedElement(root,kAXFocusedWindowAttribute)) {
        guard CFEqual(win,try unique()),
              AXUIElementPerformAction(win,kAXRaiseAction as CFString) == .success else { throw mismatch }
        for _ in 0..<10 {
            if CFEqual(win,try focusedElement(root,kAXFocusedWindowAttribute)) { break }
            try await Task.sleep(nanoseconds:50_000_000)
        }
    }
    guard CFEqual(win,try unique()), CFEqual(win,try focusedElement(root,kAXFocusedWindowAttribute)) else { throw mismatch }
    return win
}
