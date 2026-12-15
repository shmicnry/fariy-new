"""Live owner steering bypasses the conversational pending-turn lock."""
import pytest
from fairy import home_tasks, desktop_voice
from tests.test_chat_todos import send
from tests.test_desktop_chat import desktop, tasks
from tests.test_desktop_control import status
from tests.test_home_requests import inbox
from tests.test_desktop_plan import approve, desk, PAIR, ok
from tests.test_feed_bridge import bridge


def test_pause_during_unrelated_speech_requires_no_model_or_new_turn(desktop):
    app, c = desktop
    service = app.state.service
    pending = service.start_turn("talk", "pending", owner_chat=True)
    def say(words):
        return desktop_voice.intervene(service.db, words, "legacy")
    for words in ("不要暂停Mac操作", "他说我来接管Mac", "假如我来接管Mac", "你好"):
        assert say(words) is None and not status(c)["paused"]
    assert "接管" in say("我来接管 Mac")
    assert status(c)["paused"] and "接管" in say("Mac 操作进度")
    assert "文字" in say("解除Mac接管") and status(c)["paused"]
    assert service.finish_turn(pending["id"], text="done")["reply"] == "done"


def test_redirect_exact_task_only_to_new_confirmation(desktop):
    app, c = desktop
    say = lambda words, sid="legacy": desktop_voice.intervene(app.state.db, words, sid)
    send(c, "在 Mac 上打开计算器")
    ticket, = inbox(c)["items"]
    assert "没有改动" in say("取消当前Mac任务", "elsewhere")
    assert "授权" in say("把当前Mac任务改成打开音乐")
    assert inbox(c)["items"] == [ticket]
    assert "确认" in say("把当前Mac任务改成打开预览")
    assert [t["status"] for t in tasks(c)] == ["awaiting_approval", "cancelled"]
    assert "取消" in say("取消当前Mac任务")
    assert not inbox(c)["pending_count"]


def test_voice_stops_plan_before_next_dispatch(desk, monkeypatch):
    from fairy import home_desktop
    app, c, helper = desk
    send(c, PAIR)
    approve(c)
    helper.replies = [ok()]
    perform = home_desktop.HomeDesktop.perform
    def redirect(*args, **kwargs):
        result = perform(*args, **kwargs)
        text = desktop_voice.intervene(app.state.db, "把当前 Mac 任务改成打开 Safari", "legacy")
        assert "确认" in text
        return result
    monkeypatch.setattr(home_desktop.HomeDesktop, "perform", redirect)
    assert home_tasks.tick(app.state.home)["status"] == "cancelled"
    assert [r["action"] for r in helper.calls] == ["open"]
    assert tasks(c)[0]["status"] == "awaiting_approval"
    assert not home_tasks.tick(app.state.home)


@pytest.mark.parametrize("channel", ["text", "audio", "camera", "location"])
def test_unverified_transport_never_reenters_chat_commands(desktop, channel):
    app, c = desktop
    pending = app.state.service.start_turn("我来接管 Mac", "foreign", owner_chat=True, perception_channel=channel)
    assert "desktop_command_revision" not in pending
    assert not status(c)["paused"]


def test_local_whisper_traditional_and_spoken_computer_controls(desktop):
    app, c = desktop
    say = lambda words: desktop_voice.intervene(app.state.db, words, "legacy")
    for text in ("我來接管MIC", "MIF操作進度", "取消當前MAP任務", "別讓我接管電腦",
                 "他說我來接管電腦", "我來接管電腦嗎？", "我來接管電腦。打開預覽"):
        assert say(text) is None
    assert not status(c)["paused"]
    assert "已接管" in say("我來接管電腦。")
    assert "已接管" in say("電腦操作進度")
    assert "文字" in say("解除電腦接管") and status(c)["paused"]
    assert "已接管" in say("我來接管 Mac 桌面。")
    assert "已接管" in say("暫停Mac操作。")
    assert not tasks(c)


def test_voice_computer_alias_preserves_topic_and_approval(desktop):
    app, c = desktop
    send(c, "在 Mac 上打开计算器")
    assert "没有改动" in desktop_voice.intervene(app.state.db, "取消當前電腦任務", "other")
    assert "确认" in desktop_voice.intervene(app.state.db, "把當前MAC任務改成打開預覽。", "legacy")
    assert [t["status"] for t in tasks(c)] == ["awaiting_approval", "cancelled"]
    assert "取消" in desktop_voice.intervene(app.state.db, "取消当前电脑任务", "legacy")
    assert not inbox(c)["pending_count"]
