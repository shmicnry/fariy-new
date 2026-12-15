"""The real chat, approval and worker boundaries with no live Mac access."""
import pytest

from fairy import home, home_tasks
from tests.test_chat_five_cards import spoken
from tests.test_chat_todos import send
from tests.test_desktop_control import control, status
from tests.test_home import setup
from tests.test_home_requests import inbox, respond


@pytest.fixture
def desktop(owner_app, monkeypatch):
    app, c = owner_app
    setup(c, activities=["desktop", "douyin"], desktop_enabled=True)
    app.state.home.configure(0, {"mac_execute": True, "mac_allowed_apps": ["Calculator", "Preview", "Safari"]})
    monkeypatch.setattr(home.HomeDesktop, "perform", lambda *a, **kw: pytest.fail("unexpected dispatch"))
    return app, c


def tasks(c):
    return c.get("/v2/home/tasks").raise_for_status().json()["tasks"]


def test_owner_can_handoff_by_voice_and_only_release_by_text(desktop):
    _, c = desktop
    assert "接管" in spoken(c, "Fairy，我来接管 Mac。")["reply"]
    assert status(c)["paused"]
    assert "接管" in send(c, "后端 Mac 在做什么？")["reply"]
    assert "接管" in send(c, "在家刷抖音")["reply"]
    assert "接管" in send(c, "在 Mac 上打开计算器")["reply"] and not tasks(c)
    assert "文字" in spoken(c, "解除 Mac 接管")["reply"] and status(c)["paused"]
    assert "不会重做" in send(c, "解除 Mac 接管", "resume")["reply"]
    assert not status(c)["paused"]
    control(c, "pause", status(c)["revision"]).raise_for_status()
    send(c, "解除 Mac 接管", "resume")
    assert status(c)["paused"]


def test_change_and_cancel_only_exact_pending_desktop_request(desktop):
    _, c = desktop
    words = "帮我在后端 Mac 上打开计算器"
    turn = send(c, words, "first")
    assert "确认" in turn["reply"] and "已打开" not in turn["reply"]
    assert send(c, words, "first")["id"] == turn["id"]
    task, = tasks(c)
    item, = inbox(c)["items"]
    assert task["status"] == "awaiting_approval" and "Calculator" in item["detail"]
    changed = send(c, "把刚才的Mac任务改成打开预览")
    assert "预览" in changed["reply"] and "确认" in changed["reply"]
    assert respond(c, item, "allow_once").status_code == 409
    current, prior = tasks(c)
    assert current["status"] == "awaiting_approval" and prior["status"] == "cancelled"
    assert "已取消" in send(c, "取消刚才的Mac任务")["reply"]
    assert all(t["status"] == "cancelled" for t in tasks(c))
    assert not inbox(c)["pending_count"]


def test_change_cannot_retarget_an_approved_or_unrelated_task(desktop):
    _, c = desktop
    send(c, "在后端 Mac 核对 Safari 窗口")
    task, = tasks(c)
    assert task["action"] == "observe"
    respond(c, inbox(c)["items"][0], "allow_once").raise_for_status()
    assert "没有改动" in send(c, "把刚才的Mac任务改成打开预览")["reply"]
    send(c, "在Mac上打开计算器")
    assert "待确认" in send(c, "Mac操作进度")["reply"]
    assert "没有改动" in send(c, "取消刚才的Mac任务")["reply"]
    assert [t["status"] for t in tasks(c)] == ["awaiting_approval", "queued"]


def test_owner_grant_only_applies_to_exact_typed_command(desktop):
    _, c = desktop
    words = "在Mac上打开计算器"
    send(c, words)
    respond(c, inbox(c)["items"][0], "allow_always").raise_for_status()
    assert "排队" in send(c, words)["reply"]
    assert "确认" in spoken(c, words)["reply"]
    assert "确认" in send(c, "在 Mac 上点击计算器的 7")["reply"]
    click, voice, typed, _ = tasks(c)
    assert click["action"] == "click" and click["status"] == voice["status"] == "awaiting_approval"
    assert typed["status"] == "queued"


def test_no_implicit_mac_grant_and_no_dispatch_of_unsafe_targets(owner_app):
    _, c = owner_app
    words = "请在 Mac 上打开预览"
    assert "Fairy 的家" in send(c, words)["reply"]
    setup(c, activities=["desktop"], desktop_enabled=True)
    assert "授权" in send(c, words)["reply"]
    assert not tasks(c)


def test_failed_change_keeps_original_ticket(desktop):
    _, c = desktop
    send(c, "在 Mac 打开预览")
    ticket, = inbox(c)["items"]
    assert "授权" in send(c, "把刚才的Mac任务改成打开音乐")["reply"]
    assert inbox(c)["items"] == [ticket] and len(tasks(c)) == 1


@pytest.mark.parametrize("text", [
    "不要在Mac上打开计算器", "他说在 Mac 打开计算器", "例子：我来接管 Mac", "在Mac上打开计算器吗？",
    "在Mac打开计算器然后点击1", "我想知道怎么解除Mac接管", "在Mac打开微信", "在Mac上打开终端",
    "在Mac上运行 curl", "在Mac点击Safari的7", "好", "帮我翻译：解除Mac接管", "在Mac上打开计算器\n打开音乐",
])
def test_strict_command_isolation(text):
    from fairy.desktop_chat import parse
    assert parse(text) is None


