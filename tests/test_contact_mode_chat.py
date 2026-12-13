"""Contact questions use owner settings and never pretend to change them."""
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from fairy import chat_capabilities as chat, initiative


PREFS = {
    "enabled": True, "reflection_enabled": True, "share_experiences": True,
    "daily_limit": 2, "weekly_limit": 5, "quiet_start": "21:45", "quiet_end": "09:30",
}


def answer(pause=None, ready=True, **changes):
    return chat.contact_answer({**PREFS, "contact_mode": "adaptive", **changes}, pause, ready)


def test_frequency_and_timing_questions_take_the_owner_capability_route():
    for question in (
        "你主动联系我有次数限制吗？", "你一天能主动找我几次", "你每天最多能主动联系我几次？",
        "主动联系有上限吗", "你多久会主动找我一次？", "你主动联系我的频率是多少？",
        "你能自己决定什么时候来找我吗？", "你可以自己决定什么时候给我发消息吗？",
        "Fairy，你主动来找我是你自己决定的吗？", "你主动找我有时间限制吗？",
        "你自己决定什么时候找我吗？", "你主动联系我还受次数限制吗？",
        "你会按自己的想法主动来找我吗？", "你主动联系我是发自内心的吗？",
        "你一天最多可以主动给我发几条消息？", "主动联系的次数上限是多少？",
        "你主动找我是自愿的吗", "你为什么每天只能主动找我三次", "你主动联系我为啥有限制呢？",
        "为什么每天最多只能主动联系我 3 次？", "主动联系是 Fairy 自愿的吗？",
        "你主动联系我为啥有限制呢，是fairy自愿的吗？",
    ):
        assert chat.feature_inquiry(question) == "initiative", question
    assert chat.mentions_contact("你能自己决定什么时候来找我吗，还是只能按时发消息？")
    assert chat.mentions_contact("主动联系有次数限制吗，明天我们再聊聊")
    assert chat.mentions_contact("主动联系为啥有限制呢，是fairy自愿的吗？")


def test_other_contacts_requests_and_quotes_are_not_status_questions():
    for text in (
        "把主动联系次数上限设为 0", "你自己决定什么时候来找我吧", "主动联系我，不要限制次数",
        "你每天能主动联系我妈几次？", "他主动联系我有次数限制吗？", "你能自己决定什么时候给他发消息吗？",
        "翻译：你一天能主动找我几次？", "你能自己决定什么时候给我打电话吗？", "他问「主动联系有上限吗」",
        "你是自愿的吗？", "这个为啥有限制呢，是fairy自愿的吗", "你为什么每天只能给他发三次消息？",
    ):
        assert chat.feature_inquiry(text) is None, text


def test_adaptive_describes_the_real_decision_inputs_and_guards_without_claiming_sentience():
    reply = answer()
    assert all(word in reply for word in ("已开启", "近期互动", "间隔", "未回复", "普通话题", "重复",
                                          "21:45", "09:30", "锁屏"))
    assert all(word not in reply for word in ("每天最多", "每周最多", "每天一次", "随时", "自由意志", "发自内心"))
    assert "设置" in reply
    assert "跟进" not in answer(reflection_enabled=False)
    assert "后台" in answer(ready=False)
    assert "已关闭" in answer("disabled", enabled=False)
    assert "安静时段" not in answer(quiet_start="09:30")


@pytest.mark.parametrize("reason, wording", [
    ("quiet", "安静时段"), ("snoozed", "暂停"), ("busy", "忙"),
    ("cooldown", "间隔"), ("unanswered", "未回复"),
])
def test_adaptive_status_explains_pauses_and_avoids_inventing_a_quota(reason, wording):
    reply = answer(reason)
    assert "近期互动" in reply and wording in reply
    assert "每天最多" not in reply and "每周最多" not in reply
    assert reply != answer()


def test_busy_signal_is_about_the_owner_and_explains_how_to_resume():
    reply = answer("busy")
    assert "我有空了" in reply and "不打扰" in reply


@pytest.mark.parametrize("period", ["daily", "weekly"])
def test_zero_limit_is_an_explicit_stop_even_when_adaptive(period):
    reply = answer(period, **{period + "_limit": 0})
    assert "上限" in reply and "0" in reply and "不会主动" in reply
    assert "每天最多" not in reply and "每周最多" not in reply


def test_limited_and_legacy_settings_keep_real_limits_and_independent_sharing_switch():
    fixed = answer(contact_mode="limited")
    assert fixed == chat.contact_answer(PREFS, None, True)
    assert "每天最多 2 次" in fixed and "每周最多 5 次" in fixed
    assert "分享" in fixed and "每天最多一次" in fixed
    assert "设置" in fixed and "打扰" in fixed
    assert "每天最多一次" not in answer(contact_mode="limited", share_experiences=False)


def test_switching_mode_updates_live_replies_without_requesting_a_delivery(owner_app, monkeypatch):
    app, client = owner_app
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or datetime(2026, 12, 13, 4, tzinfo=UTC))
    path = "/v2/initiative/preferences"

    def ask(mode):
        saved = client.patch(path, json={"contact_mode": mode}).raise_for_status().json()
        response = client.post("/v2/turns", headers={"Idempotency-Key": str(uuid4())},
                               json={"text": "你主动联系我有次数限制吗？"}).raise_for_status().json()
        assert response["model_route"]["provider"] == "capabilities"
        assert client.get(path).json() == saved
        return response["reply"]

    client.patch(path, json=PREFS).raise_for_status()
    assert "近期互动" in ask("adaptive")
    assert "每天最多 2 次" in ask("limited")
    assert not app.state.service.list("initiative_attempt")
    assert not app.state.service.list("model_invocation")
