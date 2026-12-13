"""Owner requests may start with an explicit address. No external model or phone."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from fairy import worker
from fairy.app import create_app
from fairy.chat_reminders import reminder_input, wake_expression
from tests.db import postgres_url


@pytest.fixture
def chat(tmp_path, monkeypatch):
    identity = tmp_path / "identity"
    identity.mkdir()
    (identity / "aliases.json").write_text(json.dumps(["小晴"]))
    (identity / "persona.yaml").write_text("status: confirmed\nidentity:\n  name: 星星\n")
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    calls = []

    def provider(request):
        calls.append(request.method)
        return httpx.Response(503)

    app = create_app(postgres_url(), token="owner", transport=httpx.MockTransport(provider))
    headers = {"Authorization": "Bearer owner", "X-Fairy-Timezone": "Asia/Shanghai"}
    with TestClient(app, headers=headers) as client:
        topic = client.post("/v2/sessions", json={}).raise_for_status().json()["session_id"]

        def send(text, key, stream=True):
            result = client.post(
                "/v2/turns" + ("/stream" if stream else ""),
                json={"text": text, "session_id": topic, "routing": "local_only"},
                headers={"Idempotency-Key": key},
            ).raise_for_status()
            return json.loads(result.text.splitlines()[-1])["turn"] if stream else result.json()

        yield send, client, topic, calls


def test_addressed_wake_stream_replay_history_and_dispatch(chat, monkeypatch):
    send, client, topic, calls = chat
    words = "小晴，明天7点喊我起床"
    turn = send(words, "wake")
    assert turn.get("reminder", {}).get("state") == "created"
    assert not calls and turn["reminder"]["wake_up"]
    assert send(words, "wake", stream=False)["id"] == turn["id"]
    card, = client.get("/v2/cards").json()
    assert card["wake_up"] and card["id"] == turn["reminder"]["card_id"]
    created = datetime.fromisoformat(turn["created_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
    due = (created + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
    assert datetime.fromisoformat(card["remind_at"]) == due
    assert "07:00" in turn["reply"] and "Asia/" not in turn["reply"]
    assert "系统闹钟已设置" not in turn["reply"]
    history = client.get(f"/v2/sessions/{topic}/messages").json()
    assert history[-2]["content"] == words
    assert history[-1]["wake_reminder"]["card_id"] == card["id"]
    receipt = client.get(f"/v2/turns/{turn['id']}/receipt").json()
    assert receipt["execution"]["status"] == "reminder_created"

    class Deadline(datetime):
        @classmethod
        def now(cls, tz=None):
            return due.astimezone(tz)

    monkeypatch.setattr(worker, "datetime", Deadline)
    assert worker.dispatch_due_reminders(client.app.state.db) == [card["id"]]
    assert worker.dispatch_due_reminders(client.app.state.db) == []


def test_wake_clarification_edit_cancel_and_ordinary_time_ambiguity(chat):
    send, client, _, calls = chat
    draft = send("星星，明天叫我起床", "missing")
    assert draft.get("reminder", {}).get("state") == "pending"
    assert not client.get("/v2/cards").json()
    wake = send("七点半", "time")["reminder"]
    assert wake["wake_up"] and "07:30" in wake["remind_at"]
    moved = send("改到八点", "edit")["reminder"]
    assert moved["card_id"] == wake["card_id"] and "08:00" in moved["remind_at"]
    assert send("小晴，取消提醒", "cancel")["reminder"]["state"] == "cancelled"
    normal = send("Fairy, 明天七点提醒我喝水", "normal")["reminder"]
    assert normal["state"] == "pending" and not normal.get("wake_up")
    assert not calls


def test_questions_are_not_instructions_and_timed_questions_still_schedule(chat):
    send, client, _, calls = chat
    for i, question in enumerate(("小晴，你能叫我起床吗？", "你有定时提醒的功能吗", "你不会定时提醒我吗？")):
        turn = send(question, f"question-{i}")
        assert turn.get("model_route", {}).get("provider") == "capabilities"
        assert "提醒" in turn["reply"] and "闹钟" in turn["reply"]
    assert not client.get("/v2/cards").json()
    for i, request in enumerate(("小晴，你能明早七点钟喊我起床吗？", "明天7点提醒我起床",
                                 "Fairy，明天 7 点记得把我叫醒", "星星，叫醒我，明天7时",
                                 "小晴明天7时叫我起床", "Fairy 明天07:00叫醒我")):
        wake = send(request, f"wake-{i}").get("reminder", {})
        assert wake.get("wake_up") and "07:00" in wake["remind_at"], request
    assert not calls


def test_no_alarms_from_unknown_addresses_negation_or_quotes(chat):
    send, client, _, _ = chat
    for i, words in enumerate(("她说，明天7点喊我起床", "别人，明天7点叫醒我", "不要，明早7点喊我起床",
                               "小晴，别在明天7点喊我起床", "小晴，‘明天7点喊我起床’怎么说？",
                               "翻译：明天7点喊我起床", "小晴，明天7点喊我起床是什么意思")):
        assert not send(words, f"no-{i}").get("reminder"), words
    assert not client.get("/v2/cards").json()


def test_aliases_are_optional_bounded_and_never_follow_links(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    identity = tmp_path / "identity"
    identity.mkdir()
    path = identity / "aliases.json"
    words = "小晴，明天7点喊我起床"
    assert reminder_input(words) == words
    for content in ("{", '{"name":"小晴"}', '["小晴",null]', '["小晴"]' + " " * 4096):
        path.write_text(content)
        assert reminder_input(words) == words
    other = tmp_path / "other.json"
    path.rename(other)
    other.write_text('["小晴"]')
    path.symlink_to(other)
    assert reminder_input(words) == words


def test_wake_spacing_preserves_a_date_and_does_not_merge_numbers():
    assert wake_expression("2026-12-14 07:00 叫醒我") == "2026-12-14 07:00"
    assert wake_expression("明天 1 2 点叫醒我") is None
