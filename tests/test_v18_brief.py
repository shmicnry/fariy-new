"""Simulated city receipts and feeds. The delivery worker must never need a phone fix."""
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

import pytest
from sqlalchemy import text

from fairy import initiative, outlook
from fairy.store import Record
from fairy.weather import CityForecasts
from tests.test_brief_v17 import ready, status
from tests.test_briefings import load_news
from tests.test_chat_todos import send
from tests.test_outlook import article, diary, switch


DAILY = "以后每天9点给我发国内外大事新闻，以及我所在地的气温"
MORE = "是国内外的大事新闻，以及我所在地的气温。至于我所在的城市你定位获取我手机位置"
SAVE = "确认保存城市用于订阅"
NAMED = DAILY.replace("我所在地", "杭州")


def fix(city="鄂尔多斯市", age=0):
    return dict(purpose="weather", status="city", city=city,
                measured_at=(datetime.now(UTC) - timedelta(seconds=age)).isoformat())


def ask(c, words, location=None, *, key=None, sid=None):
    return c.post("/v2/turns", headers={"Idempotency-Key": key or str(uuid4())},
                  json={"text": words, "session_id": sid, "device_location": location,
                        "routing": "local_only"}).raise_for_status().json()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(CityForecasts, "fetch", lambda *_: pytest.fail("unexpected weather disclosure"))


def check(turn, state):
    route = turn.get("model_route") or {}
    task = route.get("v18_task", {})
    assert task.get("state") == state, turn.get("reply")
    assert task["goal"] == "每日新闻与气温简报" and task["next_step"]
    assert all(x not in str(route) for x in ("鄂尔多斯", "杭州", "latitude", "longitude", "address"))
    assert not turn.get("reminder")
    return turn["reply"]


def settings(db):
    with db.sessions() as s:
        return outlook._data(outlook._row(s))


def test_same_topic_city_consent_then_edit_cancel_and_replay(diary):
    db, c, _ = diary
    ready(diary)
    initial = send(c, DAILY)
    assert "09:00" in check(initial, "waiting_permission")
    more = ask(c, MORE, fix())
    assert more["model_route"]["location_result"] == "city"
    reply = check(more, "waiting_confirmation")
    assert all(x in reply for x in ("鄂尔多斯", "09:00", "国内", "国际", "保存", "后台"))
    assert "brief_turn" not in settings(db)
    check(send(c, "好"), "waiting_confirmation")
    assert "brief_city" not in settings(db)
    saved = send(c, SAVE, key="save")
    assert "已设置" in check(saved, "completed")
    assert settings(db)["brief_city"] == "鄂尔多斯"
    assert {initial["id"], more["id"]} <= set(saved["source_ids"])
    assert send(c, SAVE, key="save")["id"] == saved["id"]
    assert "鄂尔多斯" in status(c)
    edited = send(c, "改到十点半")
    assert "10:30" in check(edited, "completed") and "鄂尔多斯" in edited["reply"]
    assert "10:30" in status(c)
    assert "取消" in check(send(c, "取消每日简报"), "cancelled")
    assert "brief_city" not in settings(db)
    assert "未设置" in status(c)


@pytest.mark.parametrize("result", ["denied", "unavailable", "stale", "wrong_purpose", "missing"])
def test_permission_failure_never_downgrades_to_ordinary_weather_or_subscription(diary, result):
    db, c, _ = diary
    ready(diary)
    send(c, DAILY)
    location = dict(purpose="weather", status=result)
    if result == "stale":
        location = fix(age=300)
    elif result == "wrong_purpose":
        location = dict(purpose="position", status="precise", address="测试路附近", latitude=30.111,
                        longitude=114.222, accuracy_m=4, measured_at=datetime.now(UTC).isoformat())
    elif result == "missing":
        location = None
    response = ask(c, "使用当前城市", location)
    assert "09:00" in check(response, "waiting_permission")
    assert all(x not in str(response) for x in ("测试路", "30.111", "114.222", "鄂尔多斯"))
    if result in ("stale", "denied", "unavailable"):
        assert response["model_route"]["location_result"] == result
    assert "brief_turn" not in settings(db)
    assert "杭州" in check(send(c, "杭州"), "waiting_confirmation")
    assert "杭州" in check(send(c, SAVE), "completed")


