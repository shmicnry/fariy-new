import AppKit
import ApplicationServices
import Foundation
import Virtualization

@MainActor final class Session {
  var target: NSRunningApplication?
  var registered: [String: (URL, Enrollment)] = [:]
  var sample = "", kind = "", bundle = ""
  var copied = false, edited = false
  var window: AXUIElement?
  var original: Data?
  let working = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
  func open(_ r: Request) async throws {
    guard target == nil, let (url, info) = registered[r.app], info.types.contains(r.format),
      verified(url),
      NSRunningApplication.runningApplications(withBundleIdentifier: r.app).isEmpty
    else { throw Halt.unsupported }
    try FileManager.default.createDirectory(at: working, withIntermediateDirectories: false)
    sample = r.sample
    kind = r.format
    bundle = r.app
    let file = working.appendingPathComponent("Fairy-" + sample + "." + kind)
    try makeSample(sample, kind, at: file)
    if ["jpg", "png"].contains(kind) { original = NSImage(contentsOf: file)?.tiffRepresentation }
    let c = NSWorkspace.OpenConfiguration()
    c.activates = true
    c.createsNewApplicationInstance = true
    c.addsToRecentItems = false
    let app = try await NSWorkspace.shared.open([file], withApplicationAt: url, configuration: c)
    guard app.bundleIdentifier == bundle, app.bundleURL?.standardizedFileURL.path == url.path else {
      throw Halt.mismatch
    }
    target = app
    var last: Halt = .mismatch
    for _ in 0..<40 {
      try await Task.sleep(nanoseconds: 200_000_000)
      do { _ = try binding(); return }
      catch let why as Halt {
        if why == .dialog || why == .permission { throw why }
        last = why
      }
    }
    throw last
  }
  func binding() throws -> (AXUIElement, pid_t) {
    guard let app = target, !app.isTerminated, app.isActive,
      NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier
    else { throw Halt.focus }
    let pid = app.processIdentifier
    let ax = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(ax, 1)
    var focused: CFTypeRef?
    let status = AXUIElementCopyAttributeValue(ax, "AXFocusedWindow" as CFString, &focused)
    if status == .apiDisabled { throw Halt.permission }
    guard status == .success, let focused, CFGetTypeID(focused) == AXUIElementGetTypeID() else { throw Halt.mismatch }
    let w = focused as! AXUIElement
    guard readAX(w, "AXModal") as? Bool != true,
      (readAX(w, "AXSheets") as? [AXUIElement] ?? []).isEmpty else {throw Halt.dialog}
    let file = working.appendingPathComponent("Fairy-" + sample + "." + kind)
    guard let windows = readAX(ax, "AXWindows") as? [AXUIElement],
      (1...8).contains(windows.count), windows.contains(where:{ CFEqual($0,w) }),
      windows.allSatisfy({ readAX($0, "AXSubrole") as? String == "AXStandardWindow"
        && readAX($0,"AXModal") as? Bool != true && (readAX($0,"AXSheets") as? [AXUIElement] ?? []).isEmpty }),
      ownsDocument(readAX(w, "AXDocument") as? String, title:readAX(w,"AXTitle") as? String,
                   file:file, sample:sample)
    else { throw Halt.mismatch }
    if windows.count > 1 {
      let matches = windows.filter {
        ownsDocument(readAX($0,"AXDocument") as? String, title:nil, file:file, sample:sample)
      }
      guard matches.count == 1, CFEqual(matches[0],w) else { throw Halt.mismatch }
    }
    if let previous = window, !CFEqual(previous, w) { throw Halt.mismatch }
    window = w
    if let focus = element(ax, "AXFocusedUIElement"),
      readAX(focus, "AXSubrole") as? String == "AXSecureTextField"
    {
      throw Halt.gate
    }
    return (ax, pid)
  }
  func sampleDigest(_ pb: NSPasteboard) -> String? {
    if let image = original {
      guard let new = NSImage(pasteboard: pb)?.tiffRepresentation,
        let a = NSBitmapImageRep(data: image), let b = NSBitmapImageRep(data: new),
        a.pixelsWide == b.pixelsWide, a.pixelsHigh == b.pixelsHigh
      else { return nil }
      var dark = 0
      for y in stride(from: 0, to: a.pixelsHigh, by: 2) {
        for x in stride(from: 0, to: a.pixelsWide, by: 2) {
          guard let u = a.colorAt(x: x, y: y)?.usingColorSpace(.deviceGray)?.whiteComponent,
            let v = b.colorAt(x: x, y: y)?.usingColorSpace(.deviceGray)?.whiteComponent,
            abs(u - v) < 0.08
          else { return nil }
          if u < 0.5 { dark += 1 }
        }
      }
      return dark > 10 ? digest(Data(sample.utf8)) : nil
    }
    guard let body = pb.string(forType: .string), body.utf8.count < 256 else { return nil }
    return digest(Data(body.trimmingCharacters(in: .whitespacesAndNewlines).utf8))
  }
  func process(_ req: Request) async throws -> Reply {
    var reply = Reply(nonce: req.nonce)
    if req.operation == "open" { try await open(req) }
    guard req.sample == sample, req.app == bundle, req.format == kind else { throw Halt.stale }
    let (ax, pid) = try binding()
    let pb = NSPasteboard.general
    func readable() -> String? {
      guard !edited, ["txt", "md", "csv", "rtf"].contains(kind),
        let field = element(ax, "AXFocusedUIElement"), readAX(field, "AXRole") as? String == "AXTextArea",
        let owner = element(field, "AXWindow"), let window, CFEqual(owner, window),
        let value = readAX(field, "AXValue") as? String, value.utf8.count <= 256 else { return nil }
      return value.trimmingCharacters(in:.whitespacesAndNewlines)
    }
    if req.operation == "inspect" {
      guard let text = readable(), text == sample else { throw Halt.mismatch }
      _ = try binding()
      reply.digest = digest(Data(text.utf8))
    } else if !["open", "observe"].contains(req.operation) {
      guard let control = menu(ax, pid: pid)[req.operation] else { throw Halt.missing }
      if req.operation == "copy" { pb.clearContents() }
      if req.operation == "paste" {
        guard !edited, let field = element(ax, "AXFocusedUIElement"),
          readAX(field, "AXRole") as? String == "AXTextArea",
          let expected = replacement(sample, copied: copied,
            selected: readAX(field, "AXSelectedText") as? String, kind: kind),
          pb.string(forType: .string) == expected
        else { throw Halt.gate }
      }
      if req.operation == "undo" && !edited { throw Halt.gate }
      let (live, owner) = try binding()
      guard owner == pid, let current = menu(live, pid: owner)[req.operation],
        CFEqual(control, current),
        req.expires > Date().timeIntervalSince1970
      else { throw Halt.stale }
      guard AXUIElementPerformAction(current, kAXPressAction as CFString) == .success else {
        throw Halt.uncertain
      }
      try await Task.sleep(nanoseconds: 300_000_000)
      _ = try binding()
      if req.operation == "copy" {
        reply.digest = sampleDigest(pb)
        copied = reply.digest == digest(Data(sample.utf8))
        pb.clearContents()
        // A blank pasteboard disables Paste in AppKit. Stage only this disposable marker.
        if let field = element(ax, "AXFocusedUIElement"),
          readAX(field, "AXRole") as? String == "AXTextArea",
          let text = replacement(sample, copied: copied,
            selected: readAX(field, "AXSelectedText") as? String, kind: kind)
        {
          guard pb.setString(text, forType: .string) else { throw Halt.uncertain }
        }
      }
      if req.operation == "paste" { edited = true }
      if req.operation == "undo" { edited = false }
    }
    if let focus = element(ax, "AXFocusedUIElement") {
      reply.selected = readAX(focus, "AXSelectedText") as? String == sample
      reply.changed = readAX(focus, "AXValue") as? String == String(sample.reversed())
    }
    reply.available = menu(ax, pid: pid).keys.filter { k in
      (k != "paste" || (kind == "txt" && copied && !edited && reply.selected
        && pb.string(forType: .string) == String(sample.reversed())))
        && (k != "undo" || edited)
    }.sorted()
    if readable() == sample { reply.available.append("inspect") }
    return reply
  }
}

