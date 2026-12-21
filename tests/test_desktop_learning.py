"""No production AX, accounts, model or files. Only a control surface is simulated."""

import pytest
from fastapi import HTTPException

from fairy import home, home_tasks
from tests.test_chat_todos import send
from tests.test_home_requests import inbox, respond
from tests import test_installed_apps

software = test_installed_apps.software


def node(role, name, value="", **options):
    return dict(role=role, name=name, value=value, enabled=True, **options)


class Surface:
    def __init__(self, entry="书房", landing=None, player=False):
        self.entry, self.landing, self.player = entry, landing, player
        self.actions = []
        self.panel, self.typed, self.playing = "", "", False
        self.clock = 0
        self.gate = None
        self.frozen = False
        self.window = "1:5"

    def observe(self):
        tabs = [node("tab", name, selected=name == self.panel) for name in ("甲", self.entry)]
        if self.landing:
            tabs.append(node("tab", self.landing))
        if self.panel == self.entry:
            tabs.append(node("search", "关键词", "match" if self.typed else ""))
            if self.typed:
                tabs.append(node("heading", self.typed))
                if self.player:
                    if self.playing:
                        self.clock += int(not self.frozen)
                    tabs.extend(
                        [
                            node("button", "Pause" if self.playing else "Play"),
                            node("progress", "Playback", str(self.clock)),
                        ]
                    )
        if self.gate:
            tabs.insert(0, node("text", self.gate))
        for n, tab in enumerate(tabs):
            tab.update(anchor=str(n), frame=f"{n * 10} 20 30 40")
        return dict(window=self.window, nodes=tabs, truncated=False)

    def perform(self, window, verb, target, query):
        assert window == self.window
        self.actions.append((verb, target["name"]))
        if verb == "fill":
            assert not self.typed
            self.typed = query
        elif target["role"] == "tab":
            self.panel = target["name"]
        elif target["name"] == "Play":
            self.playing = True


def test_client_surface_is_owner_only_and_needs_no_environment_probe(owner_app):
    _, c = owner_app
    response = c.get("/v2/home/software")
    assert response.status_code == 200
    assert not response.json()["active"] and response.json()["skills"] == []
    assert "no-store" in response.headers["cache-control"]
    assert c.get("/v2/home/software", headers={"Authorization": ""}).status_code == 401


def test_explores_then_reuses_on_new_subject_and_repairs_only_changed_step():
    from fairy import software_engine as engine

    surface = Surface()
    first = engine.solve(surface, "find", "星尘2", lambda: None)
    assert first["proof"] == "found" and surface.typed == "星尘2"
    assert "星尘" not in str(first) and "书房" not in str(first)
    other = Surface()
    used = engine.solve(other, "find", "空间站 3", lambda: None, first["route"])
    assert other.typed == "空间站 3" and used["reused"] >= 2
    assert len(other.actions) < len(surface.actions)
    changed = Surface("丙")
    fixed = engine.solve(changed, "find", "测试", lambda: None, first["route"])
    assert fixed["repairs"] and fixed["route"] != first["route"]
    again = Surface("丙")
    assert engine.solve(again, "find", "另一次", lambda: None, fixed["route"])["repairs"] == 0
    assert len(again.actions) < len(changed.actions)


def test_progress_and_repeat_protection():
    from fairy import software_engine as engine

    player = Surface(player=True)
    assert engine.solve(player, "play", "影片2", lambda: None)["proof"] == "playing"
    frozen = Surface(player=True)
    frozen.frozen = True
    with pytest.raises(HTTPException) as err:
        engine.solve(frozen, "play", "影片2", lambda: None)
    assert err.value.detail == "skill_unverified" and frozen.actions.count(("press", "Play")) == 1


@pytest.mark.parametrize(
    "gate,reason",
    [("请先登录", "login_required"), ("安全验证", "verification_required"), ("付费观看", "payment_required")],
)
def test_wall_before_input(gate, reason):
    from fairy import software_engine as engine

    surface = Surface()
    surface.gate = gate
    with pytest.raises(HTTPException) as err:
        engine.solve(surface, "find", "星尘", lambda: None)
    assert err.value.detail == reason and not surface.actions