def test_missing_time_and_one_time_city_are_separate_from_authority(diary):
    db, c, _ = diary
    ready(diary)
    first = ask(c, MORE, fix())
    assert "几点" in check(first, "waiting_input")
    time = send(c, "早上9点")
    assert "09:00" in check(time, "waiting_confirmation")
    once = ask(c, "仅获取本次城市", fix("杭州市"))
    assert "杭州" in once["reply"] and "未设置" in once["reply"]
    assert "brief_city" not in settings(db)
    assert not send(c, SAVE).get("model_route", {}).get("daily_brief")
    assert "未设置" in status(c)


def test_auto_location_without_explicit_save_does_not_override_previous_brief(diary):
    db, c, _ = diary
    ready(diary)
    old = send(c, "每天上午九点半给我发新闻简报")
    reply = check(ask(c, MORE, fix()), "waiting_confirmation")
    assert "09:30" in reply and "替换" in reply
    assert "取消" in check(send(c, "不用了"), "cancelled")
    assert settings(db)["brief_turn"] == old["id"]
    assert "09:30" in status(c)


def test_explicit_city_before_time_cannot_be_changed_by_device(diary):
    db, c, _ = diary
    ready(diary)
    reply = check(ask(c, NAMED.replace("9点", "晚上"), fix()), "waiting_input")
    assert "杭州" in reply and "鄂尔多斯" not in reply
    assert "21:00" in check(send(c, "九点"), "waiting_confirmation")
    assert "21:00" in check(send(c, "确认保存杭州用于订阅"), "completed")
    assert settings(db)["brief_city"] == "杭州"


@pytest.mark.parametrize("reason", ["hidden", "disabled", "other_topic", "interrupted", "private", "history"])
def test_draft_cannot_survive_revoked_or_unrelated_context(diary, reason):
    db, c, _ = diary
    ready(diary)
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    draft = ask(c, DAILY, fix(), sid=sid)
    check(draft, "waiting_confirmation")
    if reason in ("hidden", "private", "history"):
        with db.tx() as s:
            row = s.get(Record, sid if reason == "private" else draft["id"])
            if reason == "history":
                row.created_at = (datetime.now(UTC) - timedelta(days=2)).isoformat()
            else:
                field = {"private": True} if reason == "private" else {"hidden_roles": ["assistant"]}
                row.payload = json.dumps(dict(json.loads(row.payload), **field))
    elif reason == "disabled":
        switch(c, False)
        switch(c)
    elif reason == "interrupted":
        ask(c, "查看每日简报", sid=sid)
    else:
        sid = None
    assert not ask(c, SAVE, sid=sid).get("model_route", {}).get("daily_brief")
    assert not settings(db).get("brief_turn")


def test_permission_and_tamper_guards(diary):
    db, c, _ = diary
    blocked = ask(c, NAMED)
    assert "未开启" in check(blocked, "blocked")
    ready(diary)
    check(ask(c, NAMED), "waiting_confirmation")
    check(send(c, SAVE), "completed")
    with db.tx() as s:
        row = outlook._row(s)
        data = outlook._data(row)
        data["brief_city"] = "深圳"
        outlook._save(db, s, row, data)
    assert "未设置" in status(c)


def fake_forecast(at):
    date = at.astimezone(initiative.ZONE).date().isoformat()
    return dict(timezone="Asia/Shanghai", daily=dict(time=[date], weather_code=[1],
                temperature_2m_min=[5], temperature_2m_max=[12])), 30.111, 114.222