@main @MainActor struct Runner {
  static func main() async {
    // A failed or cancelled bootstrap must not turn into a Swift runtime crash.
    do { try await start() } catch { exit(1) }
  }

  static func start() async throws {
    var size = 0
    sysctlbyname("hw.model", nil, &size, nil, 0)
    var buffer = [CChar](repeating: 0, count: size)
    guard size > 0, sysctlbyname("hw.model", &buffer, &size, nil, 0) == 0,
      String(cString: buffer).hasPrefix("VirtualMac")
    else { throw Halt.unsupported }
    _ = NSApplication.shared
    let fm = FileManager.default
    var root: URL?
    for _ in 0..<40 {
      let volumes = try fm.contentsOfDirectory(
        at: URL(fileURLWithPath: "/Volumes"), includingPropertiesForKeys: nil)
      root = volumes.first {
        fm.fileExists(atPath: $0.appendingPathComponent("Lessons/session").path)
      }
      if root != nil { break }
      try await Task.sleep(nanoseconds: 500_000_000)
    }
    guard let base = root else { throw Halt.missing }
    let inbox = base.appendingPathComponent("Lessons")
    let out = base.appendingPathComponent("Results")
    do {
      try await serve(inbox: inbox, out: out)
    } catch {
      LabStage.failed.record(in: out)
      throw error
    }
  }

