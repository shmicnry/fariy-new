"""Owner opt-in, topic priority and bounded contact, on a disposable database."""
from datetime import timedelta
from uuid import uuid4

import pytest

from fairy import initiative as i
from fairy.service import Service
from tests.test_home import setup
from tests.test_initiative import NOW, chat


def game_and_owner(owner_app, words="我今天去散步了"):
    app, client = owner_app
    setup(client, autonomous=True, activities=["game"], local_choice=False, interval_minutes=10)
    db = app.state.db
    session = client.post("/v2/sessions", json={}).raise_for_status().json()["session_id"]
    env = i, db, session
    chat(env, words, hours=3)
    game = app.state.home.run(current=NOW - timedelta(minutes=20))
    assert game["verification"] == "game_finished"
    return env, game


def test_share_reaches_only_the_original_chat_and_does_not_repeat(owner_app):
    app, client = owner_app
    (_, db, sid), game = game_and_owner(owner_app)
    assert not i.publish_due(db, NOW)
    i.set_preferences(db, enabled=True)
    mid = i.publish_due(db, NOW)
    assert mid
    msg, = i.feed(db)
    assert msg["trigger"] == "life_share" and msg["source_id"] == game["id"]
    assert msg["session_id"] == sid and str(game["game"]["score"]) in msg["message"]
    for prefix in ("/v2", "/api/v1"):
        row, = client.get(prefix + "/initiative/messages").raise_for_status().json()
        assert row["id"] == mid and row["trigger"] == "life_share"
        lines = client.get(prefix + "/conversation/messages").json()["messages"]
        assert [m["role"] for m in lines if m["turn_id"] == mid] == ["assistant"]
    with db.sessions() as s:
        assert i.deliverable(s, mid, now=NOW)
    setup(client, temperament="playful")
    assert app.state.home.run(current=NOW + timedelta(minutes=15))
    assert not i.publish_due(db, NOW + timedelta(hours=4))
    assert len(Service(db).list("initiative_attempt")) == 1
    # A reply and a new game do not replenish today's share quota.
    chat((i, db, sid), "下午过得还行", hours=-5)
    assert not i.publish_due(db, NOW + timedelta(hours=7))
    assert i.publish_due(db, NOW + timedelta(days=1))
    assert client.patch("/v2/initiative/preferences", json={"share_experiences": False}).is_success
    assert not i.feed(db)
    with db.sessions() as s:
        assert not i.deliverable(s, mid, now=NOW)


def test_owner_can_disable_shares_and_still_get_higher_priority_followups(owner_app):
    app, client = owner_app
    (_, db, _), _ = game_and_owner(owner_app, "我明天准备整理个人知识库，具体怎么做还没想好，你可以帮我构思下，下回我们具体聊聊")
    prefs = client.patch("/v2/initiative/preferences", json={"enabled": True, "share_experiences": False})
    assert prefs.status_code == 200 and prefs.json()["enabled"]
    assert i.reflect_idle(db, NOW) == 1
    assert i.publish_due(db, NOW)
    item, = i.feed(db)
    assert item["trigger"] == "open_loop" and "知识库" in item["message"]
    assert "原文" in item["message"] and "你可以帮我构思" not in item["message"]
    assert not i.publish_due(db, NOW + timedelta(hours=1))
    assert client.get("/v2/initiative/preferences").json()["share_experiences"] is False
    device = client.post("/v2/devices", json={"name":"pair"}, headers={"Idempotency-Key":str(uuid4())}).json()
    assert client.patch("/v2/initiative/preferences", json={"share_experiences":True},
                        headers={"Authorization":"Bearer "+device["token"]}).status_code == 403


def test_withdrawing_a_shared_read_clears_the_timeline_and_delivery(owner_app):
    app, client = owner_app
    db = app.state.db
    setup(client, autonomous=True, activities=["read"], local_choice=False)
    chat((i, db, "legacy"), "今天去散步了", hours=3)
    app.state.home.storage.save_source("read", "书架文档.txt", ("只在书房里的一句话。" * 145).encode())
    read = app.state.home.run(current=NOW - timedelta(minutes=20))
    i.set_preferences(db, enabled=True)
    mid = i.publish_due(db, NOW)
    assert mid and i.feed(db)[0]["trigger"] == "life_share"
    client.delete("/v2/home/knowledge/" + read["source_ids"][0]).raise_for_status()
    assert not i.feed(db)
    assert all(row["turn_id"] != mid for row in client.get("/v2/conversation/messages").json()["messages"])
    assert not Service(db).list("initiative_delivery")
    assert len(Service(db).list("initiative_attempt")) == 1


def ask(client, words):
    turn = client.post("/v2/turns", json={"text": words}, headers={"Idempotency-Key": str(uuid4())})
    result = turn.raise_for_status().json()
    assert result["status"] == "completed" and result["model_route"]["provider"] == "home"
    return result["reply"]


def test_owner_can_ask_about_real_activities_without_spending_contact_budget(owner_app, monkeypatch):
    app, client = owner_app
    (_, db, _), game = game_and_owner(owner_app)
    i.set_preferences(db, enabled=True)
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    monkeypatch.setattr("fairy.store.now", NOW.isoformat)
    answer = ask(client, "最近有什么想跟我分享的吗？")
    assert "消星棋" in answer and str(game["game"]["score"]) in answer
    assert "还没有" in ask(client, "你有什么想分享的？")
    assert "没有" in ask(client, "你今天主动找过我吗？")
    assert not i.feed(db) and not app.state.service.list("initiative_attempt")
    i.set_preferences(db, share_experiences=False)
    assert "关闭" in ask(client, "你有什么想分享的？")
    assert not app.state.service.list("model_invocation")


def test_contact_summary_counts_visible_messages_not_push_or_recalled_items(owner_app, monkeypatch):
    app, client = owner_app
    (_, db, sid), _ = game_and_owner(owner_app)
    i.set_preferences(db, enabled=True)
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    mid = i.publish_due(db, NOW)
    reply = ask(client, "今天你主动联系过我吗")
    assert "1 条" in reply and "生活分享" in reply and "推送" in reply
    client.delete(f"/v2/sessions/{sid}/messages/{mid}-assistant").raise_for_status()
    assert "没有" in ask(client, "你今天有没有主动找我")


@pytest.mark.parametrize("gate", ["unanswered", "quiet", "zero", "snooze", "recent", "waiting", "disabled"])
def test_voluntary_story_respects_original_limits_and_waits_for_owner(owner_app, gate):
    env, _ = game_and_owner(owner_app)
    _, db, _ = env
    i.set_preferences(db, enabled=True)
    if gate == "unanswered":
        with db.tx() as s:
            row = db.add(s, "owner", "initiative_attempt", {"key":"home_help:fixture"})
            row.created_at = (NOW - timedelta(hours=2)).isoformat()
    elif gate == "quiet":
        i.set_preferences(db, quiet_start="11:59", quiet_end="12:00")  # end is exclusive
        assert i.contact_status(db)[0]["enabled"]
        i.set_preferences(db, quiet_start="11:59", quiet_end="12:01")
    elif gate == "snooze":
        i.snooze_today(db, now=NOW)
    elif gate == "zero":
        i.set_preferences(db, daily_limit=0)
    elif gate == "recent":
        chat(env, "散步回来了", hours=0.4)
    elif gate == "disabled":
        i.set_preferences(db, share_experiences=False)
    else:
        chat(env, "我明天准备去爬山，下次再聊", hours=1)
        assert i.reflect_idle(db, NOW) == 1
    assert not i.publish_due(db, NOW)
    assert not i.feed(db)
