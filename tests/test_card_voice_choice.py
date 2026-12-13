"""Regression for voice-note addresses, local response modality and task lookups."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url
from tests.test_chat_voice import wav


def send(client, words, *, audio=False, key=None):
    message = {"text": words, "routing": "local_only"}
    if audio:
        message.update(media_type="audio", asr_text=words, media_ref="voice-example.m4a")
    return client.post("/v2/turns", json=message, headers={"Idempotency-Key": key or str(uuid4())}).raise_for_status().json()


def test_voice_only_address_wakes_once_without_tts_or_history_rewrite(tmp_path, monkeypatch):
    (tmp_path / "identity").mkdir()
    (tmp_path / "identity/voice-aliases.json").write_text('["小青"]')
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    app = create_app(postgres_url(), token="t")
    calls = []
    monkeypatch.setattr(app.state.voice, "speak", lambda text: calls.append(text) or wav())
    with TestClient(app, headers={"Authorization": "Bearer t"}) as client:
        words = "小青明天七点喊我起床"
        first = send(client, words, audio=True, key="repeat")
        assert first.get("reminder", {}).get("wake_up") and "07:00" in first["reply"]
        assert send(client, words, audio=True, key="repeat")["id"] == first["id"]
        history = client.get("/v2/sessions/legacy/messages").json()
        assert history[0]["asr_text"] == words and history[-1]["type"] == "text" and not calls
        assert not send(client, words).get("reminder")
        assert not send(client, "小青不要明天七点叫我起床", audio=True).get("reminder")
        assert len(client.get("/v2/cards").json()) == 1


def test_no_unverified_denials_or_fake_receipts(owner_app):
    app, client = owner_app
    for words in ("你不是有定时提醒功能吗", "你怎么又没有定时提醒功能了", "你可以创建待办吗",
                  "待办事项怎么用", "你不会定时喊我起床吗", "你能设置闹钟吗",
                  "你是不是没有定时提醒功能？", "你怎么又说没有定时提醒功能了",
                  "你能不能设置一个定时提醒？", "你不是说没有定时提醒功能吗？"):
        turn = send(client, words)
        assert turn.get("model_route", {}).get("provider") == "capabilities", words
        assert "提醒" in turn["reply"] and "待办" in turn["reply"]
    unknown = send(client, "小鹿明天七点喊我起床", audio=True)
    assert "没" in unknown["reply"] and "明天" in unknown["reply"] and "功能" not in unknown["reply"]
    assert not client.get("/v2/cards").json() and not app.state.service.list("model_invocation")


def test_colloquial_wake_phrases_stay_local_but_quotes_and_negatives_do_not_execute(owner_app):
    app, client = owner_app
    examples = ("明天7点喊我起床好吗？", "明天七点喊我起床啊", "明天早上七点叫我起来",
                "明天七点能不能叫我起床？", "明天七点叫我起床，谢谢。", "提醒我明天七点起床好吗？")
    for words in examples:
        turn = send(client, words, audio=True)
        assert turn.get("reminder", {}).get("wake_up") and "07:00" in turn["reply"], words
    for words in ("小鹿明天7点喊我起床好吗？", "小鹿明天七点能不能叫我起来？"):
        missed = send(client, words, audio=True)
        assert "还没建卡" in missed["reply"] and not missed.get("reminder")
    assert not app.state.service.list("model_invocation")
    for words in ("明天七点别叫我起来", "他说明天七点喊我起床好吗？", "翻译：明天7点喊我起床好吗？"):
        assert not send(client, words, audio=True).get("reminder"), words
    assert len(client.get("/v2/cards").json()) == len(examples)


def test_todo_declining_an_alert_keeps_only_the_task(owner_app):
    _, client = owner_app
    for words in ("记个待办，明天上午七点交材料，不要提醒我", "记个待办，明早七点寄件不用提醒我",
                  "记个待办，别提醒我，明天七点买菜"):
        todo = send(client, words)["reminder"]
        assert todo["state"] == "created" and todo["subtype"] == "todo" and not todo["remind_at"]
        assert "提醒我" not in todo["title"]
    missing = send(client, "记个待办，明天上午七点，不要提醒我")["reminder"]
    assert missing["state"] == "pending" and missing["awaiting_title"]
    assert all(not card["remind_at"] for card in client.get("/v2/cards").json())


def test_voice_capability_does_not_promise_mirroring_the_input():
    from fairy.chat_capabilities import available_actions

    actions = available_actions(owner=True, voice=True, search=False, reviewed_memory=False)
    assert "给我发条语音" in actions["voice"] and "文字" in actions["voice"]
    assert "我会用语音回你" not in actions["voice"]


def test_response_modality_is_chosen_for_content_not_input_format(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    choice = "text"
    reply = "我在，慢慢说。"
    calls = []
    def model(request):
        data = json.loads(request.content)
        assert "reply_mode" in data["format"]["properties"]
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "outcome": "answered", "escalation_reason": "none", "reply": reply, "reply_mode": choice,
        })}})

    app = create_app(postgres_url(), token="t", transport=httpx.MockTransport(model))
    monkeypatch.setattr(app.state.voice, "speak", lambda text: calls.append(text) or wav())
    monkeypatch.setattr(app.state.voice, "status", lambda: {"local_tts": True})
    with TestClient(app, headers={"Authorization": "Bearer t"}) as client:
        a = send(client, "今天过得有点累", audio=True)
        assert a["reply"] == reply and not calls
        choice = "voice"
        b = send(client, "今天想听你安慰安慰我", key="once")
        assert b["model_route"]["reply_voice_seconds"] == 1
        assert send(client, "今天想听你安慰安慰我", key="once")["id"] == b["id"]
        assert calls == [reply]
        assert client.get("/v2/sessions/legacy/messages").json()[-1]["voice_seconds"] == 1
        for words in ("别发语音，文字回复就行", "请文字回复", "文字就好", "我不想听语音",
                      "直接回复文字", "只回文本别说话", "这次我想看文字", "别读出来"):
            send(client, words, audio=True)
            assert calls == [reply], words
        reply = "这个地址是 https://example.org/abc"
        send(client, "这个网址是什么", audio=True)
        assert len(calls) == 1


def test_open_todos_include_unscheduled_but_upcoming_reminders_do_not(owner_app):
    _, client = owner_app
    for title, delay in (("倒垃圾", None), ("浇花", 2)):
        due = (datetime.now(timezone.utc) + timedelta(hours=delay)).isoformat() if delay else None
        client.post("/v2/cards", json={"subtype": "todo", "title": title, "text": title, "remind_at": due},
                    headers={"Idempotency-Key": str(uuid4())}).raise_for_status()
    words = send(client, "我还有哪些待办？")["reply"]
    assert "倒垃圾" in words and "浇花" in words and "未定" in words
    upcoming = send(client, "我接下来有哪些提醒？")["reply"]
    assert "倒垃圾" not in upcoming and "浇花" in upcoming
