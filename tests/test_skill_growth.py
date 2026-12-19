"""Cold start: only enable owner policies. Never send a user turn, task or target."""

from contextlib import contextmanager
from datetime import timedelta

import pytest
from fairy import home, home_tasks, live_priority, software_skills, world

from tests import test_installed_apps
from tests.test_desktop_learning import node
from tests.test_home import NOON, setup
from tests.test_home_requests import inbox
from tests.test_routine_apps import install, permit

software = test_installed_apps.software


class Tabs:
    def __init__(self, lesson):
        self.target = lesson["subject"]
        self.active = "Other"
        self.actions = []
        self.gate = None
        self.hook = lambda: None

    def observe(self):
        tabs = [node("tab", n, selected=self.active == n) for n in ("Other", self.target)]
        if self.gate:
            tabs.insert(0, node("text", self.gate))
        return {"window": "ephemeral", "nodes": tabs}

    def perform(self, window, verb, target, query):
        assert window == "ephemeral" and verb == "press"
        self.actions.append(target["name"])
        self.active = target["name"]
        self.hook()


@pytest.fixture
def idle(software, monkeypatch):
    bridge, c, root = software
    service = bridge.service
    setup(c, activities=["desktop"], auto_learn=True, interval_minutes=10, daily_limit=6)
    service.configure(0, {"mac_execute": True, "mac_installed_apps": True})
    permit(c).raise_for_status()
    from fairy import practice_lab

    clock = [NOON]
    history = []
    opts = {"idle": True, "gate": None, "hook": lambda: None}
    monkeypatch.setattr(world, "clock", lambda: clock[0])
    monkeypatch.setattr(home, "desktop_idle", lambda: opts["idle"])
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: opts["idle"])
    monkeypatch.setattr(
        practice_lab, "profile", lambda a: "browser" if a["name"] != "Google Chrome" else None
    )
    monkeypatch.setattr(practice_lab, "signature_ok", lambda app, **kw: True)
    monkeypatch.setattr(practice_lab, "goals", lambda mode: ("navigate",))

    @contextmanager
    def surface(service, target, spec, check, epoch):
        check()
        ui = Tabs(spec)
        ui.gate, ui.hook = opts["gate"], opts["hook"]
        history.append((target["name"], ui))
        yield ui

    monkeypatch.setattr(practice_lab, "workspace", surface)
    monkeypatch.setattr(software_skills, "native_surface", lambda *a: pytest.fail("personal profile touched"))

    def cycle(minutes=0):
        clock[0] += timedelta(minutes=minutes)
        return service.tick(current=clock[0])

    return service, c, root, cycle, opts, history


def report(c):
    return c.get("/v2/home/software").raise_for_status().json()


def test_owner_control_does_not_issue_new_permissions(software):
    _bridge, c, _root = software
    data = report(c)
    assert "study" in data
    assert not data["study"]["eligible"]
    url = "/v2/home/software/study"
    rev = data["study"]["revision"]
    assert c.put(url, json={"enabled": True, "revision": rev, "application": "danger"}).status_code == 422
    assert c.put(
        url, json={"enabled": True, "revision": rev}, headers={"Authorization": "Bearer guest"}
    ).status_code in {401, 403}
    c.put(url, json={"enabled": False, "revision": rev}).raise_for_status()
    assert c.put(url, json={"enabled": True, "revision": rev}).status_code == 409
    assert not report(c)["study"]["enabled"] and not inbox(c)["grants"]


def test_software_lesson_does_not_break_resource_history(idle):
    _, c, _, cycle, _, history = idle
    assert cycle()["status"] == "completed"
    assert history and report(c)["study"]["recent"]
    resources = c.get("/v2/home/resources").raise_for_status().json()
    assert resources["active"] and not resources["recent"]
    assert history[0][1].target not in str(resources)


