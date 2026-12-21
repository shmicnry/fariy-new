"""Disposable Mac only. Standard owner API and worker. No listening web server."""
import json
import os
from pathlib import Path
import re
import secrets
import time
import uuid

from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from fairy import home, home_tasks, mac_bridge, practice_lab, software_skills
from fairy.app import create_app

root = Path.cwd()
assert root.parent == Path("/private/tmp") and root.name.startswith("fairy40plus.") and root.stat().st_uid == os.getuid()
assert os.environ["FAIRY_STATE_DIR"] == str(root / "state")
assert Path(os.environ["FAIRY_MAC_BRIDGE_EXECUTABLE"]).resolve().parents[3] == root
names = json.loads((root / "names.json").read_text())
assert len(set(names)) == len(names) == 2 and all(re.fullmatch("Lab[a-f0-9]{8}", n) for n in names)
mac_bridge.APP_ROOTS = (root,)
apps = mac_bridge.installed_apps()
assert sorted(a["name"] for a in apps) == sorted(names)
assert all(a["bundle_id"].startswith("io.fairy.trial.chat") and practice_lab.signature_ok(a)
           and not practice_lab.occupied(a) for a in apps)
url = URL.create("postgresql+psycopg", database=os.environ["TRIAL_DB"], query={"host":str(root),"port":"55467"})
token = secrets.token_hex(24)
app = create_app(url.render_as_string(), token=token, secrets_dir=str(root/"empty"))
c = TestClient(app, headers={"Authorization": "Bearer "+token})
service = app.state.home
status = mac_bridge.MacBridge(service).status()
print("preflight", {k:status.get(k) for k in ("practice_pid","accessibility_permission","screen_recording_permission")},flush=True)
assert home.desktop_idle(), "not idle"
prefs = c.get("/v2/home/status").raise_for_status().json()["preferences"]
prefs.update(enabled=True, desktop_enabled=True, activities=["desktop"], auto_learn=True, autonomous=True,local_choice=False)
c.put("/v2/home/preferences",json=prefs).raise_for_status()
service.configure(0, {"mac_execute":True, "mac_allowed_apps":names})
sample = "Note "+str(secrets.randbelow(80000)+10000)
(root / "sample.txt").write_text(sample)
for flag in ["end",*(n+".acted" for n in names),*(n+".repeat" for n in names)]:
    (root/flag).unlink(missing_ok=True)
try:
    # Observe only the action type and verified outcome. No UI data leaves the bridge.
    original = software_skills.Native.exchange
    def trace(self, action, **kwargs):
        try:
            value = original(self, action, **kwargs)
        except Exception as exc:
            print(action, getattr(exc,"detail",type(exc).__name__),flush=True)
            raise
        print(action,value.get("matched","ok"),flush=True)
        return value
    software_skills.Native.exchange = trace
    query = "请在 Mac 上自己选两个应用分别查找"+sample
    response=c.post("/v2/turns/stream",headers={"Idempotency-Key":str(uuid.uuid4())},
                    json={"text":query, "routing":"local_only"}).raise_for_status()
    reply=json.loads(response.text.splitlines()[-1])["turn"]["reply"]
    assert all(k in reply for k in names+["待确认"])
    card,=[a for a in c.get("/v2/home/requests").raise_for_status().json()["items"] if a["status"]=="pending"]
    assert all(n in str(card) for n in names)
    print("owner turn + exact pair proposal",flush=True)
    # Scope limited to generated applications in a new test database.
    c.post("/v2/home/requests/"+card["id"]+"/respond",json={"revision":card["revision"],"choice":"allow_once"}).raise_for_status()
    result=home_tasks.tick(service)
    print("receipt",result["status"],result["code"],flush=True)
    assert result["status"]=="completed"
    with service.db.sessions() as s:
        activity=home.view(s.scalar(home._rows("home_activity","completed").limit(1)))
        print("steps",activity["skill_steps"],"switches",activity["target_recoveries"],flush=True)
        assert activity["target_recoveries"]==2
    plan=c.get("/v2/home/desktop").raise_for_status().json()["plan"]
    print("confirmed steps", plan["completed"],flush=True)
    assert plan["completed"]==len(plan["steps"])==4 and sample not in str(plan)
    assert home_tasks.tick(service) is None
    skills=c.get("/v2/home/software").raise_for_status().json()["skills"]
    print("committed methods",len(skills),flush=True)
    assert len(skills)==2
    assert all((root/(n+".acted")).exists() and not (root/(n+".repeat")).exists() for n in names)
finally:
    (root/"end").touch()
    time.sleep(2)
    print("exited", [not practice_lab.occupied(a) for a in apps],flush=True)
