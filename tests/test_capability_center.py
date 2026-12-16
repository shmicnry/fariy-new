"""Owner capability discovery must not depend on matching a supported command."""
from datetime import UTC, datetime
import os

from fairy import chat_capabilities, growth_api, initiative, worker, world_news
from tests.test_chat_todos import send
from tests.test_home import NOON
from tests.test_home_chat_spaces import allow
from tests.test_outlook import diary, switch


def test_only_feature_questions_are_routed_to_the_registry():
    for question in ("你能定时推送新闻吗？", "每日简报怎么订阅？", "你是不是不会发每天的新闻简报？",
                     "你支持每日简报吗", "你有新闻订阅功能吗？"):
        assert chat_capabilities.feature_inquiry(question) == "briefings", question
    for words in ("给我发新闻简报", "以后每天9点给我发新闻简报吧", "查看每日简报", "取消每日简报",
                  "他说你能发每日简报吗？", "明天提醒我去看简报", "翻译：你支持每日简报吗",
                  "你给别人推送新闻吧", "请关闭每日简报", "读一下今天的科技简报", "你有新闻吗？",
                  "你能查今天的天气吗？", "翻译你能查知识库吗", "帮我调研工作知识库：面试安排",
                  "你能帮我记住今天的安排吗", "做张卡片介绍茶艺"):
        assert chat_capabilities.feature_inquiry(words) is None, words


def _actions(**extra):
    return chat_capabilities.available_actions(
        owner=True, voice=False, search=False, reviewed_memory=False, **extra,
    )


def test_status_uses_live_authorization_and_scheduling_independently(diary, monkeypatch):
    from fairy import capability_center
    db, c, _ = diary
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or NOON)
    actions = _actions()

    def status(ready=True):
        view = capability_center.snapshot(db, actions, worker_ready=ready)
        assert actions.keys() <= view.keys() and "initiative" not in actions
        assert "北京时间" in view["briefings"] and "未设置" in view["briefings"]
        return view

    assert "主动联系未开启" in status()["briefings"]
    initiative.set_preferences(db, enabled=True)
    assert "公开新闻阅读未开启" in status()["briefings"]
    switch(c)
    assert "可订阅" in status()["briefings"]
    offline = status(False)
    assert all("后台" in offline[key] for key in ("initiative", "reminders", "briefings"))
    initiative.set_preferences(db, daily_limit=0)
    assert "上限" in status()["briefings"]
    assert "上限" not in status()["reminders"]
    initiative.set_preferences(db, daily_limit=2, reflection_enabled=False)
    assert "暂停" in status()["briefings"]
    initiative.set_preferences(db, reflection_enabled=True)
    monkeypatch.setattr(world_news, "available", lambda _: False)
    assert "来源" in status()["briefings"]
    assert not c.get("/v2/cards").raise_for_status().json()


def test_minimal_local_context_contains_only_capability_facts(diary, monkeypatch):
    from fairy import capability_center
    db, c, _ = diary
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or NOON)
    initiative.set_preferences(db, enabled=True, quiet_start="11:13", quiet_end="13:48")
    switch(c)
    raw = dict(_actions(voice_call=True), documents="private example filename", custom="do not forward")
    view = capability_center.snapshot(db, raw, worker_ready=True)
    assert "13:48" in view["initiative"]
    summary = "".join(capability_center.compact(view))
    for word in ("语音通话", "文档", "定时提醒", "待办", "卡片", "每日简报", "主动联系", "暂停", "回执"):
        assert word in summary
    for private in ("11:13", "13:48", "private example", "do not forward", "视频通话", "联网查"):
        assert private not in summary
    assert len(summary) < 400
    assert "陪看" not in summary
    video = capability_center.snapshot(db, dict(raw, video_call="enabled"), worker_ready=True)
    assert "打开镜头后可陪看，关镜头即停止共享" in "".join(capability_center.compact(video))
    initiative.set_preferences(db, enabled=False)
    changed = capability_center.snapshot(db, raw, worker_ready=False)
    offline = "".join(capability_center.compact(changed))
    assert "主动联系未开启" in offline and "后台" in offline
    assert offline != summary


def test_chat_answers_current_knowledge_grants_without_accessing_content(diary, monkeypatch):
    db, c, _ = diary
    for words in ("你能查知识库吗？", "你会调研工作知识库吗？", "你支持知识库搜索吗？"):
        result = send(c, words)
        assert result["model_route"]["provider"] == "capabilities"
        assert "生活" in result["reply"] and "空间设置" in result["reply"]
        assert "工作" not in result["reply"]
    allow(c, "work", True)
    assert "工作" in send(c, "你会查工作知识库吗")["reply"]
    allow(c, "work", False)
    assert "工作" not in send(c, "你能查知识库吗")["reply"]
    monkeypatch.setattr("fairy.home.machine_id", lambda: "moved")
    assert "居家" in send(c, "你能查知识库吗")["reply"]


def test_unavailable_search_and_study_report_their_own_requirements(owner_app, monkeypatch):
    app, c = owner_app
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "")
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    initiative.set_preferences(app.state.db, reflection_enabled=False)
    reply = send(c, "你能联网吗？")
    assert "搜索" in reply["reply"] and "未配置" in reply["reply"]
    assert "学习" in send(c, "你能自主学习吗？")["reply"]
    assert "卡片" in send(c, "你会自动生成卡片吗？")["reply"]
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8099")
    initiative.set_preferences(app.state.db, reflection_enabled=True)
    assert "联网查" in send(c, "你能上网搜索吗？")["reply"]
    assert "队列" in send(c, "你能自主学习吗？")["reply"]
    assert not app.state.service.list("model_invocation")
    assert not c.get("/v2/cards").raise_for_status().json()


def test_growth_page_and_private_export_share_live_status_only(diary, owner_app, monkeypatch):
    db, c, _ = diary
    state = owner_app[0].state.worker_state_dir
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or NOON)
    initiative.set_preferences(db, enabled=True, quiet_start="21:13", quiet_end="06:48")

    def check():
        items = c.get("/v2/evolution/growth").raise_for_status().json()["capabilities"]
        assert len({row["key"] for row in items}) == len(items)
        by_key = {row["key"]: row for row in items}
        for row in growth_api.capabilities(db, state):
            assert by_key[row["key"]] == row
        assert "21:13" not in str(items) and "06:48" not in str(items)
        return by_key

    initial = check()
    assert "公开新闻阅读未开启" in initial["briefings"]["detail"]
    assert not initial["briefings"]["available"] and initial["knowledge"]["available"]
    assert initial["reminders"]["available"] and not initial["worker"]["available"]
    assert "延后" in initial["learning"]["detail"] and "后台" in initial["rules"]["detail"]
    switch(c)
    assert "后台" in check()["briefings"]["detail"]
    worker.write_status(state, {"pid": os.getpid(), "status": "running",
                                "heartbeat_at": datetime.now(UTC).isoformat()})
    ready = check()
    assert all(ready[key]["available"] for key in ("initiative", "briefings", "rules"))
    initiative.set_preferences(db, daily_limit=0)
    paused = check()
    assert "上限" in paused["briefings"]["detail"] and not paused["briefings"]["available"]
    assert paused["reminders"]["available"] and not paused["initiative"]["available"]
    allow(c, "life", False)
    assert not check()["knowledge"]["available"]
    c.post("/v2/evolution/growth/mode", json={"mode": "off", "revision": 0}).raise_for_status()
    stopped = check()
    assert not stopped["rules"]["available"] and "关闭" in stopped["rules"]["detail"]
    assert not owner_app[0].state.service.list("initiative_attempt")
