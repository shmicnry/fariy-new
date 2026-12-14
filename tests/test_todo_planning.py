"""Voluntary task planning must remain distinct from requested due-time delivery."""
import json
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from fairy import initiative
from fairy.contact_voice import LocalVoice
from fairy.store import Record
from tests.test_chat_todos import dispatch_at, history, respond, send
from tests.test_home import setup


@pytest.fixture
def planner(owner_app):
    app, client = owner_app
    initiative.set_preferences(app.state.db, enabled=True, contact_mode="adaptive")
    return app, client


def schedule(client, *tasks, sid=None):
    turns = [send(client, f"待办，明天{task}", sid=sid) for task in tasks]
    first = datetime.fromisoformat(turns[0]["reminder"]["remind_at"]).astimezone(timezone.utc)
    return first, turns


def test_morning_plan_no_early_card_same_topic_only_once(planner, monkeypatch):
    app, client = planner
    db = app.state.db
    other = client.post("/v2/sessions", json={}).json()["session_id"]
    schedule(client, "下午一点整理唱片", sid=other)
    at, originals = schedule(client, "上午十点交报告", "下午两点取快递")
    now = at - timedelta(hours=1)
    before = client.get("/v2/cards").json()
    with ThreadPoolExecutor(2) as workers:
        ids = list(workers.map(lambda _: initiative.publish_due(db, now), range(2)))
    assert sum(bool(i) for i in ids) == 1
    item, = initiative.feed(db)
    assert item["trigger"] == "todo_plan" and item["session_id"] == "legacy"
    assert "2 项" in item["message"] and "10:00" in item["message"]
    with db.sessions() as s:
        data = json.loads(s.get(Record, item["turn_id"]).payload)
        assert not data.get("reminder")
        assert all(row["id"] in data["source_ids"] for row in originals)
        assert "唱片" not in str(data) and "交报告" not in str(data)
        assert initiative.deliverable(s, item["turn_id"], now=now)
    assert client.get("/v2/cards").json() == before
    assert not dispatch_at(app, monkeypatch, now)
    assert dispatch_at(app, monkeypatch, at) == [originals[0]["reminder"]["card_id"]]


def test_followup_checks_delivery_age_and_updates_no_cards(planner, monkeypatch):
    app, client = planner
    db = app.state.db
    at, _ = schedule(client, "上午九点交报告", "上午九点取快递")
    late = at + timedelta(hours=1)
    assert not initiative.publish_due(db, late)
    assert len(dispatch_at(app, monkeypatch, late)) == 2
    before = client.get("/v2/cards").json()
    assert not initiative.publish_due(db, late + timedelta(minutes=119))
    now = late + timedelta(hours=2)
    contact = initiative.publish_due(db, now)
    assert contact and not initiative.publish_due(db, now + timedelta(hours=1))
    item, = initiative.feed(db)
    assert item["trigger"] == "todo_followup"
    assert "交报告" not in item["message"] and "取快递" not in item["message"]
    with db.sessions() as s:
        data = json.loads(s.get(Record, contact).payload)
        assert data["reminder"]["state"] == "list"
        assert data["reminder"]["text"] == item["message"]
        assert {row["card_id"] for row in data["reminder"]["items"]} == {row["id"] for row in before}
        assert initiative.deliverable(s, contact, now=now)
    assert history(client)[-1]["card_reminder"]["text"] == item["message"]
    assert client.get("/v2/turns").json()[-1]["reminder"]["text"] == item["message"]
    assert client.get("/v2/cards").json() == before
    respond(client, before[0], "complete").raise_for_status()
    with db.sessions() as s:
        assert not initiative.deliverable(s, contact, now=now)
    assert not app.state.service.list("model_invocation")
    assert "交报告" not in str(app.state.service.list("initiative_attempt"))


def test_distinct_later_priority_task_can_prompt_after_return_but_not_repeat_previous_one(planner, monkeypatch):
    app, client = planner
    db, service = app.state.db, app.state.service
    at, _ = schedule(client, "上午九点重要答辩", "下午一点紧急报价")
    assert dispatch_at(app, monkeypatch, at)
    assert initiative.publish_due(db, at + timedelta(hours=2))
    result = service.start_turn("回来了，下午继续", "returned", owner_chat=True)
    service.finish_turn(result["id"], text="好。")
    with db.tx() as s:
        returned = s.get(Record, result["id"])
        returned.created_at = (at + timedelta(hours=3)).isoformat()
        returned.payload = json.dumps({**json.loads(returned.payload), "finished_at": returned.created_at})
    assert dispatch_at(app, monkeypatch, at + timedelta(hours=4))
    assert not initiative.publish_due(db, at + timedelta(hours=5, minutes=5))
    later = initiative.publish_due(db, at + timedelta(hours=6))
    assert later
    with db.sessions() as s:
        prompt = json.loads(s.get(Record, later).payload)
        item, = prompt["reminder"]["items"]
        assert item["title"] == "紧急报价"


