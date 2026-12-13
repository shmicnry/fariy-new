import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from fairy import chat_capabilities, initiative, worker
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


def test_initiative_questions_are_distinct_from_commands_and_quotes():
    for text in ("你不会自己来找我吗", "Fairy，你会不会主动找我聊天？", "你怎么不主动联系我呀",
                 "你能主动给我发消息吗？", "你可以主动发起对话吗", "你为什么不来找我",
                 "你是不是只能等我来找你？", "你没有主动发起对话的能力吗", "主动联系开了吗？",
                 "你会主动和我聊天吗", "你能主动给我发一条消息吗", "妳不會自己來找我嗎",
                 "你不主动来找我吗", "你怎么从来都不来找我呢", "你能不能主动一点来找我聊聊天？",
                 "你就不会自己来找我吗。", "你能主动发起聊天吗", "你会主动找我聊两句吗"):
        assert chat_capabilities.feature_inquiry(text) == "initiative", text
    for text in ("别主动找我", "今天先别主动联系我", "允许你主动找我", "明天提醒我主动联系他",
                 "他问你会主动联系我吗", "翻译：你不会自己来找我吗", "帮我找我的书",
                 "你能用微信主动找我吗", "你会主动给我打电话吗", "你怎么不主动找我妈？",
                 "不可以主动联系我！", "你不能主动找我！", "不主动找我吧", "你不要来找我"):
        assert chat_capabilities.feature_inquiry(text) is None, text
    for text in ("他来找我了", "你让他来找我吧", "别主动联系我", "今天先别主动找我", "谁会来找我"):
        assert not chat_capabilities.mentions_contact(text), text


def test_initiative_stream_uses_live_settings_without_inference_or_sending(owner_app, monkeypatch):
    app, client = owner_app
    instant = datetime(2026, 12, 13, 4, tzinfo=UTC)
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or instant)
    worker.write_status(app.state.worker_state_dir, {"pid": os.getpid(), "status": "running",
                        "heartbeat_at": datetime.now(UTC).isoformat()})
    db = app.state.db
    def ask(words="你不会自己来找我吗"):
        before = initiative.preferences(db)
        response = client.post("/v2/turns/stream", json={"text": words}, headers={"Idempotency-Key": str(uuid4())})
        turn = json.loads(response.raise_for_status().text.splitlines()[-1])["turn"]
        assert turn["status"] == "completed" and turn["model_route"]["provider"] == "capabilities"
        assert initiative.preferences(db) == before
        return turn["reply"]

    assert "已关闭" in ask()
    initiative.set_preferences(db, enabled=True, daily_limit=2, weekly_limit=5)
    reply = ask()
    assert all(s in reply for s in ("主动", "聊天", "跟进", "每天最多 2", "每周最多 5", "锁屏"))
    assert "已开启" in ask("你能做什么？")
    assert "已开启" in ask("主动联系关了吗？")
    initiative.set_preferences(db, reflection_enabled=False, quiet_start="11:00", quiet_end="14:00")
    quiet = ask("为什么你不主动找我？")
    assert "安静时段" in quiet and "14:00" in quiet and "跟进" not in quiet
    initiative.snooze_today(db, now=instant)
    assert "暂停" in ask()
    initiative.set_preferences(db, snoozed_until=None, quiet_end="11:00", daily_limit=0)
    assert "上限" in ask()
    initiative.set_preferences(db, daily_limit=1)
    with db.tx() as s:
        attempt = db.add(s, "owner", "initiative_attempt", {"key": "fixture"})
        attempt.created_at = (instant - timedelta(hours=1)).isoformat()
    limited = ask()
    assert "今天" in limited and "上限" in limited
    initiative.set_preferences(db, daily_limit=3, weekly_limit=1)
    assert "本周" in ask()
    initiative.set_preferences(db, weekly_limit=5)
    worker.write_status(app.state.worker_state_dir, {"pid": os.getpid(), "status": "running",
                        "heartbeat_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat()})
    assert "后台" in ask()
    assert not app.state.service.list("model_invocation")
    assert not app.state.service.list("initiative_delivery")
    assert len(app.state.service.list("initiative_attempt")) == 1


def test_contact_context_is_current_for_mixed_questions_and_private(monkeypatch):
    from tests.test_p1 import local
    prompts = []
    def answer(request):
        prompts.append(json.dumps(json.loads(request.content)["messages"], ensure_ascii=False))
        return local("安静时段是 21:13。" if len(prompts) == 1 else "好的")
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or datetime(2026, 12, 13, 4, tzinfo=UTC))
    app = create_app(postgres_url(), token="owner", transport=httpx.MockTransport(answer))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    initiative.set_preferences(app.state.db, enabled=True, quiet_start="21:13")
    def ask(words):
        return client.post("/v2/turns", json={"text": words, "routing": "local_only"},
                           headers={"Idempotency-Key": str(uuid4())}).raise_for_status().json()
    ask("你会主动找我吗，还是每次都要我先开口？")
    assert "21:13" in prompts[-1] and "主动联系" in prompts[-1]
    assert "21:13" in ask("你不会自己来找我吗")["reply"]
    assert "21:13" in ask("你能做什么？")["reply"]
    paired = client.post("/v2/devices", json={"name": "test"}, headers={"Idempotency-Key": "pair"}).json()
    client.headers["Authorization"] = "Bearer " + paired["token"]
    assert "21:13" not in ask("你能做什么？")["reply"]
    assert ask("你不会自己来找我吗")["status"] == "completed"
    assert len(prompts) == 2
    assert "21:13" not in prompts[-1]
