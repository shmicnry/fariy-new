import AppKit
import PDFKit

@main struct Checks {
  static func main() throws {
    func doc(_ ids: [String]) -> [String: Any] {
      ["CFBundleDocumentTypes": [["CFBundleTypeRole": "Editor", "LSItemContentTypes": ids]]]
    }
    precondition(documentTypes(doc(["public.data"])).isEmpty)
    precondition(documentTypes(doc(["public.image"])).contains("png"))
    precondition(!documentTypes(doc(["public.text"])).contains("png"))
    precondition(!documentTypes(doc(["public.image"])).contains("exe"))
    let id = String(repeating: "f", count: 32)
    func valid(
      _ step: Int = 0, _ op: String = "open", _ token: String? = nil, _ expires: Double = 15,
      _ kind: String = "txt"
    ) -> Bool {
      let req = Request(
        session: token ?? id, nonce: id, app: "org.fairy.test", format: kind, sample: id,
        operation: op, index: step, expires: expires)
      do {
        try check(req, session: id, index: step, now: 1)
        return true
      } catch { return false }
    }
    precondition(valid())
    precondition(valid(1, "select"))
    precondition(!valid(1, "open"))
    precondition(!valid(0, "paste"))
    precondition(!valid(0, "open", "wrong"))
    precondition(!valid(16, "copy"))
    precondition(!valid(1, "shell"))
    precondition(!valid(2, "copy", nil, 0))
    precondition(!valid(2, "copy", nil, 90))
    precondition(!valid(0, "open", nil, 12, "../image"))
    let marker = (0..<32).map { String($0 % 10) }.joined()
    precondition(replacement(marker, copied: true, selected: marker, kind: "txt") == String(marker.reversed()))
    precondition(replacement(marker, copied: false, selected: marker, kind: "txt") == nil)
    precondition(replacement(marker, copied: true, selected: "other", kind: "txt") == nil)
    precondition(replacement(marker, copied: true, selected: marker, kind: "pdf") == nil)
    let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: folder) }
    for stage in [LabStage.permission, .scanning, .ready, .blocked, .failed] {
      stage.record(in: folder)
      let raw = try Data(contentsOf: folder.appendingPathComponent("stage.json"))
      let entry = try JSONDecoder().decode([String: String].self, from: raw)
      precondition(entry == ["stage": stage.rawValue])
    }
    _ = NSApplication.shared
    for token in [marker, "abcdef0123456789abcdef0123456789"] {
      let file = folder.appendingPathComponent(token + ".pdf")
      try makeSample(token, "pdf", at: file)
      guard let doc = PDFDocument(url: file), doc.pageCount == 1,
        doc.page(at: 0)?.numberOfCharacters == token.count, doc.string == token
      else {
        print("PDF failed exact single-copy round trip")
        exit(1)
      }
    }
    let path = folder.appendingPathComponent(marker + ".txt")
    precondition(ownsDocument(path.absoluteString, title:"…", file:path, sample:marker))
    precondition(!ownsDocument("file:///tmp/other", title:marker, file:path, sample:marker))
    precondition(!ownsDocument(nil, title:"…", file:path, sample:marker))
    precondition(ownsDocument(nil, title:marker, file:path, sample:marker))
    precondition(valid(1,"inspect"))
    // Untrusted synthetic bundle. It may be staged locally, never installed.
    let image = folder.appendingPathComponent("Document.app")
    let info = image.appendingPathComponent("Contents/Info.plist")
    let request = folder.appendingPathComponent("mirror.json")
    let receipt = folder.appendingPathComponent("install.json")
    try FileManager.default.createDirectory(at: info.deletingLastPathComponent(), withIntermediateDirectories: true)
    let metadata = Data("fixture".utf8)
    try metadata.write(to: info)
    for (hash, expected) in [(String(repeating: "0", count: 64), "order"), (digest(metadata), "developerID")] {
      try JSONEncoder().encode(["bundle": "org.example.invalid", "digest": hash]).write(to: request)
      do {
        _ = try Provision.stage(request, image, receipt)
        preconditionFailure("invalid bundle accepted")
      } catch {
        let data = try Data(contentsOf: receipt)
        let result = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        precondition(result?["failed"] as? Bool == true && result?["step"] as? String == expected)
        precondition(result?.count == 2)
      }
    }
    print("34 checks passed")
    if CommandLine.arguments.contains("--inventory") {
      let index = registry()
      print("Signed document readers", index.count)
      for ext in types {
        print(ext, index.values.filter { $0.1.types.contains(ext) }.count)
      }
    }
  }
}