def test_stop_and_ambiguous_actions():
    from fairy import software_engine as engine

    surface = Surface()

    def check():
        if surface.actions:
            raise HTTPException(409, "desktop_interrupted")

    with pytest.raises(HTTPException):
        engine.solve(surface, "find", "星尘", check)
    assert len(surface.actions) == 1
    ambiguous = Surface("甲")
    with pytest.raises(HTTPException):
        engine.solve(ambiguous, "find", "星尘", lambda: None)
    assert not ambiguous.actions


def test_worker_learns_and_forgets_with_owner_approval(software, monkeypatch):
    bridge, c, root = software
    service = bridge.service
    from tests.test_home import setup

    setup(c, auto_learn=True)
    service.configure(0, {"mac_execute": True, "mac_installed_apps": True})
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    from fairy import software_skills as skills

    surfaces = []

    def create(*args):
        surface = Surface()
        surfaces.append(surface)
        return surface

    monkeypatch.setattr(skills, "native_surface", create)
    for index, term in enumerate(["星尘2", "山海 3"]):
        reply = send(c, "在Mac上用Sample Studio搜索" + term)
        assert "确认" in reply["reply"]
        item = next(i for i in inbox(c)["items"] if i["status"] == "pending")
        assert term in item["detail"] and "Sample Studio" in item["detail"]
        assert len(surfaces) == index
        respond(c, item, "allow_once").raise_for_status()
        result = home_tasks.tick(service)
        assert result["status"] == "completed", result
        assert surfaces[-1].typed == term
    assert len(surfaces[1].actions) < len(surfaces[0].actions)
    report = c.get("/v2/home/software").raise_for_status().json()
    assert "星尘2" not in str(report) and "山海" not in str(report) and "书房" not in str(report)
    (skill,) = report["skills"]
    assert skill["evidence"] == 2 and skill["level"] == "verified"
    remove = "/v2/home/software/" + skill["id"] + "/forget"
    assert c.post(remove, json={"revision": skill["revision"] + 1}).status_code == 409
    c.post(remove, json={"revision": skill["revision"]}).raise_for_status()
    assert not c.get("/v2/home/software").json()["skills"]


def test_occupied_fields_and_unrelated_tab_changes_are_safe():
    from fairy import software_engine as engine

    surface = Surface()
    surface.observe = lambda: dict(
        window=surface.window, nodes=[node("tab", "V"), node("search", "Find", "occupied")]
    )
    with pytest.raises(HTTPException):
        engine.solve(surface, "find", "X", lambda: None)
    assert not surface.actions
    nested = Surface()

    def next_level():
        nxt = [[node("tab", "A")], [node("tab", "B")], [node("search", "S")], [node("heading", "XX")]]
        return dict(window=nested.window, nodes=nxt[len(nested.actions)])

    nested.observe = next_level
    result = engine.solve(nested, "find", "XX", lambda: None)
    assert len(result["route"]) == 3


@pytest.fixture
def lab(software, monkeypatch):
    from tests.test_home import setup
    from fairy import software_skills

    bridge, c, root = software
    service = bridge.service
    service.configure(0, {"mac_execute": True, "mac_installed_apps": True})
    setup(c, auto_learn=True)
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    surfaces = []

    def factory(*args):
        return surfaces.pop(0)

    monkeypatch.setattr(software_skills, "native_surface", factory)
    return service, c, surfaces


def practice(c, term, app="Sample Studio", goal="find"):
    return (
        c.post(
            "/v2/home/software/practice",
            headers={"Idempotency-Key": str(abs(hash((term, app, goal))))},
            json=dict(application=app, subject=term, goal=goal),
        )
        .raise_for_status()
        .json()
    )


def allow(c, choice="allow_once"):
    card = next(i for i in inbox(c)["items"] if i["status"] == "pending")
    respond(c, card, choice).raise_for_status()


