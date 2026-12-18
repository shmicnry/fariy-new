"""Real owner queue and database, disposable application bundles, no production AX calls."""

import plistlib
import pytest
from fairy import home, home_tasks, software_skills
from tests.test_chat_todos import send
from tests.test_home import setup
from tests.test_installed_apps import software
from tests.test_desktop_learning import Surface, practice
from tests.test_home_requests import inbox


def permit(c, revision=1):
    return c.put("/v2/home/software/routine", json={"revision": revision, "scope": "installed_low_risk"})


@pytest.fixture
def enabled(software):
    bridge, c, root = software
    c.put("/v2/config", json={"revision":0, "mac_execute":True, "mac_installed_apps":True}).raise_for_status()
    return bridge.service, c, root


def install(folder, name, bundle):
    info = folder / (name+".app") / "Contents"
    info.mkdir(parents=True)
    (info/"Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier":bundle, "CFBundlePackageType":"APPL"}))


def test_explicit_owner_scope_and_new_installations(enabled):
    service, c, root = enabled
    assert practice(c, "老任务")["status"] == "awaiting_approval"
    assert permit(c, 2).status_code == 409
    assert c.put("/v2/home/software/routine", json={"revision":1, "scope":"everything"}).status_code == 422
    assert c.put("/v2/home/software/routine", headers={"Authorization":"Bearer guest"},
                 json={"revision":1, "scope":"installed_low_risk"}).status_code in (401,403)
    permit(c).raise_for_status()
    permit(c).raise_for_status()
    assert len(inbox(c)["grants"]) == 1
    assert practice(c, "老任务")["status"] == "awaiting_approval"
    install(root / "Vendor", "New Player", "org.sample.fresh")
    assert c.get("/v2/mac/status").raise_for_status().json()["configured_app_count"] == 3
    assert "New Player" in c.get("/v2/home/software").json()["applications"]
    for goal in ("find", "navigate", "read", "play"):
        assert practice(c, "公开内容", "New Player", goal)["status"] == "queued"
    assert practice(c, "确认支付", "New Player", "navigate")["status"] == "awaiting_approval"
    assert practice(c, "银行账户", "New Player", "find")["status"] == "awaiting_approval"
    assert practice(c, "login", "New Player", "read")["status"] == "awaiting_approval"
    assert inbox(c)["pending_count"] == 4


def test_scope_is_not_a_shell_click_or_file_grant(enabled):
    service, c, root = enabled
    permit(c).raise_for_status()
    install(root, "Terminal", "com.apple.Terminal")
    assert "Terminal" not in c.get("/v2/home/software").json()["applications"]
    for i,(app, action, control) in enumerate([("Terminal","open",""),("Calculator","click","1"),
                                               ("Sample Studio","scan",""),("Sample Studio","open","")]):
        result=c.post("/v2/home/tasks",headers={"Idempotency-Key":f"task{i}"},
                      json=dict(kind="activity", activity="desktop", action=action, application=app, control=control))
        if action == "scan":
            assert result.status_code == 422
            continue
        assert result.raise_for_status().json()["status"] == ("queued" if i==3 else "awaiting_approval")


def test_gate_prompts_once_without_losing_general_consent(enabled, monkeypatch):
    service,c,root=enabled
    permit(c).raise_for_status()
    surface=Surface()
    surface.gate="请先登录"
    monkeypatch.setattr(home_tasks,"desktop_idle",lambda:True)
    monkeypatch.setattr(software_skills,"native_surface",lambda *args:surface)
    assert practice(c,"公开标题")["status"]=="queued"
    assert home_tasks.tick(service)["status"]=="blocked"
    state=inbox(c)
    assert state["pending_count"]==1 and len(state["grants"])==1
    assert "登录" in state["items"][0]["message"] and not surface.actions
    assert practice(c,"新内容","Google Chrome")["status"]=="queued"


def test_withdraw_from_phone_or_disable_and_reenable(enabled):
    service,c,root=enabled
    permit(c).raise_for_status()
    assert practice(c,"测试")["status"]=="queued"
    grant,=inbox(c)["grants"]
    c.post("/v2/home/grants/"+grant["id"]+"/revoke", json={"revision":grant["revision"]}).raise_for_status()
    assert practice(c,"测试")["status"]=="paused"
    assert practice(c,"普通内容")["status"]=="awaiting_approval"
    permit(c).raise_for_status()
    for rev,flag in [(1,False),(2,True)]:
        c.put("/v2/config",json={"revision":rev,"mac_execute":True,"mac_allowed_apps":["Google Chrome"],
                                 "mac_installed_apps":flag}).raise_for_status()
    assert not inbox(c)["grants"]
    assert practice(c,"新任务")["status"]=="awaiting_approval"