@pytest.mark.parametrize("outcome", ["ok", "stale", "failed", "revoked", "partial", "no_news"])
def test_due_verifies_weather_outside_lock_then_rechecks_authority(diary, monkeypatch, outcome):
    db, c, clock = diary
    rows = load_news(diary, monkeypatch, utc_hour=1)
    at = clock[0]
    initiative.set_preferences(db, enabled=True)
    check(ask(c, NAMED), "waiting_confirmation")
    saved = send(c, SAVE)
    check(saved, "completed")
    with db.tx() as s:
        row = outlook._row(s)
        data = outlook._data(row)
        if outcome == "partial":
            data["articles"] = rows[:1]
        elif outcome == "no_news":
            data["articles"] = []
        else:
            for i in range(6):
                more = article(at, title=f"科技交流第{i}届活动在多地举行")
                more["url"] = more["url"].replace("12345678", f"1234567{i}")
                data["articles"].insert(0, more)
        outlook._save(db, s, row, data)
    calls = []

    def fetch(self, city):
        calls.append(city)
        with db.sessions() as s:
            s.execute(text("SELECT * FROM scope_locks WHERE id = 'owner' FOR UPDATE NOWAIT"))
        if outcome == "failed":
            raise TimeoutError
        if outcome == "revoked":
            switch(c, False)
        return fake_forecast(at - timedelta(days=1) if outcome == "stale" else at)

    monkeypatch.setattr(CityForecasts, "fetch", fetch)
    assert not initiative.publish_due(db, at - timedelta(minutes=1)) and not calls
    initiative.set_preferences(db, daily_limit=0)
    assert not initiative.publish_due(db, at) and not calls
    initiative.set_preferences(db, daily_limit=3)
    rid = initiative.publish_due(db, at)
    assert calls == ["杭州"]
    if outcome == "revoked":
        assert not rid
        return
    assert rid and not initiative.publish_due(db, at + timedelta(minutes=12)) and len(calls) == 1
    with db.sessions() as s:
        payload = json.loads(s.get(Record, rid).payload)
        reply = payload["reply"]
        assert "已保存" in reply and "杭州" in reply and "实时" not in reply
        assert all(x not in str(payload) for x in ("30.111", "114.222", "latitude", "longitude"))
        assert "国内" in reply and "国际" in reply
        if outcome in ("stale", "failed"):
            assert "未获取" in reply and "°C" not in reply
        else:
            assert "5°C" in reply and "12°C" in reply and "Open-Meteo" in reply
        if outcome == "no_news":
            assert "暂无" in reply
        else:
            assert payload["dynamic_card"]["family"] == "briefing"
            assert "杭州" in str(payload["dynamic_card"])
            if outcome == "partial":
                assert "国际暂无" in reply
            else:
                assert rows[1]["url"] in reply
        assert initiative.deliverable(s, rid, now=at)
    send(c, "取消每日简报")
    with db.sessions() as s:
        assert not initiative.deliverable(s, rid, now=at)


def test_location_questions_can_come_between_time_and_city_but_never_authorize(diary):
    db, c, _ = diary
    ready(diary)
    send(c, DAILY)
    precise = dict(purpose="position", status="precise", latitude=31.555, longitude=116.666,
                   accuracy_m=20, city="昆明", measured_at=datetime.now(UTC).isoformat())
    answer = ask(c, "获取我的精确位置", precise)
    assert "31.555" in answer["reply"]
    question = ask(c, "你不能通过手机定位获取我的位置吗", {"purpose": "position", "status": "authorized"})
    assert "权限" in question["reply"] or "允许" in question["reply"]
    reply = check(ask(c, "使用当前城市", fix()), "waiting_confirmation")
    assert "09:00" in reply and "昆明" not in reply
    assert "brief_turn" not in settings(db)
    saved = send(c, SAVE)
    assert "鄂尔多斯" in check(saved, "completed")
    assert not {answer["id"], question["id"]}.intersection(saved["source_ids"])


def test_enabling_missing_permission_requires_resume_and_fresh_prompt(diary):
    db, c, _ = diary
    start = ask(c, NAMED)
    assert "继续设置简报" in check(start, "blocked")
    ready(diary)
    resumed = check(send(c, "继续设置简报"), "waiting_confirmation")
    assert "杭州" in resumed and "09:00" in resumed
    assert "brief_city" not in settings(db)
    assert "杭州" in check(send(c, SAVE), "completed")


def test_change_weather_city_requires_new_confirmation(diary):
    db, c, _ = diary
    ready(diary)
    ask(c, NAMED)
    send(c, SAVE)
    change = send(c, "把简报城市改成深圳")
    assert "深圳" in check(change, "waiting_confirmation") and settings(db)["brief_city"] == "杭州"
    assert "深圳" in check(send(c, SAVE), "completed")
    assert settings(db)["brief_city"] == "深圳"
    send(c, "每天09:00给我发新闻简报")
    assert "brief_city" not in settings(db)


