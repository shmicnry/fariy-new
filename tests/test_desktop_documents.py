"""Test the boundary between a user's document, the plan and the OS launcher."""
from types import SimpleNamespace
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from fairy import desktop_chat, desktop_workflow as flow, home_tasks, software_skills as skills
from tests.test_chat_todos import send
from tests.test_chat_workflow import _declare
from tests.test_desktop_learning import lab, software, allow
from tests.test_home_requests import inbox

QUERY = '在 Mac 上打开共享文件「例子.txt」，先用查看器核对「湖水」，再用编辑器调整窗口复核并恢复「青山」'


def prepare(software, lab, tmp_path):
    service, c, _ = lab
    root = tmp_path/"shared"
    root.mkdir()
    service.db.desktop_files = root
    source = root/'例子.txt'
    source.write_text("青山\n湖水\n<script>alert(0)</script>")
    for app, role, ext in [("Clear","Viewer","html"),("Breeze","Editor","txt")]:
        _declare(software[2],app,[dict(CFBundleTypeRole=role,CFBundleTypeExtensions=[ext])])
    return service,c,source


def test_delegated_document_is_bound_to_recipients_before_consent(lab, software, tmp_path):
    service,c,source = prepare(software,lab,tmp_path)
    reply = send(c,QUERY)["reply"]
    assert all(k in reply for k in ("例子.txt","Clear","Breeze","湖水","青山","待确认"))
    ticket, = (t for t in inbox(c)["items"] if t["status"]=="pending")
    assert "只读副本" in ticket["detail"] and "网页" in ticket["detail"]
    assert "不自动打开" not in ticket["detail"] and "alert" not in str(ticket)
    assert str(tmp_path) not in str(ticket)
    assert not any(a["choice"]=="allow_always" for a in ticket["actions"])
    assert not home_tasks.tick(service)


@pytest.mark.parametrize('change', ['removed','renamed','replaced','content','symlink'])
def test_mutated_document_never_reaches_first_window(lab, software, tmp_path, monkeypatch, change):
    service,c,source = prepare(software,lab,tmp_path)
    assert "待确认" in send(c,QUERY)["reply"]
    allow(c)
    if change == 'content':
        source.write_text("new")
    else:
        old = source.rename(source.with_suffix(".old"))
        if change == 'removed':
            old.unlink()
        if change == 'replaced':
            source.write_bytes(old.read_bytes())
        if change == 'symlink':
            source.symlink_to(old)
    monkeypatch.setattr(flow,'preflight',lambda *a:None)
    monkeypatch.setattr(flow,'open_new',lambda *a,**kw:pytest.fail("unbound document"))
    assert home_tasks.tick(service)["status"] == "blocked"
    assert not home_tasks.tick(service)


@pytest.mark.parametrize('name', ['../例子.txt','file:///private/例子.txt','.hidden.txt','run.command','code.html','例子.txt/other'])
def test_paths_and_programs_are_not_document_sources(name):
    command=desktop_chat.parse(QUERY.replace("例子.txt",name))
    assert not command or command.op == "invalid_document"


def test_objective_only_plans_two_independent_checks(lab,software,tmp_path):
    service,c,_ = prepare(software,lab,tmp_path)
    reply = send(c,"请在Mac上交叉核对共享文件「例子.txt」中的「青山」")["reply"]
    assert "待确认" in reply and "Clear" in reply and "Breeze" in reply
    assert "恢复宽度" not in reply and reply.count("青山")==2
    assert not home_tasks.tick(service)


def test_protected_image_never_triggers_a_restore_write():
    group=skills.TaskWindows()
    writes=[]
    seal=dict(path="/a",bundle="a",pid=123,window="123:1",stamp="e"*64)
    def exchange(action,**kw):
        if action=="resize":
            writes.append(kw["width"])
        if action=="verify":
            return dict(matched=False,samples=["protected"])
        return dict(width=kw.get("width",800),window="123:1",seal=seal)
    surface=SimpleNamespace(base=dict(expectedPID=123,path="/a",bundle="a"),window=None,exchange=exchange,check=lambda:None)
    group.pin(surface)
    with pytest.raises(HTTPException,match="unsafe_focus"):
        flow.verify_layout(group,surface,"field")
    assert writes == [752]


