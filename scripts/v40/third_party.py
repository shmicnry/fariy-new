"""Two real programs, synthetic local files, no access to existing processes or profiles."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import tempfile
import time

from fastapi import HTTPException

from fairy.bridge_process import run_bridge
from fairy.practice_lab import running, _executable
from fairy.software_skills import Native, TaskWindows

root = Path.cwd()
bridge = Path(os.environ["FAIRY_MAC_BRIDGE_EXECUTABLE"])
if (root.parent != Path("/private/tmp") or not root.name.startswith(("fairy40x.", "fairy40real.")) or
        bridge.resolve().parents[3] != root or root.stat().st_uid != os.getuid()):
    raise SystemExit("invalid test folder")


def idle():
    if json.loads(run_bridge(bridge, "home-idle", timeout=6).stdout).get("idle") is not True:
        raise SystemExit("desktop_interrupted")


class TrialSurface(Native):
    def exchange(self, action, **fields):
        try:
            return super().exchange(action, **fields)
        except HTTPException as error:
            if action != "inspect" or error.detail != "focus_mismatch":
                print("stage",action,error.detail,flush=True)
            raise


def isolated_process(stack, app, folder, marker=None, *, document=None):
    if app not in {"Google Chrome", "Visual Studio Code"}:
        raise SystemExit("unexpected_target")
    if document is not None:
        assert marker is None and document.is_absolute() and document.resolve() == document
        assert document.parent.parent == root and document.parent.name.startswith("fairy-doc-")
        assert document.stat().st_mode & 0o777 == 0o400
    bundle = Path(root if document or app == "Visual Studio Code" else "/Applications", app+".app")
    identifier = plistlib.loads((bundle/"Contents/Info.plist").read_bytes())["CFBundleIdentifier"]
    target = dict(bundle_id=identifier, bundle_path=str(bundle))
    exe = _executable(target)
    if not exe or running(exe):
        raise SystemExit("not isolated")
    subprocess.run(["codesign","--verify","--deep","--strict",str(bundle)],check=True)
    subprocess.run(["spctl","--assess","-t","execute",str(bundle)],check=True)
    folder.mkdir()
    profile = folder/"profile"
    label = "Trial-"+secrets.token_hex(6)
    if app == "Google Chrome":
        doc = document or folder/(label+".html")
        if document is None:
            doc.write_text(f'<title>{label}</title><body style="font:60px Helvetica;text-align:center;padding-top:15vh">{marker}</body>')
        args = [f"--user-data-dir={profile}", "--app="+doc.as_uri(), "--no-first-run", "--no-default-browser-check",
                "--use-mock-keychain", "--disable-sync", "--disable-background-networking", "--disable-extensions",
                "--disable-component-update","--force-renderer-accessibility","--window-size=860,600"]
    else:
        doc = document or folder/(label+".txt")
        if document is None:
            doc.write_text(marker)
        (profile/"User").mkdir(parents=True)
        (profile/"User/settings.json").write_text(json.dumps({
            **({} if document else {"editor.fontSize":42}),"editor.lineNumbers":"off","editor.minimap.enabled":False,
            "editor.renderWhitespace":"none","workbench.startupEditor":"none","workbench.tips.enabled":False,
            "chat.disableAIFeatures":True,"telemetry.telemetryLevel":"off","extensions.autoCheckUpdates":False,
            "update.mode":"none","files.hotExit":"off","workbench.editor.restoreViewState":False}))
        args = [f"--user-data-dir={profile}","--extensions-dir="+str(folder/"extensions"),"--new-window",
                "--use-inmemory-secretstorage","--disable-extensions","--disable-updates",
                "--skip-release-notes","--skip-welcome","--force-renderer-accessibility",str(doc)]
    idle()
    if running(exe):
        raise SystemExit("busy")
    child = subprocess.Popen([str(exe),*args],cwd=folder,env={"PYTHONDONTWRITEBYTECODE":"1","HOME":str(folder),"PATH":os.defpath,"TMPDIR":str(folder)},
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

    def close():
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
    stack.callback(close)

    return child, target


def launch(stack, app, folder, marker):
    child, target = isolated_process(stack, app, folder, marker)
    bundle = Path(target["bundle_path"])
    def bound():
        if child.poll() is not None:
            raise SystemExit("child_exited")

    # URL.resolvingSymlinksInPath() canonicalises /private/tmp as /tmp on macOS.
    if bundle.parent == root:
        alias = Path("/tmp") / root.name / bundle.name
        if not alias.samefile(bundle):
            raise SystemExit("alias_mismatch")
        target["bundle_path"] = str(alias)
    surface = TrialSurface(target, marker, bound)
    surface.base["expectedPID"] = child.pid
    time.sleep(9)
    return surface


def trial():
    if running(Path("/Applications/Visual Studio Code.app/Contents/MacOS/Code")):
        raise SystemExit("editor_busy")
    windows = TaskWindows()
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
        surfaces = []
        for index, app in enumerate(["Google Chrome", "Visual Studio Code"]):
            if surfaces:
                windows.focus(surfaces[-1])
            print("opening",index,flush=True)
            s = launch(stack,app,tmp/str(index),"Record "+str(secrets.randbelow(80000)+10000))
            try:
                windows.pin(s)
            except HTTPException:
                subprocess.run(["swift","-e", """
import AppKit
let args = CommandLine.arguments
let id = Int32(args[1])!
if let app = NSRunningApplication(processIdentifier:id) {
    print("peer", NSWorkspace.shared.frontmostApplication?.processIdentifier == Int32(args[4]), "active",app.isActive,NSWorkspace.shared.frontmostApplication?.processIdentifier == id,
          "hidden",app.isHidden,"launched",app.launchDate != nil,"bundle",app.bundleIdentifier == args[2],
          "path",app.bundleURL?.resolvingSymlinksInPath().path == args[3])
}
""",str(s.base["expectedPID"]),s.base["bundle"],s.base["path"],str(surfaces[0].base["expectedPID"] if surfaces else 0)],check=True)
                raise
            surfaces.append(s)
            print("pinned",index,flush=True)
        passes = 0
        for i in range(4):
            s = surfaces[i%2]
            old = windows.focus(s)
            print("focused",i,windows.switches,flush=True)
            ok = windows.verify(s,s.subject)
            wrong = windows.verify(s,"Record 99999")
            print("read",ok,"foreign",wrong,flush=True)
            if wrong is not False:
                raise SystemExit("foreign_record")
            windows.resize(s,old["width"]-48)
            checked = windows.verify(s,s.subject)
            windows.resize(s,old["width"])
            fresh = windows.focus(s)
            if fresh != old:
                raise SystemExit("restore_failed")
            print("resized",checked,"restored",i,flush=True)
            passes += int(ok and checked)
        print("passed", passes, "switches", windows.switches, flush=True)
        if passes != 4 or windows.switches != 4:
            raise SystemExit("incomplete")


if __name__ == '__main__':
    try:
        trial()
    except HTTPException as error:
        print("stopped",error.detail,flush=True)
        raise SystemExit(1)
