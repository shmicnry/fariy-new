import AppKit
import ApplicationServices

// Only identities and focus metadata. Never read the other app's labels,
// titles, documents, values, descendants, or pixels.
struct PreparationFocus<Node> {
    var bundleID: String
    var pid: pid_t
    var window: Node
    var element: Node
    var modal: Bool?
    var role: String?
    var subrole: String?
}

extension HomeRequest {
    func canCheckOtherFocus(_ bundle: String) -> Bool {
        guard prepareProbe == true, requireIdle == true, action == "observe",
            bundle.caseInsensitiveCompare(bundleID) != .orderedSame
        else { return false }
        // Unknown applications and system UI cannot establish a safe absence.
        return [
            "com.apple.finder", "com.apple.Safari", "com.google.Chrome", "com.apple.Preview",
            "com.apple.iBooksX", "com.apple.TextEdit", "com.apple.Music", "com.apple.QuickTimePlayerX",
            "com.apple.TV", "org.videolan.vlc", "com.apple.Chess", "com.apple.calculator",
        ].contains(bundle)
    }

    func initialAbsence<Node>(
        _ first: PreparationFocus<Node>, _ second: PreparationFocus<Node>, equal: (Node, Node) -> Bool
    ) -> BridgeError {
        guard canCheckOtherFocus(first.bundleID), first.bundleID == second.bundleID,
            first.pid > 0, first.pid == second.pid,
            equal(first.window, second.window), equal(first.element, second.element),
            first.modal == false, second.modal == false,
            let role = first.role, role == second.role, first.subrole == second.subrole,
            ["AXWindow", "AXWebArea", "AXGroup", "AXScrollArea", "AXImage", "AXButton", "AXList",
             "AXTable", "AXOutline", "AXStaticText", "AXApplication"].contains(role),
            !unsafeVisualElement(role: role, subrole: first.subrole)
        else { return mismatch }
        return BridgeError(errorDescription: "target_not_frontmost")
    }

    @MainActor
    func confirmOtherApp(_ app: NSRunningApplication) async throws {
        func sample() throws -> PreparationFocus<AXUIElement> {
            guard let bundle = app.bundleIdentifier, canCheckOtherFocus(bundle),
                app.activationPolicy == .regular, app.isActive, app.isFinishedLaunching,
                !app.isHidden, !app.isTerminated,
                NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier
            else { throw mismatch }
            let front = try focusedElement(AXUIElementCreateSystemWide(), kAXFocusedApplicationAttribute)
            var owner: pid_t = 0
            guard AXUIElementGetPid(front, &owner) == .success, owner == app.processIdentifier else {
                throw mismatch
            }
            let window = try focusedElement(front, kAXFocusedWindowAttribute)
            let element = try focusedElement(front, kAXFocusedUIElementAttribute)
            for node in [window, element] {
                guard AXUIElementGetPid(node, &owner) == .success, owner == app.processIdentifier
                else { throw mismatch }
            }
            return PreparationFocus(
                bundleID: bundle, pid: owner, window: window, element: element,
                modal: attribute(window, kAXModalAttribute as CFString) as? Bool,
                role: textValue(attribute(element, kAXRoleAttribute as CFString)),
                subrole: textValue(attribute(element, kAXSubroleAttribute as CFString)))
        }
        let first = try sample()
        try await Task.sleep(for: .milliseconds(100))
        try checkIdle(desktopIdle())
        let second = try sample()
        try checkIdle(desktopIdle())
        guard app.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier
        else { throw mismatch }
        throw initialAbsence(first, second, equal: { CFEqual($0, $1) })
    }
}
