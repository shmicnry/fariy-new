import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "local-fixture")
    prompts = []

    def respond(request):
        payload = json.loads(request.content)
        if "messages" not in payload:
            return httpx.Response(503)
        prompts.append(payload["messages"])
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply": "我们一起想想。", "outcome": "answered", "escalation_reason": "none",
        })}})

    app = create_app(postgres_url(tmp_path), token="owner", transport=httpx.MockTransport(respond))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})

    def say(text, topic, stream=False):
        path = "/v2/turns" + ("/stream" if stream else "")
        response = client.post(path, headers={"Idempotency-Key": str(uuid4())},
                               json={"text": text, "routing": "local_only", "session_id": topic})
        response.raise_for_status()
        result = json.loads(response.text.splitlines()[-1])["turn"] if stream else response.json()
        assert result["status"] == "completed", result
        return result

    def topic():
        return client.post("/v2/sessions", json={}).json()["session_id"]

    return client, say, topic, prompts


def test_four_layer_decision_on_fast_tool_and_stream(chat):
    client, say, topic, prompts = chat
    sid = topic()
    turn = say("你能干啥呢", sid, stream=True)
    assert not prompts
    decision = turn["cognition"]
    assert set(decision) == {"perception", "workspace", "self", "consolidated"}
    assert decision["perception"] == {"channel": "text", "evidence_id": turn["evidence_id"]}
    assert decision["workspace"]["focus"] == turn["focus"]
    assert client.get("/v2/cognition/snapshot").json()["last_decision"]["cognition"] == decision


def test_specific_event_crosses_topics_only_with_visible_owner_original(chat):
    client, say, topic, prompts = chat
    other = topic()
    first = say("周日我们去青石桥观鸟，看到了一只白鹭。", other)
    say("今晚晚餐做番茄炒蛋。", topic())
    question = "青石桥观鸟还值得再去吗？"
    matched = say(question, topic(), stream=True)
    prompt = json.dumps(prompts[-1], ensure_ascii=False)
    assert "看到了一只白鹭" in prompt
    assert "番茄炒蛋" not in prompt
    assert matched["cognition"]["consolidated"]["episode_turn_id"] == first["id"]
    assert {first["id"], first["evidence_id"], other} <= set(matched["source_ids"])
    assert "白鹭" not in json.dumps(matched["cognition"], ensure_ascii=False)
    assert client.delete(f"/v2/sessions/{other}/messages/{first['id']}-user").is_success
    follow = say(question, topic())
    assert "白鹭" not in json.dumps(prompts[-1], ensure_ascii=False)
    assert follow["cognition"]["consolidated"]["episode_turn_id"] != first["id"]


def test_generic_similar_phrasing_does_not_surface_unrelated_chat(chat):
    _, say, topic, prompts = chat
    say("今天我们一起来看看我的私人日记。", topic())
    result = say("今天我们一起来看看怎么修好咖啡机。", topic())
    assert result["cognition"]["consolidated"]["episode_turn_id"] is None
    assert "私人日记" not in json.dumps(prompts[-1], ensure_ascii=False)


def test_hidden_original_cannot_survive_in_followup_context_or_decision(chat):
    client, say, topic, _ = chat
    origin, ongoing = topic(), topic()
    source = say("青石桥观鸟那天，我们看到了白鹭。", origin)
    used = say("青石桥观鸟值得再去吗？", ongoing)
    assert used["cognition"]["consolidated"]["episode_turn_id"] == source["id"]
    client.delete(f"/v2/sessions/{origin}/messages/{source['id']}-user").raise_for_status()
    service = client.app.state.service
    context, snapshot = service.model_context("继续聊", recalled=[], session_id=ongoing)
    assert used["id"] not in snapshot
    assert not any(e.get("turn_id") == used["id"] for e in context["entries"])
    last = client.get("/v2/cognition/snapshot").json()["last_decision"]
    assert not last or source["id"] not in json.dumps(last)


def test_visible_legacy_source_session_deleted_during_generation(chat):
    client, say, topic, _ = chat
    source = say("青石桥观鸟那天，我看到了一只白鹭。", None)
    pending = client.app.state.service.start_turn("青石桥观鸟", "pending", session_id=topic())
    client.delete("/v2/sessions/legacy").raise_for_status()
    service = client.app.state.service
    closed = service.finish_turn(pending["id"], text="不应显示原话", snapshot={source["id"]:source["revision"]})
    assert closed["status"] == "failed" and not closed["reply"]