def test_draft_city_is_verified_before_saving(diary):
    db, c, _ = diary
    ready(diary)
    turn = ask(c, DAILY, fix())
    with db.tx() as s:
        row = s.get(Record, turn["id"])
        data = json.loads(row.payload)
        data["reply"] = data["reply"].replace("鄂尔多斯", "杭州")
        row.payload = json.dumps(data)
    assert "未设置" in check(send(c, SAVE), "blocked")
    assert "brief_city" not in settings(db)


def test_standard_iphone_phrasing_without_a_clock(diary):
    db, c, _ = diary
    ready(diary)
    phrase = "每天早上给我一份国内外新闻和我所在地的气温"
    assert "几点" in check(ask(c, phrase, fix()), "waiting_input")
    assert "09:00" in check(send(c, "9:00"), "waiting_confirmation")
    other = send(c, "确认保存深圳用于订阅")
    assert "不一致" in check(other, "waiting_confirmation")
    assert "brief_turn" not in settings(db)


def test_weather_private_manual_city_requires_explicit_prefix_or_known_place(diary):
    db, c, _ = diary
    ready(diary)
    send(c, DAILY)
    changed = send(c, "城市是淄博")
    assert "淄博" in check(changed, "waiting_confirmation")
    assert "淄博" in check(send(c, SAVE), "completed")
    assert settings(db)["brief_city"] == "淄博"


@pytest.mark.parametrize("words", ["翻译" + DAILY, "如果" + DAILY, "你能" + DAILY + "吗？", "不要" + DAILY,
                                    "每天9点给我发新闻和杭州天气，然后提醒我开会", "每天9点给我发新闻和我的住址气温"])
def test_weather_does_not_accept_instruction_fragments_or_private_fields(words):
    from fairy import brief_intent

    assert not brief_intent.weather_command(brief_intent.normalize(words))


@pytest.mark.parametrize("alias", ["当前城市", "我所在的城市", "我的位置", "附近"])
def test_local_alias_never_becomes_a_saved_place(diary, alias):
    db, c, _ = diary
    ready(diary)
    text = DAILY.replace("我所在地", alias)
    check(send(c, text), "waiting_permission")
    check(ask(c, "使用当前城市", fix()), "waiting_confirmation")
    check(send(c, SAVE), "completed")
    assert settings(db)["brief_city"] == "鄂尔多斯"


def test_semantic_fallback_cannot_reduce_a_weather_request_to_news():
    from fairy import brief_intent

    assert not brief_intent.may_propose("每早9点请整理新闻和本地天气", "新闻", 540)


def test_legacy_misrouted_command_provides_only_a_recent_time(diary, owner_app):
    db, c, _ = diary
    ready(diary)
    service = owner_app[0].state.service
    turn = service.start_turn(DAILY, "old-weather", owner_chat=True)
    service.finish_turn(turn["id"], text="本次查到了杭州天气。", metadata=dict(provider="open-meteo", weather_city="杭州"))
    reply = check(ask(c, MORE), "waiting_permission")
    assert "09:00" in reply and "杭州" not in reply
    assert "brief_turn" not in settings(db)


def test_both_sources_missing_then_recovery_without_duplicate_delivery(diary, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    db, c, clock = diary
    load_news(diary, monkeypatch, utc_hour=1)
    at = clock[0]
    initiative.set_preferences(db, enabled=True)
    ask(c, NAMED)
    assert "已设置" in check(send(c, SAVE), "completed")
    with db.tx() as s:
        row = outlook._row(s)
        outlook._save(db, s, row, dict(outlook._data(row), articles=[]))
    monkeypatch.setattr(CityForecasts, "fetch", lambda *_: None)
    assert not initiative.publish_due(db, at)
    monkeypatch.setattr(CityForecasts, "fetch", lambda *_: fake_forecast(at))
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: initiative.publish_due(db, at + timedelta(minutes=1)), range(2)))
    rid, = [i for i in ids if i]
    with db.tx() as s:
        row = s.get(Record, rid)
        data = json.loads(row.payload)
        row.payload = json.dumps(dict(data, reply=data["reply"].replace("5°C", "45°C")))
    with db.sessions() as s:
        assert not initiative.deliverable(s, rid, now=at + timedelta(minutes=2))


