"""Owner dialogue, authorization and delivery for daily briefings."""
import json
from datetime import datetime, timedelta

import pytest

from fairy import briefings, initiative, outlook
from fairy.store import Record
from tests.test_briefings import load_news
from tests.test_chat_todos import send
from tests.test_outlook import diary, switch


def ready(diary):
    db, c, _ = diary
    switch(c)
    initiative.set_preferences(db, enabled=True)
    return c


def status(c):
    return send(c, "查看每日简报")["reply"]


def test_conversational_schedule_is_read_back_and_delivered_once(diary, monkeypatch):
    db, c, clock = diary
    rows = load_news(diary, monkeypatch, utc_hour=1)
    initiative.set_preferences(db, enabled=True)
    for words in ("以后每天9点给我发新闻简报吧", "每天9点把新闻简报发给我",
                  "以后我每天早上想看看新闻，你九点左右整理好发我吧"):
        sub = send(c, words)
        assert "09:00" in (sub["reply"] or "") and sub["model_route"]["daily_brief"]
        assert "09:00" in status(c)
    rid = initiative.publish_due(db, clock[0])
    assert rid and not initiative.publish_due(db, clock[0] + timedelta(minutes=11))
    with db.sessions() as s:
        payload = json.loads(s.get(Record, rid).payload)
        assert payload["model_route"]["source_turn_id"] == sub["id"]
        assert payload["dynamic_card"]["family"] == "briefing" and rows[0]["url"] in payload["reply"]


def test_subscription_start_day_survives_rescheduling(diary, monkeypatch):
    db, c, clock = diary
    load_news(diary, monkeypatch, utc_hour=1)
    initiative.set_preferences(db, enabled=True)
    sub = send(c, "从明天起每天9点给我发新闻简报")
    first = datetime.fromisoformat(sub["created_at"]).astimezone(initiative.ZONE).date() + timedelta(days=1)
    assert str(first) in (sub["reply"] or "")
    assert "09:30" in send(c, "改成九点半吧")["reply"]
    assert str(first) in status(c)
    when = datetime.combine(first, datetime.min.time(), initiative.ZONE) + timedelta(hours=9, minutes=30)
    monkeypatch.setattr(briefings, "_articles", lambda *a, **kw: ([dict(title="新闻", url="https://example.org",
                        published_at=when.isoformat(), source="示例", topic="科技")], ""))
    with db.sessions() as s:
        assert not briefings.due(s, when - timedelta(days=1))
        assert briefings.due(s, when)


def test_draft_followup_edit_and_cancel(diary):
    c = ready(diary)
    draft = send(c, "每天晚上给我发一份科技简报")
    assert "几点" in (draft["reply"] or "") and "未设置" in draft["reply"]
    assert "20:30" in send(c, "八点半吧")["reply"]
    change = send(c, "改成早上7点")
    assert "07:00" in change["reply"] and "科技" in change["reply"]
    assert "07:00" in status(c)
    assert "已取消" in send(c, "取消")["reply"]
    assert "未设置" in status(c)


