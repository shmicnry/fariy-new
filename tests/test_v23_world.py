"""Counterexamples from the V23 design review, using only disposable material."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from fairy.identity import infer_subject
from fairy.knowledge import KnowledgeService
from tests.test_p1 import factory, local
from tests.test_v18_cognition import send


@pytest.fixture
def scene(owner_app):
    app, client = owner_app
    knowledge = KnowledgeService(app.state.db)

    def claim(value, *, subject="校准量筒", predicate="容量", note="", **kwargs):
        key = uuid4().hex
        quote = f"{subject}的{predicate}为{value}"
        material = knowledge.material(subject, note + quote, key)["material"]
        result = client.post("/v2/world/claims", json=dict(
            subject=subject, predicate=predicate, value=value, source_id=material["id"], quote=quote, **kwargs
        ), headers={"Idempotency-Key": key + "-claim"})
        result.raise_for_status()
        return result.json()

    return app.state.service, client, knowledge, claim


def test_speaker_and_referent_are_distinct_even_when_quoted(scene):
    service, _, _, _ = scene
    for text in ("我父亲喜欢喝牛奶", "我的同事喜欢喝牛奶", "我爸说「我喜欢喝牛奶」", "我们喜欢喝牛奶"):
        assert infer_subject(text) != "owner"
    assert infer_subject("请记住，我最近喜欢喝白茶") == "owner"
    text = "我爸说「我喜欢喝牛奶」"
    turn = service.start_turn(text, "speaker")
    proposal = service.propose("我喜欢喝牛奶", turn["evidence_id"], "proposal")
    assert proposal["subject"] == "unspecified"
    service.review(proposal["id"], 1, "approve", "confirm")
    context, _ = service.model_context("我喜欢喝什么？")
    assert not context["entries"]


def test_equivalent_values_are_not_disputes_and_copies_add_no_support(scene):
    service, client, knowledge, claim = scene
    first = claim("1.5L", instance="甲")
    for _ in range(3):
        claim("1.5L", instance="甲")
    assert all(c["independent_sources"] == 1 for c in knowledge.world())
    other = claim("550mL", instance="乙")
    independent = claim("1500 毫升", instance="甲")
    claims = knowledge.world()
    assert not any(c["conflicts_with"] for c in claims)
    assert claims[0]["assessment"] == "corroborated" and claims[0]["independent_sources"] == 2
    assert not [r for r in client.post("/v2/autonomy/refresh").json() if r["type"] == "world_conflict"]
    context, refs = service.model_context("校准量筒甲的容量")
    assert {r["instance"] for r in context["entries"]} == {"甲"}
    assert first["id"] in refs and independent["id"] in refs and other["id"] not in refs
    knowledge.source_review(independent["source_ids"][0], 1, "rejected", "标注对象有误", None)
    assert knowledge.world()[0]["assessment"] == "reported"


def test_valid_period_is_distinct_from_source_freshness(scene, monkeypatch):
    service, _, knowledge, claim = scene
    now = datetime.now(timezone.utc)
    then, later = (now - timedelta(days=1)).isoformat(), (now + timedelta(days=1)).isoformat()
    old = claim("1L", valid_to=then)
    active = claim("2000 mL", valid_from=then, valid_to=later)
    future = claim("3L", valid_from=later)
    assert [c["assessment"] for c in knowledge.world()] == ["past", "reported", "future"]
    ctx, snap = service.model_context("校准量筒的容量是多少")
    assert [e["value"] for e in ctx["entries"]] == ["2000 mL"]
    assert active["id"] in snap and not {old["id"], future["id"]}.intersection(snap)
    turn = service.start_turn("校准量筒的容量是多少", "pending")
    monkeypatch.setattr("fairy.world.clock", lambda: datetime.fromisoformat(later))
    settled = service.finish_turn(turn["id"], text="2000 mL", snapshot=snap)
    assert settled["model_route"]["world_review"] == "expired"
    assert "2000" not in (settled["reply"] or "")
    assert [c["assessment"] for c in knowledge.world()] == ["past", "past", "reported"]


def test_prediction_needs_new_independent_observation_not_repetition(scene):
    _, _, knowledge, claim = scene
    claim("550mL", basis="observation")
    prediction = claim("1.5 L", basis="prediction")
    claim("1.5 L", basis="observation")  # Duplicate material cannot verify itself.
    claim("1500毫升", basis="inference")
    assert knowledge.world()[1]["prediction_result"] == "pending"
    witness = claim("1500毫升", basis="observation", note="新测量。")
    assert knowledge.world()[1]["prediction_result"] == "supported"
    counter = claim("3.0 L", basis="observation", note="另一次测量。")
    assert knowledge.world()[1]["prediction_result"] == "contested"
    knowledge.source_review(witness["source_ids"][0], 1, "rejected", "旧数据", None)
    assert knowledge.world()[1]["prediction_result"] == "refuted"
    knowledge.source_review(counter["source_ids"][0], 1, "rejected", "无法复核", None)
    assert knowledge.world()[1]["prediction_result"] == "pending"
    assert not next(c for c in knowledge.world() if c["id"] == prediction["id"])["conflicts_with"]


def test_new_counterevidence_rechecked_inside_finish_turn_only_for_affected_subject(scene):
    service, client, _, claim = scene
    first = claim("1.5L")
    question = "校准量筒的容量"
    turn = service.start_turn(question, "ask1")
    _, snap = service.model_context(question)
    claim("3.0L", subject="量杯")
    settled = service.finish_turn(turn["id"], text="1.5L", snapshot=snap)
    assert settled["reply"] == "1.5L"
    turn = service.start_turn(question, "ask2")
    _, snap = service.model_context(question)
    second = claim("550毫升")
    settled = service.finish_turn(turn["id"], text="确定是1.5L", snapshot=snap)
    assert settled["model_route"]["world_review"] == "disputed"
    assert "确定是" not in settled["reply"]
    assert {first["id"], second["id"]} <= set(settled["source_ids"])
    ctx, _ = service.model_context(question)
    assert all(e["assessment"] == "disputed" for e in ctx["entries"] if e["kind"] == "world_claim")
    assert not any(e["kind"] == "recent_dialogue" and e["assistant"] == "1.5L" for e in ctx["entries"])
    candidates = client.post("/v2/autonomy/refresh").json()
    assert len([item for item in candidates if item["type"] == "world_conflict"]) == 1


def test_invalid_windows_and_unsupported_observations_are_rejected(scene):
    _, client, _, claim = scene
    original = claim("21L")
    args = {k: original[k] for k in ("subject", "predicate", "value", "quote")}
    args["source_id"] = original["source_ids"][0]
    for patch in ({"instance": " "}, {"valid_from": "2025-06-01"}, {"subject": " "},
                  {"valid_to": "2026-01-01T08:00:00+08:00", "valid_from": "2026-01-01T00:00:00Z"},
                  {"basis": "observation", "value": "凭空捏造"},
                  {"basis": "observation", "value": "1L"},
                  {"basis": "observation", "valid_from": "2099-01-01T00:00:00Z"}):
        resp = client.post("/v2/world/claims", json={**args, **patch}, headers={"Idempotency-Key": uuid4().hex})
        assert resp.status_code == 422


def test_existing_conflict_only_affects_the_matching_object(scene):
    service, _, _, claim = scene
    claim("1.5L", instance="甲")
    claim("550毫升", instance="甲")
    assert not service.model_context("量杯的容量")[0]["entries"]
    turn = service.start_turn("校准量筒乙的容量", "other")
    _, snap = service.model_context(turn["text"])
    result = service.finish_turn(turn["id"], text="确定是1.5L", snapshot=snap)
    assert "确定是" not in result["reply"]
    assert result["model_route"]["world_review"] == "ambiguous"


def test_new_contradiction_during_model_answer_never_reaches_owner(factory):
    def answer(req):
        assert "1.5L" in req.content.decode()
        knowledge.claim("校准量筒", "容量", "550毫升", b["id"], "550毫升", "b-claim")
        return local("确定是1.5L")

    app, client = factory(answer)
    knowledge = KnowledgeService(app.state.db)
    a = knowledge.material("原记录", "1.5L", "a")["material"]
    b = knowledge.material("新记录", "550毫升", "b")["material"]
    knowledge.claim("校准量筒", "容量", "1.5L", a["id"], "1.5L", "a-claim")
    reply = send(client, "校准量筒的容量是多少")
    assert reply["model_route"]["world_review"] == "disputed"
    assert "确定是" not in reply["reply"]
    assert not reply.get("reminder") and not reply.get("memory_proposal_ids")
    assert not reply["model_route"].get("cloud_used")


def test_study_rechecks_sources_during_approval_and_after_review(scene):
    _, client, knowledge, claim = scene
    claim("1.5L")
    claim("1500mL")
    other = claim("550mL")
    candidate, = client.post("/v2/autonomy/refresh").json()
    assert candidate["type"] == "world_conflict"
    assert client.post("/v2/autonomy/refresh").json() == []
    client.put("/v2/config", json=dict(revision=0, autonomy_enabled=True,
                                      autonomy_daily_minutes=25, autonomy_daily_items=1)).raise_for_status()
    source = knowledge.source_review(other["source_ids"][0], 1, "rejected", "复核", None)
    action = "/v2/autonomy/candidates/" + candidate["id"] + "/accept"
    assert client.post(action, json={"revision": 1}).json()["detail"] == "world_conflict_stale"
    assert client.post("/v2/autonomy/refresh").json() == []
    knowledge.source_review(source["id"], source["revision"], "primary", "重新核准", None)
    restored, = client.post("/v2/autonomy/refresh").json()
    assert restored["id"] != candidate["id"]
    accepted = client.post("/v2/autonomy/candidates/" + restored["id"] + "/accept",
                           json={"revision": restored["revision"]}).raise_for_status().json()["goal"]
    knowledge.source_review(source["id"], source["revision"] + 1, "disputed", "证据失效", None)
    again = client.post("/v2/autonomy/goals/" + accepted["id"] + "/start", json={"revision": accepted["revision"]})
    assert again.status_code == 409 and again.json()["detail"] == "world_conflict_stale"
