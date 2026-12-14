"""Exercise the same owner API, message projection and worker as the phone."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from fairy import worker
from tests.test_card_lifecycle import post, receipt
from tests.test_chat_todos import dispatch_at, history, respond, send

TASKS = ("交报告", "取快递", "整理知识库")
BATCH = "帮我记三条待办，明天上午九点交报告、取快递、整理知识库"
LATER = "cards/todos/snooze"


def cards(client):
    return client.get("/v2/cards").raise_for_status().json()


def refs(rows):
    return [{"id": row["id"], "revision": row["revision"]} for row in rows]


def deliver_group(app, client):
    for title in TASKS:
        send(client, "待办，明天上午九点" + title)
    past = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    with app.state.db.tx() as session:
        for row in app.state.service.rows(session, "card") + app.state.service.rows(session, "turn"):
            payload = json.loads(row.payload)
            payload.get("reminder", payload)["remind_at"] = past
            row.payload = json.dumps(payload)
    with ThreadPoolExecutor(2) as pool:
        fired = list(pool.map(worker.dispatch_due_reminders, [app.state.db] * 2))
    assert sorted(map(len, fired)) == [0, 3]


def test_same_minute_one_message_one_notice_and_live_rows(owner_app):
    app, client = owner_app
    deliver_group(app, client)
    delivered, = [m for m in history(client) if m["reminder_state"] == "due"]
    assert [t["title"] for t in delivered["card_reminder"]["items"]] == list(TASKS)
    rows = cards(client)
    assert {r["due_turn_id"] for r in rows} == {delivered["turn_id"]}
    assert len(client.get("/v2/notifications").json()["items"]) == 1
    assert "3" in delivered["content"]
    respond(client, rows[1], "complete").raise_for_status()
    items = history(client)[-1]["card_reminder"]["items"]
    assert [item["status"] for item in items] == ["active", "completed", "active"]
    assert "交报告" not in str(app.state.service.model_context("你好", recalled=[]))


def test_distinct_dates_sessions_and_reminders_stay_separate(owner_app, monkeypatch):
    app, client = owner_app
    other = client.post("/v2/sessions", json={}).json()["session_id"]
    for task in TASKS[:2]:
        send(client, "待办，明天上午九点" + task)
    send(client, "待办，明天上午九点其他话题", sid=other)
    send(client, "待办，明天上午九点一分回电话")
    send(client, "明天上午九点提醒我开会")
    assert len(dispatch_at(app, monkeypatch, datetime.now(timezone.utc) + timedelta(days=2))) == 5
    messages = [m for m in history(client) if m["reminder_state"] == "due"]
    assert len(messages) == 3 and "其他话题" not in str(messages)
    assert len(client.get("/v2/notifications").json()["items"]) == 4


def test_create_group_then_dispatch_and_replay(owner_app, monkeypatch):
    app, client = owner_app
    result = send(client, BATCH, "create")
    assert [c["title"] for c in cards(client)] == list(TASKS)
    assert receipt(client, result) == "todo_created"
    assert send(client, BATCH, "create")["id"] == result["id"] and len(cards(client)) == 3
    assert not history(client)[0]["card_reminder"]
    assert "09:00" in result["reply"] and "3" in result["reply"]
    due = datetime.fromisoformat(cards(client)[0]["remind_at"])
    assert not dispatch_at(app, monkeypatch, due - timedelta(seconds=1))
    assert len(dispatch_at(app, monkeypatch, due)) == 3
    assert len(history(client)) == 3 and len(history(client)[-1]["card_reminder"]["items"]) == 3


@pytest.mark.parametrize("words", ["待办：明天上午九点交报告、取快递，下午三点整理知识库",
                                    "帮我添加待办：明早9点交报告、取快递；下午3点整理知识库"])
def test_batch_reuses_date_not_time_of_day(owner_app, words):
    _, client = owner_app
    send(client, words)
    rows = cards(client)
    assert [c["title"] for c in rows] == list(TASKS)
    assert [c["remind_at"][11:16] for c in rows] == ["09:00", "09:00", "15:00"]
    assert len({c["remind_at"][:10] for c in rows}) == 1


@pytest.mark.parametrize("words", ["帮我记两条待办，明天三点交报告、取快递", "待办：明早九点交报告、不要取快递",
                                   "帮我记三条待办，交报告、取快递", "待办：交报告、取快递，别提醒我",
                                   "待办：交报告、明天25:00取快递", "待办：交报告、交报告"])
def test_reject_ambiguous_batch_without_partial_write(owner_app, words):
    _, client = owner_app
    turn = send(client, words)
    assert not cards(client) and "没" in turn["reply"] and receipt(client, turn) == "no_receipt"


def test_group_text_changes_selected_only_and_once(owner_app):
    app, client = owner_app
    deliver_group(app, client)
    answer = "前两件做完了，最后一件明天再说"
    result = send(client, answer, "feedback")
    assert result.get("reminder", {}).get("state") == "updated"
    assert receipt(client, result) == "todo_updated"
    assert send(client, answer, "feedback")["id"] == result["id"]
    first, second, third = cards(client)
    assert first["status"] == second["status"] == "completed"
    assert third["status"] == "active" and not third.get("reminded_at")
    assert datetime.fromisoformat(third["remind_at"]).date() == datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)
    assert "明天" in result["reply"] and ":" in result["reply"]
    assert all(row["revision"] == 2 for row in cards(client))


@pytest.mark.parametrize("answer", ["做完了", "第二条做完了吗？", "前两件搞定了，第二件延后十分钟", "第四项完成了",
                                    "第一条完成了，剩下的先不动", "全部完成了？"])
def test_ambiguous_or_overlapping_changes_never_partially_apply(owner_app, answer):
    app, client = owner_app
    deliver_group(app, client)
    send(client, answer)
    assert all(row["revision"] == 1 for row in cards(client))


def test_query_numbering_is_stable_and_stale_list_is_rejected(owner_app):
    _, client = owner_app
    send(client, "待办：交报告、取快递、整理知识库")
    result = send(client, "我还有哪些待办？")
    assert result["reminder"]["state"] == "list"
    assert [item["title"] for item in result["reminder"]["items"]] == list(TASKS)
    send(client, "第二项已完成")
    assert [row["status"] for row in cards(client)] == ["active", "completed", "active"]
    send(client, "我的待办有哪些？")
    respond(client, cards(client)[-1], "snooze", minutes=5).raise_for_status()
    result = send(client, "前两项完成了")
    assert "变化" in result["reply"] and cards(client)[0]["status"] == "active"


def test_snooze_group_atomic_and_idempotent(owner_app, monkeypatch):
    app, client = owner_app
    deliver_group(app, client)
    items = refs(cards(client))
    assert post(client, LATER, {"items": [items[0]]*2, "minutes": 10}, "dup").status_code == 422
    stale = [*items[:2], {**items[2], "revision": 2}]
    assert post(client, LATER, {"items": stale, "minutes": 10}, "stale").status_code == 409
    assert [c["revision"] for c in cards(client)] == [1, 1, 1]
    body = {"items": items, "minutes": 10}
    rows = post(client, LATER, body).raise_for_status().json()
    assert len({c["remind_at"] for c in rows}) == 1
    assert post(client, LATER, body).json() == rows
    assert post(client, LATER, body, "again").status_code == 409
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(rows[0]["remind_at"])) == [r["id"] for r in rows]
    assert len([m for m in history(client) if m["reminder_state"] == "due"]) == 2


def test_batch_snooze_refuses_other_types(owner_app):
    _, client = owner_app
    send(client, "待办：交报告")
    send(client, "明早七点叫我起床")
    response = post(client, LATER, {"items": refs(cards(client)), "minutes": 10})
    assert response.status_code == 422 and all(c["revision"] == 1 for c in cards(client))


@pytest.mark.parametrize("words", [
    "我明天上午九点得交报告、取快递",
    "帮我记两条待办，明早九点提醒我交报告，取快递",
    "待办：明早九点，交报告、取快递",
    "帮我把明早九点交报告、取快递加入待办",
    "待办：交报告、取快递，明早九点提醒我",
])
def test_shared_time_forms(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert [row["title"] for row in cards(client)] == list(TASKS[:2])
    assert all(row["remind_at"][11:16] == "09:00" for row in cards(client))


@pytest.mark.parametrize("words", ["待办：交报告、取快递", "帮我记两条待办，交报告，取快递"])
def test_untimed_no_silent_schedule_and_single_item_delay(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert [row["remind_at"] for row in cards(client)] == [None, None]
    send(client, "第一项十分钟后提醒我")
    assert cards(client)[0]["remind_at"] and not cards(client)[1]["remind_at"]


def test_group_ignores_intervening_chat_and_hidden_messages(owner_app):
    app, client = owner_app
    deliver_group(app, client)
    due_id = cards(client)[0]["due_turn_id"]
    client.delete(f"/v2/sessions/legacy/messages/{due_id}-assistant").raise_for_status()
    send(client, "第一项完成了")
    send(client, "待办列表")
    send(client, "便笺：电话会议")
    send(client, "前两项完成了")
    assert all(card["status"] == "active" for card in cards(client))


def test_different_topic_never_changes_just_delivered_group(owner_app):
    app, client = owner_app
    deliver_group(app, client)
    topic = client.post("/v2/sessions", json={}).json()["session_id"]
    send(client, "第一项完成了", sid=topic)
    assert all(card["revision"] == 1 for card in cards(client))


def test_truncated_list_never_confuses_all_with_visible_page(owner_app):
    _, client = owner_app
    for index in range(11):
        send(client, f"待办：整理材料{index}")
    result = send(client, "我的待办有哪些？")
    assert result["reminder"]["truncated"] and history(client)[-1]["card_reminder"]["truncated"]
    answer = send(client, "全部完成了")
    assert "前十" in answer["reply"] and all(c["status"] == "active" for c in cards(client))


def test_text_bulk_snooze_preserves_group(owner_app):
    app, client = owner_app
    deliver_group(app, client)
    result = send(client, "全部推迟十分钟")
    assert "10 分钟" in result["reply"] and len({c["remind_at"] for c in cards(client)}) == 1
    assert all(c["revision"] == 2 and not c.get("due_turn_id") for c in cards(client))


def test_paired_device_cannot_change_todo_group(owner_app):
    _, client = owner_app
    send(client, "待办：交报告、取快递")
    token = post(client, "devices", {"name": "测试设备"}, "pair").json()["token"]
    body = {"items": refs(cards(client)), "minutes": 10}
    assert post(client, LATER, body, "device", Authorization="Bearer " + token).status_code == 403
    assert all(row["revision"] == 1 for row in cards(client))


def test_voice_list_keeps_original_positions_through_consecutive_answers(owner_app):
    from tests.test_card_voice_choice import send as voice

    _, client = owner_app
    voice(client, BATCH, audio=True)
    assert len(cards(client)) == 3
    voice(client, "第一件完成了", audio=True)
    voice(client, "第二件也做完了", audio=True)
    assert [row["status"] for row in cards(client)] == ["completed", "completed", "active"]
    voice(client, "第三件十分钟", audio=True)
    assert cards(client)[2]["revision"] == 1


def test_incomplete_time_on_its_own_is_not_an_action(owner_app):
    _, client = owner_app
    send(client, BATCH)
    send(client, "第二件十分钟")
    assert all(row["revision"] == 1 for row in cards(client))


def test_simultaneous_snooze_and_complete_cannot_overwrite_winner(owner_app):
    app, client = owner_app
    deliver_group(app, client)
    rows = cards(client)
    body = {"items": refs(rows), "minutes": 10}
    with ThreadPoolExecutor(2) as pool:
        snooze = pool.submit(post, client, LATER, body, "together")
        done = pool.submit(respond, client, rows[1], "complete")
        assert sorted([snooze.result().status_code, done.result().status_code]) == [200, 409]
    result = cards(client)
    if result[1]["status"] == "completed":
        assert [r["revision"] for r in result] == [1, 2, 1]
    else:
        assert all(r["revision"] == 2 and not r.get("reminded_at") for r in result)


def test_hidden_batch_source_disables_future_chat_deliveries(owner_app, monkeypatch):
    app, client = owner_app
    result = send(client, BATCH)
    client.delete(f"/v2/sessions/legacy/messages/{result['id']}-user").raise_for_status()
    assert not history(client)[0]["card_reminder"]
    assert len(dispatch_at(app, monkeypatch, datetime.now(timezone.utc) + timedelta(days=2))) == 3
    assert all(not c.get("due_turn_id") for c in cards(client))
    assert len(history(client)) == 1