def test_bulk_followup_orders_explicit_priority_and_hides_with_source(planner, monkeypatch):
    app, client = planner
    db = app.state.db
    source = send(client, "帮我记三条待办，明天上午九点交报告、紧急报价、整理资料")
    first = client.get("/v2/cards").json()[0]
    at = datetime.fromisoformat(first["remind_at"]).astimezone(timezone.utc)
    assert len(dispatch_at(app, monkeypatch, at)) == 3
    now = at + timedelta(hours=3)
    contact = initiative.publish_due(db, now)
    assert contact
    group = history(client)[-1]["card_reminder"]["items"]
    assert [item["title"] for item in group] == ["紧急报价", "交报告", "整理资料"]
    client.delete(f"/v2/sessions/legacy/messages/{source['id']}-assistant").raise_for_status()
    assert not initiative.feed(db)
    assert all(message["turn_id"] != contact for message in history(client))


@pytest.mark.parametrize("change", ["ordinary", "important", "cancel", "done", "snooze", "hidden", "hidden_due",
                                     "suppressed", "sensitive", "quiet", "paused", "disabled", "different_topic"])
def test_only_visible_important_unfinished_singleton_can_prompt(planner, monkeypatch, change):
    app, client = planner
    db = app.state.db
    title = {"ordinary": "交报告", "sensitive": "重要病历归档"}.get(change, "重要报告提交")
    at, (original,) = schedule(client, "上午十点" + title)
    assert dispatch_at(app, monkeypatch, at)
    card, = client.get("/v2/cards").json()
    now = at + timedelta(hours=3)
    if change == "cancel":
        respond(client, card, "cancel").raise_for_status()
    elif change == "done":
        respond(client, card, "complete").raise_for_status()
    elif change == "snooze":
        respond(client, card, "snooze", minutes=60).raise_for_status()
    elif change == "hidden":
        client.delete(f"/v2/sessions/legacy/messages/{original['id']}-user").raise_for_status()
    elif change == "hidden_due":
        client.delete(f"/v2/sessions/legacy/messages/{card['due_turn_id']}-assistant").raise_for_status()
    elif change == "suppressed":
        with db.tx() as s:
            app.state.service.bump_policy(s, [original["evidence_id"]])
    elif change == "quiet":
        initiative.set_preferences(db, quiet_start="12:00", quiet_end="15:00")
    elif change == "paused":
        initiative.snooze_today(db, now=now)
    elif change == "disabled":
        initiative.set_preferences(db, enabled=False)
    elif change == "different_topic":
        other = client.post("/v2/sessions", json={}).json()["session_id"]
        schedule(client, "上午九点办其他事", sid=other)
    assert bool(initiative.publish_due(db, now)) is (change == "important")
    assert not initiative.publish_due(db, now + timedelta(minutes=1))


@pytest.mark.parametrize("change", ["unchanged", "completed", "deferred"])
def test_optional_local_choice_gets_signals_only_and_rechecks_on_return(planner, monkeypatch, change):
    app, client = planner
    db = app.state.db
    setup(client, autonomous=True, local_choice=True, activities=["read"])
    with db.tx() as s:
        row = s.scalar(select(Record).where(Record.kind == "model_config"))
        row.payload = json.dumps({**json.loads(row.payload), "ollama_model": "test-local"})
    at, _ = schedule(client, "上午九点重要答辩")
    assert dispatch_at(app, monkeypatch, at)
    now = at + timedelta(hours=3)
    card, = client.get("/v2/cards").json()
    jobs = []

    def submit(fn, url, model, signals):
        assert "答辩" not in str(signals) and card["id"] not in str(signals)
        jobs.append(Future())
        return jobs[-1]

    voice = LocalVoice(submit)
    assert not initiative.publish_due(db, now, voice) and len(jobs) == 1
    if change == "completed":
        respond(client, card, "complete").raise_for_status()
    jobs[0].set_result((change != "deferred", ""))
    assert bool(initiative.publish_due(db, now + timedelta(minutes=1), voice)) is (change == "unchanged")
    assert not initiative.publish_due(db, now + timedelta(minutes=2), voice)
    assert len(jobs) == 1
