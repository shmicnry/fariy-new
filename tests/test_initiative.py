import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from fairy.service import Service
from fairy.store import Record, Store
from tests.db import postgres_url


NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)


@pytest.fixture(name="env")
def initiative_env():
    from fairy import initiative
    db = Store(postgres_url())
    with db.tx() as s:
        topic = db.add(s, "owner", "chat_session", {"title": "练琴"})
    return initiative, db, topic.id


def chat(env, words="我想学钢琴和弦，下次再聊练习进度", hours=5, owner=True, hidden=False):
    i, db, sid = env
    instant = (NOW - timedelta(hours=hours)).isoformat()
    with db.tx() as s:
        ev = db.add(s, "owner", "evidence", {"speaker": "owner", "text": words, "source_type": "user_statement"})
        payload = dict(text=words, reply="好", evidence_id=ev.id, session_id=sid, owner_chat=owner,
                       source_ids=[ev.id], finished_at=instant, hidden_roles=["user"] if hidden else [])
        row = db.add(s, "owner", "turn", payload, "completed")
        row.created_at = instant
        i.observe_completed_turn(db, s, row, payload)
        return row.id


def test_idle_reflection_uses_current_owner_evidence_and_local_reading(env):
    i, db, sid = env
    source = chat(env)
    with db.tx() as s:
        material = db.add(s, "owner", "material", {"title":"钢琴和弦练习", "text":"和弦练习可以从三和弦开始。", "source_type":"user_upload"})
    assert i.reflect_idle(db, NOW) == 1
    assert i.reflect_idle(db, NOW) == 0
    with db.sessions() as s:
        item, = i.relevant_reflections(s, sid, "钢琴和弦", now=NOW)
        assert source in item["source_revisions"] and material.id in item["source_revisions"]
        assert item["quote"] == "我想学钢琴和弦，下次再聊练习进度"
        assert "三和弦" in item["observation"]
        assert i.relevant_reflections(s, str(uuid4()), "钢琴和弦", now=NOW) == []
        assert i.relevant_reflections(s, sid, "几点了", now=NOW) == []
    candidate, = Service(db).list("autonomy_candidate")
    assert candidate["status"] == "proposed" and source in candidate["source_ids"]
    assert Service(db).list("memory") == [] and Service(db).list("goal") == []


@pytest.mark.parametrize("reflection_enabled", [True, False])
def test_chat_followup_queues_the_previous_topic_for_existing_idle_learning(reflection_enabled):
    from fairy.app import create_app
    from fairy import initiative

    app = create_app(postgres_url(), token="test")
    db, service = app.state.db, app.state.service
    initiative.set_preferences(db, reflection_enabled=reflection_enabled)
    prior = service.start_turn("你会唱歌吗", str(uuid4()), owner_chat=True)
    service.finish_turn(prior["id"], text="我能发语音。")
    client = TestClient(app, headers={"Authorization": "Bearer test"})
    key = {"Idempotency-Key": str(uuid4())}
    body = {"text": "你去学一下"}
    result = client.post("/v2/turns", json=body, headers=key).json()
    assert client.post("/v2/turns", json=body, headers=key).json()["id"] == result["id"]
    assert result["model_route"]["provider"] == "learning"
    if not reflection_enabled:
        assert "学习与反思已关闭" in result["reply"]
        assert not service.list("chat_reflection")
        return
    assert "唱歌" in result["reply"] and "学习队列" in result["reply"]
    pending, = service.list("chat_reflection")
    assert pending["status"] == "pending" and prior["id"] in pending["source_ids"]
    with db.tx() as s:
        db.add(s, "owner", "material", {"title": "唱歌练习", "text": "唱歌时可以练习稳定的呼吸。", "source_type": "user_upload"})
    later = datetime.now(timezone.utc) + timedelta(minutes=11)
    assert initiative.reflect_idle(db, later) == 1
    with db.sessions() as s:
        learned, = initiative.relevant_reflections(s, "legacy", "唱歌", now=later)
    assert "稳定的呼吸" in learned["observation"]
    candidate, = service.list("autonomy_candidate")
    assert candidate["status"] == "proposed"