def test_scope_transfer_correction_and_replay(lab):
    service, c, surfaces = lab
    assert practice(c, "松树") == practice(c, "松树")
    allow(c, "allow_always")
    surfaces.extend([Surface(), Surface(), Surface()])
    assert home_tasks.tick(service)["status"] == "completed"
    assert practice(c, "松树")["status"] == "completed"
    assert practice(c, "河流")["status"] == "queued"
    assert home_tasks.tick(service)["status"] == "completed"
    assert practice(c, "流水", "Google Chrome")["status"] == "awaiting_approval"
    allow(c)
    assert home_tasks.tick(service)["status"] == "completed"
    other, first = c.get("/v2/home/software").json()["skills"]
    assert other["origin"] == "transfer" and other["reused"] == 2 and other["evidence"] == 1
    url = "/v2/home/software/" + first["id"] + "/correct"
    c.post(url, json={"revision": first["revision"]}).raise_for_status()
    (corrected,) = c.get("/v2/home/software").json()["skills"]
    assert corrected["steps"] == [] and corrected["level"] == "recheck"
    surfaces.append(Surface())
    assert practice(c, "星系")["status"] == "queued"
    assert home_tasks.tick(service)["status"] == "completed"
    (new,) = c.get("/v2/home/software").json()["skills"]
    assert new["origin"] == "explore" and new["reused"] == 0 and new["evidence"] == 1


def test_failed_verification_demotes_and_prevents_automatic_selection(lab):
    service, c, surfaces = lab
    surfaces.extend([Surface(), Surface(), Surface("甲")])
    for term in ["日光", "月光"]:
        practice(c, term)
        allow(c)
        assert home_tasks.tick(service)["status"] == "completed"
    r = c.get("/v2/home/software").json()
    assert r["recommended"] == {"find": "Sample Studio"}
    reply = send(c, "在 Mac 上自己选应用搜索星光")
    assert "Sample Studio" in reply["reply"]
    allow(c)
    assert home_tasks.tick(service)["status"] == "blocked"
    r = c.get("/v2/home/software").json()
    assert not r["recommended"] and r["skills"][0]["level"] == "recheck"
    assert "证据" in r["latest"] and "星光" not in str(r)


def test_withdrawal_and_handoff_stop_a_method(lab):
    from fairy import desktop_control, software_skills

    service, c, surfaces = lab
    for term in ["空谷", "高山"]:
        surfaces.append(Surface())
        practice(c, term)
        allow(c)
        assert home_tasks.tick(service)["status"] == "completed"
    with service.db.tx() as s:
        receipt = s.scalar(home._rows("home_activity", "completed"))
        home._change(receipt, "revoked")
    r = c.get("/v2/home/software").json()
    assert r["skills"][0]["level"] == "recheck" and not r["recommended"]

    class Interrupted(Surface):
        def perform(self, *args):
            super().perform(*args)
            with service.db.tx() as s:
                desktop_control.change(service.db, s, True, desktop_control.state(s)[1])

    case = Interrupted()
    surfaces.append(case)
    practice(c, "山峰")
    allow(c)
    assert home_tasks.tick(service)["status"] != "completed"
    assert len(case.actions) == 1 and case.actions[0][1] == "甲"
    with service.db.sessions() as s:
        assert len(list(s.scalars(home._rows(software_skills.KIND)))) == 1


def test_software_learning_disabled_does_not_persist(lab):
    from tests.test_home import setup

    service, c, surfaces = lab
    setup(c, auto_learn=False)
    surfaces.append(Surface())
    practice(c, "未保留")
    allow(c)
    assert home_tasks.tick(service)["status"] == "completed"
    result = c.get("/v2/home/software").json()
    assert not result["skills"] and not result["learning"]


def test_visible_goal_outranks_old_navigation_and_never_double_dispatches():
    from fairy import software_engine as engine

    plan = engine.solve(Surface(), "find", "天空", lambda: None)
    current = Surface()
    current.entry = current.panel = ""
    current.observe = lambda: dict(
        window=current.window,
        nodes=[node("tab", "书房"), node("search", "搜索")]
        + ([node("heading", current.typed)] if current.typed else []),
    )
    result = engine.solve(current, "find", "海面", lambda: None, plan["route"])
    assert current.actions == [("fill", "搜索")]
    assert result["effects"] == ["found"]
    case = Surface()
    calls = []

    def lost(*args):
        calls.append(1)
        raise HTTPException(409, "outcome_unknown")

    case.perform = lost
    with pytest.raises(HTTPException) as error:
        engine.solve(case, "find", "未知", lambda: None)
    assert error.value.detail == "outcome_unknown" and calls == [1]


