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
    try run("/usr/bin/codesign", ["--verify", "--strict", "--deep", source.path])
    try run("/usr/sbin/spctl", ["--assess", "--type", "execute", source.path])
    let root = fm.homeDirectoryForCurrentUser.appendingPathComponent("Applications", isDirectory: true)
    try fm.createDirectory(at: root, withIntermediateDirectories: true)
    let dest = root.appendingPathComponent(source.lastPathComponent)
    guard root.resolvingSymlinksInPath().path == root.path,
      !fm.fileExists(atPath: dest.path), !["/Applications", "/System/Applications"].contains(where: {
        fm.fileExists(atPath: $0 + "/" + source.lastPathComponent)
      }) else { throw Halt.mismatch }
    try fm.copyItem(at: source, to: dest)
    guard verified(dest), Bundle(url: dest)?.bundleIdentifier == order.bundle else { throw Halt.gate }
    try run("/usr/bin/codesign", ["--verify", "--strict", "--deep", dest.path])
    return dest
  }

  static func stage(_ request: URL, _ image: URL, _ receipt: URL) throws -> URL {
    do {
      let order = try JSONDecoder().decode(Order.self, from: Data(contentsOf: request))
      let url = try install(order, from: image)
      guard let version = Bundle(url: url)?.infoDictionary?["CFBundleVersion"] as? String
      else { throw Halt.mismatch }
      let result = ["bundle": order.bundle, "digest": order.digest, "version": version]
      try JSONEncoder().encode(result).write(to: receipt, options: .atomic)
      return url
    } catch {
      try? Data(#"{"failed":true}"#.utf8).write(to: receipt, options: .atomic)
      throw error
    }
  }
}
