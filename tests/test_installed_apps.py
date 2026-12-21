import plistlib
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

from fairy import mac_bridge
from fairy.mac_bridge import MacBridge
from tests.test_home import setup
from tests.test_chat_todos import send


@pytest.fixture
def software(owner_app,tmp_path,monkeypatch):
    root = tmp_path/"Applications"
    def install(name, key):
        app = root/(name+".app")/"Contents"
        app.mkdir(parents=True)
        (app/"Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": key,"CFBundlePackageType":"APPL"}))
    install("Sample Studio","org.example.SampleStudio")
    install("Google Chrome","com.google.Chrome")
    (root/"Alias.app").symlink_to(root/"Sample Studio.app")
    (root/"Broken.app").mkdir()
    monkeypatch.setattr(mac_bridge,"APP_ROOTS",(root,),raising=False)
    app, client = owner_app
    setup(client, activities=["desktop","video","douyin"],desktop_enabled=True,autonomous=True)
    return MacBridge(app.state.home), client, root


def test_installed_scope_is_opt_in_real_bundles_only_and_reversible(software,monkeypatch):
    bridge,client,root = software
    config = {"revision":0,"mac_execute":True,"mac_allowed_apps":["Safari"]}
    client.put("/v2/config", json=config).raise_for_status()
    assert not any(a["allowed"] for a in bridge.applications()["applications"])
    config.update(revision=1,mac_installed_apps=True)
    client.put("/v2/config",json=config).raise_for_status()
    assert {a["name"] for a in bridge.applications()["applications"] if a["allowed"]} == {"Sample Studio","Google Chrome"}
    calls=[]
    def stub(args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(mac_bridge.subprocess,"run",stub)
    bridge.open_app("Sample Studio")
    assert calls[-1] == ["/usr/bin/open","-a",str(root/"Sample Studio.app")]
    for name in ("Alias","Bad","Broken","file:///tmp/test","../Sample Studio","org.example.Uninstalled"):
        with pytest.raises(HTTPException):
            bridge.open_app(name)
    config.update(revision=2,mac_installed_apps=False)
    client.put("/v2/config",json=config).raise_for_status()
    with pytest.raises(HTTPException):
        bridge.open_app("Sample Studio")


def test_ordinary_app_discovery_does_not_enable_unverified_input(software):
    bridge,client,root = software
    client.put("/v2/config",json={"revision":0,"mac_execute":True,"mac_installed_apps":True}).raise_for_status()
    from fairy import desktop_chat
    assert desktop_chat.parse("在Mac上打开Sample Studio").application == "Sample Studio"
    assert desktop_chat.parse("在Mac上点击Sample Studio的授权") is None
    assert desktop_chat.parse("在Mac上打开Sample Studio然后删除文件") is None
    reply = send(client,"在Mac上打开Sample Studio")
    assert "Sample Studio" in reply["reply"] and "已按现有授权排队" in reply["reply"]


def test_bundle_only_launch_is_unique_path_bound_and_does_not_fall_back_to_lookup(software, monkeypatch):
    bridge,c,root = software
    key = "org.example.SampleStudio"
    c.put("/v2/config",json=dict(revision=0,mac_execute=True,mac_allowed_apps=[key])).raise_for_status()
    calls = []

    def stub(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(mac_bridge.subprocess, "run", stub)
    for identifier in ("Sample Studio",key):
        bridge.open_app(identifier)
        assert calls[-1] == ["/usr/bin/open","-a",str(root/"Sample Studio.app")]
    twin = root/"Other.app"/"Contents"
    twin.mkdir(parents=True)
    (twin/"Info.plist").write_bytes((root/"Sample Studio.app"/"Contents"/"Info.plist").read_bytes())
    for denied in ("Sample Studio","Other",key,"Google Chrome"):
        with pytest.raises(HTTPException,match="application_outside_allowlist"):
            bridge.open_app(denied)
    assert not any(a["allowed"] for a in bridge.applications()["applications"])
    from fairy import software_skills
    with c.app.state.service.db.sessions() as s:
        assert not software_skills.choices(s)
    c.put("/v2/config",json=dict(revision=1,mac_execute=True,mac_allowed_apps=["Sample Studio"])).raise_for_status()
    twin.parent.rename(root/"SampleStudio.app")
    with pytest.raises(HTTPException,match="application_outside_allowlist"):
        bridge.open_app("Sample Studio")
    assert len(calls)==2