def test_all_scoped_operations_carry_original_document_seal(monkeypatch):
    monkeypatch.setattr(skills, "mac_bridge_helper",lambda:"test")
    seal=dict(path="/a",bundle="a",pid=123,window="123:1",stamp="e"*64)
    events=[]
    def bridge(*args,payload,**kw):
        events.append(json.loads(payload))
        return SimpleNamespace(returncode=0,stdout=json.dumps(dict(window="123:1",seal=seal)))
    monkeypatch.setattr(skills,"run_bridge",bridge)
    s=skills.Native(dict(bundle_path="/a",bundle_id="a"),"test",lambda:None)
    s.base["expectedPID"]=123
    skills.TaskWindows().pin(s)
    for action in ("snapshot","fill","press","submit","sample"):
        s.exchange(action)
        assert events[-1]["seal"] == seal


def test_document_caption_must_not_be_rebound_by_normalizing_or_a_second_mention():
    request = "在 Mac 上交叉核对共享文件「Ａ.txt」中的「A.txt」"
    result = desktop_chat.parse(request)
    assert not result or result.op == "invalid_document"


def test_unique_feasible_assignment_beats_an_infeasible_format(lab, software, tmp_path):
    _,c,_ = prepare(software,lab,tmp_path)
    _declare(software[2],"Breeze",[dict(CFBundleTypeRole=r,CFBundleTypeExtensions=["txt"])
                                   for r in ("Editor","Viewer")])
    reply=send(c,QUERY)["reply"]
    assert "待确认" in reply and ".html查看器 · Clear" in reply and ".txt编辑器 · Breeze" in reply


def test_multiple_valid_plans_need_a_real_choice_then_restrict_to_that_choice(lab, software, tmp_path):
    service,c,source=prepare(software,lab,tmp_path)
    _declare(software[2],"Cloud",[dict(CFBundleTypeRole="Viewer",CFBundleTypeExtensions=["html"])])
    reply=send(c,QUERY)["reply"]
    assert "没有启动" in reply and "Cloud" in reply and "Clear" in reply
    assert not home_tasks.tick(service) and not inbox(c)["pending_count"]
    confirmed=send(c,QUERY.replace("查看器","查看器 Cloud"))["reply"]
    assert "待确认" in confirmed and "Cloud" in confirmed and "Clear" not in confirmed
    assert not home_tasks.tick(service)


def test_bound_launch_uses_approved_identity_not_fresh_names(tmp_path, monkeypatch):
    from fairy import mac_bridge
    old = dict(name="Fresh",bundle_path=str(tmp_path),bundle_id="test.one",allowed=True)
    fresh = dict(old,bundle_id="test.two")
    bridge = mac_bridge.MacBridge(None)
    monkeypatch.setattr(bridge,"require_desktop",lambda revision:1)
    monkeypatch.setattr(bridge,"_config",lambda:dict(mac_execute=True,mac_installed_apps=True))
    monkeypatch.setattr(bridge,"applications",lambda:dict(applications=[fresh]))
    monkeypatch.setattr(mac_bridge.subprocess,"run",lambda *a,**k:pytest.fail("wrong application"))
    with pytest.raises(HTTPException,match="home_preferences_changed"):
        bridge.open_app("Fresh", expected_identity=mac_bridge.bundle_identity(old))


def test_pending_is_only_retried_at_initial_pin(monkeypatch):
    attempts=[]
    monkeypatch.setattr(skills.time,"sleep",lambda _:None)
    tag="Fairy-"+"1"*24+".txt"
    seal=dict(path="/a",bundle="a",pid=123,window="123:1",stamp="e"*64)
    def exchange(action, **kw):
        assert action=="pin" and kw["documentTag"]==tag
        attempts.append(action)
        if len(attempts)<3:
            raise HTTPException(409,"window_pending")
        return dict(window="123:1",seal=seal)
    surface=SimpleNamespace(base=dict(expectedPID=123,path="/a",bundle="a"),window=None,exchange=exchange,check=lambda:None)
    skills.TaskWindows().pin(surface,document_tag=tag)
    assert len(attempts)==3