def test_no_command_review_transfer_and_expiry(idle):
    _svc, c, root, cycle, _opts, history = idle
    assert not c.get("/v2/home/tasks").json()["tasks"]
    assert report(c)["study"]["ready"] == 1
    assert cycle()["status"] == "completed"
    first = report(c)
    assert first["skills"][0]["level"] == "candidate"
    assert first["skills"][0]["training"]
    cycle(2)
    assert len(history) == 1
    install(root / "Vendor", "Other Studio", "org.example.second")
    assert cycle(10)["status"] == "completed"
    data = report(c)
    assert data["skills"][0]["level"] == "verified" and not data["recommended"]
    assert history[0][1].target != history[1][1].target and all(t.target not in str(data) for _, t in history)
    cycle(15)
    assert len(history) == 2
    cycle(1440)
    assert history[-1][0] == "Other Studio"
    skill = next(x for x in report(c)["skills"] if x["application"] == "Other Studio")
    assert skill["origin"] == "transfer" and skill["evidence"] == 1
    cycle(12)
    assert report(c)["study"]["verified"] == 2
    cycle(1440 * 8)
    assert len(history) == 5 and report(c)["study"]["recent"][0]["phase"] == "review"
    cycle(1440 * 31)
    assert report(c)["study"]["verified"] == 0
    assert inbox(c)["pending_count"] == 0


def test_yield_and_revoke(idle, monkeypatch):
    _svc, c, _root, cycle, opts, history = idle
    opts["idle"] = False
    cycle()
    opts["idle"] = True
    monkeypatch.setattr(live_priority, "host_pressure", lambda: True)
    cycle(12)
    assert not history
    monkeypatch.setattr(live_priority, "host_pressure", lambda: False)

    def revoke():
        (g,) = inbox(c)["grants"]
        c.post("/v2/home/grants/" + g["id"] + "/revoke", json={"revision": g["revision"]}).raise_for_status()

    opts["hook"] = revoke
    cycle(12)
    assert history and not report(c)["skills"]
    cycle(15)
    assert len(history) == 1


def test_login_or_payment_stops_without_repeating(idle):
    _svc, c, _root, cycle, opts, history = idle
    opts["gate"] = "请先登录"
    cycle()
    cycle(1440)
    assert len(history) == 1 and not history[0][1].actions
    assert not report(c)["skills"] and inbox(c)["pending_count"] == 1


def test_switch_and_user_forgetting(idle):
    _svc, c, _root, cycle, _opts, history = idle

    def enable(flag):
        data = report(c)["study"]
        c.put(
            "/v2/home/software/study", json={"enabled": flag, "revision": data["revision"]}
        ).raise_for_status()

    enable(False)
    cycle()
    assert not history
    enable(True)
    cycle(12)
    (skill,) = report(c)["skills"]
    c.post(
        "/v2/home/software/" + skill["id"] + "/forget", json={"revision": skill["revision"]}
    ).raise_for_status()
    cycle(1440)
    assert len(history) == 1 and not report(c)["skills"]


def test_untrusted_bundle_is_only_inventory(software):
    _bridge, _c, root = software
    from fairy import practice_lab

    assert practice_lab.profile({"bundle_path": str(root / "Sample Studio.app")}) is None
    assert practice_lab.profile({"bundle_path": str(root / "Alias.app")}) is None


def test_embedded_chromium_is_not_an_isolation_contract(software):
    import plistlib

    from fairy import practice_lab as lab

    _, _, root = software
    app = {"bundle_path": str(root / "Sample Studio.app"), "bundle_id": "org.example.SampleStudio"}
    d = root / "Sample Studio.app/Contents"
    p = d / "Info.plist"
    info = plistlib.loads(p.read_bytes())
    info["CFBundleExecutable"] = "Studio"
    p.write_bytes(plistlib.dumps(info))
    exe = d / "MacOS/Studio"
    exe.parent.mkdir()
    exe.touch(mode=0o700)
    pak = d / "Frameworks/Studio Framework.framework/Resources/chrome_100_percent.pak"
    pak.parent.mkdir(parents=True)
    pak.touch()
    assert lab.profile(app) is None
    info["CFBundleURLTypes"] = [{"CFBundleURLSchemes": ["http", "https"]}]
    info["CFBundleDocumentTypes"] = [{"CFBundleTypeExtensions": ["html", "htm"]}]
    p.write_bytes(plistlib.dumps(info))
    assert lab.profile(app) == "browser"
    info["CFBundleURLTypes"] = ["invalid"]
    p.write_bytes(plistlib.dumps(info))
    assert not lab.profile(app)


