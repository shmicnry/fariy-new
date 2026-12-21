// Test-only. No network, arbitrary files or input. One standard window per instance.
import AppKit

@main final class ChatFixture: NSObject, NSApplicationDelegate {
    var window: NSWindow!
    var label = ""
    var activated = false
    let base = Bundle.main.bundleURL.deletingLastPathComponent()
    func applicationDidFinishLaunching(_ notification: Notification) {
        guard base.lastPathComponent.hasPrefix("fairy40plus."),
              let value = try? String(contentsOf:base.appendingPathComponent("sample.txt"),encoding:.utf8),
              value.range(of:"^Note [0-9]{5}$",options:.regularExpression) != nil else { exit(2) }
        label=value
        window=NSWindow(contentRect:NSRect(x:110,y:200,width:500,height:300),styleMask:[.titled,.closable,.resizable],backing:.buffered,defer:false)
        window.title="Study"
        let button=NSButton(title:"Browse",target:self,action:#selector(reveal))
        button.frame=NSRect(x:Int.random(in:35...235),y:120,width:130,height:36)
        window.contentView?.addSubview(button)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
        DispatchQueue.main.asyncAfter(deadline:.now()+90){NSApp.terminate(nil)}
        Timer.scheduledTimer(withTimeInterval:0.5,repeats:true){_ in
            if FileManager.default.fileExists(atPath:Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("end").path) {NSApp.terminate(nil)}
        }
    }
    @objc func reveal(_ sender:NSButton) {
        let key=Bundle.main.bundleURL.deletingPathExtension().lastPathComponent
        try? Data().write(to:base.appendingPathComponent(key+(activated ? ".repeat":".acted")))
        activated=true
        sender.removeFromSuperview()
        let field=NSTextField(labelWithString:label)
        field.font=NSFont.systemFont(ofSize:31)
        field.frame=NSRect(x:75,y:95,width:365,height:65)
        window.contentView?.addSubview(field)
    }
    static func main(){
        let app=NSApplication.shared
        let fixture=ChatFixture()
        app.delegate=fixture
        app.setActivationPolicy(.regular)
        withExtendedLifetime(fixture){app.run()}
    }
}
