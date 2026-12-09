import json

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_assistant_describes_available_actions_without_inference(tmp_path, monkeypatch):
    calls = []
    def provider(request):
        calls.append(str(request.url))
        return httpx.Response(503)
    app = create_app(postgres_url(tmp_path), token="test", transport=httpx.MockTransport(provider))
    monkeypatch.setattr(app.state.voice, "status", lambda: {"local_tts": False})
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "")
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    with TestClient(app, headers={"Authorization": "Bearer test"}) as c:
        sid = c.post("/v2/sessions", json={}).json()["session_id"]
        def ask(question, key):
            response = c.post("/v2/turns/stream", json={"session_id": sid, "text": question},
                              headers={"Idempotency-Key": key})
            turn = json.loads(response.text.splitlines()[-1])["turn"]
            assert turn["status"] == "completed"
            return turn["reply"]
        reply = ask("你能干啥呢", "first")
        assert all(word in reply for word in ("提醒", "表格", "追问"))
        assert "联网查" not in reply and "发语音" not in reply
        monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8099")
        monkeypatch.setattr(app.state.voice, "status", lambda: {"local_tts": True})
        updated = ask("Fairy，你都能帮我做些什么？", "second")
        assert "联网查" in updated and "语音" in updated
        assert ask("你能干啥呢", "first") == reply
        messages = c.get(f"/v2/sessions/{sid}/messages").json()
        assert [m["content"] for m in messages if m["role"] == "assistant"] == [reply, updated]
        document = ask("你能分析 Excel 表格吗？", "document-capability")
        assert "追问" in document and "没有" not in document
        assert not calls