def test_current_goal_must_have_unambiguous_proof():
    from fairy import software_engine as engine

    case = Surface()
    case.observe = lambda: dict(
        window="w", nodes=[node("heading", "片名"), node("heading", "片名"), node("button", "Play")]
    )
    with pytest.raises(HTTPException) as error:
        engine.solve(case, "play", "片名", lambda: None)
    assert not case.actions and error.value.detail == "skill_ambiguous"
    page = Surface()
    page.observe = lambda: dict(
        window="w", nodes=[node("heading", "山水"), node("text", "这是本次测试准备的独立正文段落。")]
    )
    assert engine.solve(page, "read", "山水", lambda: None)["proof"] == "opened"
    assert engine.solve(Surface(), "navigate", "书房", lambda: None)["proof"] == "selected"


def test_changed_installation_cannot_inherit_queued_practice(software, lab):
    service, c, surfaces = lab
    practice(c, "新装")
    allow(c)
    (software[2] / "Sample Studio.app" / "changed").touch()
    assert home_tasks.tick(service)["status"] == "blocked"
    assert not c.get("/v2/home/software").json()["skills"]


def test_revocation_stops_queued_practice(lab):
    from fairy import home_consent

    service, c, surfaces = lab
    practice(c, "暖阳")
    allow(c, "allow_always")
    surfaces.append(Surface())
    assert home_tasks.tick(service)["status"] == "completed"
    assert practice(c, "繁星")["status"] == "queued"
    with service.db.tx() as s:
        (item,) = home_consent.grants(s)
        home_consent.revoke(service.db, s, item["id"], item["revision"])
    assert home_tasks.tick(service) is None
    assert practice(c, "繁星")["status"] == "paused"
    assert practice(c, "晴空")["status"] == "awaiting_approval"


def test_model_can_only_choose_from_live_safe_candidates(monkeypatch, lab):
    from fairy import software_engine as engine, software_skills, home_intent
    from types import SimpleNamespace

    service, c, surfaces = lab
    with service.db.tx() as s:
        data = dict(ollama_model="fixture", ollama_base_url="http://127.0.0.1:5000")
        old = s.scalar(home._rows("model_config", "active"))
        if old:
            home._change(old, "active", **data)
        else:
            service.db.add(s, "owner", "model_config", data)
    calls = []

    def invalid(url, body):
        calls.append(body["messages"])
        return {"index": 0, "command": "buy"}

    monkeypatch.setattr(home_intent, "ask_local", invalid)
    with service.db.sessions() as s:
        rank = software_skills.ranker(s, SimpleNamespace(local_choice=True), "find")
    case = Surface(landing="删除记录")
    engine.solve(case, "find", "蓝色 78", lambda: None, rank=rank)
    assert calls and "删除记录" not in str(calls) and "蓝色 78" not in str(calls)
    assert ("press", "删除记录") not in case.actions
    assert engine.solve(Surface(), "find", "样品2", lambda: None, rank=lambda _: 1)["attempts"] == 2


@pytest.mark.parametrize(
    "value",
    ["https://example.com", "密码abc", "给他发验证码", "123456789012", "person@example.com", "path/to/file"],
)
def test_practice_rejects_sensitive_parameters_before_the_queue(value):
    from fairy.software_skills import SoftwarePractice

    with pytest.raises(ValueError):
        SoftwarePractice(application="App", goal="find", subject=value)


def test_control_drift_and_changed_window_never_retry_a_post():
    from fairy import software_engine as engine

    class Drifting(Surface):
        changed = False

        def perform(self, window, verb, target, query):
            if not self.changed:
                self.changed = True
                self.entry = "星河"
                raise HTTPException(409, "stale_control")
            super().perform(window, verb, target, query)

    case = Drifting()
    engine.solve(case, "find", "曲谱", lambda: None)
    assert case.actions == [("press", "甲"), ("press", "星河"), ("fill", "关键词")]
    case = Surface()

    def switch():
        if case.actions:
            case.window = "other"

    with pytest.raises(HTTPException) as err:
        engine.solve(case, "find", "新闻", switch)
    assert err.value.detail == "focus_mismatch" and len(case.actions) == 1


