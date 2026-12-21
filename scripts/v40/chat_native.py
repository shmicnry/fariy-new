"""Isolated integration trial. Substitute only the catalog and OS launch to force disposable profiles."""
from contextlib import ExitStack
import json
import psutil
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from fairy import home, home_tasks, mac_bridge, practice_lab, software_skills
from fairy.app import create_app
from third_party import root, isolated_process, running


def trial(stack):
    if not __debug__ or not root.name.startswith("fairy40real."):
        raise SystemExit("isolated test only")
    assert os.environ["FAIRY_STATE_DIR"] == str(root / "state")
    assert re.fullmatch("trial[0-9]+", os.environ["TRIAL_DB"])
    url = URL.create("postgresql+psycopg",database=os.environ["TRIAL_DB"],query={"host":str(root),"port":"55467"})
    delegated = os.environ.get("TRIAL_DOCUMENT") == "1"
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
    if delegated:
        assert Path(tempfile.gettempdir()).resolve() == root
        os.environ["FAIRY_FILES_ROOT"] = str(folder/"shared")
    paths = ((root if delegated else Path("/Applications"))/"Google Chrome.app", root / "Visual Studio Code.app")
    names = [p.stem for p in paths]
    mac_bridge.APP_ROOTS = tuple(dict.fromkeys(p.parent for p in reversed(paths)))
    mac_bridge._catalog = lambda parent: [p for p in paths if p.parent == parent]
    apps = mac_bridge.installed_apps()
    assert {a["bundle_id"] for a in apps} == {"com.google.Chrome", "com.microsoft.VSCode"}
    assert not running(Path("/Applications/Visual Studio Code.app/Contents/MacOS/Code"))
    assert all(not practice_lab.occupied(a) and practice_lab.signature_ok(a) for a in apps)
    token = secrets.token_hex(24)
    app = create_app(url.render_as_string(),token=token,secrets_dir=str(root/"empty"))
    c = TestClient(app, headers={"Authorization":"Bearer "+token})
    service = app.state.home
    assert home.desktop_idle()
    prefs = c.get("/v2/home/status").raise_for_status().json()["preferences"]
    prefs.update(enabled=True, desktop_enabled=True, activities=["desktop"], auto_learn=True,
                 autonomous=True, local_choice=False)
    c.put("/v2/home/preferences", json=prefs).raise_for_status()
    service.configure(0, {"mac_execute": True, "mac_allowed_apps": names})
    markers = {path: "Record " + str(number) for path, number in
               zip(paths, secrets.SystemRandom().sample(range(10000,90000),2), strict=True)}
    resize_first = os.environ.get("TRIAL_ORDER") == "resize_first"
    order = paths[::-1] if resize_first else paths
    opened, actions, copies = {}, [], []
    if delegated:
        source = "Trial-" + secrets.token_hex(5) + ".txt"
        for name, body in [(source,"\n".join(markers.values())), ("Other.txt","Unrelated")]:
            c.put("/v2/files/content",params={"path":name},content=body.encode()).raise_for_status()
        assert service.db.desktop_files == folder/"shared"

    class IsolatedLaunch:
        def __getattr__(self, name):
            return getattr(subprocess, name)

        def run(self, args, **options):
            if args[0] != "/usr/bin/open":
                return subprocess.run(args, **options)
            assert args[:2] == ["/usr/bin/open","-a"] and len(args) == (4 if delegated else 3)
            target = Path(args[2])
            assert target in paths and target not in opened
            assert not running(Path("/Applications/Visual Studio Code.app/Contents/MacOS/Code"))
            assert target == order[len(opened)]
            assert not running(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
            if delegated:
                copies.append(Path(args[3]))
                proc, _ = isolated_process(stack, target.stem, folder/str(len(opened)), document=copies[-1])
            else:
                proc, _ = isolated_process(stack, target.stem, folder/str(len(opened)), markers[target])
            opened[target] = proc
            print("isolated launch",len(opened),flush=True)
            if delegated:
                # Reproduce the OS application-ready boundary for the fresh profile.
                # No AX/window enumeration or activation while waiting for this PID.
                subprocess.run(["/usr/bin/swift","-e", """
import AppKit
let pid = Int32(CommandLine.arguments[1])!
for _ in 0..<100 {
    if let app = NSRunningApplication(processIdentifier:pid),
       app.isFinishedLaunching, app.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid {
        exit(0)
    }
    RunLoop.current.run(until:Date().addingTimeInterval(0.1))
}
exit(1)
""",str(proc.pid)],check=True,timeout=20)
            else:
                time.sleep(9)
            assert proc.poll() is None
            expected = practice_lab._executable(next(a for a in apps if a["name"]==target.stem))
            actual = Path(psutil.Process(proc.pid).exe())
            print("receipt: executable lexical",actual==expected,"same file",actual.samefile(expected),
                  "iterator",running(expected), flush=True)
            return subprocess.CompletedProcess(args,0)

    mac_bridge.subprocess = IsolatedLaunch()
    exchange = software_skills.Native.exchange
    def trace(surface, action, **kw):
        assert surface.base["expectedPID"] in {p.pid for p in opened.values() if p.poll() is None}
        assert action in {"pin","inspect","resume","verify","resize"}
        try:
            result = exchange(surface, action, **kw)
        except Exception as exc:
            print("stop",action,getattr(exc,"detail",type(exc).__name__),flush=True)
            raise
        actions.append((surface.base["expectedPID"],action,result.get("matched")))
        if action != "inspect":
            print(action,result.get("matched","ok"),result.get("samples", []),flush=True)
        return result
    software_skills.Native.exchange = trace
    roles = [".html查看器", ".txt编辑器"]
    verbs = ["核对 ", "调整窗口复核并恢复 "]
    expected = [f"{role} · {name}" for role, name in zip(roles, names, strict=True)]
    selectors = [f"用 {role}" for role in roles]
    if delegated:
        selectors = ["用查看器","用编辑器"]
    elif os.environ.get("TRIAL_MIXED") == "1":
        # Pin the first slot by name and delegate the second one by document role.
        named = int(resize_first)
        expected[named] = names[named]
        selectors[named] = f"用 {names[named]} "
        selectors[1-named] = f"到 {roles[1-named]}里"
    clauses = [selector + verb + marker for selector, verb, marker in
               zip(selectors, verbs, markers.values(), strict=True)]
    prefix = f"请在 Mac 上打开共享文件「{source}」，先" if delegated else "请在 Mac 上先"
    query = prefix + "，最后".join(clauses[::-1] if resize_first else clauses)
    response = c.post("/v2/turns/stream", headers={"Idempotency-Key":str(uuid4())},
                      json={"text":query,"routing":"local_only"}).raise_for_status()
    answer = json.loads(response.text.splitlines()[-1])["turn"]["reply"]
    assert all(k in answer for k in names+["待确认","恢复宽度"])
    ticket, = [i for i in c.get("/v2/home/requests").json()["items"] if i["status"]=="pending"]
    assert not opened and all(k in str(ticket) for k in names + list(markers.values()) + ["恢复宽度"])
    for text in (answer, ticket["detail"]):
        assert (text.index(expected[0]) > text.index(expected[1])) == resize_first
        for selector, marker in zip(expected, markers.values(), strict=True):
            section = text.split(selector, 1)[1].split("→", 1)[0]
            assert marker in section
    print("document roles and owner plan checked",flush=True)
    c.post("/v2/home/requests/"+ticket["id"]+"/respond",
           json={"revision":ticket["revision"],"choice":"allow_once"}).raise_for_status()
    result = home_tasks.tick(service)
    print("receipt",result["status"],result["code"],flush=True)
    assert all(not d.parent.exists() for d in copies)
    print("removed staged files", len(copies), flush=True)
    assert result["status"]=="completed" and len(opened)==2
    for path, p in opened.items():
        trace_for_pid = [(a,m) for pid,a,m in actions if pid==p.pid]
        assert [m for a,m in trace_for_pid if a=="verify"] == [True]*(2 if path==paths[0] else 4)
        assert sum(a=="resize" for a,_ in trace_for_pid)==(0 if path==paths[0] else 2)
        assert sum(a=="resume" for a,_ in trace_for_pid)==1
    status = c.get("/v2/home/desktop").raise_for_status().json()
    plan = status["plan"]
    if delegated:
        evidence = status["evidence"]
        print("public evidence",evidence,flush=True)
        assert evidence["documents"] == evidence["switches"] == 2 and evidence["checks"] == 6
    assert plan["completed"]==len(plan["steps"])==4 and all(m not in str(plan) for m in markers.values())
    assert home_tasks.tick(service) is None
    print("confirmed 4/4, checks 6/6, restored 1/1, switches 2",flush=True)


if __name__=="__main__":
    with ExitStack() as stack:
        trial(stack)
    print("isolated children exited", flush=True)
