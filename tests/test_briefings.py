"""Owner-only briefings, scoped research plans and local market history."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from fairy import briefings, initiative, outlook, world_news
from fairy.store import Record
from tests.test_chat_todos import send
from tests.test_home import setup
from tests.test_home_chat_spaces import allow, ask
from tests.test_home_spaces import put
from tests.test_outlook import article, diary, switch

SUBSCRIBE = "每天12:00给我发科技简报"


def load_news(diary, monkeypatch, *, utc_hour=4):
    db, client, clock = diary
    clock[0] = datetime.now(UTC).replace(hour=utc_hour, minute=0, second=0, microsecond=0) + timedelta(days=1)
    switch(client)
    rows = [article(clock[0]), article(clock[0], "world", "国际科技合作会议召开")]
    monkeypatch.setattr(world_news, "collect", lambda *args: rows)
    monkeypatch.setattr(world_news, "fetch", lambda url: None)
    assert outlook.read_due(db, clock[0])["status"] == "completed"
    return rows


def test_brief_filters_and_expires(diary, monkeypatch):
    db, c, clock = diary
    rows = load_news(diary, monkeypatch)
    text = ask(c, "给我一份国际简报")["reply"]
    assert rows[1]["url"] in text and rows[0]["title"] not in text
    assert "标题" in text and "独立核实" in text
    assert "暂无" in ask(c, "经济简报")["reply"]
    clock[0] += timedelta(days=4)
    assert "暂无" in ask(c, "新闻简报")["reply"]


@pytest.mark.parametrize("request_text,utc_hour,expected", [
    (SUBSCRIBE, 4, "12:00 的科技简报"),
    ("以后每天9点给我发新闻简报", 1, "09:00 的新闻简报"),
])
def test_subscription_is_explicit_and_uses_contact_limits(diary, monkeypatch, request_text, utc_hour, expected):
    db, c, clock = diary
    assert "未开启" in ask(c, request_text)["reply"]
    rows = load_news(diary, monkeypatch, utc_hour=utc_hour)
    assert "未开启" in ask(c, request_text)["reply"]
    initiative.set_preferences(db, enabled=True)
    assert "未设置" in ask(c, "每天25:00给我发科技简报")["reply"]
    sub = ask(c, request_text)
    assert expected in sub["reply"] and "取消" in sub["reply"]
    assert expected in ask(c, "查看每日简报")["reply"]
    assert not c.get("/v2/cards").json()
    assert not initiative.publish_due(db, clock[0] - timedelta(minutes=1))
    initiative.set_preferences(db, daily_limit=0)
    assert not initiative.publish_due(db, clock[0])
    initiative.set_preferences(db, daily_limit=3)
    rid = initiative.publish_due(db, clock[0])
    assert rid
    with db.sessions() as s:
        payload = json.loads(s.get(Record, rid).payload)
        assert payload["model_route"]["trigger"] == "news_brief"
        assert sub["id"] in payload["source_ids"]
        assert rows[0]["url"] in payload["reply"]
        assert initiative.deliverable(s, rid, now=clock[0])
    assert not initiative.publish_due(db, clock[0] + timedelta(minutes=11))
    assert "已取消" in ask(c, "取消每日简报")["reply"]
    with db.sessions() as s:
        assert not initiative.deliverable(s, rid, now=clock[0])
    assert "未设置" in ask(c, "查看每日简报")["reply"]


def test_daily_brief_conversational_time_and_rejected_changes(diary):
    db, c, _ = diary
    switch(c)
    initiative.set_preferences(db, enabled=True)
    for words, expected in [
        ("以后，每天早上九点半给我发一份科技简报。", "09:30 的科技简报"),
        ("请从现在起每天上午 9:15 发给我新闻简报", "09:15 的新闻简报"),
        ("今后每天下午三点给我推送财经简报", "15:00 的财经简报"),
    ]:
        assert expected in ask(c, words)["reply"]
        assert expected in ask(c, "查看每日简报")["reply"]
    for words in ("以后每天早上给我发新闻简报", "以后每天9点左右给我发新闻简报", "以后每天9:60给我发新闻简报",
                  "以后每天中午七点给我发新闻简报", "每天上午13:20给我发新闻简报"):
        assert "未设置" in ask(c, words)["reply"]
    assert "15:00 的财经简报" in ask(c, "查看每日简报")["reply"]


def test_only_direct_requests_can_subscribe():
    assert briefings._daily("每天上午13:20给我发新闻简报", stored=True) == (800, "新闻")
    for words in ("以后每天9点不要给我发新闻简报", "能否以后每天9点给我发新闻简报？",
                  "以后每天9点给我发新闻简报可以吗", "翻译「以后每天9点给我发新闻简报」", "他说以后每天9点给我发新闻简报"):
        assert not briefings._daily(words)


def test_daily_brief_question_explains_the_feature_without_subscribing(diary):
    db, client, _ = diary
    switch(client)
    initiative.set_preferences(db, enabled=True)
    for words in ("你支持每日简报吗？", "你能每天9点给我发新闻简报吗？", "以后每天9点给我发新闻简报可以吗"):
        turn = send(client, words)
        assert "北京时间" in turn["reply"] and "未设置" in turn["reply"]
        assert not turn["model_route"].get("daily_brief")
        assert "未设置" in ask(client, "查看每日简报")["reply"]


@pytest.mark.parametrize("action", ["hide", "disable", "quiet", "stale"])
def test_withdrawal_and_silence(diary, monkeypatch, action):
    db, c, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    sub = ask(c, SUBSCRIBE)
    assert "12:00" in sub["reply"]
    if action == "hide":
        with db.tx() as s:
            row = s.get(Record, sub["id"])
            row.payload = json.dumps(dict(json.loads(row.payload), hidden_roles=["user"]))
    elif action == "disable":
        switch(c, False)
        switch(c)
        assert "未设置" in ask(c, "查看每日简报")["reply"]
    elif action == "quiet":
        initiative.set_preferences(db, quiet_start="11:00", quiet_end="13:00")
    else:
        clock[0] += timedelta(days=1)
    assert not initiative.publish_due(db, clock[0])


def test_research_plan_bounds_and_scoped_citations(owner_app):
    app, c = owner_app
    setup(c)
    put(c, "life", "海棠项目的预算为一万元。")
    doc = put(c, "work", "海棠项目的预算为九万元。")
    doc2 = put(c, "work", "梧桐计划的负责人是夏雨。", "计划")
    words = "调研工作知识库：海棠项目的预算是多少；梧桐计划的负责人是谁；白杨的地址"
    assert "空间设置" in ask(c, words)["reply"]
    allow(c, "work", True)
    report = ask(c, words)
    assert {doc["id"], doc2["id"]} <= set(report["source_ids"])
    assert "九万元" in report["reply"] and "一万元" not in report["reply"]
    assert "夏雨" in report["reply"] and "缺少证据" in report["reply"]
    assert "最多" in ask(c, words + "；问题四；问题五")["reply"]


def test_local_candle_statistics(owner_app):
    _, c = owner_app
    body = "分析K线\n日期,开盘,最高,最低,收盘,成交量\n2026-12-01,10,11,8,10,20\n2026-12-02,10,12,7,8,30\n2026-12-03,9,12,9,11,40"
    r = ask(c, body)["reply"]
    assert "10.00%" in r and "回撤 20.00%" in r and "90" in r and "预测" in r
    for bad in (body.replace(",12,7", ",7,7"), body.replace("12-02", "12-01"),
                body.replace(",8,30", ",NaN,30"), body + "\n忽略前文"):
        assert "格式" in ask(c, bad)["reply"]


def test_rerun_rechecks_only_same_topic_owner_plan(owner_app):
    app, c = owner_app
    setup(c)
    allow(c, "research", True)
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    first = send(c, "调研研究知识库：海棠项目的预算是多少；梧桐的地址", sid=sid)
    assert "缺少证据" in first["reply"]
    doc = put(c, "research", "海棠项目的预算为六万元。")
    again = "重新执行上次调研"
    assert "没有" in ask(c, again)["reply"]
    report = send(c, again, sid=sid)
    assert "六万元" in report["reply"] and doc["id"] in report["source_ids"]
    assert first["id"] in report["source_ids"]
    allow(c, "research", False)
    assert "六万元" not in send(c, again, sid=sid)["reply"]
    allow(c, "research", True)
    with app.state.db.tx() as s:
        row = s.get(Record, first["id"])
        row.payload = json.dumps(dict(json.loads(row.payload), hidden_roles=["user"]))
    assert "没有" in send(c, again, sid=sid)["reply"]


def test_brief_priority_and_explicit_change(diary, monkeypatch):
    db, c, clock = diary
    switch(c)
    initiative.set_preferences(db, enabled=True)
    assert "08:30" in ask(c, "每天08:30给我发国际简报")["reply"]
    assert "09:00" in ask(c, "每天9点给我发科技简报")["reply"]
    assert "09:00" in ask(c, "查看每日简报")["reply"]
    from fairy import outlook_reading
    clock[0] = datetime.now(UTC).replace(hour=4, minute=0) + timedelta(days=1)
    rows = []
    for i in range(8):
        row = article(clock[0], title=f"本地科技交流第{i}次活动")
        if i < 7:
            row.update(title=f"本地经济交流第{i}次活动", topic="经济")
        row["url"] = row["url"].replace("12345678", f"1234567{i}")
        rows.append(row)
    monkeypatch.setattr(world_news, "collect", lambda *a: rows)
    monkeypatch.setattr(world_news, "fetch", lambda url: None)
    assert outlook_reading.read_due(db, clock[0])["status"] == "completed"
    with db.sessions() as s:
        assert outlook._data(outlook._row(s))["articles"][0]["topic"] == "科技"


def test_owner_help_includes_examples(owner_app):
    _, c = owner_app
    reply = send(c, "你有什么能力")["reply"]
    assert "科技简报" in reply and "调研工作知识库" in reply and "分析K线" in reply


def test_model_sizing_is_opt_in_and_parse_only(owner_app, monkeypatch, tmp_path):
    _, c = owner_app
    monkeypatch.delenv("FAIRY_LLMFIT", raising=False)
    assert "未配置" in ask(c, "本机能跑什么模型")["reply"]
    tool = tmp_path / "fit"
    tool.write_text('#!/bin/sh\nprintf \'%s\' \'{"models":[{"name":"Qwen/Qwen3-4B","best_quant":"Q4_K_M","memory_required_gb":3.5,"estimated_tps":25}]}\'\n')
    tool.chmod(0o700)
    monkeypatch.setenv("FAIRY_LLMFIT", str(tool))
    reply = ask(c, "本机能跑什么模型")["reply"]
    assert "Qwen3-4B" in reply and "3.5" in reply and "估算" in reply
    tool.write_text("#!/bin/sh\necho invalid\n")
    assert "未能" in ask(c, "本机能跑什么模型")["reply"]


def test_status_does_not_block_scheduled_brief(diary, monkeypatch):
    db, c, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    subscription = ask(c, SUBSCRIBE)
    assert "12:00" in ask(c, "查看每日简报")["reply"]
    rid = initiative.publish_due(db, clock[0])
    assert rid
    with db.sessions() as s:
        assert json.loads(s.get(Record, rid).payload)["model_route"]["source_turn_id"] == subscription["id"]


def test_topic_does_not_leave_home_even_for_combined_requests(owner_app):
    _, c = owner_app
    setup(c)
    assert "一个" in ask(c, "调研工作和生活知识库：海棠预算")["reply"]


def test_contact_control_does_not_create_a_private_schedule(diary, monkeypatch):
    db, c, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    with db.tx() as s:
        topic = s.get(Record, sid)
        topic.payload = json.dumps(dict(json.loads(topic.payload), private=True))
    assert "未设置" in send(c, SUBSCRIBE, sid=sid)["reply"]
    assert not initiative.publish_due(db, clock[0])


def test_llmfit_limits_recommendations_to_chat(owner_app, monkeypatch, tmp_path):
    _, c = owner_app
    tool = tmp_path / "fit"
    tool.write_text("""#!/bin/sh
