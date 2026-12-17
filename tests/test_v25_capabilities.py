"""Live state is derived; only narrow versioned owner preferences can change."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from fairy import capability_center, desktop_control, initiative, outlook
from tests.test_v18_cognition import send
from tests.test_outlook import diary

URL = "/v2/cognition/capabilities"


def catalog(response):
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    result = response.json()
    assert datetime.fromisoformat(result["checked_at"]).tzinfo
    entries = {i["key"]: i for i in result["items"]}
    assert len(entries) == len(result["items"])
    assert set(capability_center._LABELS) <= entries.keys()
    assert all(i["evidence"] and i["next_step"] and i["state"] != "有条件" for i in entries.values())
    return entries


def change(c, name, enabled, revision, token="manage", **values):
    return c.post(URL, json=dict(key=name, enabled=enabled, revision=revision, **values),
                  headers={"Idempotency-Key": token})


def test_owner_only_live_view_and_no_claim_of_phone_access(owner_app):
    app, c = owner_app
    with TestClient(app) as guest:
        assert guest.get(URL).status_code == 401
    device = c.post("/v2/devices", json={"name": "reader"}, headers={"Idempotency-Key": "pair"}).json()
    headers = {"Authorization": "Bearer " + device["token"], "Idempotency-Key": "paired"}
    assert c.get(URL, headers=headers).status_code == 403
    assert c.post(URL, json=dict(key="initiative", enabled=True, revision=0), headers=headers).status_code == 403
    before = initiative.preferences(app.state.db)
    rows = catalog(c.get(URL))
    assert "手机" in rows["location"]["state"] and "按次" in str(rows["location"]["evidence"])
    assert {k for k, v in rows.items() if v.get("control")} == {"learning", "initiative", "briefings", "desktop"}
    assert before == initiative.preferences(app.state.db)
    assert not app.state.service.list("model_invocation")


@pytest.mark.parametrize("name,enabled,revision,extra", [
    ("location", True, 0, {}), ("desktop", 1, 0, {}), ("learning", False, True, {}),
    ("briefings", False, -1, {}), ("initiative", True, 0, {"state": "可用"}),
])
def test_reject_forged_authority(owner_app, name, enabled, revision, extra):
    _, c = owner_app
    assert change(c, name, enabled, revision, **extra).status_code == 422


def test_contact_retains_budget_and_control_replays_never_overwrite_new_decisions(owner_app):
    app, c = owner_app
    db = app.state.db
    before = initiative.set_preferences(db, enabled=False, daily_limit=1, quiet_start="23:01")
    control = catalog(c.get(URL))["initiative"]["control"]
    assert not control["enabled"]
    first = catalog(change(c, "initiative", True, control["revision"]))
    assert initiative.preferences(db) == {**before, "enabled": True}
    assert first["initiative"]["control"]["enabled"]
    assert change(c, "initiative", False, control["revision"], "stale").status_code == 409
    assert change(c, "learning", False, first["learning"]["control"]["revision"]).status_code == 409
    initiative.set_preferences(db, enabled=False)
    replay = catalog(change(c, "initiative", True, control["revision"]))
    assert not replay["initiative"]["control"]["enabled"]
    assert initiative.preferences(db) == before
    assert not app.state.service.list("initiative_attempt")


def test_capability_controls_share_existing_settings(owner_app):
    app, c = owner_app
    db = app.state.db
    rows = catalog(c.get(URL))
    for k in ("desktop", "learning", "briefings"):
        prev = rows[k]["control"]
        rows = catalog(change(c, k, not prev["enabled"], prev["revision"], k))
        now = rows[k]["control"]
        assert now["enabled"] != prev["enabled"] and now["revision"] > prev["revision"]
    assert not initiative.preferences(db)["reflection_enabled"]
    with db.sessions() as s:
        assert desktop_control.state(s)[0]
        assert outlook._data(outlook._row(s))["news_enabled"]
    assert not app.state.service.list("card")
    assert "接管" in rows["desktop"]["detail"]
    assert not rows["learning"]["control"]["enabled"]
    assert "关闭" in send(c, "你能主动学习吗")["reply"]
    assert not catalog(change(c, "briefings", False, rows["briefings"]["control"]["revision"], "revoke"))[
        "briefings"]["control"]["enabled"]


def test_actual_bridge_permission_loss_and_recovery(owner_app, monkeypatch):
    app, c = owner_app
    monkeypatch.setattr(capability_center, "_desktop", lambda s: capability_center.Status(True, "已获应用授权。"))
    states = {"accessibility_permission": True, "screen_recording_permission": False,
              "desktop_live": True, "desktop_guard": True, "desktop_vision": True}
    monkeypatch.setattr(app.state.mac_bridge, "status", lambda: states)
    item = catalog(c.get(URL))["desktop"]
    assert item["state"] != "可用" and "录屏" in str(item)
    assert "录屏" in send(c, "你能操作Mac吗")["reply"]
    states["screen_recording_permission"] = True
    assert catalog(c.get(URL))["desktop"]["state"] == "可用"
    states["accessibility_permission"] = "unknown_not_probed"
    assert catalog(c.get(URL))["desktop"]["state"] != "可用"


def test_speech_is_checked_again_without_opening_a_call(owner_app, monkeypatch):
    app, c = owner_app
    state = {"local_asr": False, "local_tts": True}
    monkeypatch.setattr(app.state.voice, "status", lambda: state)
    old = catalog(c.get(URL))["voice_call"]
    state["local_asr"] = True
    new = catalog(c.get(URL))["voice_call"]
    assert old["state"] != new["state"] and "麦克风" in str(new)
    assert not app.state.duplex.sessions


def test_worker_down_is_not_an_authorization_failure(owner_app, monkeypatch):
    _, c = owner_app
    from fairy import home_continuity
    monkeypatch.setattr(home_continuity, "worker_summary", lambda *_: {"status": "stopped"})
    rows = catalog(c.get(URL))
    assert rows["learning"]["control"]["enabled"]
    assert rows["learning"]["state"] == "等待后台"
    assert rows["reminders"]["state"] == "可建卡"
    assert "心跳" in str(rows["learning"]["evidence"])


def test_new_subscription_invalidates_pending_news_revocation(diary):
    from tests.test_v18_brief import ask, ready, status, settings, NAMED, SAVE
    db, c, _ = diary
    ready(diary)
    old = catalog(c.get(URL))["briefings"]["control"]
    ask(c, NAMED)
    ask(c, SAVE)
    assert settings(db)["brief_city"] == "杭州"
    assert change(c, "briefings", False, old["revision"], "stale").status_code == 409
    assert "杭州" in status(c)
    button = catalog(c.get(URL))["briefings"]["control"]
    assert "取消每日简报" in button["notice"] and "城市" in button["notice"]
    closing = catalog(change(c, "briefings", False, button["revision"], "disable"))
    assert not settings(db).get("brief_city")
    catalog(change(c, "briefings", True, closing["briefings"]["control"]["revision"], "enable"))
    assert "未设置" in status(c)