def test_chat_approval_to_single_guarded_worker_action(desktop, monkeypatch):
    app, c = desktop
    calls = []
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(home, "resources", lambda *_: {"gui": True, "memory_mib": 2048, "free_mib": 1024})
    monkeypatch.setattr(home.MacBridge, "status", lambda _: dict(
        desktop_guard=True, home_actions=True, execute_action_available=True, accessibility_permission=True))
    def perform(self, kind, step, **kw):
        self.before_dispatch()
        calls.append((kind, step, kw["application"], self.require_idle))
        return dict(verification="foreground_verified", application=kw["application"])
    monkeypatch.setattr(home.HomeDesktop, "perform", perform)
    send(c, "在Mac打开计算器")
    assert not home_tasks.tick(app.state.home) and not calls
    respond(c, inbox(c)["items"][0], "allow_once").raise_for_status()
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    assert not home_tasks.tick(app.state.home)
    assert calls == [("desktop", "open", "Calculator", True)]
    assert "已结束" in send(c, "Mac操作进度")["reply"]


def test_paired_device_cannot_take_over_or_queue_actions(desktop):
    _, c = desktop
    token = c.post("/v2/devices", json={"name": "guest"}, headers={"Idempotency-Key": "pair"}).json()["token"]
    for key, words in enumerate(("我来接管Mac", "在Mac打开计算器")):
        c.post("/v2/turns", json={"text": words, "routing": "local_only"},
               headers={"Authorization": "Bearer " + token, "Idempotency-Key": str(key)}).raise_for_status()
    assert not tasks(c) and not status(c)["paused"]


def test_ordinary_model_text_cannot_claim_mac_actions_or_deny_the_feature(desktop):
    app, c = desktop
    service = app.state.service
    for i, (request, answer, reason) in enumerate((
        ("能帮我操作后端 Mac 吗", "我无法操作你的 Mac。", "denial"),
        ("替我在Mac打开计算器吧", "我已经帮你打开了计算器。", "unsupported_claim"),
        ("帮我处理一下", "已经接管 Mac 了。", "unsupported_claim"),
    )):
        turn = service.start_turn(request, "fake" + str(i), owner_chat=True)
        result = service.finish_turn(turn["id"], text=answer, metadata={"provider": "ollama"})
        assert result["model_route"].get("action_check") == reason
        assert "Mac" in result["reply"] and "没有执行" in result["reply"]
    assert not status(c)["paused"] and not tasks(c)


def test_model_knows_about_takeover_without_window_or_app_details(desktop):
    from fairy import capability_center
    app, c = desktop
    def facts():
        return "".join(capability_center.compact(capability_center.snapshot(
            app.state.db, {}, worker_ready=True)))
    current = facts()
    assert "Mac" in current and "授权" in current and "Calculator" not in current
    send(c, "我来接管Mac")
    assert "已接管" in facts()


def test_known_interruption_does_not_retire_the_underlying_grant(desktop, monkeypatch):
    from tests.test_home_consent import add, answer
    app, c = desktop
    service = app.state.home
    answer(service, add(service), "allow_always")
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    def stop_before_input(*args):
        control(c, "pause", 0).raise_for_status()
        home.fail(409, "desktop_interrupted")
    monkeypatch.setattr(service, "_perform", stop_before_input)
    assert home_tasks.tick(service)["status"] == "cancelled"
    assert len(inbox(c)["grants"]) == 1
    control(c, "resume", status(c)["revision"]).raise_for_status()
    assert home_tasks.tick(service) is None


@pytest.mark.parametrize("words", ["解除 Mac 接管", "在 Mac 上打开计算器"])
def test_pending_chat_never_outlives_a_new_handoff(desktop, words):
    app, c = desktop
    service = app.state.service
    turn = service.start_turn(words, "delayed", owner_chat=True)
    paused = control(c, "pause", 0).raise_for_status().json()
    if "打开" in words:
        control(c, "resume", paused["revision"]).raise_for_status()
    result = service.finish_turn(turn["id"], desktop_command=True)
    assert "已变化" in result["reply"] and not tasks(c)
    assert status(c)["paused"] == ("解除" in words)


def test_douyin_targets_a_single_approved_browser_not_an_app_by_name(desktop):
    _, c = desktop
    answer = send(c, "在后端Mac上打开抖音")
    assert "确认" in answer["reply"] and "Safari" in answer["reply"]
    task, = tasks(c)
    assert task["activity"] == "douyin" and task["action"] == "open"
    item, = inbox(c)["items"]
    assert "Safari" in item["detail"] and "抖音" in item["detail"]


def test_busy_mac_has_reason_even_before_activity_is_created(desktop, monkeypatch):
    app, c = desktop
    send(c, "在Mac上打开预览")
    respond(c, inbox(c)["items"][0], "allow_once").raise_for_status()
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: False)
    assert home_tasks.tick(app.state.home)["code"] == "desktop_busy"
    assert "未执行" in send(c, "Mac操作进度")["reply"]
    assert not app.state.home.status()["recent"]
