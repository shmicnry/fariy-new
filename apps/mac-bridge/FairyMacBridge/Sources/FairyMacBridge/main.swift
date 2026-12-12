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
        try writeJSON([
            "bridge": "fairy-mac-bridge",
            "version": "0.2.2",
            "home_actions": true,
            "home_window_ocr": true,
            "read_only": false,
            "input_injection": true,
            "screen_capture_content": true,
            "tcc": tccStatus(),
            "applications": runningApplications(),
        ])
    case "home-idle":
        try writeJSON(["idle": desktopIdle()])
    case "home":
        try writeJSON(try await homeAction(FileHandle.standardInput.readDataToEndOfFile()))
    case "applications":
        try writeJSON(["applications": runningApplications()])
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
        let root = AXUIElementCreateApplication(application.processIdentifier)
        try writeJSON([
            "application": application.localizedName ?? "",
            "bundle_id": application.bundleIdentifier ?? "",
            "pid": Int(application.processIdentifier),
            "max_depth": 5,
            "max_nodes": 250,
            "nodes": accessibilityTree(root: root, maxDepth: 5, maxNodes: 250),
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