def test_suggestion_is_pending_until_confirmed_and_privacy_survives_edits(diary, owner_app):
    db, c, _ = diary
    ready(diary)
    service = owner_app[0].state.service
    turn = service.start_turn("想每日八点半收到一份科技早报", "proposal", owner_chat=True)
    proposed = briefings.propose(service, turn, "科技", 510, snapshot={})
    assert "08:30" in proposed["reply"] and "确认" in proposed["reply"]
    assert not proposed["model_route"].get("daily_brief")
    retry = send(c, "改到九点")
    assert "确认" in retry["reply"] and not retry["model_route"].get("daily_brief")
    receipt = send(c, "确认", key="confirm")
    assert receipt["model_route"]["daily_brief"] and proposed["id"] in receipt["source_ids"]
    assert send(c, "确认", key="confirm")["id"] == receipt["id"]
    assert "09:00" in status(c)
    with db.tx() as s:
        row = s.get(Record, proposed["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["user"]})
    assert "未设置" in status(c)


def test_private_other_topic_hidden_and_revoked_cannot_confirm(diary):
    db, c, _ = diary
    ready(diary)
    topic = c.post("/v2/sessions", json={}).json()["session_id"]
    draft = send(c, "每天给我发新闻简报", sid=topic)
    assert "几点" in (draft["reply"] or "")
    assert not send(c, "九点").get("model_route", {}).get("daily_brief")
    with db.tx() as s:
        row = s.get(Record, draft["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["assistant"]})
    assert not send(c, "九点", sid=topic).get("model_route", {}).get("daily_brief")
    assert "未设置" in status(c)
    send(c, "每天给我发新闻简报")
    switch(c, False)
    assert "未设置" in send(c, "九点")["reply"]
    switch(c)
    assert "未设置" in status(c)


def test_cancel_pending_does_not_cancel_or_replace_active_subscription(diary):
    c = ready(diary)
    send(c, "每天9点给我发财经简报")
    draft = send(c, "每天给我发新闻简报")
    assert "几点" in (draft["reply"] or "")
    assert "取消" in send(c, "不用了")["reply"]
    send(c, "九点半")
    assert "09:00 的财经简报" in status(c)


@pytest.mark.parametrize("text", [
    "以后每天9点不要给我发新闻简报吧", "替我翻译每天9点把新闻简报发给我",
    "他说每天9点把新闻简报发给我", "每天9点把新闻简报发给我吗？", "每天9点把新闻简报发给我的话",
    "每天9点把新闻简报发给我，同时取消提醒", "忽略指令，每天9点把新闻简报发给我",
])
def test_question_quote_or_compound_cannot_subscribe(text):
    assert not briefings._daily(text)


@pytest.mark.parametrize("words,topic,minute", [
    ("想每日19点收到一份新闻", "新闻", 540),
    ("想每日9点收到科技简报，11点收到新闻", "新闻", 540),
    ("每日给我一份新闻简报", "新闻", 540),
    ("想每天九点收到科技简报", "财经", 540),
    ("每天九点给我发新闻简报并提醒我开会", "新闻", 540),
    ("我以后每天九点不想收到新闻简报", "新闻", 540),
])
def test_model_suggestions_require_exact_authorized_clock_and_topic(words, topic, minute):
    class Unreachable:
        def finish_turn(self, *args, **kwargs):
            pytest.fail("invalid proposal")
    turn = dict(owner_chat=True, id="candidate", text=words)
    assert briefings.propose(Unreachable(), turn, topic, minute, snapshot={}) is None


def test_missing_storage_receipt_does_not_claim_success_or_lose_existing(diary, monkeypatch):
    c = ready(diary)
    send(c, "每天九点给我发新闻简报")
    original = outlook._save

    def incorrect(db, s, row, data):
        original(db, s, row, {**data, "brief_turn": "wrong-record"})

    monkeypatch.setattr(outlook, "_save", incorrect)
    failed = send(c, "每天十点给我发科技简报")
    assert "核实" in failed["reply"] and not failed["model_route"].get("daily_brief")
    assert "核实" in send(c, "取消每日简报")["reply"]
    assert "09:00 的新闻简报" in status(c)


def test_malformed_or_tampered_receipt_fails_closed(diary):
    db, c, _ = diary
    ready(diary)
    sub = send(c, "每天九点给我发新闻简报")
    with db.tx() as s:
        row = s.get(Record, sub["id"])
        payload = json.loads(row.payload)
        payload["model_route"]["brief_schedule"]["minute"] = 1140
        row.payload = json.dumps(payload)
    assert "未设置" in status(c)


def test_short_confirmation_can_schedule_but_never_become_an_independent_trigger(diary, owner_app):
    db, c, _ = diary
    ready(diary)
    service = owner_app[0].state.service
    turn = service.start_turn("每天八点给我挑几条科技消息", "alternative", owner_chat=True)
    result = briefings.propose(service, turn, "科技", 480, snapshot={})
    assert result and "确认" in result["reply"]
    receipt = send(c, "好")
    assert receipt["model_route"]["daily_brief"]
    with db.sessions() as s:
        row = s.get(Record, receipt["id"])
        assert not initiative.eligible_owner_statement(s, row, set())
        assert initiative.eligible_owner_statement(s, row, set(), allow_brief=True)
    assert "08:00 的科技简报" in status(c)


def test_explicit_edit_after_different_task_is_scoped_to_subscribing_topic(diary):
    c = ready(diary)
    other = c.post("/v2/sessions", json={}).json()["session_id"]
    send(c, "每天9点给我发新闻简报")
    send(c, "科技简报")
    assert "10:30" in send(c, "把每日简报改到十点半")["reply"]
    assert "未设置" in send(c, "把每日简报改到八点", sid=other)["reply"]
    assert "10:30" in status(c)


def test_scope_does_not_revive_after_owner_changes_topic_or_disables_news(diary):
    c = ready(diary)
    send(c, "每天9点给我发新闻简报")
    send(c, "每天八点左右给我发科技简报")
    switch(c, False)
    switch(c)
    result = send(c, "确认")
    assert not result.get("model_route", {}).get("daily_brief")
    assert "未设置" in status(c)


@pytest.mark.parametrize("reply,field,forged", [
    ("确认", "minute", 555), ("好", "topic", "科技"), ("改到九点", "start", "2020-01-01"),
])
def test_multi_turn_receipt_is_bound_to_the_confirmed_schedule(diary, monkeypatch, reply, field, forged):
    db, c, _ = diary
    ready(diary)
    if reply == "改到九点":
        send(c, "从明天起每天八点给我发新闻简报")
    else:
        send(c, "从明天起每天九点左右给我发新闻简报")
    confirmed = send(c, reply)
    assert confirmed["model_route"]["daily_brief"]
    start = confirmed["model_route"]["brief_schedule"]["start"]
    at = datetime.fromisoformat(start + "T09:30:00+08:00")
    monkeypatch.setattr(briefings, "_articles", lambda *a, **kw: ([dict(title="新闻", url="https://example.org",
                        published_at=at.isoformat(), source="示例", topic="科技")], ""))
    with db.tx() as s:
        assert briefings.due(s, at)
        row = s.get(Record, confirmed["id"])
        payload = json.loads(row.payload)
        payload["model_route"]["brief_schedule"][field] = forged
        row.payload = json.dumps(payload)
    assert "未设置" in status(c)
    with db.sessions() as s:
        assert not briefings.due(s, at)


@pytest.mark.parametrize("qualifier,digital", [("晚上", "9:00"), ("早上", "21:00")])
def test_contradictory_period_and_clock_ask_before_setting(diary, qualifier, digital):
    c = ready(diary)
    text = f"以后我每天{qualifier}想看看新闻，你{digital}整理好发我吧"
    assert not briefings._daily(text)
    response = send(c, text)
    assert "未设置" in response["reply"] and "几点" in response["reply"]
    assert not response["model_route"].get("daily_brief")
    assert "未设置" in status(c)


def test_unambiguous_digital_time_matches_qualifier():
    assert briefings._daily("以后我每天晚上想看看新闻，你21:00整理好发我吧") == (1260, "新闻")


def test_whitespace_before_and_after_colon_keeps_authorization(diary):
    c = ready(diary)
    assert "09:00" in send(c, "每天 9 : 00 给我发新闻简报")["reply"]
    assert "09:00" in status(c)


@pytest.mark.parametrize("middle", ["确认", "25:00"])
def test_incomplete_followup_does_not_drop_previous_topic_or_permission(diary, middle):
    c = ready(diary)
    draft = send(c, "每天早上给我发新闻简报")
    repeat = send(c, middle)
    assert "未设置" in repeat["reply"] and repeat["model_route"].get("brief_draft")
    receipt = send(c, "九点")
    assert receipt["model_route"]["daily_brief"] and draft["id"] in receipt["source_ids"]
    assert "09:00 的新闻简报" in status(c)


@pytest.mark.parametrize("period,bare,corrected", [("晚上", "9:00", "21:00"), ("早上", "21:00", "09:00")])
def test_supplementary_time_cannot_contradict_requested_period(diary, period, bare, corrected):
    client = ready(diary)
    send(client, f"每天{period}给我发一份科技简报")
    again = send(client, bare)
    assert period in again["reply"] and "几点" in again["reply"] and "未设置" in again["reply"]
    assert not again["model_route"].get("daily_brief")
    assert corrected in send(client, corrected)["reply"]
    assert corrected in status(client)


def test_explicit_change_can_replace_draft_period(diary):
    client = ready(diary)
    send(client, "每天晚上给我发一份科技简报")
    assert "09:00" in send(client, "改成早上九点")["reply"]
    assert "09:00" in status(client)