def test_no_inherited_trust_after_bundle_replacement(enabled):
    service,c,root=enabled
    permit(c).raise_for_status()
    assert practice(c,"标题")["status"]=="queued"
    (root/"Sample Studio.app"/"replacement").touch()
    assert home_tasks.tick(service)["status"]=="blocked"


@pytest.mark.parametrize("gate,code", [("请先登录","login_required"), ("请完成验证","verification_required"),
                                       ("付费观看","payment_required")])
def test_app_response_resumes_only_the_original_safe_task(enabled,monkeypatch,gate,code):
    from tests.test_home_requests import respond
    service,c,root=enabled
    permit(c).raise_for_status()
    surface=Surface()
    surface.gate=gate
    monkeypatch.setattr(home_tasks,"desktop_idle",lambda:True)
    monkeypatch.setattr(software_skills,"native_surface",lambda *args:surface)
    task=practice(c,"公开标题")
    assert home_tasks.tick(service)["status"]=="blocked"
    item,=inbox(c)["items"]
    assert item["code"]==code and "Sample Studio" in item["title"] and not surface.actions
    assert task["id"] == item["task_id"]
    surface.gate=None
    respond(c,item,"handled").raise_for_status()
    if code=="payment_required":
        assert home_tasks.tick(service) is None
    else:
        assert practice(c,"公开标题")["status"]=="queued"
        assert home_tasks.tick(service)["status"]=="completed"


def test_revoking_while_login_is_pending_does_not_restore_work(enabled,monkeypatch):
    from tests.test_home_requests import respond
    service,c,root=enabled
    permit(c).raise_for_status()
    surface=Surface()
    surface.gate="请先登录"
    monkeypatch.setattr(home_tasks,"desktop_idle",lambda:True)
    monkeypatch.setattr(software_skills,"native_surface",lambda *args:surface)
    practice(c,"海洋")
    assert home_tasks.tick(service)["status"]=="blocked"
    state=inbox(c)
    grant,=state["grants"]
    c.post("/v2/home/grants/"+grant["id"]+"/revoke",json={"revision":grant["revision"]}).raise_for_status()
    assert inbox(c)["pending_count"] == 0
    assert not respond(c,state["items"][0],"handled").is_success
    assert home_tasks.tick(service) is None
    assert not surface.actions


def test_own_helpers_do_not_become_tools_or_authorize_themselves(enabled):
    service, c, root = enabled
    permit(c).raise_for_status()
    for num, bundle in enumerate(("io.fairy.life.desktop", "io.fairy.host.desktop", "io.fairy.desktopbridge")):
        install(root / "Support", "Helper" + str(num), bundle)
    install(root, "Fairy", "io.fairy.owner")
    names = {a["name"] for a in c.get("/v2/mac/apps").json()["applications"]}
    assert names == {"Fairy", "Sample Studio", "Google Chrome"}
    assert "Fairy" not in c.get("/v2/home/software").json()["applications"]
    response = c.post("/v2/home/tasks", headers={"Idempotency-Key":"ownerobserve"},
                      json=dict(kind="activity", activity="desktop", action="observe", application="Fairy"))
    assert response.raise_for_status().json()["status"] == "awaiting_approval"


def test_adopt_new_software_and_choose_without_prompt(software,monkeypatch):
    bridge,c,root=software
    setup(c, auto_learn=True)
    service=bridge.service
    service.configure(0,{"mac_execute":True,"mac_installed_apps":True})
    permit(c).raise_for_status()
    install(root / "Vendor", "Test Studio", "org.example.TestStudio")
    monkeypatch.setattr(home_tasks,"desktop_idle",lambda: True)
    monkeypatch.setattr(home,"desktop_idle",lambda: True)
    surfaces=[]
    def target(*args):
        surfaces.append(Surface())
        return surfaces[-1]
    monkeypatch.setattr(software_skills,"native_surface",target)
    for i,term in enumerate(("星尘2","天文馆","山海")):
        tool="用Test Studio" if i<2 else "自己选应用"
        reply=send(c,"在Mac上"+tool+"搜索"+term)["reply"]
        assert "Test Studio" in reply and "已按现有授权排队" in reply,reply
        assert inbox(c)["pending_count"]==0
        assert home_tasks.tick(service)["status"]=="completed"
        assert surfaces[-1].typed==term
    assert len(surfaces[-1].actions)<len(surfaces[0].actions)
