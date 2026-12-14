"""Owner conversational commands for notes, anniversaries and note-only approvals."""

from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from tests.test_chat_todos import send


def spoken(client, phrase):
    return client.post("/v2/turns", headers={"Idempotency-Key": str(uuid4())},
                       json={"text": phrase, "asr_text": phrase, "media_type": "audio",
                             "media_ref": "voice-example.m4a", "routing": "local_only"}).raise_for_status().json()


def test_note_is_a_private_card_not_a_reminder_or_memory(owner_app):
    _, client = owner_app
    body = "充电器在书桌上，线在第 2 层。"
    words = "Fairy，帮我记一张便笺：" + body
    saved = send(client, words, "note-one")
    assert saved["reminder"]["subtype"] == "note"
    assert send(client, words, "note-one")["id"] == saved["id"]
    card, = client.get("/v2/cards").json()
    assert card["text"] == body and not card.get("remind_at") and not card["action_authority"]
    assert not saved.get("memory_proposal_ids")
    assert send(client, "改到明天下午三点").get("reminder") is None
    assert "充电器" in send(client, "帮我看看最近的便签")["reply"]
    assert not client.get("/v2/approvals").json()


def test_spoken_note_and_explicit_suffix_command(owner_app):
    _, client = owner_app
    a = spoken(client, "Fairy，麻烦你帮我记个便签，牛奶在冰箱里。")
    assert a.get("reminder", {}).get("subtype") == "note"
    b = send(client, "帮我把会议室在三楼记成一条笔记")
    assert b["reminder"]["subtype"] == "note"
    assert {card["text"] for card in client.get("/v2/cards").json()} == {"牛奶在冰箱里。", "会议室在三楼"}


def test_approval_is_not_a_saved_note_until_owner_taps_allow_once(owner_app):
    _, client = owner_app
    words = "等我确认后再保存笔记：带上纸质资料"
    proposal = send(client, words, "approval")
    assert "确认" in proposal["reply"]
    assert send(client, words, "approval")["id"] == proposal["id"]
    approval, = client.get("/v2/approvals").json()
    assert approval["action"] == "save_note" and approval["text"] == "带上纸质资料"
    assert not client.get("/v2/notes").json() and not client.get("/v2/cards").json()
    assert "纸质资料" in send(client, "我有哪些待确认事项？")["reply"]
    send(client, "确认")
    assert not client.get("/v2/notes").json()
    client.post(f"/v2/approvals/{approval['id']}/choices", headers={"Idempotency-Key": "approve"},
                json={"choice": "allow_once", "action_digest": approval["digest"],
                      "revision": approval["revision"]}).raise_for_status()
    assert "纸质资料" not in send(client, "看看待确认")["reply"]
    assert "纸质资料" in send(client, "查一下我的笔记")["reply"]


def test_spoken_confirmation_requires_the_narrow_save_note_action(owner_app):
    _, client = owner_app
    spoken(client, "帮我发张事项确认卡，保存便签，订好酒店后留发票。")
    approval, = client.get("/v2/approvals").json()
    assert approval["action"] == "save_note" and approval["text"].startswith("订好酒店")
    declined = send(client, "事项确认：替我发送微信")
    assert "保存" in declined["reply"] and len(client.get("/v2/approvals").json()) == 1


def test_annual_birthday_and_one_time_anniversary_use_local_clock(owner_app):
    _, client = owner_app
    client.headers["X-Fairy-Timezone"] = "Asia/Tokyo"
    first = spoken(client, "帮我记一下妈妈的生日，五月二十号。")
    assert first["reminder"]["title"] == "妈妈的生日" and "09:00" in first["reply"]
    card, = client.get("/v2/cards").json()
    assert card["subtype"] == "anniversary" and card["repeat_yearly"] and card["timezone"] == "Asia/Tokyo"
    due = datetime.fromisoformat(card["remind_at"])
    assert (due.month, due.day, due.hour) == (5, 20, 9) and due.utcoffset() == timedelta(hours=9)
    assert due > datetime.fromisoformat(first["created_at"])
    one = send(client, "添加一个纪念日，明天下午三点是新家入住日")
    assert one["reminder"]["repeat_yearly"] is False
    instant = datetime.fromisoformat(one["created_at"]).astimezone(ZoneInfo("Asia/Tokyo"))
    due = datetime.fromisoformat(one["reminder"]["remind_at"])
    assert due.date() == instant.date() + timedelta(days=1) and due.hour == 15
    reply = send(client, "我的纪念日有哪些？")["reply"]
    assert "新家入住日" in reply and "妈妈的生日" in reply and "每年" in reply


def test_explicit_annual_schedule_skips_invalid_leap_dates(owner_app):
    _, client = owner_app
    saved = send(client, "帮我设置纪念日：每年2月29日上午十点，第一次旅行")
    receipt = saved["reminder"]
    assert receipt["repeat_yearly"] and receipt["title"] == "第一次旅行"
    assert "-02-29T10:00" in receipt["remind_at"]


def test_ambiguous_anniversary_keeps_title_and_topic_until_time_is_clear(owner_app):
    _, client = owner_app
    draft = send(client, "帮我记个纪念日，毕业旅行")
    assert draft["reminder"]["state"] == "pending" and not client.get("/v2/cards").json()
    sid = client.post("/v2/sessions", json={}).json()["session_id"]
    assert not send(client, "明天上午十点", sid=sid).get("reminder")
    ambiguous = send(client, "明天三点")
    assert ambiguous["reminder"]["state"] == "pending" and "上午" in ambiguous["reply"]
    final = send(client, "下午")["reminder"]
    assert final["subtype"] == "anniversary" and final["title"] == "毕业旅行"
    assert "15:00" in final["remind_at"] and len(client.get("/v2/cards").json()) == 1


