"""Cross-surface lifecycle, owner boundaries and calendar regressions."""
from datetime import datetime, timedelta, timezone

import pytest

from fairy.store import Record
from tests.test_chat_todos import dispatch_at, history, respond, send


def post(client, path, body, key="new", **headers):
    return client.post("/v2/" + path, json=body, headers={"Idempotency-Key": key, **headers})


def card(client):
    only, = client.get("/v2/cards").raise_for_status().json()
    return only


def receipt(client, turn):
    return client.get(f"/v2/turns/{turn['id']}/receipt").raise_for_status().json()["execution"]["status"]


def test_private_note_archival_history_and_context(owner_app):
    app, client = owner_app
    note = send(client, "便签：灯泡型号是 E27。")
    assert receipt(client, note) == "note_created"
    assert history(client)[-1]["card_reminder"]["text"] == "灯泡型号是 E27。"
    assert "E27" in send(client, "查看便签")["reply"]
    assert "E27" not in str(app.state.service.model_context("你好", recalled=[]))
    original = card(client)
    assert respond(client, original, "snooze", minutes=5).status_code == 422
    done = respond(client, original, "acknowledge", "once").raise_for_status().json()
    assert done["status"] == "completed" and done["text"] == original["text"]
    assert respond(client, original, "acknowledge", "once").json() == done
    assert respond(client, original, "cancel").status_code == 409
    assert "E27" not in send(client, "查看便签")["reply"]


def test_approval_receipt_is_bound_does_not_expose_digest_and_replay_is_current(owner_app):
    _, client = owner_app
    saved = send(client, "等我确认后再保存笔记：领票凭证")
    pending, = client.get("/v2/approvals").json()
    assert receipt(client, saved) == "approval_proposed"
    link = history(client)[-1]["card_reminder"]
    assert link["approval_id"] == pending["id"] and link["state"] == "proposed"
    assert "digest" not in link and "digest" not in saved["reminder"]
    assert not client.get("/v2/notes").json()
    request = {"title": "复核", "text": "路线"}
    original = post(client, "approvals", request).json()
    choice = {"revision": 1, "action_digest": original["digest"], "choice": "reject"}
    result = post(client, "approvals/" + original["id"] + "/choices", choice, "reject").json()
    assert post(client, "approvals", request).json() == result
    assert not client.get("/v2/notes").json()


def test_device_cannot_approve_or_change_owner_cards_or_templates(owner_app):
    _, client = owner_app
    device = post(client, "devices", {"name": "旧平板"}, "pair").json()
    pending = post(client, "approvals", {"title": "复核", "text": "路线"}).json()
    body = {"choice": "allow_once", "revision": 1, "action_digest": pending["digest"]}
    headers = {"Authorization": "Bearer " + device["token"]}
    for path in ("cards", "approvals", "notes"):
        assert client.get("/v2/" + path, headers=headers).status_code == 403
    for path, value in [("approvals/" + pending["id"] + "/choices", body),
                        ("approvals", {"title": "提案", "text": "正文"}),
                        ("card-templates", {"title": "模板", "subtype": "note", "field_labels": ["标题"]}),
                        ("cards", {"title": "便笺", "text": "正文"})]:
        assert post(client, path, value, "paired", **headers).status_code == 403
    assert not client.get("/v2/notes").json()


@pytest.mark.parametrize("body", [
    {"subtype": "anniversary"}, {"subtype": "reminder"},
    {"subtype": "todo", "repeat_yearly": True},
    {"subtype": "anniversary", "remind_at": "2032-01-02T12:00:00Z", "timezone": "Mars/Invalid"},
    {"subtype": "anniversary", "remind_at": "2032-01-02T12:00:00Z", "repeat_yearly": "false"},
    {"subtype": "note", "title": "   "},
])
def test_bad_card_never_committed(owner_app, body):
    _, client = owner_app
    assert post(client, "cards", {"title": "样例", "text": "正文", **body}).status_code == 422
    assert not client.get("/v2/cards").json()


def test_anniversary_rolls_without_early_duplicate_or_stale_ack(owner_app, monkeypatch):
    app, client = owner_app
    saved = send(client, "帮我设置纪念日：每年2月29日上午十点，第一次旅行")
    assert receipt(client, saved) == "anniversary_created"
    original = card(client)
    first = datetime.fromisoformat(original["remind_at"])
    second = first.replace(year=first.year + 4)
    assert respond(client, original, "acknowledge").status_code == 409
    assert dispatch_at(app, monkeypatch, first - timedelta(seconds=1)) == []
    assert dispatch_at(app, monkeypatch, first) == [original["id"]]
    delivered = card(client)
    assert delivered["next_remind_at"] == second.isoformat() and delivered["due_turn_id"]
    assert str(second.year) in send(client, "查看纪念日")["reply"]
    assert "第一次旅行" in send(client, "下一个提醒是什么")["reply"]
    assert dispatch_at(app, monkeypatch, second) == [original["id"]]
    again = card(client)
    assert again["due_turn_id"] != delivered["due_turn_id"]
    assert dispatch_at(app, monkeypatch, second) == []
    assert respond(client, delivered, "acknowledge").status_code == 409
    future = respond(client, again, "acknowledge").raise_for_status().json()
    assert future["status"] == "active" and future["remind_at"] == again["next_remind_at"]
    assert future["acknowledged_turn_id"] == again["due_turn_id"] and not future.get("reminded_at")
    assert sum(bool(m["card_reminder"]) for m in history(client)) == 1
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(future["remind_at"])) == [future["id"]]
    assert respond(client, card(client), "cancel").json()["status"] == "cancelled"


