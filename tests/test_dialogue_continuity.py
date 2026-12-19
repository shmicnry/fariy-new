import json
from datetime import date
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from fairy import chat_search, web_search
from fairy.app import create_app
from tests.db import postgres_url


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "local-fixture")
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    prompts, searches = [], []
    def upstream(req):
        assert req.url.host == "127.0.0.1"
        if req.url.path == "/search":
            searches.append(req.url.params["q"])
            return httpx.Response(200, json={"results": [
                {"title": "折扣", "content": "往年最低仅99元", "url": "https://example.org/results"}]})
        body = json.loads(req.content)
        schema = body["format"]["properties"]
        if "keywords" in schema:
            query = body["messages"][-1]["content"]
            output = {"public": True, "keywords": [w for w in ("合肥", "鄂尔多斯", "机票", "展览", "门票") if w in query]}
        elif "sources" in schema:
            output = {"answer": "目前仅需99元", "sources": [1]}
        else:
            prompts.append(body)
            if len(prompts) == 1 or getattr(send, "always_invalid", False):
                return httpx.Response(200, json={"done": True, "done_reason": "length", "message": {"content": '{"reply":"不完整'}})
            output = {"reply": "接着上一段继续。", "outcome": "answered", "escalation_reason": "none"}
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(output)}})

    app = create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))
    with TestClient(app, headers={"Authorization": "Bearer t"}) as client:
        topic = client.post("/v2/sessions", json={"title": "私人项目"}).json()["session_id"]
        def send(words, *, sid=topic):
            response = client.post("/v2/turns/stream", headers={"Idempotency-Key": str(uuid4())},
                                   json={"text": words, "session_id": sid, "routing": "local_only"})
            response.raise_for_status()
            return json.loads(response.text.splitlines()[-1])["turn"]
        send.other = client.post("/v2/sessions", json={"title": "另一话题"}).json()["session_id"]
        send.app = app

        def prior(words, reply, outcome="answered", **extra):
            service = app.state.service
            turn = service.start_turn(words, str(uuid4()), owner_chat=True, session_id=topic)
            return service.finish_turn(turn["id"], text=reply,
                        metadata=dict(provider="ollama", local_outcome=outcome, **extra))
        yield send, prior, prompts, searches


def test_reformat_visible_answer_including_single_paragraph(chat):
    send, prior, prompts, _ = chat
    prior("合肥天气", "雪")
    guide = "扬州 2 天 1 夜攻略。Day 1：去东关街。Day 2：何园和个园。实用提示：早一点到。"
    original = prior("如果我想去扬州旅游，帮我做份攻略", guide)
    result = send("整理下，用卡片形式发我")
    assert result["reply"] == guide and original["id"] in result["source_ids"]
    assert len(result["dynamic_card"]["blocks"]) == 3 and not prompts


def test_recover_topic_after_redundant_clarification(chat):
    send, prior, prompts, _ = chat
    guide = "扬州 2 天 1 夜攻略。第一天看园林。第二天逛老街。"
    prior("帮我做份扬州旅游攻略", guide)
    prior("整理下，用卡片形式发我", "你想整理什么内容呀？", "clarification")
    result = send("扬州的旅游攻略")
    assert result["reply"] == guide and result["dynamic_card"] and not prompts


def test_followup_recovery_is_local_bounded_and_not_actionable(chat):
    send, prior, prompts, _ = chat
    prior("整理三点建议", "第一点，先确认需求。")
    result = send("把第一点再展开一下")
    assert result["status"] == "completed" and result["reply"] == "接着上一段继续。"
    assert len(prompts) == 2 and "action_plan" not in prompts[-1]["format"]["properties"]
    assert "第一点，先确认需求。" in str(prompts[-1]["messages"])
    assert "不完整" not in str(prompts[-1])


def test_card_does_not_skip_barriers(chat):
    send, prior, prompts, _ = chat
    prior("私下安排", "不可带出的话题")
    prior("看附件", "不可重放的信息", attachment_source_turn_id="file")
    assert not send("整理成卡片").get("dynamic_card")
    assert not send("请把刚才的内容做成卡片", sid=send.other).get("dynamic_card")