def test_learning_request_distinguishes_instructions_from_questions():
    from fairy.initiative import requested_study

    assert requested_study("你去学一下") == ""
    assert requested_study("请你研究唱歌技巧") == "唱歌技巧"
    assert requested_study("你学一下钢琴和弦吧") == "钢琴和弦"
    assert requested_study("你去学习下怎么唱歌") == "唱歌"
    assert requested_study("你学习下这个") == ""
    assert requested_study("你去研究一下下颌放松") == "下颌放松"
    assert requested_study("你去学习下棋") == "下棋"
    for words in ("你学过唱歌吗？", "你研究过这份材料吗？", "你学会了没有", "我想跟你聊唱歌"):
        assert requested_study(words) is None


@pytest.mark.parametrize("enabled", [True, False])
def test_singing_study_question_waits_for_same_session_instruction(owner_app, enabled):
    from fairy import initiative

    app, client = owner_app
    service = app.state.service
    initiative.set_preferences(app.state.db, reflection_enabled=enabled)
    topic, other = [client.post("/v2/sessions", json={}).raise_for_status().json()["session_id"] for _ in range(2)]

    def send(sid, words, key):
        response = client.post("/v2/turns/stream", json={"session_id": sid, "text": words},
                               headers={"Idempotency-Key": key}).raise_for_status()
        return json.loads(response.text.splitlines()[-1])["turn"]

    ask = send(topic, "那你可以学习唱歌吗", "ask")
    assert ask["model_route"]["provider"] == "capabilities"
    assert ("你去学一下唱歌" in ask["reply"]) is enabled
    assert ("学习与反思已关闭" in ask["reply"]) is not enabled
    assert not service.list("chat_reflection") and not service.list("model_invocation")
    assert "唱歌" not in send(other, "你去学一下", "other")["reply"]
    assert not service.list("chat_reflection")
    command = send(topic, "你去学一下", "start")
    assert send(topic, "你去学一下", "start")["id"] == command["id"]
    if not enabled:
        assert "学习与反思已关闭" in command["reply"] and not service.list("chat_reflection")
        return
    pending, = service.list("chat_reflection")
    assert pending["study_topic"] == "唱歌" and pending["session_id"] == topic
    assert ask["id"] in pending["source_ids"] and command["id"] in pending["source_ids"]


def test_private_unconfirmed_hidden_turns_are_never_learned(env):
    i, db, _ = env
    chat(env, owner=False)
    chat(env, hidden=True)
    chat(env, words="我想学密码恢复，token 是 abc123")
    assert not i.reflect_idle(db, NOW)
    assert not Service(db).list("chat_reflection")


def test_off_by_default_assistant_only_followup_with_revocable_delivery(env):
    i, db, sid = env
    source = chat(env)
    i.reflect_idle(db, NOW)
    assert not i.publish_due(db, NOW)
    i.set_preferences(db, enabled=True)
    turn = i.publish_due(db, NOW)
    assert turn and i.publish_due(db, NOW) is None
    with db.sessions() as s:
        row = s.get(Record, turn)
        route = json.loads(row.payload)["model_route"]
        assert route["provider"] == "initiative" and route["source_turn_id"] == source
        assert s.execute(text("select role from chat_messages where turn_id=:id"), {"id":turn}).scalars().all() == ["assistant"]
        assert i.deliverable(s, turn, now=NOW)
    assert i.feed(db)[0]["source_turn_id"] == source
    assert Service(db).list("initiative_delivery")[0]["status"] == "queued"
    with db.tx() as s:
        i.revoke_derived(db, s, [source])
    with db.sessions() as s:
        assert not i.deliverable(s, turn, now=NOW)
        assert not s.execute(text("select 1 from chat_messages where turn_id=:id"), {"id":turn}).scalar()
    assert i.feed(db) == []


def test_presence_quiet_hours_snooze_and_expired_topics(env):
    i, db, sid = env
    chat(env, hours=0.01)
    i.set_preferences(db, enabled=True)
    assert not i.publish_due(db, NOW)
    i.reflect_idle(db, NOW + timedelta(hours=2))
    assert not i.publish_due(db, NOW + timedelta(hours=12))  # midnight
    assert i.snooze_today(db, now=NOW)["snoozed_until"]
    assert not i.publish_due(db, NOW + timedelta(hours=3))
    assert not i.publish_due(db, NOW + timedelta(days=9))


