"""Cards travel with the committed answer. Preferences never replay its contents."""
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from fairy import initiative
from fairy.store import Record
from tests.test_briefings import SUBSCRIBE, load_news
from tests.test_chat_todos import history, send
from tests.test_outlook import diary
from tests.test_p1 import factory, local, post

TRIP = "做一张卡片：周末出行\n- 带伞\n- 买票\n- 预订酒店"


def feedback(c, turn, action, version=0, key=None, **extra):
    return post(c, f"dynamic-cards/{turn['id']}/feedback",
                dict(action=action, revision=version, **extra), key or str(uuid4()))


def test_literal_and_projection(owner_app):
    _, c = owner_app
    turn = send(c, TRIP, "trip")
    assert turn["reply"] == TRIP.partition("：")[2]
    card = turn["dynamic_card"]
    assert card["version"] == 1 and card["revision"] == 0
    assert card["blocks"][-1]["items"] == ["带伞", "买票", "预订酒店"]
    assert card["actions"] == ["copy", "speak", "share", "favorite", "feedback"]
    assert send(c, TRIP, "trip")["dynamic_card"] == card
    for messages in [history(c), c.get("/v2/conversation/messages").json()["messages"],
                     c.get("/v2/conversation/search?q=出行").json()["messages"]]:
        assert next(m for m in messages if m["role"] == "assistant")["dynamic_card"] == card
        assert not next(m for m in messages if m["role"] == "user").get("dynamic_card")
    assert not c.get("/v2/cards").json()


def test_daily_and_on_demand_share_style(diary, monkeypatch):
    db, c, clock = diary
    rows = load_news(diary, monkeypatch)
    on_demand = send(c, "科技简报")
    card = on_demand["dynamic_card"]
    assert card["family"] == "briefing"
    assert any(block.get("url") == rows[0]["url"] for block in card["blocks"])
    assert "独立核实" in str(card)
    assert feedback(c, on_demand, "compact").json()["revision"] == 1
    initiative.set_preferences(db, enabled=True)
    assert "dynamic_card" not in send(c, SUBSCRIBE)
    rid = initiative.publish_due(db, clock[0])
    assert rid
    message = next(m for m in history(c) if m["turn_id"] == rid)
    assert message["dynamic_card"]["style"] == "compact"
    assert feedback(c, {"id": rid}, "expanded", 1).status_code == 200
    assert send(c, "科技简报")["dynamic_card"]["style"] == "expanded"
    assert next(m for m in history(c) if m["turn_id"] == on_demand["id"]
                and m["role"] == "assistant")["dynamic_card"] == card


def test_save_reuse_undo_and_stale_feedback(owner_app):
    app, c = owner_app
    first = send(c, TRIP)
    first_style = first["dynamic_card"]["style"]
    r = feedback(c, first, "save", key="a")
    assert r.json()["revision"] == 1
    assert feedback(c, first, "save", key="a").json() == r.json()
    assert feedback(c, first, "expanded", key="a").status_code == 409
    assert feedback(c, first, "compact").status_code == 409
    assert feedback(c, first, "compact", 1).json()["revision"] == 2
    assert feedback(c, first, "undo", 2).json()["revision"] == 3
    newer = send(c, TRIP.replace("带伞", "带外套"))["dynamic_card"]
    assert newer["revision"] == 3 and newer["style"] == first_style
    assert "带外套" in str(newer) and "带伞" not in str(newer)
    assert feedback(c, first, "auto", 3).json()["revision"] == 4
    assert feedback(c, first, "optimize", 4).json()["revision"] == 5
    with app.state.db.sessions() as s:
        row = s.scalar(select(Record).where(Record.kind == "dynamic_card_style"))
        assert row.scope != "owner" and "带伞" not in str(json.loads(row.payload))


