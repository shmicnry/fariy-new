"""Owner-only article imports, opt-in local reranking and cross-request withdrawal."""

import json

import httpx
from fairy.store import Record
from sqlalchemy import select

from tests.test_home import setup


def test_article_uses_approved_https_and_remains_inert(owner_app, monkeypatch):
    app, client = owner_app
    setup(client)
    client.put(
        "/v2/config", json={"revision": 0, "source_allowed_hosts": ["example.com"]}
    ).raise_for_status()

    def put(url):
        return client.post("/v2/home/knowledge/link", json={"title": "实验网页", "url": url})

    calls = []

    def fetch(url):
        calls.append(url)
        return "在家玩一局游戏。百合的花期在夏天。"

    monkeypatch.setattr("fairy.link_fetch.fetch_text", fetch)
    assert put("http://example.com").status_code == 422
    assert put("https://bad.invalid/test").status_code == 403
    assert put("https://example.com/?token=private").status_code == 422
    assert not calls
    first = put("https://example.com/article").raise_for_status().json()
    assert first["version"] == 1
    assert not client.get("/v2/home/status").json()["recent"]
    result = client.get("/v2/home/knowledge/" + first["id"]).json()
    assert result["url"] == "https://example.com/article"
    assert "百合" in result["text"]
    assert put("https://example.com/article").json()["id"] == first["id"]
    assert client.get("/v2/learning/courses").json() == []

    def stop(url):
        app.state.home.stop()
        return "不应写入本次更新"

    monkeypatch.setattr("fairy.link_fetch.fetch_text", stop)
    assert put("https://example.com/article").status_code == 409


def test_home_semantic_preview_revalidates_without_cache(owner_app, monkeypatch):
    app, client = owner_app
    setup(client)
    monkeypatch.setenv("FAIRY_EMBEDDING_MODEL", "test-model")
    ids = []
    for title, text in [("第一版", "百合喜欢充足阳光"), ("第二版", "百合喜欢通风")]:
        ids.append(client.post("/v2/home/knowledge", json={"title": title, "text": text}).json()["id"])
    hits = []

    def embed(request):
        assert request.url.path == "/api/embed" and request.url.host == "127.0.0.1"
        hits.append(1)
        values = json.loads(request.content)["input"]
        return httpx.Response(
            200, json={"embeddings": [[0.0, 1.0] if "阳光" in word else [1.0, 0.0] for word in values]}
        )

    app.state.semantic.transport = httpx.MockTransport(embed)

    def search():
        return client.post("/v2/home/search", json={"query": "百合"}).raise_for_status().json()

    result = search()
    assert hits and result["mode"] == "local_rerank" and result["results"][0]["id"] == ids[1]
    with app.state.db.sessions() as s:
        assert s.scalar(select(Record).where(Record.kind == "embedding_cache")) is None

    def withdraw(request):
        from fairy.home_library import revoke

        with app.state.db.tx() as session:
            revoke(session, session.get(Record, ids[1]))
        return embed(request)

    app.state.semantic.transport = httpx.MockTransport(withdraw)
    assert [row["id"] for row in search()["results"]] == ids[:1]
    app.state.semantic.transport = httpx.MockTransport(lambda request: httpx.Response(503))
    assert search()["mode"] == "lexical"