def test_one_time_anniversary_acknowledges_once(owner_app, monkeypatch):
    app, client = owner_app
    due = datetime.now(timezone.utc) + timedelta(days=1)
    created = post(client, "cards", {"subtype": "anniversary", "title": "相遇", "text": "旅行",
                                     "remind_at": due.isoformat()}).raise_for_status().json()
    assert dispatch_at(app, monkeypatch, due) == [created["id"]]
    assert respond(client, created, "snooze", minutes=15).status_code == 422
    assert respond(client, created, "acknowledge").json()["status"] == "completed"
    assert dispatch_at(app, monkeypatch, due + timedelta(days=370)) == []


def test_corrupt_legacy_schedule_does_not_block_another_alert_or_query(owner_app, monkeypatch):
    app, client = owner_app
    with app.state.db.tx() as s:
        legacy = app.state.db.add(s, "owner", "card", {"subtype": "reminder", "title": "旧版", "remind_at": "bad"})
        assert isinstance(legacy, Record)
    reminder = send(client, "明天下午三点提醒我交资料")["reminder"]
    assert "交资料" in send(client, "下一个提醒是什么")["reply"]
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(reminder["remind_at"])) == [reminder["card_id"]]


def test_clear_first_person_commitment_and_follow_up(owner_app):
    _, client = owner_app
    item = send(client, "我明天下午三点得去交报告。")
    assert item["reminder"]["subtype"] == "todo" and "15:00" in item["reminder"]["remind_at"]
    assert card(client)["title"] == "去交报告"
    assert send(client, "我得记得带充电器")["reminder"]["remind_at"] is None
    assert send(client, "明早八点提醒我")["reminder"]["state"] == "rescheduled"
    assert len(client.get("/v2/cards").json()) == 2


@pytest.mark.parametrize("words", [
    "我明天下午三点得去交报告吗？", "她说我明天下午三点得去交报告", "我明天下午三点得去交报告，不过别提醒我",
    "我明天下午三点得去交报告这句话怎么翻译", "我得记得不要迟到吗", "我明天下午三点可能得去交报告",
])
def test_no_card_from_quotes_negations_or_uncertainty(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert not client.get("/v2/cards").json() and not client.get("/v2/approvals").json()


def test_approved_note_becomes_one_archivable_card_and_one_search_hit(owner_app):
    _, client = owner_app
    original = post(client, "approvals", {"title": "凭证", "text": "行李存放在 A19"}).json()
    path = "approvals/" + original["id"] + "/choices"
    choice = {"revision": 1, "action_digest": original["digest"], "choice": "allow_once"}
    confirmed = post(client, path, choice, "once").raise_for_status().json()
    assert post(client, path, choice, "once").json() == confirmed
    saved, = client.get("/v2/notes").json()
    new = card(client)
    assert saved["card_id"] == new["id"] and new["source_ids"] == [saved["id"]]
    assert new["text"] == saved["text"] and not new["action_authority"]
    assert send(client, "查看便签")["reply"].count("A19") == 1
    respond(client, new, "acknowledge").raise_for_status()
    assert "A19" not in send(client, "查看便签")["reply"]


def test_autonomous_note_or_proposal_without_magic_card_words(owner_app):
    _, client = owner_app
    direct = send(client, "帮我记一下，车停在负二层西区。")
    assert receipt(client, direct) == "note_created" and card(client)["text"] == "车停在负二层西区。"
    ask = send(client, "这条先给我确认再保存，快递柜在北门")
    assert receipt(client, ask) == "approval_proposed"
    assert not client.get("/v2/notes").json() and card(client)["text"].startswith("车停")


def test_annual_clock_keeps_original_time_after_dst_gap():
    from fairy.card_schedule import next_yearly

    zone = "America/New_York"
    anchor = datetime.fromisoformat("2024-03-09T02:30:00-05:00")
    # Missing local time on March 9 in 2025. The following year returns to 02:30.
    second = next_yearly(anchor, zone, anchor)
    assert second == "2025-03-09T03:30:00-04:00"
    assert next_yearly(anchor, zone, datetime.fromisoformat(second)) == "2026-03-09T02:30:00-04:00"


def test_new_anniversary_does_not_also_start_a_separate_conversation():
    from tests.test_initiative import NOW, chat
    from fairy import initiative
    from fairy.store import Store
    from tests.db import postgres_url

    db = Store(postgres_url())
    with db.tx() as s:
        topic = db.add(s, "owner", "chat_session", {"title": "练琴"})
        db.add(s, "owner", "card", {"subtype": "anniversary", "title": "开始练琴",
               "remind_at": (NOW - timedelta(minutes=10)).isoformat(), "repeat_yearly": False})
    chat((initiative, db, topic.id), words="我今天练琴了", hours=5)
    initiative.set_preferences(db, enabled=True)
    assert not initiative.publish_due(db, NOW)
