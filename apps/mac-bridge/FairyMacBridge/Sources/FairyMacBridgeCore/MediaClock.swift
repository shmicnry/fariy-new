import ApplicationServices
import Foundation

// Ignore volume percentages and numeric slider values, whose units are unknown.
func playerClock(_ raw: String) -> String? {
    guard raw.utf8.prefix(129).count <= 128 else { return nil }
    let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    let stamp = #"[0-9]{1,3}:[0-5][0-9](?::[0-5][0-9])?(?:[.,][0-9]{1,3})?"#
    let range = value.range(of: "^\(stamp)(?: *(?:/|of|–|-) *\(stamp))?$", options: .regularExpression)
    if range != nil { return value }
    // VoiceOver can expose a duration as localized words instead of a timecode.
    let spoken = #"^(?:([0-9]{1,3}) *(?:小时|hours?) *[,，]? *)?"#
        + #"(?:([0-5]?[0-9]) *(?:分钟|分|minutes?) *[,，]? *)?"#
        + #"([0-5]?[0-9]) *(?:秒|seconds?)$"#
    guard let pattern = try? NSRegularExpression(pattern: spoken, options: .caseInsensitive),
        let match = pattern.firstMatch(in: value, range: NSRange(value.startIndex..., in: value))
    else { return nil }
    func unit(_ index: Int) -> Int {
        guard let range = Range(match.range(at: index), in: value) else { return 0 }
        return Int(value[range]) ?? 0
    }
    return String(format: "%02d:%02d:%02d", unit(1), unit(2), unit(3))
}

// Empty indicates a conflicting document; never degrade it to a title-only match.
func playerDocument(_ raw: String) -> String {
    guard raw.utf8.prefix(4097).count <= 4096,
        raw.rangeOfCharacter(from: .controlCharacters) == nil
    else { return "" }
    if raw.hasPrefix("/") && !raw.hasPrefix("//") { return raw }
    guard let url = URLComponents(string: raw), url.scheme == "file",
        ["", "localhost"].contains(url.host ?? ""), url.path.hasPrefix("/"),
        url.user == nil, url.password == nil, url.port == nil,
        url.query == nil, url.fragment == nil
    else { return "" }
    return raw
}

// Called only for QuickTime. Never traverse another application or request access.
func addPlayerAttributes(_ element: AXUIElement, to row: inout [String: Any]) {
    switch row["role"] as? String {
    case "AXWindow":
        let main = attribute(element, kAXMainAttribute as CFString) as? Bool
        row["main"] = main
        var pid: pid_t = 0
        if AXUIElementGetPid(element, &pid) == .success, pid > 0 {
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, 0.3)
            if let focused = attribute(app, kAXFocusedWindowAttribute as CFString),
                CFGetTypeID(focused) == AXUIElementGetTypeID()
            {
                row["focused"] = CFEqual(element, focused)
            }
        }
        guard main != false, row["focused"] as? Bool != false else { return }
        if let value = attribute(element, kAXDocumentAttribute as CFString) {
            row["document"] = playerDocument((value as? URL)?.absoluteString ?? textValue(value) ?? "")
        }
    case "AXSlider", "AXValueIndicator":
        if let value = textValue(attribute(element, kAXValueDescriptionAttribute as CFString)) {
            row["value_description"] = playerClock(value)
        }
    default:
        break
    }
}
