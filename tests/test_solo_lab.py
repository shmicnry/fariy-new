"""Black-box ordering, evidence and user control. Only the transport is simulated."""

from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from fairy import home, live_priority, practice_lab, world

from tests import test_installed_apps, test_skill_growth
from tests.test_home import NOON, setup
from tests.test_routine_apps import install, permit

idle = test_skill_growth.idle
software = test_installed_apps.software

URL = "/v2/home/software"


class Surface:
    def __init__(self, sample, layout):
        self.sample, self.layout = sample, layout
        self.digest = None
        self.selected = self.edited = False
        self.actions = []
        self.hook = lambda: None

    def step(self, verb):
        self.actions.append(verb)
        self.hook()
        self.digest = None
        if verb == "select":
            self.selected = True
        if verb == "copy" and (self.selected or self.layout == "direct"):
            result = self.sample[::-1] if self.edited else self.sample
            self.digest = sha256(result.encode()).hexdigest()
        if verb == "paste":
            self.edited, self.selected = True, False
        if verb == "undo":
            self.edited, self.selected = False, False
        actions = ["select"]
        if self.selected or self.layout in ("direct", "ambiguous"):
            actions.append("copy")
        if self.layout == "ambiguous":
            actions.append("copy")
        if self.layout == "edit":
            actions.extend(["undo"] if self.edited else ["paste"] if self.selected else [])
        return dict(
            available=actions,
            digest=self.digest,
            selected=self.selected,
            changed=self.edited,
        )


def test_independent_validation_and_hypothesis_repair():
    from fairy import lab_course

    token = uuid4().hex
    surface = Surface(token, "direct")
    first = lab_course.solve(surface, "capture", token, [], lambda: None)
    assert first["method"] == ["copy"]
    surface = Surface(token, "select")
    new = lab_course.solve(surface, "capture", token, first["method"], lambda: None)
    assert new["repaired"] and new["method"] == ["select", "copy"]
    assert lab_course.solve(Surface(token, "edit"), "restore", token, new["method"], lambda: None)["changed"]
    with pytest.raises(lab_course.Stopped):
        lab_course.solve(Surface("wrong", "direct"), "capture", token, [], lambda: None)
    surface = Surface(token, "ambiguous")
    with pytest.raises(lab_course.Stopped):
        lab_course.solve(surface, "capture", token, [], lambda: None)
    assert surface.actions == ["open"]


