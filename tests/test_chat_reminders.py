import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_wake_request_schedules_next_six_am_and_preserves_kind_on_edit(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner")
    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer owner", "X-Fairy-Timezone": "Asia/Shanghai"})
        topic = client.post("/v2/sessions", json={}).json()["session_id"]

        def send(message, key):
            response = client.post("/v2/turns", json={"text": message, "session_id": topic, "routing": "local_only"},
                                   headers={"Idempotency-Key": key})
            response.raise_for_status()
            return response.json()

        turn = send("6点叫醒我", "wake")
        reminder = turn["reminder"]
        created = datetime.fromisoformat(turn["created_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
        due = created.replace(hour=6, minute=0, second=0, microsecond=0)
        if due <= created:
            due += timedelta(days=1)
        assert reminder["state"] == "created" and reminder["wake_up"] is True
        assert datetime.fromisoformat(reminder["remind_at"]) == due
        assert send("6点叫醒我", "wake")["id"] == turn["id"]
        changed = send("改到早上七点", "move")
        assert changed["reminder"]["wake_up"] is True
        assert changed["reminder"]["card_id"] == reminder["card_id"]
        cards = client.get("/v2/cards").json()
        assert len(cards) == 1 and cards[0]["wake_up"] is True
        messages = client.get(f"/v2/sessions/{topic}/messages").json()
        wake = messages[-1]["wake_reminder"]
        assert wake["card_id"] == reminder["card_id"] and wake["wake_up"] is True


def test_chat_reminder_clarifies_then_creates_once_in_the_same_topic(tmp_path, monkeypatch, record_mobile_call):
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
        record_mobile_call(client, topic)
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


def test_chat_reschedules_and_cancels_the_same_card(tmp_path, monkeypatch):
    from fairy import worker

    app = create_app(postgres_url(tmp_path), token="owner")
    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer owner", "X-Fairy-Timezone": "Asia/Shanghai"})
        sid = client.post("/v2/sessions", json={}).json()["session_id"]

        def send(text, key):
            response = client.post("/v2/turns", headers={"Idempotency-Key": key},
                                   json={"text": text, "session_id": sid, "routing": "local_only"})
            response.raise_for_status()
            return response.json()

        created = send("明天下午三点提醒我带上讲义", "create")
        card_id = created["reminder"]["card_id"]
        original = datetime.fromisoformat(created["reminder"]["remind_at"])
        changed = send("那就改到下午四点吧", "move")
        assert changed.get("reminder", {}).get("state") == "rescheduled", changed
        assert changed["reminder"]["card_id"] == card_id and "带上讲义" in changed["reply"]
        assert send("那就改到下午四点吧", "move")["id"] == changed["id"]
        assert client.get(f"/v2/turns/{changed['id']}/receipt").json()["execution"]["status"] == "reminder_rescheduled"
        cards = client.get("/v2/cards").json()
        assert len(cards) == 1 and datetime.fromisoformat(cards[0]["remind_at"]) == original + timedelta(hours=1)

        class AtOriginalDeadline(datetime):
            @classmethod
            def now(cls, tz=None):
                return original.astimezone(tz)

        monkeypatch.setattr(worker, "datetime", AtOriginalDeadline)
        assert worker.dispatch_due_reminders(app.state.db) == []
        cancelled = send("算了，不用提醒我了", "cancel")
        assert cancelled["reminder"]["state"] == "cancelled" and cancelled["reminder"]["card_id"] == card_id
        assert send("算了，不用提醒我了", "cancel")["id"] == cancelled["id"]
        assert client.get(f"/v2/turns/{cancelled['id']}/receipt").json()["execution"]["status"] == "reminder_cancelled"
        card, = client.get("/v2/cards").json()
        assert card["id"] == card_id and card["remind_at"] is None

        class AfterNewDeadline(datetime):
            @classmethod
            def now(cls, tz=None):
                return (original + timedelta(hours=2)).astimezone(tz)

        monkeypatch.setattr(worker, "datetime", AfterNewDeadline)
        assert worker.dispatch_due_reminders(app.state.db) == []
        assert client.get("/v2/notifications").json()["items"] == []


def test_reminder_edit_needs_visible_topic_context_and_unfired_card(tmp_path):
    from fairy.chat_reminders import finish_chat_reminder
    from fairy.store import Record

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer owner"
        topic, other = [client.post("/v2/sessions", json={}).json()["session_id"] for _ in range(2)]

        def send(text, key, sid=topic):
            turn = service.start_turn(text, key, session_id=sid)
            result = finish_chat_reminder(service, turn)
            if result is None:
                service.finish_turn(turn["id"], text="普通对话")
            return result

        created = send("明天下午三点提醒我喝水", "first")["reminder"]
        assert send("取消提醒", "elsewhere", other) is None
        with service.db.tx() as session:
            card = session.get(Record, created["card_id"])
            card.payload = json.dumps({**json.loads(card.payload), "reminded_at": created["remind_at"]})
        stale = send("改到后天", "too-late")
        assert stale and "已送达" in stale["reply"] and "reminder" not in stale
        again = send("后天下午三点提醒我带钥匙", "another")
        client.delete(f"/v2/sessions/{topic}/messages/{again['id']}-assistant",
                      headers={"Idempotency-Key": "hide-created"}).raise_for_status()
        assert send("取消提醒", "hidden") is None
        assert [c["status"] for c in service.list("card")] == ["active", "active"]


def test_referential_reminder_confirms_visible_task_or_asks_and_retains_time(tmp_path):
    from fairy.chat_reminders import finish_chat_reminder

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer owner"
        topic, other = [client.post("/v2/sessions", json={}).json()["session_id"] for _ in range(2)]

        def send(message, key, sid=topic):
            turn = service.start_turn(message, key, session_id=sid)
            result = finish_chat_reminder(service, turn)
            if result is None:
                service.finish_turn(turn["id"], text="普通对话")
            return result

        send("我要提交预算表", "task")
        prompt = send("明早九点提醒我这件事", "reference")
        assert prompt and prompt["reminder"]["state"] == "pending" and "提交预算表" in prompt["reply"]
        assert service.list("card") == []
        confirmed = send("对", "yes")
        assert confirmed["reminder"]["title"] == "提交预算表"
        assert datetime.fromisoformat(confirmed["reminder"]["remind_at"]).hour == 9
        unknown = send("明早九点给我发送提醒", "unknown", other)
        assert unknown and unknown["reminder"]["state"] == "pending" and "提交预算表" not in unknown["reply"]
        clarified = send("带上身份证", "supply", other)
        assert clarified["reminder"]["title"] == "带上身份证"
        assert clarified["reminder"]["remind_at"] == confirmed["reminder"]["remind_at"]


def test_declining_suggested_title_keeps_reminder_time_without_creating_a_card(tmp_path):
    from fairy.chat_reminders import finish_chat_reminder

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer owner"
        topic = client.post("/v2/sessions", json={}).json()["session_id"]
        task = service.start_turn("我要提交报表", "task", session_id=topic)
        service.finish_turn(task["id"], text="好。")

        def send(text, key):
            return finish_chat_reminder(service, service.start_turn(text, key, session_id=topic))

        prompt = send("请提醒我在明早九点做这件事", "reference")
        assert prompt and "提交报表" in prompt["reply"] and prompt["reminder"]["state"] == "pending"
        declined = send("不是", "no")
        assert declined["reminder"]["state"] == "pending" and service.list("card") == []
        changed = send("交毕业材料", "clarify")
        assert changed["reminder"]["state"] == "created" and changed["reminder"]["title"] == "交毕业材料"
        assert datetime.fromisoformat(changed["reminder"]["remind_at"]).hour == 9


def test_hidden_task_cannot_be_confirmed_through_a_later_time_clarification(tmp_path):
    from fairy.chat_reminders import finish_chat_reminder

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer owner"
        topic = client.post("/v2/sessions", json={}).json()["session_id"]
        source = service.start_turn("我要提交预算表", "task", session_id=topic)
        service.finish_turn(source["id"], text="好。")

        def send(text, key):
            return finish_chat_reminder(service, service.start_turn(text, key, session_id=topic))

        assert send("提醒我这件事", "refer")["reminder"]["state"] == "pending"
        assert send("对", "confirm")["reminder"]["state"] == "pending"
        client.delete(f"/v2/sessions/{topic}/messages/{source['id']}-user",
                      headers={"Idempotency-Key": "hide-source"}).raise_for_status()
        final = send("明天下午三点", "time")
        assert final["status"] == "failed" and service.list("card") == []


def test_polite_timed_requests_from_chat(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner")
    with TestClient(app, headers={"Authorization": "Bearer owner"}) as client:
        for index, question in enumerate(("你能明天下午三点提醒我交预算表吗？", "可以提醒我明早九点带报告吗？")):
            response = client.post("/v2/turns/stream", json={"text": question},
                                   headers={"Idempotency-Key": f"polite-{index}"})
            turn = json.loads(response.text.splitlines()[-1])["turn"]
            assert (turn.get("reminder") or {}).get("state") == "created", turn
        assert {c["title"] for c in client.get("/v2/cards").json()} == {"交预算表", "带报告"}
        from fairy.chat_reminders import request_parts
        for hypothetical in ("这句话是什么意思：你能明天下午三点提醒我交预算表吗？",
                             "你能提醒我吗？", "能不能别在明天下午三点提醒我喝水？"):
            assert request_parts(hypothetical) is None