def test_idle_observation_changes_local_next_answer_context(chat):
    from datetime import datetime, timedelta, timezone
    from fairy import initiative

    client, say, topic, prompts = chat
    sid = topic()
    source = say("我想学钢琴和弦，下次再聊练习进度。", sid)
    service = client.app.state.service
    service.material("钢琴和弦笔记", "和弦练习可以从三和弦开始。", "reading")
    assert initiative.reflect_idle(service.db, datetime.now(timezone.utc) + timedelta(hours=5)) == 1
    answer = say("钢琴和弦练习该怎么开始？", sid)
    assert answer["cognition"]["consolidated"]["reflection_ids"]
    assert source["id"] in answer["source_ids"]
    assert "三和弦" in json.dumps(prompts[-1], ensure_ascii=False)


def test_workspace_competes_for_three_slots_and_preserves_required_context(chat):
    from fairy.turn_cognition import attend, initial_decision

    client, _, _, _ = chat
    entries = [{"kind": "quoted_memory", "id": f"m{i}", "quote": "蓝色球拍",
                "recall_mode": "spontaneous", "source_ids": [f"s{i}"]} for i in range(6)]
    required = [{"kind": "quoted_memory", "id": "exact", "source_ids": ["original"], "recall_mode": "source_lookup"},
                {"kind": "recent_dialogue", "turn_id": "previous", "user": "更正了", "assistant": "收到"}]
    snapshot = {ref: 1 for e in entries for ref in [e["id"], *e["source_ids"]]}
    snapshot.update(exact=1, original=1, previous=1)
    turn = {"cognition": initial_decision("current", "text", "蓝色球拍"), "created_at":"2026-12-10T12:00:00+00:00"}
    context = {"entries": entries + required, "memory_relevance": {f"m{i}": 1 - .1 * i for i in range(6)}}
    decision = attend(client.app.state.service, turn, "蓝色球拍", context, snapshot, conversational=False)
    assert [item["ref"] for item in decision["workspace"]["selected"]] == ["current", "m0", "m1", "m2"]
    assert decision["workspace"]["deferred_count"] == 3
    assert all(e in context["entries"] for e in required)
    assert {e["id"] for e in context["entries"] if e["kind"] == "quoted_memory"} == {"exact","m0","m1","m2"}
    assert set(snapshot) == {"m0","m1","m2","s0","s1","s2","previous","exact","original"}


def test_workspace_carry_decays_and_workload_threshold_is_bounded():
    from fairy.turn_cognition import carry_bonus, workspace_threshold
    assert carry_bonus(.8, 0) == pytest.approx(.096)
    assert carry_bonus(.8, 90) == pytest.approx(.048)
    assert carry_bonus(.8, 301) == carry_bonus(.8, -1) == 0
    assert workspace_threshold(None, None) == .55
    assert workspace_threshold(1, None) == .63
    assert workspace_threshold(None, 1) == .49


def test_legacy_transcript_remains_in_topic_and_reviewed_legacy_memory_can_cross(chat):
    client, say, topic, prompts = chat
    service = client.app.state.service
    original_topic = topic()
    detail = "灰鲸展览的展签上写着暮潮。"
    legacy = service.start_turn(detail, "old", session_id=original_topic)
    service.finish_turn(legacy["id"], text="好")
    say("继续说说刚才的展览。", original_topic)
    assert detail in json.dumps(prompts[-1], ensure_ascii=False)
    elsewhere = say("灰鲸展览的展签上写着什么？", topic())
    assert elsewhere["cognition"]["consolidated"]["episode_turn_id"] is None
    assert detail not in json.dumps(prompts[-1], ensure_ascii=False)
    reviewed = service.memory(detail, [legacy["evidence_id"]], "approve")
    after = say("查原文，灰鲸展览的展签上写着什么？", topic())
    assert reviewed["id"] in after["cognition"]["consolidated"]["memory_ids"]
    assert detail in json.dumps(prompts[-1], ensure_ascii=False)
