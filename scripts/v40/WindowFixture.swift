// Offline AppKit fixture. Only creates windows for the disposable process itself.
import AppKit

final class Lab: NSObject, NSApplicationDelegate {
    let base = Bundle.main.bundleURL.deletingLastPathComponent()
    var windows = [NSWindow]()
    var root: URL!
    var mode = "", text = ""
    var timer: Timer?
    var stage = 0

    func applicationDidFinishLaunching(_ notification: Notification) {
        let args = CommandLine.arguments
        guard args.count == 5, UUID(uuidString:args[1]) != nil else { exit(2) }
        root = base.appendingPathComponent(args[1])
        mode = args[2]
        text = args[3]
        NSApp.activate(ignoringOtherApps:true)
        let win = make("a")
        if mode=="interrupt" {
            DispatchQueue.main.asyncAfter(deadline:.now()+0.1) {
                if NSApp.isActive { self.report("interrupted") }
            }
            DispatchQueue.main.asyncAfter(deadline:.now()+1.2) { NSApp.terminate(nil) }
            return
        }
        let button = NSButton(title:args[4],target:self,action:#selector(advance))
        button.frame = NSRect(x:Int.random(in:30...200), y:Int.random(in:40...140),width:150,height:36)
        let box = NSBox(frame: NSRect(x: 10,y: 10,width: 500,height: 250))
        box.title = UUID().uuidString.prefix(6).description
        win.contentView?.addSubview(box)
        box.contentView?.addSubview(button)
        if Bool.random() { button.bezelStyle = .rounded }
        report("ready")
        timer = Timer.scheduledTimer(withTimeInterval:0.1,repeats:true){[weak self] _ in
            if let self, FileManager.default.fileExists(atPath:self.root.appendingPathComponent("end").path) { NSApp.terminate(nil) }
        }
        DispatchQueue.main.asyncAfter(deadline:.now()+45) { NSApp.terminate(nil) }
    }
    func report(_ flag:String) {
        try? Data().write(to:root.appendingPathComponent(flag),options:.atomic)
    }
    func make(_ name:String) -> NSWindow {
        let w = NSWindow(contentRect:NSRect(x:70+windows.count*80,y:130+windows.count*40,width:560,height:280),
                         styleMask:[.titled,.closable,.resizable],backing:.buffered,defer:false)
        w.isReleasedWhenClosed=false
        let url=root.appendingPathComponent(name+"/record.txt")
        w.representedURL=url
        w.setAccessibilityDocument(url.absoluteString)
        w.title="Sample"
        w.makeKeyAndOrderFront(nil)
        windows.append(w)
        return w
    }
    @objc func advance(_ button:NSButton) {
        stage += 1
        guard stage==1 else { report("repeat");return }
        report("acted")
        button.removeFromSuperview()
        if mode=="replace" { try? Data("v2".utf8).write(to:root.appendingPathComponent("a/record.txt"),options:.atomic) }
        if mode=="rebuild" || mode=="both" { windows[0].close() }
        let w = (mode=="rebuild" || mode=="both") ? make("a") : windows[0]
        let label=NSTextField(labelWithString:text)
        label.font=NSFont.systemFont(ofSize:22)
        label.frame=NSRect(x:40,y:70,width:420,height:40)
        w.contentView?.addSubview(label)
        if mode=="duplicate" { _=make("a") }
        if mode == "transient" {
            let other = base.appendingPathComponent("Relay.app")
            let task = Process()
            task.executableURL = URL(fileURLWithPath:"/usr/bin/open")
            task.arguments = ["-n", other.path, "--args", root.lastPathComponent, "interrupt", "x", "y"]
            try? task.run()
        }
        if mode != "rebuild" {
            let decoy=make("b")
            let wrong=NSButton(title:"Search",target:self,action:#selector(wrongWindow))
            wrong.frame=NSRect(x:30,y:40,width:150,height:36)
            decoy.contentView?.addSubview(wrong)
        }
    }
    @objc func wrongWindow() { report("wrong") }
}

@main struct Fixture {
    static func main() {
        let app=NSApplication.shared
        let lab=Lab()
        app.delegate=lab
        app.setActivationPolicy(.regular)
        withExtendedLifetime(lab) { app.run() }
    }
}
