import AppKit
import ApplicationServices
import CoreText
import CryptoKit
import Foundation
import UniformTypeIdentifiers

struct Enrollment: Codable {
  let id, version: String
  let types: [String]
}
// The host can diagnose an empty catalog without seeing guest paths, content or errors.
enum LabStage: String {
  case permission, scanning, ready, blocked, failed

  func record(in directory: URL) {
    guard let data = try? JSONEncoder().encode(["stage": rawValue]) else { return }
    try? data.write(to: directory.appendingPathComponent("stage.json"), options: .atomic)
  }
}

struct Request: Codable {
  let session, nonce, app, format, sample, operation: String
  let index: Int
  let expires: Double
}
struct Reply: Codable {
  let nonce: String
  var blocked: String?
  var available: [String] = []
  var digest: String?
  var selected: Bool = false
  var changed: Bool = false
}
func ownsDocument(_ document: String?, title: String?, file: URL, sample: String) -> Bool {
  // A contradictory document URL always wins over a matching title.
  guard let value = document, !value.isEmpty else { return title?.contains(sample) == true }
  let url = value.hasPrefix("/") ? URL(fileURLWithPath: value) : URL(string: value)
  guard let url, url.isFileURL, url.host == nil || url.host == "" || url.host == "localhost" else {return false}
  return url.resolvingSymlinksInPath().path == file.resolvingSymlinksInPath().path
}

enum Halt: Error {
  case focus, dialog, permission
  case mismatch, gate, missing, unsupported, stale, uncertain
}
func digest(_ data: Data) -> String {
  SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}

let types = ["txt", "rtf", "pdf", "csv", "png", "jpg", "html", "md"]
func documentTypes(_ info: [String: Any]) -> [String] {
  let docs = info["CFBundleDocumentTypes"] as? [[String: Any]] ?? []
  return types.filter { ext in
    guard let type = UTType(filenameExtension: ext) else { return false }
    return docs.contains { doc in
      guard ["Viewer", "Editor"].contains(doc["CFBundleTypeRole"] as? String ?? "") else {
        return false
      }
      let ids = (doc["LSItemContentTypes"] as? [String] ?? []).compactMap { UTType($0) }
      let extensions = doc["CFBundleTypeExtensions"] as? [String] ?? []
      return extensions.contains(ext)
        || ids.contains { ![.item, .content, .data].contains($0) && type.conforms(to: $0) }
    }
  }
}
func verified(_ url: URL) -> Bool {
  var code: SecStaticCode?
  var requirement: SecRequirement?
  let f = SecCSFlags(rawValue: 0)
  guard SecStaticCodeCreateWithPath(url as CFURL, f, &code) == errSecSuccess, let code,
    SecRequirementCreateWithString("anchor apple generic" as CFString, f, &requirement)
      == errSecSuccess
  else { return false }
  return SecStaticCodeCheckValidity(code, f, requirement) == errSecSuccess
}
func registry(added: URL? = nil) -> [String: (URL, Enrollment)] {
  var result: [String: (URL, Enrollment)] = [:]
  var seen = Set<String>()
  for root in ["/System/Applications", "/Applications"] + (added.map { [$0.deletingLastPathComponent().path] } ?? []) {
    let apps =
      (try? FileManager.default.contentsOfDirectory(
        at: URL(fileURLWithPath: root), includingPropertiesForKeys: nil, options: .skipsHiddenFiles))
      ?? []
    for url in apps
    where url.pathExtension == "app" && url.resolvingSymlinksInPath().path == url.path {
      if let added, root == added.deletingLastPathComponent().path && added.path != url.path { continue }
      guard let bundle = Bundle(url: url), let info = bundle.infoDictionary,
        let id = bundle.bundleIdentifier, !id.hasPrefix("io.fairy."),
        id.range(of: "^[A-Za-z0-9_-]+([.][A-Za-z0-9_-]+)+$", options: .regularExpression) != nil,
        ![
          "com.apple.terminal", "com.apple.scripteditor2", "com.apple.systempreferences",
          "com.apple.automator", "com.apple.mail", "com.apple.finder", "com.apple.messages",
          "com.apple.systemevents", "com.apple.keychainaccess", "com.apple.passwords",
          "com.googlecode.iterm2", "com.tencent.xinwechat",
        ].contains(id.lowercased())
      else { continue }
      guard seen.insert(id).inserted else {
        result[id] = nil
        continue
      }
      let formats = documentTypes(info)
      guard !formats.isEmpty, let version = info["CFBundleVersion"] as? String, verified(url) else {
        continue
      }
      result[id] = (url, Enrollment(id: id, version: version, types: formats))
    }
  }
  return result
}