def test_lab_suggests_a_route_only_with_a_new_real_task(idle, monkeypatch):
    from tests.test_desktop_learning import practice

    svc, c, _root, cycle, _opts, _history = idle
    cycle()
    cycle(11)
    assert not report(c)["recommended"]

    def live(service, target, spec, *args):
        assert not spec.get("lesson")
        return Tabs(spec)

    monkeypatch.setattr(software_skills, "native_surface", live)
    assert practice(c, "海洋", "Sample Studio", "navigate")["status"] == "queued"
    assert home_tasks.tick(svc)["status"] == "completed"
    data = report(c)
    assert len(data["skills"]) == 2 and not data["recommended"]
    (real,) = [k for k in data["skills"] if not k["training"]]
    assert real["evidence"] == 1 and real["reused"] and real["origin"] == "rehearsal"


def test_pause_during_action_and_automatic_limit(idle):
    _svc, c, _root, cycle, opts, history = idle

    def stop():
        c.put("/v2/home/software/study", json={"enabled": False, "revision": 0}).raise_for_status()

    opts["hook"] = stop
    cycle()
    assert not report(c)["skills"] and not report(c)["study"]["enabled"]
    cycle(20)
    assert len(history) == 1


def test_unrelated_task_first_and_no_grant_no_lesson(idle):
    _svc, c, _root, cycle, _opts, history = idle
    from tests.test_desktop_learning import practice

    assert practice(c, "登录", "Sample Studio", "navigate")["status"] == "awaiting_approval"
    cycle()
    assert not history
    (g,) = inbox(c)["grants"]
    c.post("/v2/home/grants/" + g["id"] + "/revoke", json={"revision": g["revision"]}).raise_for_status()
    cycle(15)
    assert not history


def test_quiet_hours_and_quota(idle):
    _svc, c, _root, cycle, _opts, history = idle
    cycle(11 * 60)
    assert not history
    setup(c, daily_limit=0)
    cycle(13 * 60)
    assert not history


def test_loan_cannot_outlive_donor_identity(idle):
    _svc, c, root, cycle, _opts, _history = idle
    cycle()
    cycle(11)
    install(root, "New Studio", "org.example.new")
    cycle(1440)
    cycle(11)
    assert report(c)["study"]["verified"] == 2
    (root / "Sample Studio.app" / "version").touch()
    assert not report(c)["study"]["verified"]


def test_in_use_apps_do_not_consume_budget(idle, monkeypatch):
    from fairy import practice_lab

    _svc, c, _root, cycle, _opts, history = idle
    monkeypatch.setattr(practice_lab, "occupied", lambda *args: True, raising=False)
    cycle()
    assert not history
    assert report(c)["study"]["used"] == 0


def test_inventory_does_not_claim_unisolated_apps(idle):
    _service, c, _root, cycle, _opts, _history = idle
    data = report(c)["study"]
    assert data["inventory"] == [
        {"application": "Google Chrome", "state": "unavailable", "detail": "未核实独立练习环境",
         "route": "unavailable", "next_step": "没有符合授权、应用签名和课程条件的环境，暂不启动"},
        {"application": "Sample Studio", "state": "ready", "detail": "可使用临时资料",
         "route": "profile", "next_step": "使用主机临时资料，练习后清理"},
    ]
    cycle()
    assert report(c)["study"]["recent"][0]["phase"] == "explore"
    assert "bundle_path" not in str(data) and "org.example" not in str(data)


def test_new_version_starts_with_one_fresh_receipt(idle):
    _service, c, root, cycle, _opts, _history = idle
    cycle()
    cycle(11)
    (root / "Sample Studio.app" / "replacement").touch()
    assert not report(c)["study"]["verified"]
    cycle(1440)
    (first,) = report(c)["skills"]
    assert first["level"] == "candidate" and first["evidence"] == 1
    assert report(c)["study"]["recent"][0]["phase"] == "repair"


def test_fresh_scheduler_can_resume_and_concurrent_ticks_do_not_duplicate(idle):
    from concurrent.futures import ThreadPoolExecutor

    service, c, _root, _cycle, _opts, history = idle
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(service.tick, current=NOON) for _ in range(2)]
        for j in jobs:
            j.result()
    assert len(history) == 1 and report(c)["study"]["used"] == 1
    worker = home.HomeService(service.db, service.storage.root.parent)
    worker.tick(current=NOON + timedelta(minutes=12))
    assert len(history) == 2 and report(c)["study"]["verified"] == 1


