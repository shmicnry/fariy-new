"""Owner chat should not outsource real schedule requests to a language model."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from fairy.chat_schedule import answer_if_requested
from fairy.store import Record
from tests.test_card_lifecycle import receipt
from tests.test_chat_todos import dispatch_at, history, send
from tests.test_todo_groups import cards


PLAN = "明天下午三点，在研发中心有个培训。然后明天11点之前我要完成项目的流程配置，记得提醒我"


def test_departure_followup_keeps_time_and_creates_once(owner_app, monkeypatch):
    app, client = owner_app
    plan = send(client, "明天八点半我要出发去科技园")
    assert plan["model_route"]["provider"] == "reminders"
    assert plan["reminder"]["state"] == "pending"
    assert not cards(client)
    tomorrow = datetime.fromisoformat(plan["created_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)
    prompt = send(client, "你不应该帮我建个提醒吗")
    assert prompt["model_route"]["provider"] == "reminders"
    assert all(x in prompt["reply"] for x in ("出发去科技园", "08:30", "20:30", "还没"))
    assert prompt["reminder"]["options"] == [f"{tomorrow} 08:30", f"{tomorrow} 20:30"]
    assert not cards(client) and receipt(client, prompt) == "no_receipt"
    assert history(client)[1]["reminder_state"] == "resolved"
    chosen = send(client, "早上", "departure")
    assert send(client, "早上", "departure")["id"] == chosen["id"]
    assert receipt(client, chosen) == "reminder_created"
    item, = cards(client)
    assert item["title"] == "出发去科技园" and item["remind_at"] == f"{tomorrow}T08:30:00+08:00"
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(item["remind_at"])) == [item["id"]]
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(item["remind_at"])) == []


def test_precise_plan_is_only_a_proposal_until_confirmed(owner_app):
    _, client = owner_app
    draft = send(client, "我明天上午八点半要出发去公司。")
    assert "08:30" in draft["reply"] and "确认" in draft["reply"] and not cards(client)
    assert receipt(client, send(client, "确认")) == "reminder_created"
    followup = send(client, "你不应该帮我建个提醒吗？")
    assert "08:30" in followup["reply"] and len(cards(client)) == 1


def test_repeated_followup_needs_time_choice_not_just_yes(owner_app):
    _, client = owner_app
    send(client, "明天八点半，我要去公司")
    send(client, "你不应该帮我建个提醒吗？")
    choice = send(client, "确认")
    assert not cards(client)
    when = choice["reminder"]["options"][1]
    answer = send(client, when)
    assert receipt(client, answer) == "reminder_created"
    item, = cards(client)
    assert item["remind_at"] == when.replace(" ", "T") + ":00+08:00"


def test_direct_confirmation_of_precise_plan(owner_app):
    _, client = owner_app
    send(client, "明天08:30我要出发去公司")
    assert "还没" in send(client, "你不应该帮我建个提醒吗？")["reply"]
    assert not cards(client)
    assert receipt(client, send(client, "帮我建个提醒")) == "reminder_created"
    assert len(cards(client)) == 1


def test_followup_preserves_explicit_reminder_and_can_be_declined(owner_app):
    _, client = owner_app
    initial = send(client, "明天八点半提醒我开会")
    retry = send(client, "你不应该帮我建个提醒吗")
    assert "开会" in retry["reply"] and retry["reminder"]["options"] == initial["reminder"]["options"]
    assert send(client, "不用")["reminder"]["state"] == "cancelled"
    send(client, "早上")
    assert not cards(client)


@pytest.mark.parametrize("index", [0, 1])
def test_expired_choices_are_removed_on_followup(owner_app, index):
    app, client = owner_app
    first = send(client, "明天八点半我要去公司")
    options = first["reminder"]["options"]
    service = app.state.service
    turn = service.start_turn("帮我建个提醒", "later", owner_chat=True)
    at = datetime.fromisoformat(options[index]).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    turn["created_at"] = at.astimezone(ZoneInfo("UTC")).isoformat()
    with app.state.db.tx() as session:
        session.get(Record, turn["id"]).created_at = turn["created_at"]
    retry = answer_if_requested(service, turn, turn["text"], "Asia/Shanghai")
    assert retry["reminder"].get("options", []) == options[index + 1:]
    assert "08:30" not in retry["reply"] and not cards(client)
    if index:
        assert "已过" in retry["reply"] and retry["reminder"]["state"] == "cancelled"


def test_followup_does_not_cross_topics_or_revive_cancelled_plan(owner_app):
    _, client = owner_app
    topic = client.post("/v2/sessions", json={}).json()["session_id"]
    send(client, "明天八点半我要去公司")
    other = send(client, "你不应该帮我建个提醒吗", sid=topic)
    assert "提醒" in other["reply"] and "公司" not in other["reply"]
    assert send(client, "不用了")["reminder"]["state"] == "cancelled"
    followup = send(client, "帮我建个提醒")
    assert "公司" not in followup["reply"]
    send(client, "上午")
    assert not cards(client)


@pytest.mark.parametrize("words", [
    "他说，明天八点半我要出发去公司", "我明天八点半要不要出发去公司？",
    "明天八点半我要出发去公司，不要提醒我", "明天八点半我要出发去公司还是去家里",
    "明天上午八点我要你帮我翻译这句话", "明天八点半我要去公司然后九点开会",
])
def test_narrative_is_not_an_authorization(owner_app, words):
    _, client = owner_app
    assert not send(client, words).get("reminder")
    send(client, "确认")
    assert not cards(client)


def test_spoken_style_deadline_proposal_confirm_then_deliver_in_order(owner_app, monkeypatch):
    app, client = owner_app
    draft = send(client, PLAN, "draft")
    assert draft.get("reminder", {}).get("state") == "pending"
    assert draft["model_route"]["provider"] == "reminders"
    assert all(word in draft["reply"] for word in ("10:30", "11:00", "15:00", "确认", "还没", "研发中心", "流程配置"))
    assert not cards(client) and receipt(client, draft) == "no_receipt"
    assert history(client)[0]["reminder_state"] == "pending"
    assert send(client, PLAN, "draft")["id"] == draft["id"]
    turn = send(client, "确认", "ok")
    assert send(client, "确认", "ok")["id"] == turn["id"]
    assert receipt(client, turn) == "todo_created"
    assert draft["id"] in turn["source_ids"]
    assert history(client)[0]["reminder_state"] == "resolved"
    first, second = cards(client)
    tomorrow = datetime.fromisoformat(draft["created_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)
    assert "11:00" in first["title"] and "完成项目的流程配置" in first["title"]
    assert "研发中心" in second["title"] and "培训" in second["title"]
    assert "然后" not in str(turn["reminder"]) and "之前我要" not in str(turn["reminder"])
    assert [it["card_id"] for it in turn["reminder"]["items"]] == [first["id"], second["id"]]
    assert all(word in turn["reply"] for word in ("10:30", "11:00", "15:00"))
    for row, hhmm in ((first, "10:30"), (second, "15:00")):
        due = datetime.fromisoformat(row["remind_at"])
        assert due.isoformat() == f"{tomorrow}T{hhmm}:00+08:00"
        assert not dispatch_at(app, monkeypatch, due - timedelta(seconds=1))
        assert dispatch_at(app, monkeypatch, due) == [row["id"]]
        assert not dispatch_at(app, monkeypatch, due)
        assert history(client)[-1]["card_reminder"]["card_id"] == row["id"]
    assert len(client.get("/v2/notifications").json()["items"]) == 2


@pytest.mark.parametrize("words", [
    "明天上午九点开会，下午三点交报告，记得提醒我",
    "Fairy，明早9点，开会。然后下午3点交报告，到时候提醒我。",
    "明天上午9点提醒我开会，下午3点提醒我交报告",
    "提醒我明天上午九点开会、下午三点交报告",
])
def test_unambiguous_schedule_no_special_keyword_needed(owner_app, words):
    _, client = owner_app
    result = send(client, words)
    assert result.get("reminder", {}).get("state") == "created"
    a, b = cards(client)
    assert [a["title"], b["title"]] == ["开会", "交报告"]
    assert a["remind_at"][:10] == b["remind_at"][:10]
    assert [it["remind_at"][11:16] for it in [a, b]] == ["09:00", "15:00"]


def test_trailing_request_for_one_event_keeps_existing_edits(owner_app):
    _, client = owner_app
    single = send(client, "我明天下午三点需要开会，记得提醒我一下。")
    assert receipt(client, single) == "reminder_created"
    assert single["reminder"]["title"] == "开会"
    moved = send(client, "改到下午四点")["reminder"]
    assert moved["card_id"] == single["reminder"]["card_id"]
    assert moved["remind_at"][11:16] == "16:00"


def test_proposal_topic_cancel_and_retry_do_not_write_cards(owner_app):
    _, client = owner_app
    topic = client.post("/v2/sessions", json={}).json()["session_id"]
    send(client, PLAN)
    send(client, "确认", sid=topic)
    assert not cards(client)
    assert send(client, "算了")["reminder"]["state"] == "cancelled"
    send(client, "确认")
    assert not cards(client)


@pytest.mark.parametrize("words", [
    "明天下午三点开会，然后明天25:00交材料，记得提醒我",
    "明天上午九点开会，上午九点开会，记得提醒我",
    "明天上午九点开会，然后还要交材料，记得提醒我",
    "明天下午要交报告，记得提醒我",
])
def test_incomplete_request_stays_local_without_partial_write(owner_app, words):
    _, client = owner_app
    result = send(client, words)
    assert not cards(client)
    assert result.get("model_route", {}).get("provider") == "reminders"
    assert "还没" in result["reply"] and "没法主动" not in result["reply"]


@pytest.mark.parametrize("words", [
    "明天上午九点开会，下午三点交报告", "明天上午九点开会，下午三点交报告，不要提醒我",
    "如果明天上午九点开会，下午三点交报告，记得提醒我",
    "她说明天上午九点开会，下午三点交报告，记得提醒我",
    "翻译「明天上午九点开会，下午三点交报告，记得提醒我」",
    "明天上午九点开会，下午三点交报告，记得提醒我是什么意思？",
])
def test_no_implicit_actions(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert not cards(client)


def test_ability_to_send_a_scheduled_chat_message_is_grounded(owner_app):
    _, client = owner_app
    for question in ("你不能主动发消息提醒我吗？", "你能到点提醒我吗？", "你可以主动提醒我吗？", "你能帮我建个提醒吗？"):
        result = send(client, question)
        assert result.get("model_route", {}).get("provider") == "capabilities"
        assert "定时提醒" in result["reply"] and "聊天" in result["reply"]
    assert not cards(client)


@pytest.mark.parametrize("words", [
    "明天下午三点老板会提醒我", "明天上午九点的会不需要提醒我",
    "明天上午九点开会，她会记得提醒我", "明天上午九点开会，下午三点交材料，不需要提醒我",
])
def test_reported_speech_and_opt_out_are_not_commands(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert not cards(client)


@pytest.mark.parametrize("words", [
    "明天上午九点老板会提醒我开会，下午三点经理会提醒我提交报告",
    "明天上午九点开会他会记得提醒我",
    "明天上午九点开会他会记得提醒我，下午三点培训他也会记得提醒我",
    "明天上午九点开会不用记得提醒我",
])
def test_third_party_never_authorizes_a_reminder(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert not cards(client)


def test_second_time_can_be_part_of_the_object(owner_app):
    _, client = owner_app
    result = send(client, "明天上午九点提醒我买下午三点的车票")
    assert result["reminder"]["title"] == "买下午三点的车票"
    assert result["reminder"]["remind_at"][11:16] == "09:00"
    assert len(cards(client)) == 1


def test_deadline_in_front_of_verb_and_non_deadline_word(owner_app):
    _, client = owner_app
    plan = send(client, "明天上午9点之前提醒我交报告")
    assert plan.get("reminder", {}).get("state") == "pending"
    assert "08:30" in plan["reply"] and "09:00" in plan["reply"]
    assert not cards(client)
    send(client, "取消")
    result = send(client, "明天上午9点前往会场，记得提醒我")
    assert result["reminder"]["title"] == "前往会场"
    assert result["reminder"]["remind_at"][11:16] == "09:00"


def test_intervening_delivered_card_does_not_authorize_an_older_proposal(owner_app, monkeypatch):
    app, client = owner_app
    send(client, "一分钟后提醒我喝水")
    send(client, PLAN)
    original, = cards(client)
    dispatch_at(app, monkeypatch, datetime.fromisoformat(original["remind_at"]))
    assert history(client)[-1]["reminder_state"] == "due"
    # A delivery may arrive between a proposal and the owner's acknowledgement.
    delivered = history(client)[-1]["turn_id"]
    with app.state.db.tx() as session:
        session.get(Record, delivered).created_at = datetime.now(ZoneInfo("UTC")).isoformat()
    send(client, "好的")
    assert len(cards(client)) == 1


def test_consumed_schedule_cannot_be_used_twice(owner_app):
    app, client = owner_app
    draft = send(client, PLAN)
    send(client, "确认")
    service = app.state.service
    stale = service.start_turn("确认", "stale", owner_chat=True)
    result = service.finish_turn(stale["id"], text="已设置", reminder_draft_id=draft["id"],
                                 todo_batch=draft["reminder"]["schedule"])
    assert "失效" in result["reply"] and "reminder" not in result
    assert len(cards(client)) == 2


def test_literal_note_and_paired_device_cannot_schedule_the_plan(owner_app):
    _, client = owner_app
    note = send(client, "记个便笺：" + PLAN)
    assert receipt(client, note) == "note_created"
    device = client.post("/v2/devices", json={"name": "paired"},
                         headers={"Idempotency-Key": "pair"}).raise_for_status().json()
    result = client.post("/v2/turns", json={"text": "明天上午九点开会，下午三点培训，记得提醒我"},
                         headers={"Authorization": "Bearer " + device["token"],
                                  "Idempotency-Key": "device"}).raise_for_status().json()
    assert not result.get("reminder")
    assert [card["subtype"] for card in cards(client)] == ["note"]


def test_expired_draft_does_not_roll_to_tomorrow(owner_app):
    app, client = owner_app
    draft = send(client, PLAN)
    service = app.state.service
    turn = service.start_turn("确认", "late", owner_chat=True)
    turn["created_at"] = datetime.fromisoformat(draft["reminder"]["schedule"][0][1]).astimezone(ZoneInfo("UTC")).isoformat()
    with app.state.db.tx() as session:
        session.get(Record, turn["id"]).created_at = turn["created_at"]
    late = answer_if_requested(service, turn, "确认", "Asia/Shanghai")
    assert "已过" in late["reply"] and not cards(client)


def test_plain_endpoint_uses_device_zone_and_keeps_day_boundaries(owner_app):
    _, client = owner_app
    result = client.post("/v2/turns", json={"text": "明天上午九点开会，后天14:00提交报告，记得提醒我"},
                         headers={"Idempotency-Key": "tokyo", "X-Fairy-Timezone": "Asia/Tokyo"}).raise_for_status().json()
    dates = [datetime.fromisoformat(t["remind_at"]) for t in result["reminder"]["items"]]
    today = datetime.fromisoformat(result["created_at"]).astimezone(ZoneInfo("Asia/Tokyo")).date()
    assert [d.date() for d in dates] == [today + timedelta(days=1), today + timedelta(days=2)]
    assert all(d.utcoffset() == timedelta(hours=9) for d in dates)
    assert [d.hour for d in dates] == [9, 14]
