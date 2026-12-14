"""Use synthetic owner turns and a Beijing clock. Never send an actual notification."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from fairy import chat_capabilities, initiative as i
from fairy.service import Service
from fairy.store import Record
from tests.test_initiative import NOW, chat, initiative_env as initiative_env

NIGHT = NOW + timedelta(hours=12)  # 00:00 next day, Asia/Shanghai
API = "/v2/initiative/preferences"


def say(env, words, at):
    return chat(env, words, hours=(NOW - at).total_seconds() / 3600)


def pause(env, at):
    with env[1].sessions() as s:
        return i._pause_reason(i._prefs(s), at, s)


@pytest.fixture
def adaptive(env):
    i.set_preferences(env[1], enabled=True, contact_mode="adaptive", quiet_mode="adaptive")
    return env


def anniversary(env, at):
    _, db, sid = env
    with db.tx() as s:
        db.add(s, "owner", "card", {"title": "相识纪念日", "subtype": "anniversary",
               "remind_at": at.isoformat(), "session_id": sid})


def test_modes_independent_owner_only_and_compatible(owner_app):
    app, c = owner_app
    old = c.get(API).json()
    assert old["quiet_mode"] == "fixed"
    assert c.patch(API, json={"quiet_mode": "anything"}).status_code == 422
    token = c.post("/v2/devices", json={"name": "test"}, headers={"Idempotency-Key": str(uuid4())}).json()["token"]
    assert c.patch(API, json={"quiet_mode": "off"}, headers={"Authorization": "Bearer " + token}).status_code == 403
    assert c.patch(API, json={"quiet_mode": "adaptive"}).json() == {**old, "quiet_mode": "adaptive"}
    assert c.patch(API, json={"quiet_start": "23:15"}).json()["quiet_mode"] == "adaptive"
    assert c.get("/api/v1/initiative/preferences").json()["quiet_start"] == "23:15"
    assert c.patch(API, json={"quiet_mode": "off"}).json()["quiet_end"] == "08:00"
    assert not i.preferences(app.state.db)["enabled"]


@pytest.mark.parametrize("words", ["我还没睡。", "我还醒着", "Fairy，我在熬夜呢", "我今晚还要熬夜", "我刚醒了", "我起床了"])
def test_awake_is_temporary_crosses_midnight_and_needs_no_ledger(adaptive, words):
    _, db, _ = adaptive
    at = NIGHT - timedelta(minutes=15)
    say(adaptive, words, at)
    assert not pause(adaptive, NIGHT.astimezone(timezone(timedelta(hours=8))))
    assert pause(adaptive, at + timedelta(minutes=45)) == "quiet"
    assert not Service(db).list("initiative_attempt")


@pytest.mark.parametrize("words", ["我有时候还熬夜呢", "他说我还没睡", "我还没睡吗？", "“我还醒着”", "明天我还要熬夜",
                                   "翻译：我还醒着", "我不想熬夜", "提醒我还没睡", "我还醒着的话再说"])
def test_one_ambiguous_message_never_opens_the_night(adaptive, words):
    say(adaptive, words, NIGHT - timedelta(minutes=15))
    assert pause(adaptive, NIGHT) == "quiet"


def test_sustained_conversation_silence_and_an_explicit_early_bedtime(adaptive):
    say(adaptive, "我刚听到一首歌", NIGHT - timedelta(minutes=39))
    say(adaptive, "想再听听另一版", NIGHT - timedelta(minutes=32))
    assert not pause(adaptive, NIGHT)
    assert pause(adaptive, NIGHT + timedelta(minutes=13)) == "quiet"
    say(adaptive, "晚安，明天见。", NIGHT - timedelta(minutes=5))
    assert pause(adaptive, NIGHT) == "resting"
    say(adaptive, "好呀", NIGHT)
    assert pause(adaptive, NIGHT + timedelta(minutes=12)) == "resting"
    say(adaptive, "我又醒了", NIGHT + timedelta(minutes=18))
    assert not pause(adaptive, NIGHT + timedelta(minutes=30))


def test_sleep_first_then_late_rise_or_early_rise(adaptive):
    bedtime = NIGHT - timedelta(hours=3)
    say(adaptive, "我先睡了", bedtime)
    assert pause(adaptive, bedtime + timedelta(minutes=10)) == "resting"
    assert pause(adaptive, NIGHT + timedelta(hours=6)) == "quiet"
    say(adaptive, "我醒了", NIGHT + timedelta(hours=7))
    assert not pause(adaptive, NIGHT + timedelta(hours=7, minutes=15))
    assert not pause(adaptive, NIGHT + timedelta(hours=8))
    say(adaptive, "我去睡了", NIGHT + timedelta(hours=7, minutes=25))
    assert pause(adaptive, NIGHT + timedelta(hours=8)) == "resting"
    assert not pause(adaptive, NIGHT + timedelta(hours=16))


def test_night_window_opens_only_in_chat_with_no_late_push(adaptive, monkeypatch):
    _, db, _ = adaptive
    at = NIGHT + timedelta(hours=7, minutes=53)
    say(adaptive, "我还醒着", at - timedelta(minutes=15))
    anniversary(adaptive, at)
    monkeypatch.setattr(i, "_clock", lambda value=None: value or at)
    assert i.contact_status(db)[1] is None
    mid = i.publish_due(db)
    assert mid and i.feed(db)[0]["turn_id"] == mid
    assert not Service(db).list("initiative_delivery")
    with db.sessions() as s:
        assert not i.deliverable(s, mid, now=at)
    assert not i.publish_due(db, at + timedelta(minutes=5))
    assert len(Service(db).list("initiative_attempt")) == 1


def test_stays_quiet_if_occupied_or_busy_or_paused(adaptive):
    _, db, _ = adaptive
    say(adaptive, "我正在开会", NIGHT - timedelta(minutes=31))
    say(adaptive, "我还没睡", NIGHT - timedelta(minutes=20))
    anniversary(adaptive, NIGHT)
    assert not i.publish_due(db, NIGHT)
    say(adaptive, "我忙完了", NIGHT - timedelta(minutes=3))
    assert not i.publish_due(db, NIGHT)
    for changes in (dict(quiet_mode="fixed"), dict(quiet_mode="adaptive", daily_limit=0),
                    dict(daily_limit=3, snoozed_until=(NIGHT+timedelta(hours=1)).isoformat()),
                    dict(quiet_mode="off"), dict(snoozed_until=None, enabled=False)):
        i.set_preferences(db, **changes)
        assert not i.publish_due(db, NIGHT + timedelta(minutes=10))
    assert not Service(db).list("initiative_attempt")
    i.set_preferences(db, enabled=True)
    assert i.publish_due(db, NIGHT + timedelta(minutes=10))


@pytest.mark.parametrize("change", [{"call_only": True}, {"asr_text": "我还没睡"}, {"hidden_roles": ["user"]},
                                    {"owner_chat": False}, {"private": True}, {"retry_of": "older"},
                                    {"source_ids": []}, {"model_route": {"provider": "initiative"}},
                                    {"practice": {"mode": "test"}}, {"quality": {"rating": "disputed"}}])
def test_untrusted_turn_does_not_lift_quiet(adaptive, change):
    _, db, _ = adaptive
    tid = say(adaptive, "我还没睡", NIGHT - timedelta(minutes=11))
    with db.tx() as s:
        t = s.get(Record, tid)
        t.payload = json.dumps({**json.loads(t.payload), **change})
    assert pause(adaptive, NIGHT) == "quiet"


def test_ignored_sources_lost_evidence_and_dedup(adaptive):
    _, db, _ = adaptive
    say(adaptive, "我还没睡", NIGHT + timedelta(minutes=1))
    say(adaptive, "还挺有趣", NIGHT - timedelta(minutes=13))
    say(adaptive, "还挺有趣", NIGHT - timedelta(minutes=14))
    assert pause(adaptive, NIGHT) == "quiet"
    tid = say(adaptive, "原来是这样", NIGHT - timedelta(minutes=15))
    assert not pause(adaptive, NIGHT)
    with db.tx() as s:
        eid = json.loads(s.get(Record, tid).payload)["evidence_id"]
        db.add(s, "owner", "memory_policy", {"suppressed_source_ids": [eid]})
    assert pause(adaptive, NIGHT) == "quiet"


def test_sleep_works_with_real_turns(adaptive):
    _, db, sid = adaptive
    svc = Service(db)
    at = NIGHT - timedelta(minutes=25)
    for phrase in ("我在熬夜", "我去睡了"):
        turn = svc.start_turn(phrase, str(uuid4()), owner_chat=True, session_id=sid)
        svc.finish_turn(turn["id"], text="好的", metadata={"provider": "ollama"})
        with db.tx() as s:
            row = s.get(Record, turn["id"])
            row.created_at = at.isoformat()
            row.payload = json.dumps({**json.loads(row.payload), "finished_at": row.created_at})
        at += timedelta(minutes=8)
    assert pause(adaptive, NIGHT) == "resting"


def test_an_explicit_reminder_still_fires_once_while_asleep(owner_app, monkeypatch):
    from tests.test_chat_todos import dispatch_at, send

    app, c = owner_app
    db = app.state.db
    i.set_preferences(db, enabled=True, quiet_mode="adaptive", contact_mode="adaptive")
    c.headers["X-Fairy-Timezone"] = "Asia/Shanghai"
    reminder = send(c, "明天凌晨一点提醒我喝水")["reminder"]
    due = datetime.fromisoformat(reminder["remind_at"])
    assert due.astimezone(i.ZONE).hour == 1
    env = (i, db, "legacy")
    say(env, "晚安", due - timedelta(minutes=25))
    assert pause(env, due) == "resting"
    assert dispatch_at(app, monkeypatch, due - timedelta(seconds=1)) == []
    assert dispatch_at(app, monkeypatch, due) == [reminder["card_id"]]
    assert dispatch_at(app, monkeypatch, due) == []


def test_no_automatic_screen_or_audio_at_night_even_when_chat_is_open(owner_app, monkeypatch):
    from fairy import home, home_explore, outlook
    from tests.test_home import setup

    app, c = owner_app
    db = app.state.db
    monkeypatch.setattr(home, "machine_id", lambda: "fixture")
    setup(c, autonomous=True, auto_learn=True, desktop_enabled=True,
          activities=["video", "douyin", "music", "read", "game"])
    i.set_preferences(db, enabled=True, quiet_mode="adaptive")
    def options():
        with db.sessions() as s:
            prefs, _ = home.preferences(s)
            choices = home.HomeService(db)._options(s, prefs, NIGHT, False)
            return {a.activity for _, a, _ in choices}, bool(home_explore._eligible(s, NIGHT, "read", None, None)), outlook._idle(s, NIGHT, prefs)
    assert options() == (set(), False, False)
    say((i, db, "legacy"), "我还没睡", NIGHT - timedelta(minutes=12))
    assert options() == ({"game", "read"}, True, True)
    i.set_preferences(db, quiet_mode="fixed")
    assert options() == (set(), False, False)


def test_pending_daytime_push_does_not_bypass_rest_or_awake_exception(adaptive):
    _, db, _ = adaptive
    at = NIGHT - timedelta(hours=2, minutes=4)
    say(adaptive, "我还醒着", at - timedelta(minutes=14))
    anniversary(adaptive, at)
    mid = i.publish_due(db, at)
    assert mid
    with db.sessions() as s:
        assert i.deliverable(s, mid, now=at)
        assert not i.deliverable(s, mid, now=at + timedelta(minutes=6))


def test_manual_snooze_and_same_clock_is_no_window(adaptive):
    _, db, _ = adaptive
    i.set_preferences(db, quiet_start="08:00", quiet_end="08:00")
    assert not pause(adaptive, NIGHT)
    i.snooze_today(db, NIGHT)
    assert pause(adaptive, NIGHT + timedelta(hours=1)) == "snoozed"


def test_limited_frequency_does_not_relax_an_explicit_pause_at_night(adaptive):
    _, db, _ = adaptive
    i.set_preferences(db, contact_mode="limited")
    say(adaptive, "先别打扰我", NIGHT - timedelta(hours=2))
    say(adaptive, "我还醒着，可以找我聊天", NIGHT - timedelta(minutes=20))
    assert pause(adaptive, NIGHT) == "busy"


def test_owner_chat_explanation_tracks_real_modes(owner_app, monkeypatch):
    _, c = owner_app
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NIGHT)
    c.patch(API, json={"enabled": True, "quiet_mode": "adaptive"}).raise_for_status()
    def ask():
        return c.post("/v2/turns", headers={"Idempotency-Key": str(uuid4())},
                      json={"text": "安静时段为什么要设置？"}).json()
    thought = ask()
    assert thought["model_route"]["provider"] == "capabilities"
    assert all(w in thought["reply"] for w in ("打扰", "作息", "晚安", "提醒"))
    c.patch(API, json={"quiet_mode": "off"}).raise_for_status()
    assert "22:00" not in ask()["reply"]
    assert chat_capabilities.feature_inquiry("我熬夜时你会主动找我吗？") == "initiative"
    assert not chat_capabilities.feature_inquiry("他说我熬夜时你会主动找我吗？")