def test_feedback_from_chat_and_authority(owner_app):
    _, c = owner_app
    assert "没有" in send(c, "这张卡片太长了")["reply"]
    first = send(c, TRIP)
    assert "精简" in send(c, "这张卡片太长了")["reply"]
    assert send(c, TRIP)["dynamic_card"]["style"] == "compact"
    assert "恢复" in send(c, "撤销卡片样式")["reply"]
    assert feedback(c, first, "delete").status_code == 422
    assert feedback(c, first, "save", template="xyz").status_code == 422
    paired = post(c, "devices", {"name": "test"}, "pair").json()
    c.headers["Authorization"] = "Bearer " + paired["token"]
    assert feedback(c, first, "compact", 2).status_code == 403


@pytest.mark.parametrize("role", ["assistant", "user"])
def test_hide_withdraws_card_and_controls(owner_app, role):
    _, c = owner_app
    first = send(c, TRIP)
    c.delete(f"/v2/sessions/legacy/messages/{first['id']}-{role}").raise_for_status()
    assert all(not row.get("dynamic_card") for row in history(c))
    assert not c.get("/v2/turns").json()[0].get("dynamic_card")
    assert feedback(c, first, "compact").status_code == 404


def test_writers_serialize(owner_app):
    _, c = owner_app
    first = send(c, TRIP)
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda a: feedback(c, first, a).status_code, ["compact", "expanded"]))
    assert sorted(codes) == [200, 409]


def model_reply(reply, hint):
    result = local(reply).json()
    result["message"]["content"] = json.dumps(dict(json.loads(result["message"]["content"]), presentation=hint))
    return httpx.Response(200, json=result)


def test_model_selects_new_family_without_code(factory):
    calls = []
    def respond(req):
        calls.append(json.loads(req.content))
        return model_reply("寻访古镇\n抵达码头\n漫步古街\n傍晚返程\n可选渡船", "travel|timeline:3,details:1")
    _, c = factory(respond)
    turn = post(c, "turns", {"text": "帮我设计一份古镇游览方案"}).json()
    assert len(calls) == 1 and "presentation" in calls[0]["format"]["properties"]
    card = turn["dynamic_card"]
    assert card["family"] == "custom_travel" and card["title"] == "寻访古镇"
    assert [b["kind"] for b in card["blocks"]] == ["timeline", "details"]
    assert "presentation" not in str(turn["model_route"])
    assert feedback(c, turn, "expanded").status_code == 200
    assert send(c, TRIP)["dynamic_card"]["revision"] == 0


@pytest.mark.parametrize("hint", ["travel|timeline:1", "travel|article:2", "a|javascript:2",
                                  "a|text:999999", {"action": "save_note"}, "text"])
def test_untrusted_layout_cannot_change_reply_or_trigger_actions(factory, hint):
    reply = "简短回复\n买票\n吃饭"
    _, c = factory(lambda req: model_reply(reply, hint))
    turn = post(c, "turns", {"text": "随便聊聊"}).json()
    assert turn["reply"] == reply and "dynamic_card" not in turn
    assert not c.get("/v2/cards").json()


def test_never_override_specialized_cards_or_casual_chat(factory):
    _, c = factory(lambda req: local("我在。"))
    assert "dynamic_card" not in post(c, "turns", {"text": "你好"}).json()
    todo = send(c, "记个待办，买牛奶")
    assert todo["reminder"]["card_id"] and "dynamic_card" not in todo
    literal = send(c, "做一张卡片：安排\n- 记个待办，去开会\n- 取消每日简报")
    assert literal["dynamic_card"] and len(c.get("/v2/cards").json()) == 1


def test_optimization_uses_content_and_layout_is_reusable(factory):
    replies = iter([
        ("本周活动\n周一阅读\n周二整理", "week|list:2"),
        ("本周活动\n周三画画\n周四跑步", "week|list:2"),
        ("本周活动\n开会\n浇花", "week|list:2"),
        ("本周活动\n开会\n浇花\n" + "长说明" * 170, "week|list:2,text:1"),
    ])
    _, c = factory(lambda req: model_reply(*next(replies)))
    def plan():
        return post(c, "turns", {"text": "给我一个安排"}, str(uuid4())).json()
    first = plan()
    assert feedback(c, first, "optimize").status_code == 200
    auto = plan()
    assert auto["dynamic_card"]["blocks"] == [{"kind": "timeline", "items": ["周三画画", "周四跑步"]}]
    assert feedback(c, auto, "save", 1).status_code == 200
    reused = plan()
    assert reused["dynamic_card"]["blocks"] == [{"kind": "timeline", "items": ["开会", "浇花"]}]
    assert feedback(c, reused, "undo", 2).status_code == 200
    longer = plan()["dynamic_card"]
    assert longer["style"] == "compact" and longer["blocks"][-1]["kind"] == "details"