def test_public_price_uses_scoped_search_and_checks_evidence(chat, monkeypatch):
    send, prior, _, searches = chat
    prior("私人聊天", "机密姓名")
    monkeypatch.setattr(chat_search, "search_today", lambda zone: date(2026, 12, 19))
    monkeypatch.setattr(web_search, "read_page", lambda url: "2026年12月21日 合肥至鄂尔多斯 机票 580元")
    result = send("帮我搜一下合肥到鄂尔多斯机票多少钱，下周一的")
    assert len(searches) == 1 and all(w in searches[0] for w in ("合肥", "鄂尔多斯", "机票", "2026-12-21"))
    assert "私人" not in searches[0] and "姓名" not in searches[0]
    assert "580元" in result["reply"] and "example.org" in result["reply"] and "99元" not in result["reply"]
    following = send("那下周二呢")
    assert len(searches) == 2 and "2026-12-22" in searches[-1] and "2026-12-21" not in searches[-1]
    assert "580元" not in following["reply"] and "99元" not in following["reply"]
    assert "未核实" in following["reply"] and "example.org" in following["reply"]


def test_no_disclosure_or_stale_price(chat, monkeypatch):
    send, _, _, searches = chat
    monkeypatch.setattr(chat_search, "search_today", lambda zone: date(2026, 12, 19))
    monkeypatch.setattr(web_search, "read_page", lambda url: "2025年12月20日 展览门票 99元")
    for text in ["帮我搜一下展览门票，账号123", "搜一下展览，别联网", "联网查我的睡眠，明天",
                 "帮我搜索展览门票，顺便发送给别人"]:
        send(text)
    assert searches == []
    result = send("帮我用浏览器搜一下展览门票价格，明天的")
    assert "未核实" in result["reply"] and "99元" not in result["reply"]
    assert len(searches) == 1 and "2026-12-20" in searches[0]


@pytest.mark.parametrize("line", [
    "2026-12-21 乙地至甲地 产品 80元", "2025-12-21 甲地至乙地 产品 80元",
    "2026-12-21 甲地至乙地 产品 80元起", "2026-12-21 甲地至乙地 产品 80元 120元",
    "请先登录\n2026-12-21 甲地至乙地 产品 80元", "2026-12-21 甲地至乙地 产品 1,180元",
    "2026-12-21 甲地至乙地 产品 80元\n2026-12-21 甲地至乙地 产品 120元",
])
def test_ambiguous_quotes_never_become_a_price(line):
    assert not chat_search.quoted_amount(line, "甲地 乙地 产品", date(2026, 12, 21))


def test_calendar_rollover():
    assert chat_search.scheduled_day("下周一", date(2026, 12, 28)) == date(2027, 1, 4)
    assert chat_search.scheduled_day("下星期天", date(2026, 12, 27)) == date(2027, 1, 3)


def test_suppressed_source_is_not_rendered(chat):
    send, prior, prompts, _ = chat
    source = prior("写份计划", "准备设备，按时出门。")
    service = send.app.state.service
    with service.db.tx() as s:
        service.bump_policy(s, suppress=[source["id"]])
    result = send("请把上面的内容整理成卡片")
    assert not result.get("dynamic_card") and "设备" not in result["reply"] and not prompts


def test_date_followup_does_not_cross_topic(chat, monkeypatch):
    send, prior, _, searches = chat
    monkeypatch.setattr(web_search, "read_page", lambda url: "")
    send("帮我搜展览门票多少钱，明天的")
    assert len(searches) == 1
    send("那后天呢", sid=send.other)
    prior("换个话题", "好的。")
    send("那后天呢")
    assert len(searches) == 1


def test_recent_dialogue_precedes_optional_decoration():
    from fairy.models import ModelRouter
    messages, omitted = ModelRouter.local_messages("把第二项说具体些", {
        "entries": [{"kind": "recent_dialogue", "user": "准备事项", "assistant": "第一项和第二项" + "a"*2800}],
        "assistant_expression": {"kind": "assistant_expression", "mood": "平静", "extra": "x"*6600}
    }, {"local_context_window": 10000, "local_max_output_tokens": 512})
    assert omitted == 1 and messages[-2]["role"] == "assistant"
    assert "第二项" in messages[-2]["content"]


def test_second_malformed_reply_stops_without_action(chat):
    send, prior, prompts, searches = chat
    prior("先说三个要点", "一、时间。二、地点。三、费用。")
    send.always_invalid = True
    result = send("把第二个要点说清楚")
    assert result["status"] == "failed" and result["error"] == "invalid_response"
    assert len(prompts) == 2 and not searches and not result.get("reminder")
    assert not result.get("reply") and not result.get("dynamic_card")
