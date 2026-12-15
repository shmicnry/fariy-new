import ApplicationServices
import Foundation

private let unsafePlayer = BridgeError(errorDescription: "unsafe_focus")
private let wrongFile = BridgeError(errorDescription: "document_mismatch")
private let noControl = BridgeError(errorDescription: "mac_home_control_unavailable")

func matchesPlayerDocument(_ path: String, document: String?, title: String?) -> Bool {
    if let document {
        let checked = playerDocument(document)
        if checked.hasPrefix("/") { return checked == path }
        guard !checked.isEmpty, let url = URLComponents(string: checked) else { return false }
        return url.path == path
    }
    // The server has already rejected an ambiguous basename. Unlike an
    // observation, an action requires the extension too.
    return title == URL(fileURLWithPath: path).lastPathComponent
}

func isPlayControl(_ role: String, _ label: String, _ value: Int?) -> Bool {
    let name = label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if role == "AXButton" { return ["播放", "play"].contains(name) }
    return role == "AXCheckBox" && ["播放/暂停", "play/pause"].contains(name) && value == 0
}

// The only target is the play control of the already-opened media file.
// Do not send space or any other key to an unknown first responder.
func pressPlay(pid: pid_t, path: String, validate: () throws -> Void) throws {
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.4)
    func text(_ element: AXUIElement, _ name: String) -> String {
        textValue(attribute(element, name as CFString)) ?? ""
    }
    func window() throws -> AXUIElement {
        guard let windows = attribute(root, kAXWindowsAttribute as CFString) as? [AXUIElement],
            windows.count == 1, let item = windows.first,
            let current = attribute(root, kAXFocusedWindowAttribute as CFString),
            CFGetTypeID(current) == AXUIElementGetTypeID(), CFEqual(item, current),
            text(item, kAXSubroleAttribute) == "AXStandardWindow",
            attribute(item, kAXMainAttribute as CFString) as? Bool == true,
            attribute(item, kAXModalAttribute as CFString) as? Bool == false
        else { throw unsafePlayer }
        let raw = attribute(item, kAXDocumentAttribute as CFString)
        let doc = raw.map { ($0 as? URL)?.absoluteString ?? textValue($0) ?? "" }
        guard matchesPlayerDocument(path, document: doc, title: text(item, kAXTitleAttribute))
        else { throw wrongFile }
        return item
    }
    func eligible(_ item: AXUIElement) -> Bool {
        let role = text(item, kAXRoleAttribute)
        guard role == "AXCheckBox" || role == "AXButton",
            attribute(item, kAXEnabledAttribute as CFString) as? Bool == true
        else { return false }
        let value = (attribute(item, kAXValueAttribute as CFString) as? NSNumber)?.intValue
        let label = text(item, kAXDescriptionAttribute)
        return isPlayControl(role, label.isEmpty ? text(item, kAXTitleAttribute) : label, value)
    }
    let expected = try window()
    var candidates: [AXUIElement] = []
    var pending = [expected]
    var count = 0
    while let item = pending.popLast() {
        count += 1
        if count > 240 { throw unsafePlayer }
        if ["AXSheet", "AXDialog", "AXTextField", "AXTextArea", "AXComboBox"].contains(
            text(item, kAXRoleAttribute))
        { throw unsafePlayer }
        if eligible(item) { candidates.append(item) }
        pending.append(contentsOf: children(item))
    }
    guard candidates.count == 1, let button = candidates.first else { throw noControl }
    guard CFEqual(expected, try window()), eligible(button),
        let parent = attribute(button, kAXWindowAttribute as CFString),
        CFEqual(expected, parent)
    else { throw unsafePlayer }
    try validate()
    guard AXUIElementPerformAction(button, kAXPressAction as CFString) == .success else {
        throw BridgeError(errorDescription: "outcome_unknown")
    }
}
