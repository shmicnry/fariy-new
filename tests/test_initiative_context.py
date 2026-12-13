"""The previous in-app follow-up is an assistant utterance with revocable sources."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from fairy import initiative, service
from fairy.store import Record
from tests import test_p1
from tests.test_home import setup
from tests.test_p1 import cloud, enable, local, post

factory = test_p1.factory


def published(factory, *, game=False):
    requests = []

    def answer(request):
        requests.append(json.loads(request.content)["messages"])
        if request.url.path != "/api/chat":
            return cloud()
        return local("继续聊练习进度", memories=[{"category": "fact", "quote": "练琴"}])

    app, client = factory(answer)
    service = app.state.service
    db = service.db
    sid = client.post("/v2/sessions", json={}).raise_for_status().json()["session_id"]
    initiative.set_preferences(db, enabled=True, quiet_start="00:00", quiet_end="00:00")
    words = "我今天去散步了" if game else "我明天准备去练琴，下次再聊进度"
    source = service.start_turn(words, "source", session_id=sid, owner_chat=True)
    service.finish_turn(source["id"], text="好呀。")
    sent = datetime.now(UTC) - timedelta(seconds=30)
    with db.tx() as s:
        row = s.get(Record, source["id"])
        row.created_at = (sent - timedelta(hours=3)).isoformat()
        row.payload = json.dumps({**json.loads(row.payload), "finished_at": row.created_at})
    if game:
        setup(client, autonomous=True, activities=["game"], local_choice=False)
        receipt = app.state.home.run(current=sent - timedelta(minutes=20))
        assert receipt["verification"] == "game_finished"
    else:
        assert initiative.reflect_idle(db, sent) == 1
    mid = initiative.publish_due(db, sent)
    item, = initiative.feed(db)
    assert mid and item["turn_id"] == mid and item["session_id"] == sid
    return service, client, requests, item


@pytest.fixture
def contact(factory):
    return published(factory)


def ask(client, sid, words="好呀", routing="auto"):
    return post(client, "turns", {"session_id": sid, "text": words, "routing": routing},
                str(uuid4())).raise_for_status().json()


def test_owner_reply_gets_local_assistant_message_and_original_sources_once(contact):
    service, client, requests, item = contact
    sid, mid = item["session_id"], item["turn_id"]
    turn = ask(client, sid)
    assert turn["status"] == "completed"
    assert {mid, item["source_turn_id"]} <= set(turn["source_ids"])
    messages, = requests
    records = json.loads(messages[1]["content"].split("：", 1)[1])
    followup, = [r for r in records if r["kind"] == "initiative_message"]
    assert followup == {"kind": "initiative_message", "assistant": item["message"]}
    assert "initiative_message" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "好呀"}
    assert not turn["memory_proposal_ids"]
    assert not service.list("memory")
    ask(client, sid)
    assert item["message"] not in str(requests[-1])


def test_direct_reply_stays_local_even_on_escalation(contact, monkeypatch):
    _, client, requests, item = contact
    enable(client)

    def answer(request):
        requests.append(request.url.path)
        if request.url.path == "/api/chat":
            return local("需要更多信息", "needs_cloud", "knowledge_gap")
        return cloud()

    monkeypatch.setattr(client.app.state.router, "transport", httpx.MockTransport(answer))
    result = ask(client, item["session_id"], "我还没开始")
    assert requests == ["/api/chat"]
    assert result["model_route"]["cloud_skip_reason"] == "local_only"
    assert item["turn_id"] in result["source_ids"]


@pytest.mark.parametrize("change", ["none", "missing_receipt", "no_longer_allowed"])
def test_reply_to_real_game_share_uses_only_the_published_summary(factory, change):
    svc, client, requests, item = published(factory, game=True)
    assert item["trigger"] == "life_share"
    if change == "missing_receipt":
        with svc.db.tx() as s:
            row = s.get(Record, item["source_id"])
            data = json.loads(row.payload)
            del data["game"]
            row.payload = json.dumps(data)
    elif change == "no_longer_allowed":
        initiative.set_preferences(svc.db, share_experiences=False)
    turn = ask(client, item["session_id"], "真厉害！")
    assert turn["status"] == "completed"
    if change == "none":
        assert {item["source_id"], item["turn_id"]} <= set(turn["source_ids"])
        assert item["message"] in str(requests)
    else:
        assert item["turn_id"] not in turn["source_ids"]
        assert item["message"] not in str(requests)
    assert item["source_id"] not in str(requests)
    assert "game_finished" not in str(requests)


def test_life_share_feedback_and_topic_changes():
    game = {"trigger": "life_share", "message": "我试了两种消星棋走法，差了 20 分！"}
    music = {"trigger": "life_share", "message": "你最近有喜欢的音乐吗？"}
    reading = {"trigger": "life_share", "message": "提炼要点和整理结构，你喜欢哪种读法？"}
    for item, words in ((game, "真厉害"), (game, "怎么玩的"), (music, "我喜欢听钢琴曲"), (reading, "提炼要点")):
        assert service._answers_contact(words, item)
    assert not service._answers_contact("帮我写一篇游记", game)
    assert not service._answers_contact("怎么编写一个游戏", music)
    question = {"trigger": "open_loop", "message": "你最想先查什么？"}
    assert service._answers_contact("我想先查设备手册", question)
    assert service._answers_contact("先查设备手册吧", question)
    assert not service._answers_contact("我想换个话题", question)


@pytest.mark.parametrize("reason", ["device", "topic", "other_request", "hidden", "expired", "revoked",
                                    "private", "disabled", "cloud_assist", "newer_turn", "private_source"])
def test_contact_is_never_shared_outside_an_eligible_direct_reply(contact, reason):
    service, client, requests, item = contact
    sid, mid = item["session_id"], item["turn_id"]
    if reason == "device":
        device = post(client, "devices", {"name": "test"}, "pair").raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + device["token"]
    elif reason == "topic":
        sid = client.post("/v2/sessions", json={}).raise_for_status().json()["session_id"]
    elif reason == "hidden":
        client.delete(f"/v2/sessions/{sid}/messages/{mid}-assistant").raise_for_status()
    elif reason == "expired":
        with service.db.tx() as s:
            s.get(Record, mid).created_at = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    elif reason == "revoked":
        client.delete(f"/v2/sessions/{sid}/messages/{item['source_turn_id']}-user").raise_for_status()
    elif reason == "private":
        with service.db.tx() as s:
            row = s.get(Record, sid)
            row.payload = json.dumps({**json.loads(row.payload), "private": True})
    elif reason == "private_source":
        with service.db.tx() as s:
            for ref in json.loads(s.get(Record, mid).payload)["source_ids"]:
                row = s.get(Record, ref)
                if row.kind == "chat_reflection":
                    row.payload = json.dumps({**json.loads(row.payload), "private": True})
                    break
            else:
                pytest.fail("missing reflection")
    elif reason == "disabled":
        initiative.set_preferences(service.db, enabled=False)
    elif reason == "cloud_assist":
        enable(client)
    elif reason == "newer_turn":
        later = service.start_turn("换个话题吧", "later", session_id=sid, owner_chat=True)
        service.finish_turn(later["id"], text="好呀")
    words = "帮我写一篇关于海洋的作文" if reason == "other_request" else "好呀"
    result = ask(client, sid, words, "cloud_assist" if reason == "cloud_assist" else "auto")
    assert result["status"] == "completed" and requests
    assert mid not in result["source_ids"] and item["message"] not in str(requests)
    if reason == "cloud_assist":
        assert result["model_route"]["cloud_used"]


@pytest.mark.parametrize("change", ["revision", "hidden", "disable", "source"])
def test_source_changes_fence_inflight_answer(contact, change):
    service, client, requests, item = contact
    sid, mid = item["session_id"], item["turn_id"]
    turn = service.start_turn("好呀", "pending", owner_chat=True, session_id=sid)
    context, snapshot = service.model_context("好呀", session_id=sid)
    assert service.attach_initiative_reply(turn, context, snapshot)
    if change == "hidden":
        client.delete(f"/v2/sessions/{sid}/messages/{mid}-assistant").raise_for_status()
    elif change == "source":
        client.delete(f"/v2/sessions/{sid}/messages/{item['source_turn_id']}-user").raise_for_status()
    elif change == "disable":
        initiative.set_preferences(service.db, enabled=False)
    else:
        with service.db.tx() as s:
            s.get(Record, mid).revision += 1
    result = service.finish_turn(turn["id"], text="old answer", snapshot=snapshot)
    assert result["error"] == "context_snapshot_invalidated" and not result["reply"]