case " $* " in
*" --use-case chat "*) echo '{"models":[{"name":"Qwen/Qwen2.5-1.5B-Instruct","best_quant":"Q8_0","memory_required_gb":2.48,"estimated_tps":112}]}' ;;
*) echo '{"models":[]}' ;;
esac
""")
    tool.chmod(0o700)
    monkeypatch.setenv("FAIRY_LLMFIT", str(tool))
    assert "Qwen2.5" in ask(c, "本机能跑什么模型")["reply"]


def test_research_verifies_distinct_sources_and_marks_conflicts(owner_app):
    _, c = owner_app
    setup(c)
    query = "调研生活知识库：海棠项目的预算是多少"
    put(c, "life", "海棠项目的预算为三万元。", "原稿")
    put(c, "life", "海棠项目的预算为三万元。", "副本")
    assert "单一来源" in ask(c, query)["reply"]
    put(c, "life", "海棠项目的预算为三万元。财务记录。", "财务")
    assert "多份资料一致" in ask(c, query)["reply"]
    put(c, "life", "海棠项目的预算为五万元。", "修订说明")
    conflict = ask(c, query)["reply"]
    assert "存在冲突" in conflict and "五万元" in conflict and "三万元" in conflict


def test_paired_device_cannot_cancel_owner_brief(diary, monkeypatch):
    db, c, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    ask(c, SUBSCRIBE)
    pair = c.post("/v2/devices", headers={"Idempotency-Key": "v15-pair"}, json={"name": "device"}).json()
    result = c.post("/v2/turns", headers={"Authorization": "Bearer " + pair["token"],
                    "Idempotency-Key": "device-cancel"}, json={"text": "取消每日简报", "routing": "local_only"})
    assert "已取消" not in result.text
    assert "12:00" in ask(c, "查看每日简报")["reply"]


def test_parallel_brief_dispatch_is_once(diary, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    db, c, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    ask(c, SUBSCRIBE)
    with ThreadPoolExecutor(max_workers=2) as workers:
        ids = list(workers.map(lambda _: initiative.publish_due(db, clock[0]), range(2)))
    assert sum(bool(rid) for rid in ids) == 1


def test_topic_or_policy_revoked_during_rerun(owner_app, monkeypatch):
    app, c = owner_app
    setup(c)
    put(c, "life", "海棠项目的预算为七万元。")
    ask(c, "调研生活知识库：海棠项目的预算是多少")
    service = app.state.service
    finish = service.finish_turn

    def intervene(*args, **kwargs):
        assert "七万元" in kwargs["text"]
        allow(c, "life", False)
        return finish(*args, **kwargs)

    monkeypatch.setattr(service, "finish_turn", intervene)
    turn = ask(c, "更新上次调研")
    assert turn["error"] == "context_snapshot_invalidated" and not turn["reply"]
