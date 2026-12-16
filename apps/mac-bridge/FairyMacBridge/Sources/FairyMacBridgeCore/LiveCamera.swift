import AppKit
import AVFoundation
import CoreImage
import CryptoKit

private let offline = BridgeError(errorDescription: "camera_offline")
private let failed = BridgeError(errorDescription: "camera_unavailable")
private let missing = BridgeError(errorDescription: "camera_permission_required")

func externalCameraID(_ uniqueID: String) -> String {
    SHA256.hash(data: Data("Fairy.externalCamera.v1/\(uniqueID)".utf8))
        .map { String(format: "%02x", $0) }.joined()
}

func cameraIndex(_ id: String, ids: [String]) throws -> Int {
    guard id.utf8.count == 64, id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
        let index = ids.firstIndex(of: id), ids.lastIndex(of: id) == index
    else { throw offline }
    return index
}

private func externalDevices() -> [AVCaptureDevice] {
    AVCaptureDevice.DiscoverySession(deviceTypes: [.external], mediaType: .video, position: .unspecified)
        .devices.filter { $0.deviceType == .external && $0.isConnected && !$0.isContinuityCamera && !$0.uniqueID.isEmpty }
        .sorted { externalCameraID($0.uniqueID) < externalCameraID($1.uniqueID) }
}

private func permission() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .video) {
    case .authorized: return "granted"
    case .denied: return "denied"
    case .restricted: return "restricted"
    default: return "unknown"
    }
}

// The status path does not open the sensor, request permission or return raw
// model names, serials or other device attributes.
public func cameraInventory() -> [String: Any] {
    let state = permission()
    let ids = state == "granted" ? externalDevices().map { externalCameraID($0.uniqueID) } : []
    return ["protocol": liveProtocol, "permission": state, "devices": ids]
}

public func requestCamera() async {
    if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
        _ = await AVCaptureDevice.requestAccess(for: .video)
    }
}

private final class SingleFrame: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    private let semaphore = DispatchSemaphore(value: 0)
    private var received = false
    private var data: Data?

    func captureOutput(
        _ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection
    ) {
        guard !received, let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        received = true
        defer { semaphore.signal() }
        let image = CIImage(cvPixelBuffer: pixelBuffer)
        let scale = min(1, 960 / max(image.extent.width, image.extent.height))
        let scaled = image.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        let context = CIContext(options: [.cacheIntermediates: false])
        guard let cg = context.createCGImage(scaled, from: scaled.extent) else { return }
        let rep = NSBitmapImageRep(cgImage: cg)
        for quality in [0.72, 0.5, 0.35] {
            if let jpeg = rep.representation(using: .jpeg, properties: [.compressionFactor: quality]),
                jpeg.count <= 300_000
            {
                data = jpeg
                break
            }
        }
    }

    func take(budget: Duration) throws -> Data {
        let remaining = Double(budget.components.seconds) + Double(budget.components.attoseconds) / 1e18
        guard remaining > 0, semaphore.wait(timeout: .now() + remaining) == .success, let data else {
            throw failed
        }
        return data
    }
}

@MainActor
private func askOnMac(index: Int) throws {
    let app = NSApplication.shared
    let alert = NSAlert()
    alert.messageText = "允许使用外接摄像头 \(index + 1) 看一次？"
    alert.informativeText = "仅在你刚发起本次请求时允许。将一帧画面交给本机请求方，不采集声音。20 秒后自动取消。"
    alert.addButton(withTitle: "取消").keyEquivalent = "\r"
    alert.addButton(withTitle: "仅这一次").keyEquivalent = ""
    let deadline = ContinuousClock.now.advanced(by: .seconds(20))
    let timer = Timer(timeInterval: 20, repeats: false) { _ in
        MainActor.assumeIsolated { NSApplication.shared.abortModal() }
    }
    RunLoop.main.add(timer, forMode: .modalPanel)
    defer { timer.invalidate() }
    app.setActivationPolicy(.accessory)
    app.activate()
    let choice = alert.runModal()
    alert.window.orderOut(nil)
    if app.isActive { app.hide(nil) }
    guard choice == .alertSecondButtonReturn, ContinuousClock.now < deadline else {
        throw BridgeError(errorDescription: "camera_declined")
    }
}

@MainActor
func captureExternal(
    _ data: Data, permit: (String) throws -> ContinuousClock.Instant
) throws -> [String: Any] {
    guard let request = try JSONSerialization.jsonObject(with: data) as? [String: String],
        request.count == 1, let id = request["id"]
    else { throw failed }
    guard permission() == "granted" else { throw missing }
    let devices = externalDevices()
    let index = try cameraIndex(id, ids: devices.map { externalCameraID($0.uniqueID) })
    let device = devices[index]
    func recheck() throws {
        guard permission() == "granted" else { throw missing }
        guard device.isConnected, externalCameraID(device.uniqueID) == id,
            try cameraIndex(id, ids: externalDevices().map { externalCameraID($0.uniqueID) }) == index
        else { throw offline }
    }
    try askOnMac(index: index)
    try recheck()
    guard !device.isInUseByAnotherApplication else { throw failed }
    let limit = try permit("capture")
    let session = AVCaptureSession()
    if session.canSetSessionPreset(.medium) { session.sessionPreset = .medium }
    let input = try AVCaptureDeviceInput(device: device)
    let output = AVCaptureVideoDataOutput()
    let receiver = SingleFrame()
    output.alwaysDiscardsLateVideoFrames = true
    output.setSampleBufferDelegate(receiver, queue: DispatchQueue(label: "fairy.camera.once"))
    guard session.canAddInput(input) else { throw failed }
    session.addInput(input)
    guard session.canAddOutput(output) else { throw failed }
    session.addOutput(output)
    try recheck()
    guard ContinuousClock.now < limit else { throw failed }
    let jpeg: Data
    do {
        session.startRunning()
        defer { session.stopRunning() }
        jpeg = try receiver.take(budget: ContinuousClock.now.duration(to: limit))
    }
    try recheck()
    guard ContinuousClock.now < limit else { throw failed }
    let encoded = jpeg.base64EncodedString()
    let release = try permit("release")
    try recheck()
    guard ContinuousClock.now < release else { throw failed }
    return ["id": id, "jpeg": encoded]
}