def test_card_text_does_not_become_prompt_or_cross_templates(owner_app):
    app, c = owner_app
    trip = send(c, TRIP)
    assert feedback(c, trip, "compact").status_code == 200
    other = send(c, "做一张卡片：会议提纲\n- 评审\n- 复盘")
    assert other["dynamic_card"]["revision"] == 0
    send(c, "卡片精简一点")
    context, _ = app.state.service.model_context("你好", recalled=[], session_id="legacy")
    assert not any(item["kind"] == "recent_dialogue" for item in context["entries"])
    with app.state.db.sessions() as s:
        assert not initiative.eligible_owner_statement(s, s.get(Record, trip["id"]), set())


def test_plain_request_wins_over_model_and_card_request_overrides_auto_text(factory):
    _, c = factory(lambda req: model_reply("计划\n- 写作\n- 跑步", "text"))
    assert "dynamic_card" not in post(c, "turns", {"text": "只用文字写一份计划"}).json()
    turn = post(c, "turns", {"text": "帮我生成一张日程卡片"}, "daily-plan").json()
    assert turn["dynamic_card"]["blocks"][0]["items"] == ["写作", "跑步"]


def test_automatic_folding_preserves_warning_and_all_articles():
    from fairy.dynamic_cards import _arrange
    blocks = [dict(kind="text", text="未经独立核实"), *[dict(kind="article") for _ in range(5)]]
    card = dict(family="briefing", blocks=blocks)
    assert _arrange(card, {}) == "compact"
    assert len(card["blocks"]) == 6 and card["blocks"][0]["kind"] == "text"
    assert _arrange(card, {"style": "expanded"}) == "expanded"


@pytest.mark.parametrize("words", ["别用卡片", "不要做成一张卡片", "请不要使用卡片", "今天不用做成卡片"])
def test_no_card_request_overrides_model(factory, words):
    _, c = factory(lambda req: model_reply("我的清单\n香蕉\n苹果", "shopping|list:2"))
    assert "dynamic_card" not in post(c, "turns", {"text": words + "，推荐两种水果"}).json()


def test_literal_can_quote_receipt_without_becoming_one(owner_app):
    app, c = owner_app
    quote = "项目交接\n- 文档已保存\n- 待校对"
    turn = send(c, "做一张卡片：" + quote)
    assert quote in turn["reply"] and "文档已保存" in str(turn["dynamic_card"])
    assert turn["memory_receipt"]["status"] == "not_written"
    note = send(c, "做一张卡片：我明天去东京")
    with app.state.db.sessions() as s:
        assert not initiative.eligible_owner_statement(s, s.get(Record, note["id"]), set())
        assert not s.scalar(select(Record).where(Record.kind == "chat_reflection"))


def test_small_context_omits_optional_layout_before_dispatch(factory, monkeypatch):
    from fairy.models import ModelError
    calls = []
    def respond(req):
        calls.append(json.loads(req.content))
        return local("你好。")
    app, c = factory(respond)
    original = app.state.router.local_messages
    def constrained(text, context, config):
        if context.get("choose_card"):
            raise ModelError("local_input_too_large")
        return original(text, context, config)
    monkeypatch.setattr(app.state.router, "local_messages", constrained)
    assert post(c, "turns", {"text": "你好"}).json()["reply"] == "你好。"
    assert len(calls) == 1 and "presentation" not in calls[0]["format"]["properties"]


