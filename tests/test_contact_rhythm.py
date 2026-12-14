"""V11 uses the same serial dispatch ledger in either mode."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest

from fairy import initiative as i
from fairy.service import Service
from fairy.store import Record
from tests.test_initiative import NOW, chat, initiative_env as initiative_env


def anniversary(env, title="钢琴课纪念日"):
    _, db, sid = env
    with db.tx() as s:
        db.add(s, "owner", "card", {"subtype": "anniversary", "title": title,
               "remind_at": NOW.isoformat(), "session_id": sid})


def linked_reply(env, mid, hours, words="好呀"):
    rid = chat(env, words, hours=hours)
    with env[1].tx() as s:
        row = s.get(Record, rid)
        data = json.loads(row.payload)
        data["source_ids"].append(mid)
        row.payload = json.dumps(data)
    return rid


def test_modes_are_opt_in_owner_only_and_preserve_settings(owner_app):
    app, c = owner_app
    api = "/v2/initiative/preferences"
    old = c.get(api).json()
    assert old["contact_mode"] == "limited"
    assert not old["enabled"]
    assert c.patch(api, json={"contact_mode": "anything"}).status_code == 422
    assert c.patch(api, json={"contact_mode": "adaptive"}).json() == {**old, "contact_mode": "adaptive"}
    assert c.patch(api, json={"quiet_end": "08:30"}).json()["contact_mode"] == "adaptive"
    assert c.get("/api/v1/initiative/preferences").json()["contact_mode"] == "adaptive"
    paired = c.post("/v2/devices", headers={"Idempotency-Key": str(uuid4())}, json={"name": "t"}).json()
    assert c.patch(api, json={"contact_mode": "limited"},
                   headers={"Authorization": "Bearer " + paired["token"]}).status_code == 403
    assert not i.preferences(app.state.db)["enabled"]


def test_adaptive_has_no_day_week_or_life_counter_then_reverts(env, monkeypatch):
    _, db, _ = env
    chat(env, "我去散步了", hours=2)
    with db.tx() as s:
        for n in range(7):
            record = db.add(s, "owner", "initiative_attempt", {"key": f"life_share:old{n}"})
            record.created_at = (NOW - timedelta(hours=5+n)).isoformat()
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    assert i.contact_status(db)[1] is None
    from fairy import home_sharing

    seen = []
    def proposal(*args, adaptive=False):
        seen.append(adaptive)
    monkeypatch.setattr(home_sharing, "suggest", proposal)
    assert not i.publish_due(db, NOW)
    assert seen == [True]
    anniversary(env)
    assert i.publish_due(db, NOW)
    assert len(Service(db).list("initiative_attempt")) == 8
    i.set_preferences(db, contact_mode="limited")
    assert i.contact_status(db)[1] == "weekly"


@pytest.mark.parametrize("changes", [
    {"enabled": False}, {"daily_limit": 0}, {"weekly_limit": 0},
    {"quiet_start": "11:30", "quiet_end": "12:30"}, {"snoozed_until": (NOW+timedelta(hours=2)).isoformat()},
])
def test_hard_stops_are_not_relaxed(env, changes):
    _, db, _ = env
    chat(env)
    anniversary(env)
    i.set_preferences(db, **{"enabled": True, "contact_mode": "adaptive", **changes})
    assert not i.publish_due(db, NOW)
    assert not Service(db).list("initiative_attempt")


def test_competing_workers_and_unanswered_messages_across_sessions(env, monkeypatch):
    _, db, _ = env
    chat(env, "刚刚读完一本书")
    anniversary(env)
    anniversary(env, "第一次骑车")
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda _: i.publish_due(db, NOW), range(3)))
    assert sum(map(bool, results)) == 1
    later = NOW + timedelta(hours=4)
    monkeypatch.setattr(i, "_clock", lambda value=None: value or later)
    assert not i.publish_due(db, later)
    with db.tx() as s:
        other = db.add(s, "owner", "chat_session", {"title": "别的事"}).id
    chat((i, db, other), "今天天气怎么样", hours=-1)
    assert not i.publish_due(db, later)
    assert i.contact_status(db)[1] == "unanswered"
    assert len(Service(db).list("initiative_attempt")) == 1


def test_response_and_snooze_history_affect_spacing_without_new_profile(env, monkeypatch):
    _, db, _ = env
    chat(env, "今天去爬山")
    anniversary(env)
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    mid = i.publish_due(db, NOW)
    assert mid
    rid = linked_reply(env, mid, -0.25)
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW + timedelta(minutes=20))
    assert i.contact_status(db)[1] == "cooldown"
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW + timedelta(minutes=110))
    assert i.contact_status(db)[1] is None
    with db.tx() as s:
        row = s.get(Record, rid)
        payload = json.loads(row.payload)
        payload["source_ids"].remove(mid)
        row.payload = json.dumps(payload)
    assert i.contact_status(db)[1] == "cooldown"
    linked_reply(env, mid, -0.5)
    assert i.contact_status(db)[1] is None
    with db.tx() as s:
        row = db.add(s, "owner", "initiative_feedback", {"choice": "snooze_today"})
        row.created_at = (NOW - timedelta(days=1)).isoformat()
    assert i.contact_status(db)[1] == "cooldown"
    assert len(Service(db).list("initiative_attempt")) == 1


def test_future_plan_waits_for_the_promised_day(env):
    _, db, _ = env
    chat(env, "我明天准备去答辩，下次再聊", hours=3)
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    assert i.reflect_idle(db, NOW) == 1
    assert not i.publish_due(db, NOW)
    assert i.publish_due(db, NOW+timedelta(days=1))
    msg, = i.feed(db)
    assert msg["trigger"] == "open_loop"
    assert "答辩" in msg["message"] and "明天" not in msg["message"]
    assert "通过了" not in msg["message"]


def test_two_real_discoveries_can_be_shared_on_one_day_after_a_reply(owner_app):
    from tests.test_home import setup

    app, c = owner_app
    db = app.state.db
    topic = (i, db, "legacy")
    chat(topic, "我去散步了", hours=3)
    setup(c, autonomous=True, local_choice=False, activities=["game"], interests={"game": 5})
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    first = app.state.home.run(current=NOW-timedelta(minutes=30))
    mid = i.publish_due(db, NOW)
    assert mid
    linked_reply(topic, mid, -0.25)
    later = NOW+timedelta(hours=2)
    second = app.state.home.run(current=later-timedelta(minutes=15))
    assert i.publish_due(db, later)
    recent, prior = i.feed(db)
    assert [recent["source_id"], prior["source_id"]] == [second["id"], first["id"]]
    assert recent["reason"] != prior["reason"] and recent["message"] != prior["message"]


def test_why_explains_only_verified_contact_in_same_session(owner_app, monkeypatch):
    app, c = owner_app
    db = app.state.db
    chat((i, db, "legacy"), "我准备练琴，下次再聊")
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    i.reflect_idle(db, NOW)
    mid = i.publish_due(db, NOW)
    assert mid
    def ask(sid):
        response = c.post("/v2/turns", headers={"Idempotency-Key": str(uuid4())},
                          json={"text": "你刚才为什么主动来找我？", "session_id": sid})
        answer = response.raise_for_status().json()
        assert answer["status"] == "completed" and answer["model_route"]["provider"] == "home"
        return answer
    other = c.post("/v2/sessions", json={}).raise_for_status().json()["session_id"]
    assert "没有" in ask(other)["reply"]
    reply = ask("legacy")
    assert mid in reply["source_ids"] and reply["reply"] == i.feed(db)[0]["reason"]
    assert not app.state.service.list("model_invocation")


def test_does_not_invent_a_reason_after_withdrawal(owner_app, monkeypatch):
    from tests.test_initiative_life import ask

    app, c = owner_app
    db = app.state.db
    chat((i, db, "legacy"), "我准备练琴，下次再聊")
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    i.reflect_idle(db, NOW)
    mid = i.publish_due(db, NOW)
    c.delete(f"/v2/sessions/legacy/messages/{mid}-assistant").raise_for_status()
    assert "没有" in ask(c, "刚才为什么来找我？")
    assert "特别想" in ask(c, "你有什么想分享的？")
