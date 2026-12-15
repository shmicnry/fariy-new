import Foundation

private let unsafe = BridgeError(errorDescription: "unsafe_focus")
private let noEvidence = BridgeError(errorDescription: "window_ocr_unavailable")

func calculatorMarker(_ stage: StaticString, role: String?, subrole: String?) -> String {
    let allowed = ["AXButton", "AXGroup", "AXStaticText", "AXTextField", "AXTextArea",
                   "AXComboBox", "AXStandardTextField", "AXSearchField", "AXSecureTextField",
                   "AXScrollArea", "AXWindow", "AXPopover", "AXUnknown", "AXSplitGroup",
                   "AXSheet", "AXDialog", "AXToolbar", "AXSplitter", "AXWebArea"]
    func known(_ name: String?) -> String {
        guard let name else { return "none" }
        return allowed.contains(name) ? name : "other"
    }
    return "calculator: \(stage) \(known(role)) \(known(subrole))"
}

extension HomeRequest {
    // AXNumberOfCharacters lets us verify emptiness without reading any value.
    // An absent attribute, focus, or even a single character blocks capture.
    func maySkipSearchField(
        inPage: Bool, sameWindow: Bool, role: String?, subrole: String?, focused: Bool?, characters: Int?
    ) -> Bool {
        visualState == true && activity == "douyin" && action == "scan" && inPage && sameWindow
            && role == "AXTextField" && subrole == "AXSearchField" && focused == false && characters == 0
    }
}

func unsafeVisualElement(role: String?, subrole: String?) -> Bool {
    let blocked = [
        "AXSheet", "AXDialog", "AXSystemDialog", "AXPopover", "AXApplicationAlert", "AXAlert",
        "AXTextField", "AXTextArea", "AXComboBox", "AXSecureTextField", "AXSearchField",
    ]
    return blocked.contains(role ?? "") || blocked.contains(subrole ?? "")
}

// Run on AX labels before capture and again on all OCR candidates, including
// faint text. Never interpolate a UI string into an error or a reply.
private func checkForPrompts(_ labels: [String]) throws {
    let text = labels.joined().lowercased().filter { !$0.isWhitespace }
    let credentials = [
        "登录", "登入", "密码", "验证码", "安全验证", "完成验证", "拖动滑块",
        "signin", "login", "password", "passcode", "verificationcode", "captcha",
    ]
    if credentials.contains(where: text.contains) || loginRequired(labels) {
        throw BridgeError(errorDescription: "login_required")
    }
    let sensitive = [
        "支付", "付款", "银行卡", "收款码", "确认购买", "身份证", "权限申请", "允许访问", "弹窗",
        "payment", "paynow", "checkout", "creditcard", "allowaccess", "popup", "dialogbox",
    ]
    guard !sensitive.contains(where: text.contains) else { throw unsafe }
}

// Labels on a single button may be localized aliases. Two different
// enabled buttons claiming the same control make the observation ambiguous.
struct VisualControls: Equatable {
    let activity: String
    let names: [String]

    init(activity: String, labels: [String], buttons: [[String]], chessSquares: Int = 0) throws {
        do {
            try checkForPrompts(labels + buttons.flatMap { $0 })
        } catch {
            if activity == "desktop" { FileHandle.standardError.write(Data("calculator: prompt\n".utf8)) }
            throw error
        }
        self.activity = activity
        let aliases: [(String, [String])]
        switch activity {
        case "douyin":
            aliases = [
                ("play", ["播放", "play"]), ("pause", ["暂停", "pause"]),
                ("next", ["下一条", "下一个", "next"]), ("previous", ["上一条", "上一个", "previous"]),
            ]
        case "game":
            aliases = [("start", ["开始", "开始游戏", "start"]), ("resume", ["继续", "继续游戏", "resume"])]
        case "desktop":
            aliases = []
        default:
            throw unsafe
        }
        let digits = (0...9).map(String.init)
        var seen = Set<String>()
        for button in buttons {
            let titles = button.map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
            var matches = aliases.compactMap { name, variants in
                variants.contains(where: titles.contains) ? name : nil
            }
            if activity == "desktop" {
                matches = digits.filter { titles.contains($0) }
                if matchesCalculatorControl("=", labels: titles) { matches.append("equals") }
                if matchesCalculatorControl("AC", labels: titles) { matches.append("clear") }
            }
            guard let name = matches.first else { continue }
            guard matches.count == 1, seen.insert(name).inserted else {
                if activity == "desktop" { FileHandle.standardError.write(Data("calculator: ambiguous_control\n".utf8)) }
                throw unsafe
            }
        }
        guard !(seen.contains("play") && seen.contains("pause")) else { throw unsafe }
        if activity == "desktop" {
            if seen.isSuperset(of: digits) { seen.insert("keypad") }
            names = ["keypad", "equals", "clear"].filter(seen.contains)
        } else {
            // Chess has 64 enabled squares but may have no visible text.
            // This is evidence of the board only, never of a move or outcome.
            let board = activity == "game" && chessSquares == 64
            names = aliases.map { $0.0 }.filter(seen.contains) + (board ? ["board"] : [])
        }
    }
}

struct VisualState {
    let activity: String
    let payload: [String: Any]

    init(controls: VisualControls, lines: [[String: Any]]) throws {
        // recognizeImage caps the local Vision result at 500 lines. Refuse
        // the boundary case where an unexamined prompt could be omitted.
        guard lines.count < 500 else { throw noEvidence }
        try checkForPrompts(lines.compactMap { $0["text"] as? String })
        var occupied = Set<String>()
        var outcomes = Set<String>()
        var count = 0
        for row in lines {
            guard let label = row["text"] as? String, let confidence = row["confidence"] as? Float,
                let y = row["y"] as? CGFloat, let height = row["height"] as? CGFloat,
                (0...1).contains(confidence), (0...1).contains(y), height > 0, y + height <= 1.001
            else { throw noEvidence }
            let text = label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            guard !text.isEmpty, confidence >= 0.5 else { continue }
            count += 1
            // Vision's normalized origin is at the lower left.
            let center = y + height / 2
            occupied.insert(center < 1 / 3 ? "bottom" : center > 2 / 3 ? "top" : "middle")
            if controls.activity == "game", confidence >= 0.8 {
                switch text {
                case "胜利", "获胜", "you win", "victory": outcomes.insert("won")
                case "失败", "落败", "you lose", "defeat": outcomes.insert("lost")
                case "游戏结束", "game over": outcomes.insert("over")
                default: break
                }
            }
        }
        guard outcomes.count <= 1 else { throw unsafe }
        let density: String
        switch count {
        case 0: density = "none"
        case 1...4: density = "sparse"
        case 5...15: density = "moderate"
        default: density = "dense"
        }
        // A button name is a hint only. OCR text can never establish a
        // playback state, authorize an action or become a control.
        let playback: String
        if controls.names.contains("pause") { playback = "playing_hint" }
        else if controls.names.contains("play") { playback = "paused_hint" }
        else { playback = "unknown" }
        activity = controls.activity
        payload = [
            "text_density": density, "regions": ["top", "middle", "bottom"].filter(occupied.contains),
            "controls": controls.names, "playback": playback, "game": outcomes.first ?? "unknown",
        ]
    }
}
