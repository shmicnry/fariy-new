"""An inferred departure and its reminder are distinct instants."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from fairy.chat_schedule import answer_if_requested
from fairy.store import Record
from tests.test_card_lifecycle import receipt
from tests.test_chat_todos import dispatch_at, history, send
from tests.test_todo_groups import cards

DEPARTURE = "明天八点半我要出发去公司"


def test_departure_lead_is_only_a_proposal_until_approved(owner_app, monkeypatch):
    app, c = owner_app
    draft = send(c, DEPARTURE)
    assert all(word in draft["reply"] for word in ("08:30", "08:00", "20:30", "提前", "好的", "还没"))
    assert not cards(c) and receipt(c, draft) == "no_receipt"
    created = send(c, "好的", "approve")
    assert receipt(c, created) == "reminder_created"
    assert send(c, "好的", "approve")["id"] == created["id"]
    send(c, "好的")
    item, = cards(c)
    tomorrow = datetime.fromisoformat(draft["created_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)
    assert item["remind_at"] == f"{tomorrow}T08:00:00+08:00"
    assert "08:30" in item["title"] and "出发去公司" in item["title"]
    assert draft["id"] in created["source_ids"]
    due = datetime.fromisoformat(item["remind_at"])
    assert not dispatch_at(app, monkeypatch, due - timedelta(seconds=1))
    assert dispatch_at(app, monkeypatch, due) == [item["id"]]
    assert not dispatch_at(app, monkeypatch, due)


@pytest.mark.parametrize("answer,when", [("早上", "08:30"), ("08:30", "08:30"), ("20:30", "20:30")])
def test_explicit_choice_overrides_departure_suggestion(owner_app, answer, when):
    _, c = owner_app
    send(c, DEPARTURE)
    follow = send(c, "你咋没给我加个提醒呢？")
    assert "出发去公司" in follow["reply"] and "08:00" in follow["reply"]
    assert not cards(c)
    assert receipt(c, send(c, answer)) == "reminder_created"
    item, = cards(c)
    assert item["title"] == "出发去公司" and item["remind_at"][11:16] == when


def test_lead_revisions_use_the_event_not_the_previous_alarm(owner_app):
    _, c = owner_app
    send(c, DEPARTURE)
    revised = send(c, "改成提前十五分钟吧")
    assert "08:15" in revised["reply"] and "08:30" in revised["reply"] and not cards(c)
    revised = send(c, "提前二十分钟提醒我")
    assert "08:10" in revised["reply"] and "08:30" in revised["reply"] and not cards(c)
    assert history(c)[1]["reminder_state"] == "resolved"
    assert receipt(c, send(c, "好")) == "reminder_created"
    item, = cards(c)
    assert item["remind_at"][11:16] == "08:10"


@pytest.mark.parametrize("words,when", [
    ("我明天八点半出发去公司", "08:00"),
    ("明天八点半我要出门，提前一刻钟提醒我", "08:15"),
    ("我明天早上八点半要出发，帮我提前四十五分钟提醒我", "07:45"),
])
def test_colloquial_departure_respects_requested_lead(owner_app, words, when):
    _, c = owner_app
    plan = send(c, words)
    assert plan.get("reminder", {}).get("state") == "pending" and not cards(c)
    assert "08:30" in plan["reply"] and when in plan["reply"]
    assert receipt(c, send(c, "好的")) == "reminder_created"
    item, = cards(c)
    assert item["remind_at"][11:16] == when


@pytest.mark.parametrize("words", [
    "明天八点半我要出发去公司，不用提前十分钟提醒我",
    "我明天八点半出发去公司吗？", "明天八点半老板出发去公司", "翻译我明天八点半出发去公司",
])
def test_uncertain_or_third_party_departures_do_not_authorize(owner_app, words):
    _, c = owner_app
    plan = send(c, words)
    assert not (plan.get("reminder") or {}).get("schedule")
    send(c, "好的")
    assert not cards(c)


def test_absolute_time_revision_requires_confirmation_and_supports_cancel(owner_app):
    _, c = owner_app
    send(c, DEPARTURE)
    updated = send(c, "改到早上七点四十五分")
    assert "07:45" in updated["reply"] and "出发去公司" in updated["reply"] and not cards(c)
    assert send(c, "先不用了")["reminder"]["state"] == "cancelled"
    send(c, "好的")
    assert not cards(c)
    send(c, "明天08:30我要出发去公司")
    assert "08:20" in send(c, "提前10分钟")["reply"]
    assert "07:45" in send(c, "改到07:45")["reply"]
    assert receipt(c, send(c, "确认")) == "reminder_created"
    item, = cards(c)
    assert item["remind_at"][11:16] == "07:45"


def test_lead_never_applies_to_an_explicit_request_or_an_unrelated_plan(owner_app):
    _, c = owner_app
    for words in ("明天八点半提醒我出发去公司", "明天八点半我要读书", "明天一点半我要出发去公司"):
        first = send(c, words)
        assert "提前" not in first["reply"]
        send(c, "好的")
        assert not cards(c)
        send(c, "取消")
    answer = send(c, "明天08:30提醒我出发去公司")
    assert answer["reminder"]["remind_at"][11:16] == "08:30"


def test_other_topic_or_hidden_proposal_does_not_authorize(owner_app):
    _, c = owner_app
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    draft = send(c, DEPARTURE, sid=sid)
    send(c, "好的")
    assert not cards(c)
    c.delete(f"/v2/sessions/{sid}/messages/{draft['id']}-user", headers={"Idempotency-Key": "hide"}).raise_for_status()
    send(c, "好的", sid=sid)
    assert not cards(c)


@pytest.mark.parametrize("revisions,answer", [
    (("改成提前十五分钟", "你咋没给我加个提醒呢"), "好的"),
    (("明天",), "早上"),
])
def test_hiding_original_after_revision_withdraws_confirmation(owner_app, revisions, answer):
    _, c = owner_app
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    draft = send(c, DEPARTURE, sid=sid)
    for text in revisions:
        assert send(c, text, sid=sid)["reminder"]["state"] == "pending"
    c.delete(f"/v2/sessions/{sid}/messages/{draft['id']}-user", headers={"Idempotency-Key": "hide"}).raise_for_status()
    confirmation = send(c, answer, sid=sid)
    assert not cards(c) and "失效" in confirmation["reply"]


def test_pending_time_choices_can_be_replaced_with_an_explicit_time(owner_app):
    _, c = owner_app
    send(c, "明天八点半提醒我参加培训")
    update = send(c, "改到早上九点")
    assert "参加培训" in update["reply"] and "09:00" in update["reply"] and not cards(c)
    assert receipt(c, send(c, "确认")) == "reminder_created"
    item, = cards(c)
    assert item["remind_at"][11:16] == "09:00"


def test_expired_lead_never_rolls_forward_or_picks_another_option(owner_app):
    app, c = owner_app
    draft = send(c, DEPARTURE)
    service = app.state.service
    turn = service.start_turn("好的", "late", owner_chat=True)
    at = datetime.fromisoformat(draft["reminder"]["options"][0]).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    turn["created_at"] = (at - timedelta(minutes=5)).astimezone(timezone.utc).isoformat()
    with app.state.db.tx() as session:
        session.get(Record, turn["id"]).created_at = turn["created_at"]
    reply = answer_if_requested(service, turn, "好的", "Asia/Shanghai")
    assert "已过" in reply["reply"] and "08:00" not in reply["reply"] and not cards(c)


def test_pending_group_ordinal_edits_are_confirmed_together(owner_app):
    _, c = owner_app
    plan = send(c, "明天上午九点前交报告，下午三点培训，晚上七点跑步，记得提醒我")
    assert plan["reminder"]["state"] == "pending" and not cards(c)
    update = send(c, "把第二项改到下午四点")
    assert all(word in update["reply"] for word in ("08:30", "16:00", "19:00", "还没", "确认"))
    remaining = send(c, "取消第3项")
    assert "培训" in remaining["reply"] and "跑步" not in remaining["reply"]
    assert not cards(c)
    assert receipt(c, send(c, "确认")) == "todo_created"
    assert sorted(item["remind_at"][11:16] for item in cards(c)) == ["08:30", "16:00"]


def test_unqualified_revision_of_group_never_changes_all_items(owner_app):
    _, c = owner_app
    send(c, "明天上午九点前交报告，下午三点培训，记得提醒我")
    for phrase in ("改到16:30", "第三项改到16:30", "第二项改到25:00"):
        retry = send(c, phrase)
        assert retry["reminder"]["state"] == "pending"
        assert "08:30" in retry["reply"] and "15:00" in retry["reply"]
        assert "16:30" not in retry["reply"] and not cards(c)
    assert send(c, "取消")["reminder"]["state"] == "cancelled"


def test_single_proposals_from_the_planner_can_be_retimed(owner_app):
    app, c = owner_app
    initial = app.state.service.start_turn("明天中午十二点喊我吃饭", "initial", owner_chat=True)
    when = datetime.fromisoformat(initial["created_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
    due = (when + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    app.state.service.finish_turn(initial["id"], text="想在中午12点提醒你吃饭吗？",
                                  reminder=dict(state="pending", subtype="schedule", target="reminder",
                                                schedule=[["吃饭", due.isoformat()]], timezone="Asia/Shanghai"))
    update = send(c, "改到12:30")
    assert "12:30" in update["reply"] and "吃饭" in update["reply"] and not cards(c)
    assert receipt(c, send(c, "确认")) == "reminder_created"
    item, = cards(c)
    assert item["remind_at"][11:16] == "12:30" and item["title"] == "吃饭"


@pytest.mark.parametrize("text", [
    "明天09:00提醒我开会，算了不要提醒", "明天09:00提醒我出发，先别设",
    "明天09:00提醒我出发，算了", "明天09:00提醒我开会，不过还是别提醒我了",
])
def test_withdrawal_inside_request_cannot_write_a_reminder(owner_app, text):
    _, c = owner_app
    answer = send(c, text)
    assert "不设置" in answer["reply"] and not cards(c)
    send(c, "好的")
    assert not cards(c)


def test_negative_task_title_still_works(owner_app):
    _, c = owner_app
    answer = send(c, "明天09:00提醒我别忘了带伞")
    assert receipt(c, answer) == "reminder_created"
    item, = cards(c)
    assert "别忘了带伞" in item["title"]
