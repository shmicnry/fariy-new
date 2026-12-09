import json

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_explicit_web_chat_is_query_only_and_replayable(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    sent = []

    def upstream(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": json.dumps(
                {"keywords": ["SwiftUI", "文档"], "public": True}
            )}})
        assert request.url.host == "127.0.0.1" and request.url.path == "/search"
        sent.append(request.url.params["q"])
        return httpx.Response(200, json={"results": [{"title": "公开来源", "content": "公开摘要",
                                                       "url": "https://example.org/result"}]})

    with TestClient(create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))) as c:
        c.headers["Authorization"] = "Bearer t"
        sid = c.post("/v2/sessions", json={"title": "私人项目编号 Secret123"}).json()["session_id"]

        def send(text, key, stream=False):
            response = c.post("/v2/turns" + ("/stream" if stream else ""), json={
                "text": text, "session_id": sid, "routing": "local_only"
            }, headers={"Idempotency-Key": key})
            assert response.status_code == 200
            return json.loads(response.text.splitlines()[-1])["turn"] if stream else response.json()

        missing_city = send("帮我查询今天天气", "a")
        assert "城市" in (missing_city["reply"] or "") and not sent
        first = send("上海", "b", stream=True)
        assert first["status"] == "completed" and "https://example.org/result" in first["reply"]
        assert send("上海", "b")["id"] == first["id"]
        send("帮我查上海今天天气", "c")
        send("请联网查一下 SwiftUI 文档", "d")
        assert sent == ["上海 今天 天气", "上海 今天 天气", "SwiftUI 文档"]
        private = send("帮我上网搜索我的账号 alice@example.com", "e")
        assert private["status"] == "completed" and len(sent) == 3


def test_unsafe_terms_and_lookup_failures_do_not_escape_as_model_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    sent = []

    def upstream(req):
        if req.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": json.dumps(
                {"public": True, "keywords": ["不在提问中的关键词"]}
            )}})
        sent.append(req.url.params["q"])
        return httpx.Response(503)

    with TestClient(create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))) as c:
        c.headers["Authorization"] = "Bearer t"
        for n, text in enumerate(["帮我上网搜公开资料但不要联网", "请联网搜索某个研究主题",
                                  "联网查询联系电话13800000000", "帮我查上海今天天气"]):
            turn = c.post("/v2/turns", json={"text": text}, headers={"Idempotency-Key": str(n)}).json()
            assert turn["status"] == "completed" and turn["reply"]
        assert "暂时不可用" in turn["reply"]
        assert sent == ["上海 今天 天气"]
