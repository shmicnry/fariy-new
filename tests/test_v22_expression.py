"""Unverified fields can ask a question but can never authorize a write."""
from uuid import uuid4

import pytest

from fairy.expression import Gap
from tests.test_card_voice_choice import send


def test_unseen_fields_are_selected_by_verification_and_never_carry_values():
    names = [uuid4().hex for _ in range(4)]
    checks = dict(zip(names, [True, False, True, False]))
    prompt = Gap.from_checks("unsaved", "清单", checks)
    assert prompt.fields == (names[1], names[3])
    for spoken in (False, True):
        reply = prompt.say(spoken=spoken)
        assert all((label in reply) != valid for label, valid in checks.items())
        assert "还没保存" in reply
    assert prompt.say() != prompt.say(spoken=True)
    assert Gap.from_checks("unsaved", "清单", dict.fromkeys(names, True)) is None
    with pytest.raises(TypeError):
        Gap.from_checks("unsaved", "清单", {"正文": "已经保存"})


@pytest.mark.parametrize("words,missing", [
    ("明天提醒我检查工具箱", ["时间"]),
    ("提醒我明天下午检查工具箱", ["时间"]),
    ("明天三点提醒我检查工具箱", ["时段（上午或下午）"]),
    ("明天25:30提醒我检查工具箱", ["时间"]),
    ("2月30日下午三点提醒我检查工具箱", ["日期"]),
    ("明早叫醒我", ["叫醒时间"]),
    ("待办：明天下午检查工具箱", ["时间"]),
    ("帮我添加一条待办事项", ["待办内容"]),
    ("保存便签：", ["正文"]),
    ("明天下午要交报告，记得提醒我", ["时间"]),
    ("设置一个提醒，明天上午九点", ["提醒内容"]),
    ("明天上午九点检查工具箱，明天25:30交材料，记得提醒我", ["时间"]),
    ("待办：明早九点检查工具箱、明天25:30交材料", ["时间"]),
])
def test_only_missing_fields_appear_in_owner_receipt(owner_app, words, missing):
    app, c = owner_app
    turn = send(c, words)
    gap = turn["model_route"]["gap"]
    assert gap["fields"] == missing
    assert "工具箱" not in str(gap) and "交材料" not in str(gap)
    assert not any(token in turn["reply"] for token in ("已设置", "已创建", "已保存", "比如", "例如"))
    assert not c.get("/v2/cards").json() and not app.state.service.list("model_invocation")


def test_spoken_and_typed_drafts_keep_the_same_facts_and_use_the_previous_period(owner_app):
    app, c = owner_app
    words = "提醒我明天下午检查工具箱"
    typed = send(c, words)
    voice = send(c, words, audio=True)
    assert typed["model_route"]["gap"] == voice["model_route"]["gap"]
    assert typed["reply"] != voice["reply"] and not c.get("/v2/cards").json()
    result = send(c, "三点", audio=True)
    assert result["reminder"]["title"] == "检查工具箱"
    assert "15:00" in result["reply"] and "gap" not in result.get("model_route", {})
    assert len(c.get("/v2/cards").json()) == 1 and not app.state.service.list("model_invocation")


def test_ambiguous_edit_preserves_the_existing_card_and_does_not_claim_it_is_missing(owner_app):
    _, c = owner_app
    send(c, "明天下午三点提醒我检查工具箱")
    before = c.get("/v2/cards").json()
    result = send(c, "改到四点")
    assert result["model_route"]["gap"]["fields"] == ["时段（上午或下午）"]
    assert "还没建卡" not in result["reply"] and "没改" in result["reply"]
    assert c.get("/v2/cards").json() == before


@pytest.mark.parametrize("refusal", ["不要提醒我", "先不设", "别设了", "我不需要提醒"])
def test_refusal_is_not_a_title_for_a_pending_timed_reminder(monkeypatch, refusal):
    from fairy import chat_reminders
    from fairy.growth_chat import _Preview

    pending = dict(id="prior", reminder=dict(state="pending", subtype="reminder", awaiting_title=True,
                   title="", expression="明天下午三点", timezone="Asia/Shanghai"))
    monkeypatch.setattr(chat_reminders, "previous_turn", lambda *a, **kw: pending)
    turn = dict(id="turn", text=refusal, created_at="2030-01-01T10:00:00+08:00")
    result = chat_reminders.finish_chat_reminder(_Preview(), turn)
    assert result["reminder"]["state"] == "cancelled"
    assert result["reminder_draft_id"] == pending["id"]


def test_refine_invalid_date_as_well_as_ambiguous_clock():
    from datetime import datetime
    from fairy.chat_reminders import check_time

    now = datetime.fromisoformat("2030-01-01T10:00:00+08:00")
    due, gap = check_time("2月30日下午", now)
    assert due is None and gap.fields == ("日期", "时间")
    due, gap = check_time("2月30日三点", now)
    assert due is None and gap.fields == ("日期", "时段（上午或下午）")
