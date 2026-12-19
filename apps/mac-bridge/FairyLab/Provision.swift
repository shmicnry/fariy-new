import Foundation

// Only invoked after Runner's VirtualMac check. No installer scripts, updates or elevation.
enum Provision {
  struct Order: Decodable {
    let bundle, digest: String
    var valid: Bool {
      let key = bundle.lowercased()
      return !key.hasPrefix("com.apple.") && !key.hasPrefix("io.fairy.")
        && bundle.utf8.count <= 160
        && bundle.range(of: "^[A-Za-z0-9_-]+([.][A-Za-z0-9_-]+)+$", options: .regularExpression) != nil
        && digest.utf8.count == 64 && digest.allSatisfy { "0123456789abcdef".contains($0) }
    }
  }
  static func run(_ path: String, _ arguments: [String]) throws {
    let task = Process()
    task.executableURL = URL(fileURLWithPath: path)
    task.arguments = arguments
    task.standardOutput = FileHandle.nullDevice
    task.standardError = FileHandle.nullDevice
    task.standardInput = FileHandle.nullDevice
    try task.run()
    task.waitUntilExit()
    guard task.terminationStatus == 0 else { throw Halt.gate }
  }

  static func install(_ order: Order, from image: URL) throws -> URL {
    let fm = FileManager.default
    let props = try image.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey])
    guard order.valid, props.isRegularFile == true, props.isSymbolicLink == false,
      let count = props.fileSize, (1...314572800).contains(count)
    else { throw Halt.mismatch }
    let temp = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let mount = temp.appendingPathComponent("media")
    let local = temp.appendingPathComponent("image.dmg")
    try fm.createDirectory(at: mount, withIntermediateDirectories: true)
    // Never recurse into a mount point on a failed detach.
    defer { try? fm.removeItem(at: local); _ = rmdir(mount.path); _ = rmdir(temp.path) }
    try fm.copyItem(at: image, to: local)
    guard digest(try Data(contentsOf: local, options: .mappedIfSafe)) == order.digest
    else { throw Halt.mismatch }
    let tool = "/usr/bin/hdiutil"
    try run(tool, ["attach", "-readonly", "-noautoopen", "-nobrowse", "-mountpoint", mount.path, local.path])
    defer { try? run(tool, ["detach", mount.path]) }
    let apps = try fm.contentsOfDirectory(at: mount, includingPropertiesForKeys: nil)
      .filter { $0.pathExtension == "app" }
    guard apps.count == 1, let source = apps.first,
      source.resolvingSymlinksInPath() == source.standardizedFileURL,
      Bundle(url: source)?.bundleIdentifier == order.bundle,
      verified(source) else { throw Halt.gate }
    return try copyApp(order, source)
  }

  static func copyApp(_ order: Order, _ source: URL, progress: (String) -> Void = { _ in }) throws -> URL {
    progress("identity")
    let fm = FileManager.default
    guard order.valid, source.resolvingSymlinksInPath().path == source.path,
      verified(source), Bundle(url:source)?.bundleIdentifier == order.bundle else { throw Halt.gate }
    progress("signature")
    try run("/usr/bin/codesign", ["--verify", "--strict", "--deep", source.path])
    progress("assessment")
    try run("/usr/sbin/spctl", ["--assess", "--type", "execute", source.path])
    progress("destination")
    let root = fm.homeDirectoryForCurrentUser.appendingPathComponent("Applications", isDirectory: true)
    try fm.createDirectory(at: root, withIntermediateDirectories: true)
    let dest = root.appendingPathComponent(source.lastPathComponent)
    guard root.resolvingSymlinksInPath().path == root.path,
      !fm.fileExists(atPath: dest.path), !["/Applications", "/System/Applications"].contains(where: {
        fm.fileExists(atPath: $0 + "/" + source.lastPathComponent)
      }) else { throw Halt.mismatch }
    try fm.copyItem(at: source, to: dest)
    progress("installedSignature")
    guard verified(dest), Bundle(url: dest)?.bundleIdentifier == order.bundle else { throw Halt.gate }
    try run("/usr/bin/codesign", ["--verify", "--strict", "--deep", dest.path])
    return dest
  }

  // Read-only shared volumes do not necessarily expose native bundle metadata.
  // Never launch from the share. Recheck identity and trust on the private local copy.
  static func mirror(_ order: Order, _ image: URL, progress: (String) -> Void) throws -> URL {
    let fm = FileManager.default
    let info = "Contents/Info.plist"
    let plist = image.appendingPathComponent(info)
    guard order.valid, image.lastPathComponent == "Document.app",
      plist.resolvingSymlinksInPath().path == plist.path,
      digest(try Data(contentsOf: plist)) == order.digest else { throw Halt.mismatch }
    let temp = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try fm.createDirectory(at: temp, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    defer { try? fm.removeItem(at: temp) }
    let local = temp.appendingPathComponent(image.lastPathComponent)
    progress("transfer")
    try run("/usr/bin/ditto", ["--norsrc", "--noextattr", "--noacl", image.path, local.path])
    progress("developerID")
    guard digest(try Data(contentsOf: local.appendingPathComponent(info))) == order.digest
    else { throw Halt.mismatch }
    try run("/usr/bin/codesign", ["--verify", "--strict",
      "-R=anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists", local.path])
    return try copyApp(order, local, progress: progress)
  }

  static func stage(_ request: URL, _ image: URL, _ receipt: URL) throws -> URL {
    var checkpoint = "order"
    do {
      let order = try JSONDecoder().decode(Order.self, from: Data(contentsOf: request))
      let url: URL
      if request.lastPathComponent == "mirror.json" {
        url = try mirror(order, image) { checkpoint = $0 }
      } else {
        checkpoint = "package"
        url = try install(order, from:image)
      }
      checkpoint = "version"
      guard let version = Bundle(url: url)?.infoDictionary?["CFBundleVersion"] as? String
      else { throw Halt.mismatch }
      let result = ["bundle": order.bundle, "digest": order.digest, "version": version]
      try JSONEncoder().encode(result).write(to: receipt, options: .atomic)
      return url
    } catch {
      let failure: [String: Any] = ["failed": true, "step": checkpoint]
      try? JSONSerialization.data(withJSONObject: failure).write(to: receipt, options: .atomic)
      throw error
    }
  }
}