def test_invalid_calendar_days_no_silent_defaults_or_misrouted_followups(owner_app):
    _, client = owner_app
    for words in ["记个纪念日，2月30日搬家", "帮我记一下爸爸生日，农历八月十五",
                  "设置纪念日，明天下午毕业典礼"]:
        result = send(client, words)
        assert result.get("reminder", {}).get("state") == "pending"
        assert send(client, "算了")["reminder"]["state"] == "cancelled"
    assert not client.get("/v2/cards").json()


@pytest.mark.parametrize("words", [
    "别给我记便签，买牛奶", "我刚刚说的是“帮我记张便签，买菜”", "翻译：添加纪念日，8月1日毕业",
    "帮我记个待确认事项是什么意思", "不要创建纪念日，1月1日", "我妈妈生日是七月一日",
    "帮我记个纪念日，明天聚会，不用提醒我", "你能记便签吗", "请不要等我确认后再保存便签：买菜",
    "创建便签是什么意思", "如果我说帮我记个便签会发生什么", "设置生日提醒怎么说",
])
def test_negative_quoted_ambiguous_or_hypothetical_requests_have_no_side_effects(owner_app, words):
    _, client = owner_app
    send(client, words)
    assert not client.get("/v2/cards").json()
    assert not client.get("/v2/approvals").json()


def test_card_inquiry_names_all_supported_types_without_creating_one(owner_app):
    _, client = owner_app
    for words in ("你支持哪些卡片", "你能记便笺吗", "纪念日怎么设置", "你可以创建事项确认卡吗"):
        turn = send(client, words)
        assert turn.get("model_route", {}).get("provider") == "capabilities", words
        assert all(word in turn["reply"] for word in ("便笺", "纪念日", "确认", "待办", "提醒"))
    assert not client.get("/v2/cards").json() and not client.get("/v2/approvals").json()


def test_notes_and_approvals_are_distinct_even_without_speech_punctuation():
    from fairy.chat_cards import note_command
    assert note_command("帮我记个便签买菜") == ("note", "买菜")
    assert note_command("待确认：保存笔记，地铁换乘路线") == ("approval", "地铁换乘路线")
    assert note_command("帮我记一下妈妈生日") is None
    assert note_command("你能帮我记个便签吗") is None
    assert note_command("帮我写条便签，买花，等我确认后再保存") == ("approval", "买花")
    assert note_command("先让我确认一下再保存便笺：带资料") == ("approval", "带资料")
    assert note_command("便签：买牛奶，算了，不要记了") is None
    assert note_command("便笺：这个地址还能用吗？") == ("note", "这个地址还能用吗？")


def test_anniversary_commands_do_not_turn_a_cake_errand_into_an_annual_schedule(owner_app):
    _, client = owner_app
    item = send(client, "提醒我明天上午九点买生日蛋糕")["reminder"]
    assert item["subtype"] == "reminder" and not item.get("repeat_yearly")
    first = send(client, "把五月二十号设为我们的纪念日")["reminder"]
    assert first["title"] == "我们的纪念日" and not first["repeat_yearly"]
    birthday = send(client, "爸爸的生日是九月三号，每年提醒我")["reminder"]
    assert birthday["title"] == "爸爸的生日" and birthday["repeat_yearly"]


def test_invalid_legacy_dates_do_not_break_private_card_queries(owner_app):
    app, client = owner_app
    with app.state.db.tx() as session:
        app.state.db.add(session, "owner", "card", {
            "title": "旧数据", "subtype": "anniversary", "remind_at": "bad"})
        app.state.db.add(session, "owner", "approval", {
            "title": "历史请求", "action": "save_note", "expires_at": "bad"})
    send(client, "纪念日：明天第一次见面")
    assert "第一次见面" in send(client, "查纪念日")["reply"]
    assert "历史请求" not in send(client, "查看待确认事项")["reply"]


def test_polite_voice_notes_and_review_requests_preserve_literal_instructions(owner_app):
    _, client = owner_app
    note = spoken(client, "嗯，能帮我写条便签，提醒我明天下午三点买花吗？")
    assert note["reminder"]["subtype"] == "note"
    assert client.get("/v2/cards").json()[0]["text"] == "提醒我明天下午三点买花"
    requested = spoken(client, "请先让我确认一下再保存笔记：明天上午九点给我发消息。")
    assert requested["reminder"]["subtype"] == "approval"
    assert len(client.get("/v2/cards").json()) == len(client.get("/v2/approvals").json()) == 1


def test_annual_repeat_must_follow_an_explicit_one_time_override(owner_app):
    _, client = owner_app
    result = send(client, "帮我记一下妈妈的生日，五月二十号，只提醒这一次")
    assert result["reminder"]["title"] == "妈妈的生日"
    assert result["reminder"]["repeat_yearly"] is False
    assert not send(client, "她说爸爸生日是七月一日，每年提醒我").get("reminder")
    assert not send(client, "如果我说爸爸生日是七月一日，每年提醒我").get("reminder")
    assert len(client.get("/v2/cards").json()) == 1


def test_annual_marker_requires_clear_intent_and_respects_an_explicit_todo(owner_app):
    _, client = owner_app
    for words in ("爸爸生日是九月三号，记得提醒我", "提醒我每年八月十号是相遇纪念日"):
        saved = send(client, words)["reminder"]
        assert saved["subtype"] == "anniversary" and saved["repeat_yearly"]
    task = send(client, "帮我记个待办，明天上午九点提醒我给妈妈过生日")["reminder"]
    assert task["subtype"] == "todo" and not task.get("repeat_yearly")
    assert not send(client, "记个纪念日，明天是搬家纪念日，算了，不记了").get("reminder")
    assert len(client.get("/v2/cards").json()) == 3