@pytest.mark.parametrize("cancelled", [False, True])
def test_background_fetch_never_delays_worker_or_reuses_revoked_authority(diary, monkeypatch, cancelled):
    from concurrent.futures import Future
    from fairy import worker

    db, c, clock = diary
    load_news(diary, monkeypatch, utc_hour=1)
    at = clock[0]
    initiative.set_preferences(db, enabled=True)
    ask(c, NAMED)
    check(send(c, SAVE), "completed")
    requests, pending = [], Future()
    def submit(fetch):
        requests.append(fetch)
        return pending
    background = worker._Forecasts(submit)
    assert not initiative.publish_due(db, at, None, background)
    assert not initiative.publish_due(db, at, None, background)
    assert not background.ready and len(requests) == 1
    if cancelled:
        send(c, "取消每日简报")
    pending.set_result(fake_forecast(at))
    assert background.ready
    assert bool(initiative.publish_due(db, at, None, background)) is not cancelled
    assert not background.ready and len(requests) == 1


@pytest.mark.parametrize("words,state", [
    ("每天9点给我新闻和本地天气", "waiting_confirmation"),
    ("每天早上给我一份国内外新闻和我所在地的气温", "waiting_input"),
    ("国内外新闻和本地天气", "waiting_input"),
])
def test_iphone_combined_phrases_are_never_single_weather_lookups(diary, words, state):
    db, c, _ = diary
    ready(diary)
    reply = check(ask(c, words, fix()), state)
    assert "国内" in reply and "国际" in reply and "气温" in reply
    assert ("09:00" if "9点" in words else "几点") in reply
    assert not settings(db).get("brief_turn")


def test_worker_consumes_finished_forecast_between_initiative_polls(diary, monkeypatch, tmp_path):
    from concurrent.futures import Future
    from fairy import initiative_push, worker
    from fairy.autonomy import AutonomyService

    db, c, clock = diary
    load_news(diary, monkeypatch, utc_hour=1)
    at = clock[0]
    initiative.set_preferences(db, enabled=True)
    ask(c, NAMED)
    check(send(c, SAVE), "completed")
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or at)
    monkeypatch.setattr(initiative_push, "deliver_pending", lambda *_: None)
    pending = Future()
    forecasts = worker._Forecasts(lambda fetch: pending)
    args = db, AutonomyService(db), tmp_path, at.isoformat()
    assert worker.run_cycle(*args, 1, forecasts=forecasts)
    assert not worker.read_status(tmp_path)["initiative_created"]
    pending.set_result(fake_forecast(at))
    assert worker.run_cycle(*args, 2, forecasts=forecasts, check_initiative=False)
    assert worker.read_status(tmp_path)["initiative_created"]
    assert not forecasts.ready and "杭州" not in str(worker.read_status(tmp_path))


@pytest.mark.parametrize("place", [
    "北京朝阳区东三环路五号", "北京东三环路五号院", "鼓楼区", "光明县", "西长安街道", "金星路",
    "恒景公寓", "海棠苑八栋", "翠湖八号楼", "三单元", "桂花村", "Main Street", "Fifth Avenue",
])
def test_non_city_labels_cannot_be_submitted_to_weather(place):
    from fairy import brief_intent

    assert not brief_intent.city_name(place)


@pytest.mark.parametrize("place", ["运城市", "鄂尔多斯市", "昆明市", "New York", "São Paulo"])
def test_real_city_labels_survive_normalization(place):
    from fairy import brief_intent

    assert brief_intent.city_name(place) == place.removesuffix("市")


def test_address_disguised_as_a_weather_city_is_not_saved_or_echoed(diary):
    db, c, _ = diary
    ready(diary)
    reply = check(ask(c, DAILY, fix("北京朝阳区东三环路五号")), "waiting_permission")
    assert "朝阳区" not in reply
    send(c, SAVE)
    assert not settings(db).get("brief_turn")


@pytest.mark.parametrize("words,state", [
    ("每天9点给我新闻及本地天气", "waiting_confirmation"),
    ("每天早上播报国内外新闻和本地气温", "waiting_input"),
])
def test_daily_broadcast_or_short_conjunction_is_combined(diary, words, state):
    db, c, _ = diary
    ready(diary)
    assert "鄂尔多斯" in check(ask(c, words, fix()), state)
    assert "brief_turn" not in settings(db)