def test_explicit_voice_never_gets_a_second_card(factory, monkeypatch):
    from fairy import chat_voice

    async def audio(*args):
        return args[0], {"reply_type": "audio", "reply_media_ref": "fixture.m4a"}
    monkeypatch.setattr(chat_voice, "render_voice_answer", audio)
    _, c = factory(lambda req: local("水果\n- 苹果\n- 香蕉"))
    turn = send(c, "用语音告诉我两种水果")
    assert turn["model_route"]["reply_type"] == "audio" and "dynamic_card" not in turn
    assert feedback(c, turn, "compact").status_code == 404


def test_deleted_topic_revokes_card_everywhere(owner_app):
    _, c = owner_app
    first = send(c, TRIP)
    c.delete("/v2/sessions/legacy").raise_for_status()
    assert c.get("/v2/turns").json() == []
    assert not c.get("/v2/conversation/messages").json()["messages"]
    assert feedback(c, first, "compact").status_code == 410
    assert c.post("/v2/turns/" + first["id"] + "/cancel").status_code == 410


@pytest.mark.parametrize("hint", ["cycling|list:3", "cycling|list:4", None])
def test_ollama_can_flatten_numbered_card_lines(factory, hint):
    title = "骑行准备 🚴‍♀️"
    items = ["查路线和天气：核对路线", "检查车况：检查刹车", "带齐补给：1.5 升水"]
    reply = "# " + title + " " + " ".join(f"{i}. {s}" for i, s in enumerate(items, 1))
    _, c = factory(lambda req: model_reply(reply, hint))
    turn = post(c, "turns", {"text": "周末城市骑行前，需要做哪三项准备？请用一张卡片列出三点，标题为骑行准备。"}).json()
    assert turn["reply"] == reply
    assert turn["dynamic_card"]["title"] == title
    if hint == "cycling|list:3":
        assert turn["dynamic_card"]["family"] == "custom_cycling"
    assert turn["dynamic_card"]["blocks"] == [dict(kind="list", items=items)]
    assert history(c)[-1]["dynamic_card"] == turn["dynamic_card"]


def test_uncertain_inline_numbers_do_not_form_a_list():
    from fairy.card_layout import build
    for reply in ("距离 1.5 千米 2.5 千米", "共 1. 示例 3. 非连续", "版本 1.0.2 到 2.0.0", "准备 1. 路线 2."):
        card = build("用一张卡片", reply, {"provider": "ollama"}, force=True)
        assert card["blocks"] == [dict(kind="text", text=reply)]


def test_flattened_list_preserves_first_item_without_a_title(factory):
    reply = "1、查天气 2、带水 3、检查车况"
    _, c = factory(lambda req: model_reply(reply, "cycling|list:2"))
    turn = post(c, "turns", {"text": "用卡片列出准备事项"}).json()
    assert turn["dynamic_card"]["blocks"] == [dict(kind="list", items=["查天气", "带水", "检查车况"])]


@pytest.mark.parametrize("separator,hint", [("：", "trip|list:2"), ("\n", "trip|list:2"), ("\n", "text")])
def test_inline_schedule_with_numeric_items(factory, separator, hint):
    reply = "周末出行" + separator + "1、7点出发 2、10点休息"
    _, c = factory(lambda req: model_reply(reply, hint))
    turn = post(c, "turns", {"text": "帮我做一张出行卡片"}).json()
    assert turn["reply"] == reply
    assert turn["dynamic_card"]["title"] == "周末出行"
    assert turn["dynamic_card"]["blocks"] == [dict(kind="list", items=["7点出发", "10点休息"])]


def test_heading_alone_is_not_a_completed_card(factory):
    calls = []
    def respond(req):
        calls.append(json.loads(req.content))
        return model_reply("# 骑行准备 🚴‍♀️", "cycling|list:3")
    _, c = factory(respond)
    turn = post(c, "turns", {"text": "用一张卡片列出三点，标题为骑行准备。"}).json()
    assert turn["reply"] == "# 骑行准备 🚴‍♀️"
    assert "dynamic_card" not in turn
    assert history(c)[-1]["dynamic_card"] is None
    assert len(calls) == 1
