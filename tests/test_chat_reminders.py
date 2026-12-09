import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_chat_reminder_clarifies_then_creates_once_in_the_same_topic(tmp_path, monkeypatch):
    app = create_app(postgres_url(tmp_path), token="owner")
    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer owner", "X-Fairy-Timezone": "Asia/Tokyo"})
        topic = client.post("/v2/sessions", json={"title": "饮水"}).json()["session_id"]

        def send(message, key, streaming=False):
            response = client.post("/v2/turns" + ("/stream" if streaming else ""),
                                   json={"text": message, "session_id": topic, "routing": "local_only"},
                                   headers={"Idempotency-Key": key})
            assert response.status_code == 200
            return json.loads(response.text.splitlines()[-1])["turn"] if streaming else response.json()

        first = send("3点的时候提醒我喝水", "remind")
        assert "下午" in (first["reply"] or "") and first["status"] == "completed", first
        assert len(first["reminder"]["options"]) == 2
        history = client.get(f"/v2/sessions/{topic}/messages").json()
        assert history[-1]["reminder_options"] == first["reminder"]["options"]
        assert client.get("/v2/cards").json() == []
        reply = send("明天下午", "confirm", streaming=True)
        assert reply["status"] == "completed" and "已创建" in reply["reply"], reply
        assert "15:00" in reply["reply"] and "Asia/Tokyo" in reply["reply"]
        assert send("明天下午", "confirm")["id"] == reply["id"]
        cards = client.get("/v2/cards").json()
        assert len(cards) == 1 and cards[0]["subtype"] == "reminder" and cards[0]["title"] == "喝水"
        tokyo = ZoneInfo("Asia/Tokyo")
        due = datetime.fromisoformat(cards[0]["remind_at"]).astimezone(tokyo)
        assert due.date() == datetime.now(tokyo).date() + timedelta(days=1) and due.hour == 15
        assert reply["reminder"]["card_id"] == cards[0]["id"]
        assert client.get(f"/v2/turns/{reply['id']}/receipt").json()["execution"]["status"] == "reminder_created"
        history = client.get(f"/v2/sessions/{topic}/messages").json()
        assert history[-1]["reminder_state"] == "created"
        assert history[1]["reminder_state"] == "resolved" and history[1]["reminder_options"] is None

        from fairy import worker

        class AfterDeadline(datetime):
            @classmethod
            def now(cls, tz=None):
                return (due + timedelta(seconds=1)).astimezone(tz)

        monkeypatch.setattr(worker, "datetime", AfterDeadline)
        assert worker.dispatch_due_reminders(app.state.db) == [cards[0]["id"]]
        assert worker.dispatch_due_reminders(app.state.db) == []
        assert client.get("/v2/notifications").json()["items"][0]["body"] == "喝水"


def test_local_time_parser_and_explicit_requests():
    from fairy.chat_reminders import request_parts, resolve_time

    now = datetime(2026, 12, 9, 14, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    for text, expected_date in [
        ("明天下午三点半提醒我喝水", datetime(2026, 12, 10, 15, 30)),
        ("请提醒我在后天上午九点一刻喝水", datetime(2026, 12, 11, 9, 15)),
        ("提醒我喝水，2026-12-10 08:15", datetime(2026, 12, 10, 8, 15)),
        ("十分钟后，提醒我喝水", datetime(2026, 12, 9, 14, 40)),
        ("提醒我半个小时后喝水", datetime(2026, 12, 9, 15, 0)),
    ]:
        title, expression = request_parts(text)
        assert title == "喝水", text
        due, question = resolve_time(expression, now)
        assert question is None and due == expected_date.replace(tzinfo=now.tzinfo)
    for text in ["今天上午七点", "明天13:70", "2月30日下午三点", "三点半", "零分钟后"]:
        due, question = resolve_time(text, now)
        assert due is None and question
    for text in ["不要明天下午三点提醒我喝水", "她说下午三点提醒我喝水", "提醒我明天下午三点开会是什么意思"]:
        assert request_parts(text) is None


def test_confirmations_are_topic_bound_and_cancellation_drops_pending_request(tmp_path):
    from fairy.chat_reminders import finish_chat_reminder

    service = create_app(postgres_url(tmp_path), token="owner").state.service
    for sid in ("first", "second"):
        with service.db.tx() as session:
            topic = service.db.add(session, "owner", "chat_session", {"title": sid})
            topic.id = sid

    def handle(text, key, sid):
        turn = service.start_turn(text, key, session_id=sid)
        result = finish_chat_reminder(service, turn)
        if result is None:
            service.finish_turn(turn["id"], text="普通对话")
        return result

    assert handle("提醒我喝水", "a", "first")["reminder"]["state"] == "pending"
    assert handle("明天下午三点", "b", "second") is None
    assert handle("取消", "c", "first")["reminder"]["state"] == "cancelled"
    assert handle("明天下午三点", "d", "first") is None
    assert service.list("card") == []
    result = handle("明天下午三点提醒我喝水", "e", "first")
    assert result["reminder"]["state"] == "created" and len(service.list("card")) == 1
    prompt = handle("三点的时候提醒我喝水", "f", "first")
    selected = prompt["reminder"]["options"][0]
    confirmed = handle(selected, "g", "first")
    assert confirmed["reminder"]["state"] == "created" and selected in confirmed["reply"]


def test_deleted_confirmation_does_not_reactivate_the_previous_draft(tmp_path):
    from fairy.chat_reminders import finish_chat_reminder

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer owner"
        sid = client.post("/v2/sessions", json={}).json()["session_id"]
        def send(text, key):
            return finish_chat_reminder(service, service.start_turn(text, key, session_id=sid))
        send("3点的时候提醒我喝水", "first")
        followup = send("取消", "cancel")
        service.invalidate(followup["evidence_id"], 1)
        assert send("明天下午", "stale") is None
        assert service.list("card") == []
        service.finish_turn(service.list("turn")[-1]["id"], text="普通对话")
        second = send("三点提醒我喝水", "next")
        client.delete(f"/v2/sessions/{sid}/messages/{second['id']}-user", headers={"Idempotency-Key": "hide"}).raise_for_status()
        assert send("明天下午", "after-hidden") is None
        assert service.list("card") == []