@pytest.mark.parametrize("review", ["你确定吗", "查看任务进度"])
def test_explicit_consent_survives_only_a_linked_read_only_review(diary, review):
    db, c, _ = diary
    ready(diary)
    draft = ask(c, DAILY, fix())
    check(draft, "waiting_confirmation")
    inspected = send(c, review)
    response = send(c, SAVE)
    assert "鄂尔多斯" in check(response, "completed")
    assert inspected["model_route"]["review_task_id"] == draft["id"] and draft["id"] in inspected["source_ids"]
    assert draft["id"] in response["source_ids"]
    assert settings(db)["brief_turn"] == response["id"]


@pytest.mark.parametrize("interrupt", ["好", "确认保存", "unlinked", "unreferenced", "hidden"])
def test_short_acceptance_or_unchecked_review_cannot_cross_a_draft(diary, interrupt):
    db, c, _ = diary
    ready(diary)
    check(ask(c, DAILY, fix()), "waiting_confirmation")
    review = send(c, "查看任务进度")
    if interrupt in ("好", "确认保存"):
        answer = send(c, interrupt)
        assert not answer.get("model_route", {}).get("weather_draft")
    else:
        with db.tx() as s:
            row = s.get(Record, review["id"])
            data = json.loads(row.payload)
            if interrupt == "unlinked":
                data["model_route"]["review_task_id"] = str(uuid4())
            elif interrupt == "unreferenced":
                data["source_ids"] = [data["evidence_id"]]
            else:
                data["hidden_roles"] = ["user"]
            row.payload = json.dumps(data)
    assert not send(c, SAVE).get("model_route", {}).get("daily_brief")
    assert not settings(db).get("brief_turn")


@pytest.mark.parametrize("reason", ["ok", "expired", "permission_changed", "other_topic"])
def test_chained_reviews_recheck_original_time_permission_and_topic(diary, reason):
    db, c, _ = diary
    ready(diary)
    original = ask(c, DAILY, fix())
    for words in ("你确定吗", "查看任务进度"):
        review = send(c, words)
        assert review["model_route"]["review_task_id"] == original["id"]
    sid = None
    if reason == "expired":
        with db.tx() as s:
            row = s.get(Record, original["id"])
            row.created_at = (datetime.now(UTC) - timedelta(minutes=16)).isoformat()
    elif reason == "permission_changed":
        switch(c, False)
        switch(c)
    elif reason == "other_topic":
        sid = c.post("/v2/sessions", json={}).json()["session_id"]
    response = ask(c, SAVE, sid=sid)
    if reason == "ok":
        assert "已设置" in check(response, "completed")
    else:
        assert not response.get("model_route", {}).get("daily_brief")
    assert bool(settings(db).get("brief_turn")) == (reason == "ok")


@pytest.mark.parametrize("when", ["九点", "改到九点"])
def test_fill_time_after_linked_review_needs_new_confirmation(diary, when):
    db, c, _ = diary
    ready(diary)
    original = ask(c, "每天早上给我一份国内外新闻和我所在地的气温", fix())
    check(original, "waiting_input")
    review = send(c, "查看任务进度")
    assert review["model_route"]["review_task_id"] == original["id"]
    draft = send(c, when)
    reply = check(draft, "waiting_confirmation")
    assert "09:00" in reply and "鄂尔多斯" in reply and original["id"] in draft["source_ids"]
    assert not settings(db).get("brief_turn")
    assert "09:00" in check(send(c, SAVE), "completed")


@pytest.mark.parametrize("review,words", [
    (False, "帮我使用当前城市"), (False, "通过手机定位获取当前城市"),
    (True, "使用当前城市"), (True, "帮我使用当前城市"), (True, "通过手机定位获取当前城市"),
    (True, "请用手机定位获取我所在的城市"), (True, "杭州"),
])
def test_city_retry_after_denial_continues_draft_without_authorization(diary, review, words):
    db, c, _ = diary
    ready(diary)
    original = ask(c, DAILY, {"purpose": "weather", "status": "denied"})
    check(original, "waiting_permission")
    if review:
        assert send(c, "查看任务进度")["model_route"]["review_task_id"] == original["id"]
    draft = ask(c, words, None if words == "杭州" else fix("杭州市"))
    reply = check(draft, "waiting_confirmation")
    assert "09:00" in reply and "杭州" in reply
    assert not settings(db).get("brief_turn")
    assert "杭州" in check(send(c, SAVE), "completed")