func readAX(_ item: AXUIElement, _ attribute: String) -> AnyObject? {
  var v: CFTypeRef?
  guard AXUIElementCopyAttributeValue(item, attribute as CFString, &v) == .success else {
    return nil
  }
  return v
}
func element(_ item: AXUIElement, _ attribute: String) -> AXUIElement? {
  guard let v = readAX(item, attribute), CFGetTypeID(v) == AXUIElementGetTypeID() else {
    return nil
  }
  return (v as! AXUIElement)
}
func menu(_ app: AXUIElement, pid: pid_t) -> [String: AXUIElement] {
  guard let bar = element(app, "AXMenuBar") else { return [:] }
  var groups = [String: [AXUIElement]]()
  var pending = [bar]
  for _ in 0..<4 {
    var next = [AXUIElement]()
    for entry in pending.prefix(512) {
      var owner: pid_t = 0
      guard AXUIElementGetPid(entry, &owner) == .success, owner == pid else { continue }
      if let key = readAX(entry, "AXMenuItemCmdChar") as? String,
        let op = ["a": "select", "c": "copy", "v": "paste", "z": "undo"][key.lowercased()],
        readAX(entry, "AXMenuItemCmdModifiers") as? Int == 0,
        readAX(entry, "AXEnabled") as? Bool == true,
        readAX(entry, "AXRole") as? String == "AXMenuItem"
      {
        groups[op, default: []].append(entry)
      }
      next.append(contentsOf: readAX(entry, "AXChildren") as? [AXUIElement] ?? [])
    }
    pending = next
  }
  return groups.compactMapValues { $0.count == 1 ? $0[0] : nil }
}

func check(_ r: Request, session: String, index: Int, now: Double) throws {
  let hex = try NSRegularExpression(pattern: "^[0-9a-f]{32}$")
  func valid(_ s: String) -> Bool {
    s.utf8.count == 32 && hex.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)) != nil
  }
  guard valid(session), r.session == session, valid(r.nonce), valid(r.sample), r.index == index,
    (0..<15).contains(index),
    r.expires > now, r.expires < now + 45, types.contains(r.format),
    ["open", "select", "copy", "paste", "undo", "observe", "inspect"].contains(r.operation),
    (index == 0) == (r.operation == "open")
  else { throw Halt.stale }
}

func replacement(_ sample: String, copied: Bool, selected: String?, kind: String) -> String? {
  guard copied, selected == sample, kind == "txt" else { return nil }
  let next = String(sample.reversed())
  return next != sample ? next : nil
}

func makeSample(_ text: String, _ ext: String, at url: URL) throws {
  let attr = NSAttributedString(string: text, attributes: [.font: NSFont.systemFont(ofSize: 14)])
  let size = NSSize(width: 520, height: 128)
  switch ext {
  case "png", "jpg":
    let image = NSImage(size: size)
    image.lockFocus()
    NSColor.white.setFill()
    NSRect(origin: .zero, size: size).fill()
    attr.draw(at: NSPoint(x: 20, y: 60))
    image.unlockFocus()
    guard let tiff = image.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff),
      let data = bitmap.representation(using: ext == "png" ? .png : .jpeg, properties: [:])
    else { throw Halt.missing }
    try data.write(to: url, options: .withoutOverwriting)
  case "pdf":
    // Printing a label can emit overlapping text runs. Draw one selectable line.
    var bounds = CGRect(origin: .zero, size: size)
    let data = NSMutableData()
    guard let consumer = CGDataConsumer(data: data),
      let context = CGContext(consumer: consumer, mediaBox: &bounds, nil)
    else { throw Halt.missing }
    context.beginPDFPage(nil)
    context.textPosition = CGPoint(x: 20, y: 60)
    CTLineDraw(CTLineCreateWithAttributedString(attr), context)
    context.endPDFPage()
    context.closePDF()
    try (data as Data).write(to: url, options: .withoutOverwriting)
  case "rtf":
    try attr.data(
      from: NSRange(location: 0, length: attr.length),
      documentAttributes: [.documentType: NSAttributedString.DocumentType.rtf]
    ).write(to: url, options: .withoutOverwriting)
  case "txt", "csv", "html", "md":
    try Data(text.utf8).write(to: url, options: .withoutOverwriting)
  default: throw Halt.unsupported
  }
}
