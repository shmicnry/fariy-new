import ApplicationServices
import FairyMacBridgeCore
import Foundation

@MainActor
func main() async throws {
    let arguments = CommandLine.arguments
    let command = arguments.count > 1 ? arguments[1] : "status"
    if arguments.count == 2,
        let prompt = PermissionPrompt(
            command: command, isApp: Bundle.main.bundleURL.pathExtension == "app")
    {
        prompt.request()
        try writeJSON(tccStatus())
        return
    }
    switch command {
    case "status":
        let chat = supportsPrivateChat()
        try writeJSON([
            "bridge": "fairy-mac-bridge",
            "version": "0.3.0",
            "wechat_read": chat,
            "wechat_send": chat,
            "wechat_protocol": chat ? "native-v1" : "",
            "feed_evidence": true,
            "quicktime_control": true,
            "home_actions": true,
            "desktop_guard": true,
            "desktop_live": chat,
            "desktop_vision": true,
            "desktop_prepare": true,
            "desktop_practice": true,
            "practice_pid": true,
            "practice_seal": true,
            "home_window_ocr": true,
            "read_only": false,
            "input_injection": true,
            "screen_capture_content": true,
            "tcc": tccStatus(),
            "applications": runningApplications(),
        ])
    case "wechat-read", "wechat-send":
        guard arguments.count == 3, supportsPrivateChat() else {
            throw BridgeError(errorDescription: "private_channel_required")
        }
        try await exchangePrivateChat(endpoint: arguments[2], send: command == "wechat-send")
    case "camera-inventory", "request-camera":
        guard arguments.count == 2, supportsPrivateChat(),
            Bundle.main.object(forInfoDictionaryKey: "NSCameraUsageDescription") != nil
        else { throw BridgeError(errorDescription: "camera_unavailable") }
        if command == "request-camera" { await requestCamera() }
        try writeJSON(cameraInventory())
    case "camera-once", "home-live":
        guard arguments.count == 3, supportsPrivateChat(),
            command != "camera-once" || Bundle.main.object(forInfoDictionaryKey: "NSCameraUsageDescription") != nil
        else { throw BridgeError(errorDescription: "private_channel_required") }
        try await exchangeLive(endpoint: arguments[2], command: command)
    case "home-idle":
        try writeJSON(["idle": desktopIdle()])
    case "home":
        try writeJSON(try await homeAction(FileHandle.standardInput.readDataToEndOfFile()))
    case "applications":
        try writeJSON(["applications": runningApplications()])
    case "practice":
        try writeJSON(try await practice(FileHandle.standardInput.readDataToEndOfFile()))
    case "ax-tree":
        guard AXIsProcessTrusted() else {
            throw BridgeError(
                errorDescription: "accessibility_permission_required"
            )
        }
        let bundleID = arguments.count > 2 ? arguments[2] : nil
        guard let application = application(for: bundleID) else {
            throw BridgeError(errorDescription: "application_not_running")
        }
        guard let actualID = application.bundleIdentifier, mayInspectTree(actualID) else {
            throw BridgeError(errorDescription: "wechat_scope_required")
        }
        let player = actualID == "com.apple.QuickTimePlayerX"
        let depth = player ? 10 : 5
        let root = AXUIElementCreateApplication(application.processIdentifier)
        try writeJSON([
            "application": application.localizedName ?? "",
            "bundle_id": application.bundleIdentifier ?? "",
            "pid": Int(application.processIdentifier),
            "max_depth": depth,
            "max_nodes": 250,
            "nodes": accessibilityTree(root: root, maxDepth: depth, maxNodes: 250, quickTime: player),
        ])
    case "ocr":
        guard arguments.count > 2 else {
            throw BridgeError(errorDescription: "ocr_path_required")
        }
        try writeJSON(try recognizeText(path: arguments[2]))
    case "ocr-pdf":
        guard arguments.count > 2 else {
            throw BridgeError(errorDescription: "ocr_pdf_path_required")
        }
        try writeJSON(try recognizePDF(path: arguments[2]))
    default:
        throw BridgeError(
            errorDescription: "usage: FairyMacBridge status|applications|home-idle|home|ax-tree [bundle-id]|ocr <image>|ocr-pdf <pdf>"
        )
    }
}

do {
    try await main()
} catch {
    FileHandle.standardError.write(Data("\(error.localizedDescription)\n".utf8))
    exit(1)
}
