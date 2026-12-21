// Developer-only trial. Synthetic in-memory text. No window, file or accessibility access.
import AppKit
import CoreText
@testable import FairyMacBridgeCore

@main struct VisionTrial {
    static func image(_ text: String, _ font: String, _ size: CGFloat, _ scale: CGFloat) -> CGImage {
        let context = CGContext(data:nil, width:Int(1720*scale), height:Int(1120*scale),
            bitsPerComponent:8, bytesPerRow:0, space:CGColorSpaceCreateDeviceRGB(),
            bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.scaleBy(x:scale, y:scale)
        context.setFillColor(CGColor(gray:1,alpha:1))
        context.fill(CGRect(x:0,y:0,width:1720,height:1120))
        let line = CTLineCreateWithAttributedString(NSAttributedString(string:text,attributes:[
            .font:CTFontCreateWithName(font as CFString, size, nil), .foregroundColor:CGColor(gray:0,alpha:1)]))
        context.textPosition = CGPoint(x:(1720-CTLineGetTypographicBounds(line,nil,nil,nil))/2,y:748)
        CTLineDraw(line, context)
        return context.makeImage()!
    }

    @MainActor static func main() async throws {
        var first = [String:Int](), recovered = 0, matched = 0, falsePass = 0
        var injected = 0, recoveredAfterDrop = 0, recoveredAfterLow = 0, falseLow = 0
        let count = 48
        for i in 0..<count {
            let number = 10000 + (i * 5323 + 13729) % 70000
            let text = "Sample " + String(number)
            let wrong = "Sample " + String(number + (number % 10 == 9 ? -1 : 1))
            let font = ["Helvetica","Menlo","Times New Roman"][i % 3]
            let size: CGFloat = [120,84,58,40][(i/3) % 4]
            // Precompute fresh passes independently. Do not pass the target to Vision.
            var frames = [[[String:Any]]]()
            for (index, scale) in [CGFloat(1), 1, 0.75].enumerated() {
                let pixels = image(text,font,size,scale)
                let result = try recognizeImage(pixels,literalASCII:index>0)
                frames.append(result["lines"] as! [[String:Any]])
            }
            let initial = windowTextSample(frames[0],query:text)
            first[initial.rawValue,default:0] += 1
            // Simulate an independent exact AX label. Negative controls even allow
            // an incorrect label to request another sample. It cannot prove a match.
            func run(_ query: String, dropFirst: Bool = false, lowFirst: Bool = false) async throws -> Bool {
                var index = 0
                return try await confirmWindowText { _ in
                    defer { index += 1 }
                    if dropFirst && index == 0 { return WindowTextSample.missing.withWitness(true).evidence }
                    let observed = lowFirst && index == 0 ? [["text":query,"confidence":Float(0.35)]] : frames[index]
                    return witnessedSample(observed,query:query,editorConfirmed:false,witness:{true}).evidence
                }
            }
            if try await run(text) {
                matched += 1
                if initial == .missing { recovered += 1 }
            }
            if try await run(wrong) { falsePass += 1 }
            if try await run(text,lowFirst:true) { recoveredAfterLow += 1 }
            if try await run(wrong,lowFirst:true) { falseLow += 1 }
            injected += 1
            if try await run(text,dropFirst:true) { recoveredAfterDrop += 1 }
        }
        print("observed",first,"verified",matched,"missing recovered",recovered)
        print("injected first miss",injected,"recovered",recoveredAfterDrop)
        print("wrong values accepted",falsePass,"of",count)
        print("injected low",injected,"recovered",recoveredAfterLow,"wrong accepted",falseLow)
        guard falsePass == 0 && falseLow == 0 && recoveredAfterLow > 0 && recoveredAfterDrop > 0 else { exit(1) }
    }
}
