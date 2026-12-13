"""Learning material changes must be observed by search, review and assessment."""
import base64

import pytest

from fairy.knowledge import KnowledgeService
from fairy.learning import CHUNK_SIZE
from fairy.worker import tick


def search(client):
    return client.get("/v2/learning/search", params={"q": "星河标记"}).raise_for_status().json()["results"]


def test_exact_hit_after_first_200_chunks_survives_semantic_search(owner_app, monkeypatch):
    app, client = owner_app
    text = "z" * (200 * CHUNK_SIZE) + "星河标记"
    response = client.post("/v2/learning/files", headers={"Idempotency-Key": "upload"},
                           json={"filename": "record.txt", "content_base64": base64.b64encode(text.encode()).decode()})
    assert response.raise_for_status().json()["chunk_count"] == 201
    for _ in range(201):
        assert tick(app.state.db)
    assert search(client)[0]["index"] == 200

    async def rank(query, docs):
        assert len(docs) <= 200
        return [dict(doc, semantic_relevance=float(query in doc["text"])) for doc in docs]

    monkeypatch.setattr(app.state.semantic, "rerank", rank)
    hits = search(client)
    assert hits and hits[0]["index"] == 200
    assert hits[0]["semantic_relevance"] == 1


@pytest.mark.parametrize("withdraw", ["delete", "reject"])
@pytest.mark.parametrize("model_available", [False, True])
def test_recheck_results_after_awaiting_model(owner_app, monkeypatch, withdraw, model_available):
    app, client = owner_app
    svc = KnowledgeService(app.state.db)
    old, kept = [svc.material(name, "星河标记" + name, name)["material"] for name in ("旧", "新")]
    assert tick(app.state.db) and tick(app.state.db)

    async def rank(query, docs):
        assert len(docs) == 2
        if withdraw == "delete":
            app.state.service.invalidate(old["id"], old["revision"])
        else:
            svc.source_review(old["id"], old["revision"], "rejected", "资料有误", None)
        return [dict(doc, semantic_relevance=1) for doc in docs] if model_available else None

    monkeypatch.setattr(app.state.semantic, "rerank", rank)
    assert [hit["source_ids"][0] for hit in search(client)] == [kept["id"]]


@pytest.mark.parametrize("started", [False, True])
def test_source_review_cannot_skip_unfinished_reading(owner_app, started):
    app, client = owner_app
    svc = KnowledgeService(app.state.db)
    source = svc.material("长文", "字" * (CHUNK_SIZE + 1), "material")["material"]
    if started:
        assert tick(app.state.db)
    paused = svc.source_review(source["id"], source["revision"], "disputed", "核对中", None)
    assert not tick(app.state.db)
    svc.source_review(paused["id"], paused["revision"], "primary", "核对通过", None)
    course, = client.get("/v2/learning/courses").json()
    path = "/v2/learning/courses/" + course["id"]
    assert client.post(path + "/assess", json={"revision": course["revision"], "passed": True,
                                              "evidence": "未读完"}).status_code == 409
    assert course["stage"] == ("reading" if started else "queued")
    while tick(app.state.db):
        pass
    assert [part["index"] for part in client.get(path + "/chunks").json()] == [0, 1]
    assert svc.list("course")[0]["stage"] == "awaiting_assessment"


def test_disputed_claim_no_longer_counts_as_an_active_conflict(owner_app):
    app, client = owner_app
    svc = KnowledgeService(app.state.db)
    for value in ("红色", "蓝色"):
        source = svc.material(value, value, value)["material"]
        svc.claim("天空", "颜色", value, source["id"], value, "claim-" + value)
    assert all(row["conflicts_with"] for row in svc.world())
    disputed = svc.source_review(source["id"], source["revision"], "disputed", "有疑问", None)
    claims = client.get("/v2/world/claims").json()
    assert len(claims) == 2 and not any(row["conflicts_with"] for row in claims)
    svc.source_review(source["id"], disputed["revision"], "primary", "已核实", None)
    assert all(row["conflicts_with"] for row in svc.world())


def test_replaced_web_source_waits_for_review_before_use(owner_app):
    app, client = owner_app
    svc = KnowledgeService(app.state.db)
    imported = svc.link("https://example.com", "网页", "link", lambda url: "星河标记")
    source = svc.source_review(imported["material_id"], 1, "rejected", "内容过时", None)
    refreshed = svc.refresh_source(source["id"], source["revision"], "refresh", lambda url: "星河标记！")
    assert refreshed["changed"]
    current, = client.get("/v2/learning/sources").json()
    assert current["quality"]["rating"] == "unreviewed" and not current["source_eligible"]
    assert not tick(app.state.db) and not search(client)
    claim = {"subject": "星河", "predicate": "归类", "value": "标记",
             "source_id": current["id"], "quote": "星河标记"}
    assert client.post("/v2/world/claims", json=claim, headers={"Idempotency-Key": "claim"}).status_code == 409
    svc.source_review(current["id"], current["revision"], "corroborated", "已核对新原文", None)
    assert tick(app.state.db) and search(client)[0]["text"] == "星河标记！"