  static func serve(inbox: URL, out: URL) async throws {
    let fm = FileManager.default
    let session = try String(contentsOf: inbox.appendingPathComponent("session"), encoding: .utf8)
    let setup = fm.fileExists(atPath: inbox.appendingPathComponent("bootstrap").path)
    if setup && !AXIsProcessTrusted() {
      LabStage.permission.record(in: out)
      _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
      for _ in 0..<600 where !AXIsProcessTrusted() {
        try await Task.sleep(nanoseconds: 1_000_000_000)
      }
    }
    guard AXIsProcessTrusted() else {
      LabStage.permission.record(in: out)
      return
    }
    LabStage.scanning.record(in: out)
    let mirror = fm.fileExists(atPath:inbox.appendingPathComponent("mirror.json").path)
    let order = inbox.appendingPathComponent(mirror ? "mirror.json" : "install.json")
    var installed: URL?
    if !setup && fm.fileExists(atPath: order.path) {
      installed = try Provision.stage(order,
        inbox.deletingLastPathComponent().appendingPathComponent(mirror ? "Kit/Document.app" : "Kit/package.dmg"),
        out.appendingPathComponent("install.json"))
    }
    let worker = Session()
    worker.registered = registry(added: installed)
    let catalog = worker.registered.values.map { $0.1 }
    try JSONEncoder().encode(catalog).write(
      to: out.appendingPathComponent("catalog.json"), options: .atomic)
    // Offline snapshots may resume with yesterday’s wall clock.
    try JSONEncoder().encode(["session":session,"time":String(Date().timeIntervalSince1970)])
      .write(to:out.appendingPathComponent("clock.json"), options:.atomic)
    LabStage.ready.record(in: out)
    if setup { return }
    let deadline = Date().addingTimeInterval(115)
    for index in 0..<15 {
      let url = inbox.appendingPathComponent("step-\(index).json")
      while !fm.fileExists(atPath: url.path) {
        if Date() > deadline { return }
        try await Task.sleep(nanoseconds: 100_000_000)
      }
      let request = try JSONDecoder().decode(Request.self, from: Data(contentsOf: url))
      try check(request, session: session, index: index, now: Date().timeIntervalSince1970)
      var reply = Reply(nonce: request.nonce)
      do { reply = try await worker.process(request) }
      catch Halt.focus { reply.blocked = "focus" }
      catch Halt.dialog { reply.blocked = "dialog" }
      catch Halt.permission { reply.blocked = "permission" }
      catch Halt.mismatch { reply.blocked = "binding" }
      catch Halt.missing { reply.blocked = "unavailable" }
      catch { reply.blocked = "unverified" }
      try JSONEncoder().encode(reply).write(
        to: out.appendingPathComponent("step-\(index).json"), options: .atomic)
      if reply.blocked != nil { return }
    }
  }
}