@pytest.mark.parametrize("words", ["取消", "取消本次设置"])
def test_explicit_cancel_after_review_keeps_previous_subscription(diary, words):
    db, c, _ = diary
    ready(diary)
    active = send(c, "每天十点给我发新闻简报")
    original = ask(c, DAILY, fix())
    assert send(c, "你确定吗")["model_route"]["review_task_id"] == original["id"]
    check(send(c, words), "cancelled")
    assert settings(db)["brief_turn"] == active["id"]
    assert not send(c, SAVE).get("model_route", {}).get("daily_brief")


def test_prefixed_one_time_city_reply_cannot_become_a_subscription_after_review(diary):
    db, c, _ = diary
    ready(diary)
    send(c, DAILY)
    send(c, "查看任务进度")
    reply = check(ask(c, "请仅获取本次城市", fix()), "waiting_permission")
    assert "鄂尔多斯" in reply and "09:00" in reply
    assert not send(c, SAVE).get("model_route", {}).get("daily_brief")
    assert not settings(db).get("brief_city")


def test_unlinked_review_blocks_time_fill_and_cannot_authorize(diary):
    db, c, _ = diary
    ready(diary)
    original = ask(c, "每天早上给我一份国内外新闻和我所在地的气温", fix())
    review = send(c, "查看任务进度")
    with db.tx() as s:
        row = s.get(Record, review["id"])
        data = json.loads(row.payload)
        data["model_route"]["review_task_id"] = str(uuid4())
        row.payload = json.dumps(data)
    result = send(c, "九点")
    assert original["id"] not in result.get("source_ids", [])
    assert not result.get("model_route", {}).get("weather_draft")
    assert not send(c, SAVE).get("model_route", {}).get("daily_brief")
    assert not settings(db).get("brief_turn")


def test_end_to_end_city_review_recovery_delivery_and_revocation(diary, monkeypatch):
    db, c, clock = diary
    load_news(diary, monkeypatch, utc_hour=1)
    initiative.set_preferences(db, enabled=True)
    at = clock[0]
    calls = []
    monkeypatch.setattr(CityForecasts, "fetch", lambda self, city: calls.append(city) or fake_forecast(at))
    # Switch a news-only schedule to a mixed one without silently replacing it.
    original = ask(c, "以后每天9点给我发新闻简报")
    assert original["model_route"]["daily_brief"]
    pending = ask(c, MORE, {"purpose": "weather", "status": "denied"})
    assert "09:00" in check(pending, "waiting_permission")
    assert "设置" in pending["reply"] and "使用当前城市" in pending["reply"] and "原订阅" in pending["reply"]
    precise = dict(purpose="position", status="precise", latitude=31.555, longitude=116.666,
                   accuracy_m=20, city="昆明", measured_at=datetime.now(UTC).isoformat())
    ask(c, "获取我的精确位置", precise)
    inquiry = ask(c, "你不能通过手机定位获取我的位置吗", {"purpose": "position", "status": "authorized"})
    assert "刚才已成功定位" in inquiry["reply"] and "已允许" in inquiry["reply"]
    draft = ask(c, "使用当前城市", fix("杭州"))
    assert "09:00" in check(draft, "waiting_confirmation")
    assert "待确认" in ask(c, "你确定吗")["reply"]
    assert "待确认" in ask(c, "查看任务进度")["reply"]
    view = c.get("/v2/cognition/snapshot").raise_for_status().json()["awareness"]
    assert view["tasks"][0]["state"] == "待确认"
    assert not any(value in str(view) for value in ("昆明", "杭州", "31.555", "116.666"))
    assert settings(db)["brief_turn"] == original["id"] and not calls
    saved = check(ask(c, SAVE), "completed")
    assert "杭州" in saved
    for receipt in (saved, status(c)):
        assert "长期记忆" not in receipt and "后台定位" in receipt
    rid = initiative.publish_due(db, at)
    assert rid and not initiative.publish_due(db, at + timedelta(minutes=2)) and calls == ["杭州"]
    with db.sessions() as s:
        message = json.loads(s.get(Record, rid).payload)["reply"]
        assert all(item in message for item in ("国内", "国际", "杭州", "5°C", "12°C"))
    check(ask(c, "取消每日简报"), "cancelled")
    assert not settings(db).get("brief_city") and not settings(db).get("brief_turn")