def test_playback_auth_requires_specific_consent_and_login_asks_without_learning(lab):
    service, c, surfaces = lab
    practice(c, "星球", goal="play")
    card = next(i for i in inbox(c)["items"] if i["status"] == "pending")
    assert all(a["choice"] != "allow_always" for a in card["actions"])
    respond(c, card, "allow_once").raise_for_status()
    blocked = Surface()
    blocked.gate = "请先登录"
    surfaces.append(blocked)
    result = home_tasks.tick(service)
    assert result["code"] == "login_required" and not blocked.actions
    assert not c.get("/v2/home/software").json()["skills"]
    assert any(i["category"] == "account" for i in inbox(c)["items"])


@pytest.mark.parametrize("samples,success", [([0.4, 1.1], True), ([0.4, 0.4], False), ([1.0, 0.4], False), ([0.4, None], False)])
def test_stale_slider_needs_two_fresh_samples_after_our_play(samples, success):
    from fairy import software_engine as engine

    player = Surface(player=True)
    player.frozen = True
    calls = []

    def refresh(target):
        assert target["role"] == "progress" and target["name"] == "Playback"
        calls.append(target)
        return samples[len(calls) - 1]

    player.sample_progress = refresh
    if success:
        assert engine.solve(player, "play", "影片2", lambda: None)["proof"] == "playing"
    else:
        with pytest.raises(HTTPException) as err:
            engine.solve(player, "play", "影片2", lambda: None)
        assert err.value.detail == "skill_unverified"
    assert len(calls) == 2 and player.actions.count(("press", "Play")) == 1


def test_progress_sampling_avoids_existing_playback_or_ambiguous_sliders():
    from fairy import software_engine as engine

    for playing in (False, True):
        player = Surface(player=True)
        player.frozen = True
        player.playing = playing
        original = player.observe

        def observe():
            frame = original()
            if not playing:
                frame["nodes"].append(node("progress", "Timeline", "0"))
            return frame

        player.observe = observe
        player.sample_progress = lambda _: pytest.fail("must not change focus")
        with pytest.raises(HTTPException) as err:
            engine.solve(player, "play", "影片2", lambda: None)
        assert err.value.detail == "skill_unverified"


def test_clocked_progress_precedes_countdown_but_not_an_ordinary_progress_bar():
    from fairy import software_engine as engine

    controls = [node("text", "0:23"), node("progress", "Progress Bar", "13.59")]
    assert engine.elapsed(controls) == ("clock", 23)
    controls[1]["mediaTime"] = True
    assert engine.elapsed(controls) == ("progressbar", 13.59)
    controls.append(node("progress", "Media", "1.1", mediaTime=True))
    assert engine.elapsed(controls) is None


def test_handoff_between_progress_samples_stops_immediately():
    from fairy import software_engine as engine

    player = Surface(player=True)
    player.frozen = True
    samples = []
    player.sample_progress = lambda item: samples.append(item) or 1

    def check():
        if samples:
            raise HTTPException(409, "desktop_interrupted")

    with pytest.raises(HTTPException) as err:
        engine.solve(player, "play", "影片2", check)
    assert err.value.detail == "desktop_interrupted" and len(samples) == 1


def test_extra_ocr_time_is_limited_to_read_only_verification(monkeypatch):
    import json
    from types import SimpleNamespace

    from fairy import software_skills

    calls = []

    def exchange(path, command, *, timeout, payload):
        calls.append((json.loads(payload)["action"], timeout))
        return SimpleNamespace(returncode=0, stdout='{"window":"1:5","matched":true,"posted":true}')

    monkeypatch.setattr(software_skills, "run_bridge", exchange)
    monkeypatch.setattr(software_skills, "mac_bridge_helper", lambda: "test")
    surface = software_skills.Native({"bundle_path": "/test", "bundle_id": "test"}, "query", lambda: None)
    surface.observe()
    assert surface.match_visible("1:5", "query")
    surface.perform("1:5", "press", {}, "query")
    assert calls == [("snapshot", 7), ("match", 15), ("press", 7)]
