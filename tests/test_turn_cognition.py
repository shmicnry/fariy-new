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
        if request.url.host == "provider.test":
            return httpx.Response(200, json={"choices":[{"message":{"content":"云端回答"}, "finish_reason":"stop"}]})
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


def make_confirmed_legacy_turn(service, topic, provider=None):
    from fairy.store import Record

    original = service.start_turn("青石桥观鸟时，我们看到了白鹭。", "legacy-source", session_id=topic)
    service.finish_turn(original["id"], text="不应带入其他话题的旧回复",
                        metadata={"provider": provider} if provider else None)
    with service.db.tx() as s:
        row = s.get(Record, original["id"])
        data = json.loads(row.payload)
        assert "owner_chat" not in data
        evidence = s.get(Record, data["evidence_id"])
        record = service.db.add(s, "owner", "history_claim", {
            "turn_id": row.id, "evidence_id": evidence.id, "evidence_revision": evidence.revision,
            "source_ids": [row.id, evidence.id], "confirmed_by": "owner",
        })
        data["history_claim"] = record.id
        row.payload = json.dumps(data)
        row.revision += 1
    return original, record.id


def test_confirmed_pre_identity_turn_recalls_only_original_and_obeys_revocation(chat):
    from fairy.store import Record
    from fairy import initiative
    from fairy.turn_cognition import attend

    client, say, topic, prompts = chat
    service = client.app.state.service
    original_topic, ongoing = topic(), topic()
    original, claim_id = make_confirmed_legacy_turn(service, original_topic)
    question = "青石桥观鸟时我们看到了哪种鸟？"
    used = say(question, ongoing)
    assert used["cognition"]["consolidated"]["episode_turn_id"] == original["id"]
    assert {claim_id, original["id"], original["evidence_id"]} <= set(used["source_ids"])
    prompt = json.dumps(prompts[-1], ensure_ascii=False)
    assert original["text"] in prompt and "不应带入其他话题的旧回复" not in prompt
    # The interactive consent is specific to recall. Idle learning and proactive contact still require owner_chat.
    with service.db.sessions() as s:
        assert not initiative.eligible_owner_statement(s, s.get(Record, original["id"]), set())
    pending = service.start_turn(question, "in-flight", session_id=topic(), owner_chat=True)
    context, refs = service.model_context(question, recalled=[], session_id=pending["session_id"])
    attend(service, pending, question, context, refs, conversational=True)
    assert claim_id in refs
    with service.db.tx() as s:
        row = s.get(Record, claim_id)
        row.status = "revoked"
        row.revision += 1
    # Even a stale turn pointer cannot grant new or in-flight recall.
    aborted = service.finish_turn(pending["id"], text="白鹭", snapshot=refs)
    assert aborted["status"] == "failed" and not aborted["reply"]
    again = say(question, ongoing)
    assert original["text"] not in json.dumps(prompts[-1], ensure_ascii=False)
    assert claim_id not in again["source_ids"] and used["id"] not in again["source_ids"]


def test_legacy_claim_is_fenced_by_evidence_revision_and_known_device_identity(chat):
    from fairy.store import Record

    client, say, topic, prompts = chat
    service = client.app.state.service
    original, _ = make_confirmed_legacy_turn(service, topic(), provider="cloud")
    question = "青石桥观鸟时看到了哪种鸟？"
    assert say(question, topic())["cognition"]["consolidated"]["episode_turn_id"] == original["id"]
    with service.db.tx() as s:
        evidence = s.get(Record, original["evidence_id"])
        evidence.revision += 1
    assert say(question, topic())["cognition"]["consolidated"]["episode_turn_id"] is None
    with service.db.tx() as s:
        r = s.get(Record, original["id"])
        d = json.loads(r.payload)
        claim = s.get(Record, d["history_claim"])
        p = json.loads(claim.payload)
        p["evidence_revision"] = evidence.revision
        claim.payload = json.dumps(p)
        d["owner_chat"] = False
        r.payload = json.dumps(d)
        r.revision += 1
    assert say(question, topic())["cognition"]["consolidated"]["episode_turn_id"] is None


def test_claimed_original_never_enters_outbound_cloud_prompt(chat):
    from tests.test_p1 import enable

    client, _, topic, prompts = chat
    enable(client, cloud_context="approved_memories")
    original, claim_id = make_confirmed_legacy_turn(client.app.state.service, topic())
    question = "青石桥观鸟时我们遇见哪种鸟？"
    result = client.post("/v2/turns", headers={"Idempotency-Key": str(uuid4())},
                         json={"text":question, "session_id":topic(), "routing":"cloud_assist"}).json()
    assert result["status"] == "completed" and result["model_route"]["cloud_used"]
    local_prompt, cloud_prompt = (json.dumps(prompt, ensure_ascii=False) for prompt in prompts)
    assert original["text"] in local_prompt
    assert all(value not in cloud_prompt for value in ("白鹭", claim_id, original["id"], "prior_owner_statement"))


def test_later_rejection_blocks_pending_and_derived_use_of_claim(chat):
    from fairy.turn_cognition import attend

    client, say, topic, _ = chat
    service = client.app.state.service
    original, claim_id = make_confirmed_legacy_turn(service, topic())
    question = "青石桥观鸟时我们遇见哪种鸟？"
    ongoing = topic()
    used = say(question, ongoing)
    pending = service.start_turn(question, "pending-claim", session_id=topic(), owner_chat=True)
    context, refs = service.model_context(question, recalled=[], session_id=pending["session_id"])
    attend(service, pending, question, context, refs, conversational=True)
    assert claim_id in refs
    with service.db.tx() as s:
        service.db.add(s, "owner", "memory_proposal", {"source_ids":[original["evidence_id"]]}, status="rejected")
    assert service.finish_turn(pending["id"], text="白鹭", snapshot=refs)["status"] == "failed"
    _, next_refs = service.model_context("好的", recalled=[], session_id=ongoing)
    assert not {claim_id, used["id"]}.intersection(next_refs)