@pytest.mark.parametrize("mode", ["editor", "browser"])
def test_lab_has_no_connection_to_personal_secret_store(tmp_path, mode):
    from fairy import practice_lab as lab

    argv, names = lab.prepare(tmp_path, mode, "navigate", lab.sample())
    assert ("--use-inmemory-secretstorage" if mode == "editor" else "--use-mock-keychain") in argv
    assert "--disable-extensions" in argv
    assert "--user-data-dir=" + str(tmp_path / "profile") in argv
    assert len(set(names)) == 3


def test_lab_rejects_unrelated_controls_before_planning_and_still_sees_gates():
    from fairy import practice_lab, software_engine
    from fastapi import HTTPException

    class Workshop(Tabs):
        def observe(self):
            frame = super().observe()
            frame["nodes"].insert(0, node("button", "Search"))
            if self.active == self.target:
                frame["nodes"].append(node("text", "Needle"))
            return frame

    native = Workshop({"subject": "Collection"})
    surface = practice_lab.ScopedSurface(native, ["Collection"], {"goal": "find", "subject": "Needle"})
    assert software_engine.solve(surface, "find", "Needle", lambda: None)["proof"] == "found"
    assert native.actions == ["Collection"]
    native.gate = "请先登录"
    with pytest.raises(HTTPException) as stopped:
        software_engine.solve(surface, "find", "Needle", lambda: None)
    assert stopped.value.detail == "login_required"
    with pytest.raises(HTTPException):
        surface.perform("ephemeral", "press", node("button", "Search"), "")
    assert native.actions == ["Collection"]


def test_identical_training_sample_cannot_promote_a_skill(idle, monkeypatch):
    from fairy import practice_lab

    _, c, _, cycle, _, history = idle
    cycle()
    monkeypatch.setattr(practice_lab, "sample", lambda: history[0][1].target)
    cycle(15)
    assert len(history) == 1
    assert report(c)["study"]["verified"] == 0 and report(c)["study"]["used"] == 1


def test_due_reviews_leave_space_for_unfamiliar_apps(idle):
    _, c, root, cycle, _, history = idle
    install(root, "Study B", "org.example.studyB")
    for minutes in (0, 15, 1440, 15):
        assert cycle(minutes)["status"] == "completed"
    assert report(c)["study"]["verified"] == 2
    install(root, "Study C", "org.example.studyC")
    cycle(8 * 1440)
    assert report(c)["study"]["recent"][0]["phase"] == "review"
    cycle(15)
    assert history[-1][0] == "Study C"
    assert report(c)["study"]["recent"][0]["phase"] == "transfer"
    cycle(1440)
    assert report(c)["study"]["verified"] == 3


def test_growth_report_reads_inventory_once_and_rechecks_next_time(idle, monkeypatch):
    from fairy import mac_bridge

    _, c, root, cycle, _, _ = idle
    cycle()
    cycle(15)
    install(root, "Study B", "org.example.studyB")
    cycle(1440)
    cycle(15)
    scans = []
    original = mac_bridge.installed_apps

    def catalog():
        scans.append(True)
        return original()

    monkeypatch.setattr(mac_bridge, "installed_apps", catalog)
    assert report(c)["study"]["verified"] == 2
    assert len(scans) == 1
    (root / "Sample Studio.app" / "replacement").touch()
    assert report(c)["study"]["verified"] == 0
    assert len(scans) == 2


def test_unverified_signature_is_not_ready_and_never_spends_a_lesson(idle, monkeypatch):
    from fairy import practice_lab

    _, c, _, cycle, _, history = idle
    monkeypatch.setattr(practice_lab, "signature_ok", lambda app, **kw: False, raising=False)
    study = report(c)["study"]
    assert study["ready"] == 0 and not study["plans"]
    entry = next(a for a in study["inventory"] if a["application"] == "Sample Studio")
    assert entry["state"] == "blocked" and "签名" in entry["detail"]
    cycle()
    assert not history and report(c)["study"]["used"] == 0


def test_cached_preview_never_authorizes_execution(tmp_path, monkeypatch):
    from fairy import practice_lab as lab

    app = {"bundle_path": str(tmp_path), "bundle_id": "test.signed"}
    checks = iter((True, False))
    monkeypatch.setattr(lab, "_verify_signature", lambda path: next(checks))
    assert lab.signature_ok(app, preview=True)
    assert not lab.signature_ok(app)