@pytest.mark.parametrize("interrupt", [False, True])
def test_only_completed_current_handoff_gets_public_evidence(lab, software, tmp_path, monkeypatch, interrupt):
    service,c,source = prepare(software,lab,tmp_path)
    seen, active = [], []
    def launch(service, target, subject, check, epoch, *, document):
        check()
        assert target["approved_identity"][0] == target["bundle_id"]
        path = document.path
        assert path != source and path.stat().st_mode & 0o777 == 0o400
        content = path.read_text()
        if not seen:
            assert path.suffix == ".html" and "&lt;script&gt;" in content and "<script>" not in content
        else:
            assert path.suffix == ".txt" and content == source.read_text()
        seen.append(path)
        pid = len(seen)
        active.append(pid)
        surface=SimpleNamespace(base=dict(expectedPID=pid,path="/a",bundle="a"),window=None,check=check,width=900)
        def exchange(action, **kw):
            if action=="pin":
                assert kw["documentTag"] == path.name
            if action=="resume":
                active.append(pid)
            if active[-1]!=pid:
                raise HTTPException(409,"focus_mismatch")
            if action=="resize":
                surface.width=kw["width"]
            if interrupt and pid==2 and action=="verify":
                source.write_text("changed")
            seal=dict(path="/a",bundle="a",pid=pid,window=f"{pid}:2",stamp="c"*64)
            return dict(window=seal["window"],width=surface.width,matched=kw.get("query","") in content,
                        seal=seal,samples=["weak" if pid==1 else "witnessedLow","verified"])
        surface.exchange=exchange
        return surface
    monkeypatch.setattr(flow,"preflight",lambda *_:None)
    monkeypatch.setattr(flow,"open_new",launch)
    def evidence():
        return c.get("/v2/home/desktop").json().get("evidence")
    assert "待确认" in send(c,QUERY)["reply"] and not evidence()
    allow(c)
    # The worker reconstructs its own store after the API grants the task.
    from fairy.home import HomeService
    from fairy.store import Store
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(source.parent))
    worker_db = Store(service.db.engine.url)
    try:
        background = HomeService(worker_db, str(tmp_path/"worker"))
        result = home_tasks.tick(background)
    finally:
        worker_db.engine.dispose()
    assert len(seen)==2 and all(not path.parent.exists() for path in seen)
    if interrupt:
        assert result["status"]=="blocked" and not evidence()
    else:
        assert result["status"]=="completed"
        assert evidence()==dict(source="window_verification",checks=6,rereads=6,switches=2,documents=2)
        assert "待确认" in send(c,QUERY)["reply"] and not evidence()


def test_owner_upload_to_chat_uses_the_exact_shared_root_entry(lab, software, tmp_path):
    service, c, _ = lab
    assert service.db.desktop_files.resolve().is_relative_to(tmp_path.resolve())
    for name, role, ext in [("Clear", "Viewer", "html"), ("Breeze", "Editor", "txt")]:
        _declare(software[2], name, [dict(CFBundleTypeRole=role, CFBundleTypeExtensions=[ext])])

    def upload(path, text):
        response = c.put("/v2/files/content", params={"path": path}, content=text.encode())
        assert response.raise_for_status().json()["path"] == path

    c.post("/v2/files/folder", json={"path": "子目录"}).raise_for_status()
    upload("子目录/例子.txt", "湖水 青山 同名文件")
    assert "待确认" not in send(c, QUERY)["reply"]
    assert not inbox(c)["pending_count"]

    upload("例子.txt", "湖水 青山 未引用的正文")
    reply = send(c, QUERY)["reply"]
    assert all(token in reply for token in ("例子.txt", "Clear", "Breeze", "待确认"))
    ticket, = (t for t in inbox(c)["items"] if t["status"] == "pending")
    assert "未引用的正文" not in reply + str(ticket)
    assert not home_tasks.tick(service)


@pytest.mark.parametrize("during", ["source","copy"])
def test_path_replaced_mid_read_is_not_accepted(tmp_path, monkeypatch, during):
    from fairy import desktop_documents as docs
    db = SimpleNamespace(desktop_files=tmp_path)
    source=tmp_path/"Test.txt"
    source.write_text("first")
    current,_=docs.read(db,source.name)
    steps=[dict(application="View",role=".txt查看器",goal="verify",source=current)]
    with docs.stage(db,steps) as copies:
        item=copies["View"]
        victim=source if during=="source" else item.path
        original = docs.os.fstat
        calls = []
        def replace(fd):
            info = original(fd)
            if victim.exists() and info.st_ino == victim.stat().st_ino:
                calls.append(fd)
            if len(calls)==2 and victim.exists() and info.st_ino == victim.stat().st_ino:
                other=victim.with_suffix(".new")
                other.write_text("different")
                other.replace(victim)
            return info
        monkeypatch.setattr(docs.os,"fstat",replace)
        with pytest.raises(HTTPException,match="document_mismatch"):
            if during=="source":
                docs.read(db,source.name,current)
            else:
                item.check()
