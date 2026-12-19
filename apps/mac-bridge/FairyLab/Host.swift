import AppKit
import Foundation
import Virtualization

func note(_ s: String) {
  print(s)
  fflush(stdout)
}
enum Problem: Error { case unsuitable, invalid, missing }
@main @MainActor
final class Lab: NSObject, @preconcurrency VZVirtualMachineDelegate, NSWindowDelegate {
  static let controller = Lab()
  let disk: URL = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
  var vm: VZVirtualMachine!
  var window: NSWindow?
  func file(_ name: String) -> URL { disk.appendingPathComponent(name) }
  func config(
    _ hw: VZMacHardwareModel, _ id: VZMacMachineIdentifier, _ aux: VZMacAuxiliaryStorage,
    _ image: URL
  ) throws -> VZVirtualMachineConfiguration {
    let v = VZVirtualMachineConfiguration()
    v.cpuCount = 4
    v.memorySize = 8 << 30
    let p = VZMacPlatformConfiguration()
    p.hardwareModel = hw
    p.machineIdentifier = id
    p.auxiliaryStorage = aux
    v.platform = p
    v.bootLoader = VZMacOSBootLoader()
    v.storageDevices = [
      VZVirtioBlockDeviceConfiguration(
        attachment: try VZDiskImageStorageDeviceAttachment(url: image, readOnly: false))
    ]
    let graphics = VZMacGraphicsDeviceConfiguration()
    graphics.displays = [
      VZMacGraphicsDisplayConfiguration(
        widthInPixels: 1440, heightInPixels: 900, pixelsPerInch: 100)
    ]
    v.graphicsDevices = [graphics]
    v.keyboards = [VZUSBKeyboardConfiguration()]
    v.pointingDevices = [VZUSBScreenCoordinatePointingDeviceConfiguration()]
    v.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
    v.networkDevices = []
    try v.validate()
    return v
  }
  func install() async throws {
    let source =
      CommandLine.arguments.count == 3
      ? URL(fileURLWithPath: CommandLine.arguments[2]) : file("restore.ipsw")
    let image = try await VZMacOSRestoreImage.image(from: source)
    guard image.isSupported, let r = image.mostFeaturefulSupportedConfiguration,
      r.minimumSupportedCPUCount <= 4, r.minimumSupportedMemorySize <= 8 << 30
    else { throw Problem.unsuitable }
    let hw = r.hardwareModel
    let id = VZMacMachineIdentifier()
    let path = file("System.img")
    guard !FileManager.default.fileExists(atPath: path.path) else { throw Problem.invalid }
    try hw.dataRepresentation.write(to: file("hardware"), options: .withoutOverwriting)
    try id.dataRepresentation.write(to: file("machine"), options: .withoutOverwriting)
    let aux = try VZMacAuxiliaryStorage(
      creatingStorageAt: file("aux"), hardwareModel: hw, options: [])
    try Data().write(to: path, options: .withoutOverwriting)
    let handle = try FileHandle(forWritingTo: path)
    try handle.truncate(atOffset: 150 << 30)
    try handle.close()
    vm = VZVirtualMachine(configuration: try config(hw, id, aux, path))
    let setup = VZMacOSInstaller(virtualMachine: vm, restoringFromImageAt: source)
    let observed = setup.progress.observe(\.fractionCompleted, options: [.new]) { p, _ in
      let percent = Int(100 * p.fractionCompleted)
      if percent.isMultiple(of: 5) { note("progress \(percent)") }
    }
    note("install \(image.buildVersion) 4/8 offline")
    try await setup.install()
    observed.invalidate()
    note("installed")
    exit(0)
  }
  func start(_ mode: String) async throws {
    let check = mode == "check"
    let visible = mode == "setup"
    guard let hw = VZMacHardwareModel(dataRepresentation: try Data(contentsOf: file("hardware"))),
      let id = VZMacMachineIdentifier(dataRepresentation: try Data(contentsOf: file("machine")))
    else { throw Problem.missing }
    let aux = VZMacAuxiliaryStorage(contentsOf: file("aux"))
    let c = try config(hw, id, aux, file("System.img"))
    if !check {
      let fs = VZVirtioFileSystemDeviceConfiguration(
        tag: VZVirtioFileSystemDeviceConfiguration.macOSGuestAutomountTag)
      let folders = try ["Lessons", "Results", "Kit"].map { key -> (String, VZSharedDirectory) in
        let path = file(key)
        let values = try path.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
        guard values.isDirectory == true, values.isSymbolicLink == false,
          path.resolvingSymlinksInPath().path == path.path
        else { throw Problem.invalid }
        return (key, VZSharedDirectory(url: path, readOnly: key != "Results"))
      }
      fs.share = VZMultipleDirectoryShare(directories: Dictionary(uniqueKeysWithValues: folders))
      c.directorySharingDevices = [fs]
      try c.validate()
    }
    if visible {
      let view = VZVirtualMachineView()
      let w = NSWindow(
        contentRect: NSMakeRect(0, 0, 1152, 720),
        styleMask: [.closable, .titled, .miniaturizable, .resizable], backing: .buffered,
        defer: false)
      w.title = "Fairy V32 · 独立练习 Mac（离线）"
      w.delegate = self
      w.contentView = view
      w.center()
      w.makeKeyAndOrderFront(nil)
      NSApp.activate(ignoringOtherApps: true)
      window = w
    }
    vm = VZVirtualMachine(configuration: c)
    vm.delegate = self
    (window?.contentView as? VZVirtualMachineView)?.virtualMachine = vm
    try await vm.start()
    note("running \(vm.state.rawValue)")
    if mode == "work" {
      let until = Date().addingTimeInterval(210)
      while Date() < until && !FileManager.default.fileExists(atPath: file("STOP").path) {
        try await Task.sleep(nanoseconds: 250_000_000)
      }
      try await vm.stop()
      exit(0)
    }
    if check {
      try await Task.sleep(nanoseconds: 8_000_000_000)
      try await vm.pause()
      note("paused \(vm.state.rawValue)")
      try await vm.resume()
      note("resumed \(vm.state.rawValue)")
      try await vm.stop()
      note("stopped \(vm.state.rawValue)")
      exit(0)
    }
  }
  func guestDidStop(_ virtualMachine: VZVirtualMachine) {
    note("shutdown")
    exit(0)
  }
  func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
    note("stop \(error)")
    exit(2)
  }
  func windowShouldClose(_ sender: NSWindow) -> Bool {
    try? vm?.requestStop()
    return false
  }
  static func main() {
    guard CommandLine.arguments.count > 1 else { exit(1) }
    let mode = CommandLine.arguments[1]
    if mode == "setup" { NSApplication.shared.setActivationPolicy(.regular) }
    Task { @MainActor in
      do {
        guard VZVirtualMachine.isSupported else { throw Problem.unsuitable }
        switch mode {
        case "install": try await controller.install()
        case "setup", "check", "work": try await controller.start(mode)
        default: throw Problem.invalid
        }
      } catch {
        note("fault \(error)")
        exit(1)
      }
    }
    if mode == "setup" { NSApplication.shared.run() } else { dispatchMain() }
  }
}
