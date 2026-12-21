// In-process rendering/OCR control. No screen recording or cross-process commands.
import AppKit
import Vision

@main struct LocalWindows {
    @MainActor static func main() throws {
        _ = NSApplication.shared
        for i in 0..<3 {
            let frame = NSRect(x:0,y:0,width:640,height:280)
            let window = NSWindow(contentRect: frame, styleMask: [.borderless], backing:.buffered, defer:false)
            window.isReleasedWhenClosed = false
            let canvas = window.contentView!
            let token = CommandLine.arguments.count > 1 ? String(Int.random(in:210000...899999)) : ["PEAR","MINT","NAVY","SAGE","ROSE"].randomElement()! + " PATH"
            let field = NSTextField(labelWithString:token)
            field.textColor = .black; field.drawsBackground = true; field.backgroundColor = .white; field.font = NSFont.monospacedDigitSystemFont(ofSize:54,weight:.regular)
            field.frame = NSRect(x:32,y:40,width:380,height:90)
            switch i {
            case 0: canvas.addSubview(field)
            case 1:
                let box = NSBox(frame:frame)
                canvas.addSubview(box)
                box.contentView!.addSubview(field)
            default:
                let image = NSImage(size:frame.size)
                image.lockFocus()
                NSColor.white.setFill()
                frame.fill()
                (token as NSString).draw(at:.init(x:50,y:40), withAttributes:[.font:field.font!, .foregroundColor:NSColor.black])
                image.unlockFocus()
                let view = NSImageView(frame:frame)
                view.image = image
                canvas.addSubview(view)
            }
            func observe() throws -> Bool {
                canvas.layoutSubtreeIfNeeded()
                let rep = canvas.bitmapImageRepForCachingDisplay(in:canvas.bounds)!
                canvas.cacheDisplay(in:canvas.bounds,to:rep)
                let req = VNRecognizeTextRequest()
                req.recognitionLevel = .fast
                req.usesLanguageCorrection = CommandLine.arguments.count == 1
                try VNImageRequestHandler(cgImage:rep.cgImage!).perform([req])
                print(token,(req.results ?? []).compactMap{$0.topCandidates(1).first?.string}); return (req.results ?? []).contains { $0.topCandidates(1).first?.string.contains(token) == true }
            }
            let read = try observe()
            let goal = CGSize(width:720,height:360)
            window.setContentSize(goal)
            let changed = canvas.frame.size == goal
            canvas.subviews.first!.setFrameOrigin(.init(x:55,y:16))
            let fresh = try observe()
            window.setContentSize(frame.size)
            let restored = canvas.frame.size == frame.size && fresh
            print(i,read,changed,restored)
            guard read && changed && restored else { exit(1) }
            window.close()
        }
    }
}