def test_long_gap_and_anniversary_keep_a_real_source(env):
    i, db, sid = env
    source = chat(env, words="今天练了几首曲子", hours=24 * 32)
    i.set_preferences(db, enabled=True)
    turn = i.publish_due(db, NOW)
    assert i.feed(db)[0]["trigger"] == "relationship_gap"
    assert turn and not i.publish_due(db, NOW + timedelta(days=1))
    with db.tx() as s:
        card = db.add(s, "owner", "card", {"subtype":"anniversary", "title":"开始练琴",
                      "remind_at":(NOW - timedelta(minutes=10)).isoformat(), "session_id":sid})
    another = i.publish_due(db, NOW + timedelta(minutes=30))
    assert another
    item = i.feed(db)[0]
    assert item["source_id"] == card.id and item["source_turn_id"] == source


def test_later_reply_closes_older_topic_and_study_budget_is_honored(env):
    i, db, sid = env
    chat(env)
    chat(env, "这件事已经解决了", hours=2)
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    assert not i.publish_due(db, NOW)
    with db.tx() as s:
        db.add(s, "owner", "config", {"daily_minutes":0})
    chat(env, "我还想学习即兴伴奏", hours=1)
    assert not i.reflect_idle(db, NOW)


def test_hidden_and_deleted_messages_clean_native_history_immediately(env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fairy.sessions import session_routes

    i, db, sid = env
    source = chat(env)
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    outbound = i.publish_due(db, NOW)
    api = FastAPI()
    api.include_router(session_routes(Service(db)))
    response = TestClient(api).delete(f"/sessions/{sid}/messages/{source}-user")
    assert response.status_code == 200
    assert i.feed(db) == []
    assert Service(db).list("autonomy_candidate") == []
    with db.sessions() as s:
        assert not s.execute(text("select 1 from chat_messages where turn_id=:id"), {"id":outbound}).scalar()


def test_budget_backoff_after_unanswered_contacts_and_source_revocation(env):
    i, db, sid = env
    source = chat(env)
    i.set_preferences(db, enabled=True, weekly_limit=2)
    i.reflect_idle(db, NOW)
    first = i.publish_due(db, NOW)
    for title in ["练琴纪念", "阅读纪念", "散步纪念"]:
        with db.tx() as s:
            db.add(s, "owner", "card", {"subtype":"anniversary", "title":title,
                   "remind_at":NOW.isoformat(), "session_id":sid})
    assert first and not i.publish_due(db, NOW + timedelta(seconds=30))
    assert i.publish_due(db, NOW + timedelta(minutes=3))
    assert not i.publish_due(db, NOW + timedelta(minutes=20))
    with db.sessions() as s:
        ev = json.loads(s.get(Record, source).payload)["evidence_id"]
    Service(db).invalidate(ev, 1)
    assert i.feed(db) == []
    assert not Service(db).list("autonomy_candidate")


def test_worker_cycle_runs_local_reflection_and_publish_even_without_push(env, tmp_path, monkeypatch):
    from fairy.autonomy import AutonomyService
    from fairy.worker import run_cycle, read_status

    i, db, sid = env
    chat(env)
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    i.set_preferences(db, enabled=True)
    assert run_cycle(db, AutonomyService(db), tmp_path, NOW.isoformat(), 1)
    assert i.feed(db)
    assert read_status(tmp_path)["idle_reflections_created"] == 1


def test_confirmed_owner_episode_allows_harmless_possessives_and_honors_privacy(env):
    i, db, sid = env
    assert i.safe_topic_query("周日我们去青石桥观鸟，看到了一只白鹭")
    assert i.safe_topic_query("我想把我的钢琴练习做好")
    assert not i.safe_topic_query("我的家庭住址是多少")
    assert not i.safe_topic_query("请查一下我的位置")


def test_changed_local_material_cannot_support_old_observation(env):
    i, db, sid = env
    chat(env)
    with db.tx() as s:
        material = db.add(s, "owner", "material", {"title":"钢琴和弦练习", "text":"和弦练习从三和弦开始。", "source_type":"user_upload"})
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    with db.tx() as s:
        row = s.get(Record, material.id)
        data = json.loads(row.payload)
        data["text"] = "一段新内容。"
        row.payload = json.dumps(data)
        row.revision += 1
    with db.sessions() as s:
        assert not i.relevant_reflections(s, sid, "钢琴和弦", now=NOW)
    assert not i.publish_due(db, NOW)


def test_snooze_records_owner_feedback_but_does_not_consume_daily_allowance(env):
    i, db, sid = env
    chat(env)
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    assert i.snooze_today(db, now=NOW)["snoozed_until"]
    assert i.snooze_today(db, now=NOW)["snoozed_until"]
    assert len(Service(db).list("initiative_feedback")) == 1
    assert not i.publish_due(db, NOW + timedelta(hours=1))
    assert i.publish_due(db, NOW + timedelta(days=1))


def test_anniversary_repeats_on_local_calendar_date_after_original_year(env):
    i, db, sid = env
    chat(env, "今天在练琴")
    i.set_preferences(db, enabled=True)
    with db.tx() as s:
        db.add(s, "owner", "card", {"subtype":"anniversary", "title":"相识纪念",
               "remind_at":NOW.replace(year=2025).isoformat(), "session_id":sid})
    assert i.publish_due(db, NOW)
    assert not i.publish_due(db, NOW + timedelta(minutes=10))
    assert not i.publish_due(db, NOW + timedelta(days=1))


def test_no_study_or_contact_after_request_to_keep_topic_private(env):
    i, db, sid = env
    chat(env, "我想学钢琴，但别再跟进这件事")
    assert not i.reflect_idle(db, NOW)
    i.set_preferences(db, enabled=True)
    assert not i.publish_due(db, NOW)


def test_owner_quality_review_withdraws_derived_observation_from_history(env):
    from fairy.knowledge import KnowledgeService

    i, db, sid = env
    chat(env)
    with db.tx() as s:
        material = db.add(s, "owner", "material", {"title":"钢琴和弦练习", "text":"和弦练习从三和弦开始。", "source_type":"user_upload"})
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    turn = i.publish_due(db, NOW)
    KnowledgeService(db).source_review(material.id, 1, "rejected", "原文有误", None)
    with db.sessions() as s:
        assert not s.execute(text("select 1 from chat_messages where turn_id=:id"), {"id":turn}).scalar()


def test_owner_projection_and_record_lookup_exclude_push_private_installations(env):
    from fastapi import HTTPException
    from fairy import initiative_push
    i, db, sid = env
    device = str(uuid4())
    initiative_push.register(db, device, "sandbox", "ad" * 32)
    service = Service(db)
    assert service.list("installation") == []
    with db.sessions() as s, pytest.raises(HTTPException) as exc:
        service.get(s, initiative_push._id(device))
    assert exc.value.status_code == 404


def test_latest_deleted_topic_does_not_block_contact_in_visible_topic(env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fairy.sessions import session_routes

    i, db, sid = env
    source = chat(env)
    with db.tx() as s:
        removed = db.add(s, "owner", "chat_session", {"title":"临时验收"})
    chat((i, db, removed.id), "这一段验收已经结束", hours=1)
    api = FastAPI()
    api.include_router(session_routes(Service(db)))
    assert TestClient(api).delete("/sessions/" + removed.id).is_success
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    contact = i.publish_due(db, NOW)
    assert contact and i.feed(db)[0]["source_turn_id"] == source


@pytest.mark.parametrize("trigger", ["open_loop", "anniversary"])
def test_hidden_latest_input_does_not_override_topic_source(env, trigger):
    i, db, sid = env
    source = chat(env)
    chat(env, "这句已被删除", hours=1, hidden=True)
    i.set_preferences(db, enabled=True)
    if trigger == "anniversary":
        with db.tx() as s:
            db.add(s, "owner", "card", {"subtype":"anniversary", "title":"相识纪念",
                   "remind_at":NOW.isoformat(), "session_id":sid})
    i.reflect_idle(db, NOW)
    assert i.publish_due(db, NOW)
    item = i.feed(db)[0]
    assert item["trigger"] == trigger and item["source_turn_id"] == source


def test_deleted_newer_input_cannot_veto_pending_delivery_after_idle_period(env):
    i, db, sid = env
    chat(env)
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    outbound = i.publish_due(db, NOW)
    chat(env, "后来删除的测试输入", hours=-0.05, hidden=True)
    with db.sessions() as s:
        assert i.deliverable(s, outbound, now=NOW + timedelta(minutes=17))


def test_visible_private_input_keeps_contact_suppressed(env):
    i, db, sid = env
    chat(env)
    chat(env, "这是保密话题", hours=1)
    i.set_preferences(db, enabled=True)
    i.reflect_idle(db, NOW)
    assert not i.publish_due(db, NOW)