@pytest.fixture
def isolated(software, monkeypatch):
    from fairy import lab_runtime

    bridge, client, root = software
    obj = bridge.service
    setup(
        client,
        activities=["desktop"],
        desktop_enabled=True,
        auto_learn=True,
        autonomous=True,
        daily_limit=1,
    )
    obj.configure(0, {"mac_execute": True, "mac_installed_apps": True})
    permit(client).raise_for_status()
    now = [NOON]
    monkeypatch.setattr(world, "clock", lambda: now[0])
    monkeypatch.setattr(practice_lab, "profile", lambda _: None)
    monkeypatch.setattr(practice_lab, "signature_ok", lambda app, **kw: True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(lab_runtime, "available", lambda **kw: True)
    apps = {"org.example.SampleStudio": dict(version="1", types=["txt"])}
    monkeypatch.setattr(lab_runtime, "inventory", lambda: apps)
    seen = []
    state = {"layout": "direct", "hook": lambda: None}

    @contextmanager
    def session(job, guard):
        ui = Surface(job["sample"], state["layout"])
        ui.hook = state["hook"]
        seen.append(ui)
        yield ui

    monkeypatch.setattr(lab_runtime, "session", session)

    def tick(minutes=0):
        now[0] += timedelta(minutes=minutes)
        return obj.tick(current=now[0])

    def report():
        return client.get(URL).raise_for_status().json()["study"]["lab"]

    return obj, client, root, now, tick, report, apps, seen, state


def test_missing_lab_and_legacy_controls(software):
    _, c, _ = software
    lab = c.get(URL).json()["study"]["lab"]
    assert lab["ready"] == 0 and lab["minutes"] == 120
    assert c.put(URL + "/study", json=dict(revision=0, enabled=True, minutes=999)).status_code == 422
    assert c.put(URL + "/study", json=dict(revision=0, enabled=True, minutes=30)).status_code == 200
    assert c.put(URL + "/study", json=dict(revision=1, enabled=False)).status_code == 200
    assert c.get(URL).json()["study"]["lab"]["minutes"] == 30


def test_zero_tasks_new_sample_transfer_and_repair(isolated):
    obj, c, root, now, tick, report, apps, seen, state = isolated
    assert not c.get("/v2/home/tasks").json()["tasks"]
    assert report()["ready"] == 1 and report()["verified"] == 0
    tick()
    assert report()["skills"][0]["evidence"] == 1
    tick(11)
    assert report()["verified"] == 1
    assert seen[0].sample != seen[1].sample
    install(root, "Mystery Writer", "test.v32.new")
    apps["test.v32.new"] = dict(version="9", types=["txt"])
    tick(11)
    assert report()["recent"][0]["phase"] == "transfer"
    tick(11)
    assert report()["verified"] == 2
    assert not c.get(URL).json()["recommended"] and not c.get(URL).json()["skills"]
    assert not any(s.sample in str(report()) for s in seen)
    state["layout"] = "select"
    tick(8 * 1440)
    assert report()["recent"][0]["repaired"] and report()["verified"] == 1
    tick(11)
    assert report()["verified"] == 2
    assert not c.get("/v2/home/tasks").json()["tasks"]
    tick(31 * 1440)
    assert report()["verified"] == 0


def test_yield_before_and_during_action(isolated, monkeypatch):
    obj, c, _, _, tick, report, _, seen, state = isolated
    monkeypatch.setattr(live_priority, "busy", lambda *a, **k: True)
    tick()
    assert seen == []
    monkeypatch.setattr(live_priority, "busy", lambda *a, **k: False)

    def pause():
        c.put(URL + "/study", json=dict(revision=0, enabled=False)).raise_for_status()

    state["hook"] = pause
    tick(11)
    assert seen[0].actions == ["open"]
    assert not report()["verified"] and not report()["skills"]


def test_filesystem_boundary_nonce_and_corrupt_catalog(tmp_path, monkeypatch):
    from fairy import lab_runtime as rt

    incoming = tmp_path / "incoming"
    incoming.write_text('{"nonce":"fresh"}')
    assert rt.read_json(incoming) == {"nonce": "fresh"}
    alias = tmp_path / "alias"
    alias.symlink_to(incoming)
    with pytest.raises(OSError):
        rt.read_json(alias)
    alias.unlink()
    alias.write_bytes(b"1" * 1000000)
    with pytest.raises(ValueError):
        rt.read_json(alias)
    monkeypatch.setenv("FAIRY_LAB_ROOT", str(tmp_path))
    assert not rt.inventory()
    assert not rt.decode_catalog([dict(id="org.test", types=["cmd"], version="1")])
    assert not rt.decode_catalog([dict(id="org.test", types=["txt"], version="1")] * 2)
    assert not rt.decode_catalog([dict(id="com.apple.Terminal", types=["txt"], version="1")])
    with pytest.raises(Exception, match="unknown"):
        rt.receive(incoming, "old")
    assert rt.receive(incoming, "fresh")["nonce"] == "fresh"


def test_declines_resource_pressure_or_missing_metrics(monkeypatch):
    from types import SimpleNamespace

    from fairy import lab_runtime as rt

    monkeypatch.setattr(rt.os, "getloadavg", lambda: (0, 0, 0))
    monkeypatch.setattr(rt.psutil, "virtual_memory", lambda: SimpleNamespace(available=16 << 30))
    assert rt.available()
    assert rt.available(active=True)
    monkeypatch.setattr(rt.psutil, "virtual_memory", lambda: SimpleNamespace(available=3 << 30))
    assert not rt.available() and not rt.available(active=True)


def test_day_budget_not_shared_misses_and_reentry(isolated, monkeypatch):
    from fairy import lab_study

    obj, c, root, now, tick, report, apps, seen, state = isolated
    with obj.db.tx() as s:
        r = obj.db.add(
            s,
            "owner",
            "home_activity",
            {"autonomous": True, "space": "life", "activity": "read"},
            "completed",
        )
        r.created_at = now[0].isoformat()
    tick()
    assert len(seen) == 1
    assert report()["seconds"] >= 1
    with obj.db.sessions() as s:
        assert len(home._automatic_history(s)) == 1
    assert c.put(URL + "/study", json=dict(revision=0, enabled=True, minutes=0)).status_code == 200
    tick(11)
    assert len(seen) == 1
    assert c.put(URL + "/study", json=dict(revision=1, enabled=True, minutes=5)).status_code == 200
    now[0] += timedelta(minutes=11)
    job = lab_study.claim(obj, now[0], apps)
    assert job and not lab_study.claim(obj, now[0], apps)
    now[0] += timedelta(minutes=11)
    assert not lab_study.claim(obj, now[0], apps)
    assert 240 <= report()["seconds"] <= 300


def test_aggregate_deleted_evidence_invalidates_descendants(isolated):
    _, c, root, _, tick, report, apps, seen, state = isolated
    tick()
    tick(11)
    first = report()["skills"][0]
    install(root, "New Studio", "test.child")
    apps["test.child"] = dict(version="1", types=["txt"])
    tick(11)
    tick(11)
    assert report()["verified"] == 2
    result = c.post(URL + "/lab/" + first["id"] + "/forget", json=dict(revision=first["revision"]))
    assert result.status_code == 200, result.text
    assert not report()["skills"] and not report()["verified"]
    tick(11)
    assert all(row["application"] != "Sample Studio" for row in report()["plans"] + report()["skills"])


def test_specific_counterexample_and_repair(isolated):
    _, c, root, _, tick, report, apps, seen, state = isolated
    tick()
    tick(11)
    first = report()["skills"][0]
    path = URL + "/lab/" + first["id"] + "/correct"
    assert c.post(path, json=dict(revision=first["revision"] + 1)).status_code == 409
    assert c.post(path, json=dict(revision=first["revision"])).status_code == 200
    assert not report()["verified"]
    tick(11)
    assert report()["recent"][0]["phase"] == "repair"
    assert report()["skills"][0]["evidence"] == 1


def test_no_implied_consent_or_personal_fallback(isolated, monkeypatch):
    from tests.test_home_requests import inbox

    _, c, _, _, tick, report, apps, seen, state = isolated
    apps["org.example.SampleStudio"]["types"] = []
    tick()
    assert not seen and not report()["ready"]
    apps["org.example.SampleStudio"]["types"] = ["txt"]
    (g,) = inbox(c)["grants"]
    c.post("/v2/home/grants/" + g["id"] + "/revoke", json={"revision": g["revision"]}).raise_for_status()
    tick(11)
    assert not seen and report()["ready"] == 0


def test_rejected_sample_and_version_change(isolated, monkeypatch):
    import fairy.lab_study as study

    _, _, _, _, tick, report, apps, seen, state = isolated
    tick()
    with monkeypatch.context() as alias:
        alias.setattr(study.secrets, "token_hex", lambda n: seen[0].sample)
        tick(11)
        assert len(seen) == 1 and report()["verified"] == 0
    tick(11)
    assert report()["verified"] == 1
    apps["org.example.SampleStudio"]["version"] = "2"
    assert not report()["verified"]
    tick(11)
    assert report()["skills"][0]["evidence"] == 1


def test_daily_contacts_and_desktop_exercises_never_charge_one_another(idle):
    obj, c, root, cycle, _, seen = idle
    with obj.db.tx() as s:
        for _ in range(6):
            r = obj.db.add(
                s,
                "owner",
                "home_activity",
                dict(activity="read", autonomous=True, space="life"),
                "completed",
            )
            r.created_at = (NOON - timedelta(minutes=45)).isoformat()
    cycle()
    assert len(seen) == 1
    cycle(11)
    cycle(11)
    assert len(seen) == 2
    with obj.db.sessions() as s:
        assert len(home._automatic_history(s)) == 6
    assert c.get(URL).json()["study"]["used"] == 2


@pytest.mark.parametrize("layout,expected", [("direct", False), ("edit", True)])
def test_advanced_course_requires_observed_edit_capability(isolated, layout, expected):
    _, _, _, _, tick, report, _, seen, state = isolated
    state["layout"] = layout
    tick()
    tick(11)
    assert bool(report()["plans"]) == expected
    if expected:
        assert report()["plans"][0]["phase"] == "extend"
        tick(11)
        assert "undo" in seen[-1].actions


def test_two_lanes_prevent_unintended_fallback_and_stale_transfer(isolated):
    _, c, root, _, tick, report, apps, seen, state = isolated
    inventory = c.get(URL).json()["study"]["inventory"]
    item = next(row for row in inventory if row["application"] == "Sample Studio")
    assert item["lab"] == "独立虚拟机可练习 · 纯文本"
    assert item["state"] == "unavailable"
    tick()
    tick(11)
    install(root, "Blank Paper", "test.paper")
    apps["test.paper"] = dict(version="1", types=["txt"])
    tick(11)
    assert report()["recent"][0]["phase"] == "transfer"
    apps["org.example.SampleStudio"]["version"] = "changed"
    assert all(skill["level"] == "recheck" for skill in report()["skills"])


def test_unexpected_io_and_early_abandonment_never_publish(isolated, monkeypatch):
    from fairy import lab_runtime as rt

    _, _, _, _, tick, report, apps, _, _ = isolated

    @contextmanager
    def refusing(job, check):
        yield Surface(job["sample"], "direct")
        raise OSError("private detail")

    monkeypatch.setattr(rt, "session", refusing)
    tick()
    assert not report()["skills"] and report()["recent"][0]["status"] == "blocked"
    assert "private detail" not in str(report())


def test_closed_session_prevents_host_budget_or_vm_overlap(isolated, monkeypatch):
    from fairy import lab_study

    obj, c, root, now, tick, report, apps, seen, state = isolated
    assert lab_study.claim(obj, now[0], apps)
    monkeypatch.setattr(practice_lab, "profile", lambda _: "editor")
    from fairy import skill_growth

    with obj.db.sessions() as s:
        assert "隔离" in skill_growth.account(s, home.check_enabled(s), now[0])[2]


def test_replay_untrusted_catalog_and_failed_registration(tmp_path, monkeypatch):
    import json

    from fairy import lab_runtime as rt

    base = tmp_path / "private"
    base.mkdir(mode=0o700)
    monkeypatch.setenv("FAIRY_LAB_ROOT", str(base))
    for name in (*rt.FILES, "FairyLabHost"):
        (base / name).write_text("stub")
    (base / "catalog.json").write_text(json.dumps([dict(id="org.demo", version="1", types=["txt"])]))
    (base / "enrolled.json").write_text(json.dumps({"seal": rt.seal(base)}))
    assert rt.inventory()["org.demo"]["types"] == ["txt"]
    (base / "machine").write_text("stale")
    assert rt.inventory() == {}


@pytest.mark.skipif(
    __import__("sys").platform != "darwin",
    reason="APFS copy-on-write requires Apple clonefile",
)
def test_apfs_restoration_and_no_overlapping_lease(tmp_path):
    import tempfile

    from fairy import lab_runtime as rt
    from fairy.lab_course import Stopped

    root = tmp_path / "base"
    root.mkdir(mode=0o700)
    for name in rt.FILES:
        (root / name).write_bytes(b"baseline")
    with rt.exclusive(root):
        with pytest.raises(Stopped, match="busy"):
            with rt.exclusive(root):
                raise AssertionError("lease bypass")
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path = type(root)(tmp)
            rt.clone(root, path, lambda: None)
            assert (path / "System.img").read_bytes() == b"baseline"
            (path / "System.img").write_bytes(b"guest changes")
            (path / "aux").write_bytes(b"guest state")
            assert all((root / name).read_bytes() == b"baseline" for name in rt.FILES)
        assert not path.exists()
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path = type(root)(tmp)
            rt.clone(root, path, lambda: None)
            assert all((path / name).read_bytes() == b"baseline" for name in rt.FILES)


def test_unexpected_runner_cleanup_and_heartbeat(tmp_path):
    import json
    from types import SimpleNamespace

    from fairy import lab_runtime as rt
    from fairy.lab_course import Stopped

    session = rt.prepare(tmp_path)
    requests = []

    def guard():
        f = tmp_path / "Lessons/step-0.json"
        if f.exists():
            req = json.loads(f.read_text())
            assert req["session"] == session
            assert set(req) == {
                "session",
                "nonce",
                "operation",
                "expires",
                "index",
                "sample",
                "format",
                "app",
            }
            requests.append(req)
            (tmp_path / "Results/step-0.json").write_text(
                json.dumps({"nonce": "forged", "available": ["copy"]})
            )

    guest = rt.Guest(
        tmp_path,
        SimpleNamespace(poll=lambda: None),
        session,
        {"app": "demo", "format": "txt", "sample": uuid4().hex, "secret": "private"},
        guard,
    )
    with pytest.raises(Stopped, match="unknown"):
        guest.step("open")
    assert len(requests) == 1


def test_signature_checks_never_hold_owner_write_lock(isolated, monkeypatch):
    obj, _, _, _, tick, _, _, seen, _ = isolated
    original = obj.db.tx
    inside = []
    probes = []

    @contextmanager
    def instrumented(*args, **kwargs):
        with original(*args, **kwargs) as s:
            inside.append(True)
            try:
                yield s
            finally:
                inside.pop()

    def probe(app, *, preview=False):
        assert not inside, "signature probe under owner lock"
        probes.append(preview)
        return True

    monkeypatch.setattr(obj.db, "tx", instrumented)
    monkeypatch.setattr(practice_lab, "signature_ok", probe)
    tick()
    assert seen and probes == [True, False]


def test_app_disappears_after_signature_preflight(isolated, monkeypatch):
    obj, _, _, _, tick, report, _, seen, _ = isolated
    from fairy import mac_bridge

    def changed(app, *, preview=False):
        if not preview:
            monkeypatch.setattr(mac_bridge, "launch_identity", lambda name: None)
        return True

    monkeypatch.setattr(practice_lab, "signature_ok", changed)
    tick()
    assert not seen and not report()["skills"]


def test_enroll_only_authorized_targets():
    from scripts.mac_lab import enrollable

    apps = [
        dict(id="org.example.reader", version="1", types=["pdf"]),
        dict(id="org.example.writer", version="2", types=["txt"]),
    ]
    assert enrollable(apps, []) == apps
    assert enrollable(apps, ["org.example.reader"]) == apps[:1]
    with pytest.raises(ValueError):
        enrollable(apps, ["org.unknown"])
    with pytest.raises(ValueError):
        enrollable(apps + apps, ["org.example.reader"])


def test_guest_login_settles_before_first_request(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fairy import lab_runtime as rt

    token = rt.prepare(tmp_path)
    results = tmp_path / "Results"
    catalog = results / "catalog.json"
    catalog.write_text("[]")
    clock = [0.0]
    checks = []
    monkeypatch.setattr(rt.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rt.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    guest = rt.Guest(
        tmp_path,
        SimpleNamespace(poll=lambda: None),
        token,
        {},
        lambda: checks.append(clock[0]),
    )
    assert guest.ready_catalog() == catalog
    assert 10 <= clock[0] <= 11 and len(checks) >= 10
    assert not (tmp_path / "Lessons/step-0.json").exists()

    def busy():
        if clock[0] > 12:
            raise rt.Stopped("guard")

    guest.guard = busy
    with pytest.raises(rt.Stopped, match="guard"):
        guest.ready_catalog()
    assert clock[0] <= 13


@pytest.mark.parametrize("stage", ["blocked", "failed", "invalid"])
def test_guest_bad_startup_preempts_even_existing_catalog(tmp_path, stage):
    import json
    from types import SimpleNamespace

    from fairy import lab_runtime as rt

    token = rt.prepare(tmp_path)
    (tmp_path / "Results/stage.json").write_text(json.dumps({"stage": stage}))
    (tmp_path / "Results/catalog.json").write_text("[]")
    guest = rt.Guest(tmp_path, SimpleNamespace(poll=lambda: None), token, {}, lambda: None)
    with pytest.raises(rt.Stopped, match="guest"):
        guest.ready_catalog()


@pytest.mark.parametrize("recovers", [True, False])
def test_delayed_control_is_observed_once_without_replaying_selection(recovers):
    from fairy import lab_course

    class Delayed(Surface):
        def step(self, verb):
            frame = super().step(verb)
            if verb == "select" or not recovers:
                frame["available"] = ["select"]
            return frame

    token = uuid4().hex
    ui = Delayed(token, "select")
    if recovers:
        result = lab_course.solve(ui, "capture", token, [], lambda: None)
        assert result["method"] == ["select", "copy"]
        assert ui.actions == ["open", "select", "observe", "copy"]
    else:
        with pytest.raises(lab_course.Stopped, match="unsupported"):
            lab_course.solve(ui, "capture", token, [], lambda: None)
        assert ui.actions == ["open", "select", "observe"]


def test_guest_request_is_published_once_and_never_overwritten(tmp_path):
    from types import SimpleNamespace

    from fairy import lab_runtime as rt

    session = rt.prepare(tmp_path)
    request = tmp_path / "Lessons/step-0.json"
    request.write_bytes(b"already delivered")
    guest = rt.Guest(
        tmp_path,
        SimpleNamespace(poll=lambda: 1),
        session,
        {"app": "org.demo", "format": "txt", "sample": uuid4().hex},
        lambda: None,
    )
    with pytest.raises(rt.Stopped, match="unknown"):
        guest.step("open")
    assert request.read_bytes() == b"already delivered"


def test_late_visibility_only_refreshes_the_directory(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from fairy import lab_runtime as rt

    token = rt.prepare(tmp_path)
    inbox = tmp_path / "Lessons"
    clock = [0.0]
    seen = set()
    monkeypatch.setattr(rt.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rt.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))

    def check():
        for path in inbox.glob("step-*.json"):
            seen.add((path.name, path.stat().st_ino, path.read_bytes()))
            if len(list(inbox.glob(".refresh-*"))) >= 2:
                ack = {"nonce": rt.read_json(path)["nonce"], "available": ["select"]}
                (tmp_path / "Results" / path.name).write_text(json.dumps(ack))

    guest = rt.Guest(
        tmp_path,
        SimpleNamespace(poll=lambda: None),
        token,
        {"app": "org.demo", "format": "txt", "sample": uuid4().hex},
        check,
    )
    assert guest.step("open")["available"] == ["select"]
    assert len(seen) == guest.index == 1
    assert 5 <= clock[0] < 7


@pytest.mark.parametrize("drift", [False, True])
def test_restore_waits_for_menus_without_repeating_an_edit(drift):
    from fairy import lab_course

    class SlowEdit(Surface):
        def step(self, verb):
            frame = super().step(verb)
            if verb == "copy" and "paste" not in self.actions:
                frame["available"].remove("paste")
            if verb == "paste":
                frame["available"].remove("undo")
            if verb == "observe" and self.edited and drift:
                frame["changed"] = False
            return frame

    sample = uuid4().hex
    ui = SlowEdit(sample, "edit")
    if drift:
        with pytest.raises(lab_course.Stopped, match="unknown"):
            lab_course.solve(ui, "restore", sample, [], lambda: None)
        assert ui.actions[-2:] == ["paste", "observe"]
    else:
        result = lab_course.solve(ui, "restore", sample, [], lambda: None)
        assert result["method"] == ["select", "copy", "paste", "undo", "select", "copy"]
        assert ui.actions.count("observe") == 2
    assert ui.actions.count("paste") == 1


@pytest.mark.parametrize("editable", [True, False])
def test_discover_delayed_editing_without_writing_or_losing_capture(editable):
    from fairy import lab_course

    class Candidate(Surface):
        def step(self, verb):
            frame = super().step(verb)
            if verb == "copy" and "paste" in frame["available"]:
                frame["available"].remove("paste")
            return frame

    sample = uuid4().hex
    ui = Candidate(sample, "edit" if editable else "select")
    outcome = lab_course.solve(ui, "capture", sample, [], lambda: None, probe_edit=True)
    assert outcome["editable"] is editable
    assert outcome["method"] == ["select", "copy"]
    assert ui.actions == ["open", "select", "copy", "observe"]


def test_source_planning_is_separate_from_evidence(isolated, monkeypatch):
    from fairy import lab_supply
    _, _, _, _, tick, report, entries, seen, _ = isolated
    key = "org.example.SampleStudio"
    entries.clear()
    entries["org.example.other"] = dict(version="1", types=["txt"], baseline="clone")
    monkeypatch.setattr(lab_supply, "sources", lambda: {key: dict(types=["txt"], digest="A")})
    lab = report()
    assert not lab["ready"] and not lab["verified"] and lab["preparing"]
    assert lab["plans"] and not seen
    tick()
    assert len(seen) == 1 and not report()["verified"]
    tick(11)
    assert report()["verified"] == 1
    monkeypatch.setattr(lab_supply, "sources", lambda: {})
    tick(11)
    assert len(seen) == 2 and not report()["verified"]


def test_read_out_alternative_requires_independent_evidence():
    from fairy import lab_course as c
    sample = uuid4().hex
    class Viewer:
        digest = sha256(sample.encode()).hexdigest()
        def step(self, op):
            return {"available":["inspect"], "digest": self.digest if op == "inspect" else None}
    viewer = Viewer()
    solved = c.solve(viewer, "capture", sample, ["select","copy"], lambda:None)
    assert solved["method"] == ["inspect"] and solved["repaired"]
    viewer.digest = "unrelated"
    with pytest.raises(c.Stopped, match="mismatch"):
        c.solve(viewer, "capture", sample, [], lambda:None)


def test_permission_failure_deferred_across_formats_and_expires_by_scope(isolated,monkeypatch):
    from fairy import lab_runtime
    _, c, root, _, tick, report, apps, seen, _ = isolated
    apps["org.example.SampleStudio"]["types"].append("md")
    original = lab_runtime.session

    @contextmanager
    def blocked(job, guard):
        with original(job,guard) as surface:
            surface.step = lambda op: {"blocked":"permission"}
            yield surface
    monkeypatch.setattr(lab_runtime,"session",blocked)
    tick()
    item, = report()["assistance"]
    assert not report()["ready"] and not report()["plans"]
    tick(24 * 60)
    assert len(seen)==1
    monkeypatch.setattr(lab_runtime,"session",original)
    install(root,"Independent","org.demo.independent")
    apps["org.demo.independent"] = dict(version="5",types=["txt"])
    tick(11)
    assert len(seen)==2 and report()["recent"][0]["application"]=="Independent"
    path = URL+"/lab/"+item["id"]
    c.post(path+"/dismiss",json=dict(revision=item["revision"])).raise_for_status()
    assert c.post(path+"/retry",json=dict(revision=item["revision"])).status_code==409
    newer,=report()["assistance"]
    assert newer["dismissed"]
    c.post(path+"/retry",json=dict(revision=newer["revision"])).raise_for_status()
    assert not report()["assistance"] and not report()["verified"]
    tick(11)
    tick(11)
    assert len(seen)==4


def test_clock_session_defends_offline_boot(tmp_path,monkeypatch):
    from fairy import lab_runtime as rt
    import json
    from types import SimpleNamespace
    result = tmp_path/"Results"
    result.mkdir()
    (result/"catalog.json").write_text("[]")
    clock = result/"clock.json"
    clock.write_text(json.dumps(dict(session="wrong",time="23")))
    guest = rt.Guest(tmp_path,SimpleNamespace(poll=lambda:None),"v34",{},lambda:None)
    with pytest.raises(rt.Stopped,match="clock"):
        guest.ready_catalog()
    clock.write_text(json.dumps(dict(session="v34",time="23")))
    monkeypatch.setattr(rt,"LOGIN_GRACE",0)
    guest.ready_catalog()
    assert guest.clock[0]==23


def test_readable_document_recovers_when_copy_never_appears():
    from fairy import lab_course
    sample = uuid4().hex
    class Document:
        def step(self, op):
            assert op in ("open", "select", "observe", "inspect")
            return dict(available=["select", "inspect"], changed=False, selected=op != "open",
                        digest=sha256(sample.encode()).hexdigest() if op == "inspect" else None)
    result = lab_course.solve(Document(), "capture", sample, ["select", "copy"], lambda: None, probe_edit=True)
    assert result["method"] == ["select", "inspect"] and result["repaired"] and not result["editable"]
