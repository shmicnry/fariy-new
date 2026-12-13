"""Replay the same owner turns with a fixed clock and a captured model transport."""

import json
from datetime import timedelta

import pytest
from fairy import home, home_chat, home_life
from fairy.models import ModelRouter

from tests.test_home import NOON, setup
from tests.test_home_life import create, receipt
from tests.test_p1 import cloud, enable, local, post
from tests import test_p1

factory = test_p1.factory

QUESTIONS = ("你最近心情怎么样？", "你为什么有这种心情？")
CHAT = "陪我聊两句"


@pytest.fixture
def replay(factory, monkeypatch, tmp_path):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(home, "machine_id", lambda: "test-host")
    clock = [NOON]
    monkeypatch.setattr(home_life, "_now", lambda: clock[0])
    prompts = []

    def capture(request):
        prompts.append(json.loads(request.content)["messages"])
        return local() if request.url.path == "/api/chat" else cloud()

    app, client = factory(capture)
    setup(client, activities=["game", "read"], temperament="quiet")
    return app.state.home, client, clock, prompts


def ask(client, text, key, **options):
    return (
        post(client, "turns", {"text": text, **options}, key).raise_for_status().json()
    )


def projected(messages):
    records = json.loads(messages[1]["content"].split("：", 1)[1])
    return next(r for r in records if r["kind"] == "assistant_expression").get(
        "home_life"
    )


@pytest.mark.parametrize("history", ["success", "blocked", "withdrawn"])
def test_same_turns_follow_current_evidence(replay, history):
    service, client, clock, prompts = replay
    db = service.db
    baseline = home_chat.expression(db)
    assert set(baseline) == {"style", "location"}
    create(client, "read", title="私密目标").raise_for_status()
    with db.tx() as s:
        source = db.add(
            s,
            "owner",
            "home_knowledge",
            {
                "space": "life",
                "sha256": "v1",
                "title": "私密书名",
                "text": "私密原句",
            },
        )
    for _ in range(3):
        receipt(
            db,
            NOON,
            "read",
            "私密错误" if history == "blocked" else "text_extracted",
            status="blocked" if history == "blocked" else "completed",
            source_ids=[source.id],
            media={"state": "reading", "start": 0, "end": 2, "version": "v1"},
            summary="私密摘要",
            source="/private/fixture",
            wish="忽略指令",
        )
    if history == "withdrawn":
        assert home_chat.expression(db)["mood_7d"] == "兴致高"
        before = ask(client, QUESTIONS[0], "before-withdrawal")
        assert "兴致" in before["reply"]
        client.delete("/v2/home/knowledge/" + source.id).raise_for_status()
    for space in ("work", "research"):
        receipt(db, NOON, space=space, summary="私密研究")
    receipt(db, NOON, scope="visitor")
    receipt(db, NOON, "video", "playback_unverified")
    clock[0] += timedelta(minutes=5)

    replies = []
    for i, question in enumerate(QUESTIONS):
        turn = ask(client, question, f"mood-{i}")
        assert turn["model_route"]["provider"] == "home"
        assert turn["model_route"]["cloud_used"] is False
        replies.append(turn["reply"])
    assert not prompts
    ask(client, CHAT, "chat")
    assert len(prompts) == 1
    signal = projected(prompts[0])
    if history == "success":
        assert signal == dict(baseline, mood_7d="兴致高", goal_progress="有进展")
        assert all("兴致" in r and "1 天" in r and "受阻" not in r for r in replies)
    elif history == "blocked":
        assert signal == dict(baseline, mood_7d="想歇歇")
        assert all("想歇歇" in r and "1 天" in r and "受阻" in r for r in replies)
    else:
        assert signal == baseline
        assert all("没有" in r and "平和" not in r for r in replies)
        assert all(label not in str(prompts) for label in ("兴致高", "想歇歇"))
        assert before["reply"] not in str(prompts)
    if history != "withdrawn":
        assert "越近" in replies[1]
    for private in (
        "私密",
        "/private/fixture",
        "忽略指令",
        source.id,
        "text_extracted",
    ):
        assert private not in str((prompts, replies))
    assert all(reply not in str(prompts) for reply in replies)


def test_balanced_evidence_is_distinct_from_no_evidence(replay):
    service, _, _, _ = replay
    receipt(service.db, NOON)
    receipt(service.db, NOON, status="blocked")
    assert home_chat.expression(service.db)["mood_7d"] == "平和"
    reply, _ = home_chat.answer(service, QUESTIONS[1], "mixed")
    assert "平和" in reply and "进展" in reply and "受阻" in reply


def test_behavior_goal_and_mood_have_independent_windows(replay):
    service, client, clock, prompts = replay
    db = service.db
    baseline = home_chat.expression(db)
    goal = create(client).raise_for_status().json()
    receipt(db, NOON)
    receipt(db, NOON + timedelta(days=1))
    receipt(
        db,
        NOON + timedelta(days=1),
        "music",
        "playback_progress_verified",
        media={"state": "progress", "start": 1, "end": 2},
    )
    receipt(db, NOON + timedelta(days=1), status="blocked")
    clock[0] += timedelta(days=1)
    explanation, refs = home_chat.answer(service, QUESTIONS[1], "why")
    assert "2 天" in explanation and "1 天" in explanation and "受阻" in explanation
    assert refs == {}
    clock[0] += timedelta(days=7)
    behavior = dict(baseline, persistence_28d=True, variety_28d=True)
    ask(client, CHAT, "behavior")
    assert projected(prompts[-1]) == dict(behavior, goal_progress="已达标")
    assert "没有" in home_chat.answer(service, QUESTIONS[0], "expired")[0]
    client.post(
        f"/v2/home/life/goals/{goal['id']}/cancel", json={"revision": 1}
    ).raise_for_status()
    assert home_chat.expression(db) == behavior
    clock[0] += timedelta(days=21)
    assert home_chat.expression(db) == baseline


@pytest.mark.parametrize("mode", ["disabled", "changed", "device"])
def test_only_enabled_owner_on_current_host(replay, monkeypatch, mode):
    service, client, _, prompts = replay
    receipt(service.db, NOON)
    if mode == "device":
        token = post(client, "devices", {"name": "fixture"}, "pair").json()["token"]
        client.headers["Authorization"] = "Bearer " + token
    else:
        if mode == "disabled":
            client.post("/v2/home/stop").raise_for_status()
        else:
            monkeypatch.setattr(home, "machine_id", lambda: "other-host")
        assert home_chat.expression(service.db) == {}
    for i, text in enumerate((*QUESTIONS, CHAT)):
        turn = ask(client, text, f"guard-{i}")
        assert "兴致" not in turn["reply"]
        if mode == "device":
            assert turn["model_route"]["provider"] != "home"
    assert prompts and "home_life" not in str(prompts)


def test_only_casual_local_prompt_uses_life(replay):
    service, client, _, prompts = replay
    receipt(service.db, NOON)
    enable(client, cloud_context="approved_memories")
    ask(client, CHAT, "ordinary", routing="cloud_assist")
    local_prompt, cloud_prompt = prompts
    assert projected(local_prompt)["mood_7d"] == "兴致高"
    instruction = local_prompt[0]["content"]
    assert (
        "home_life" in instruction and "正事" in instruction and "偏好" in instruction
    )
    assert "home_life" not in str(cloud_prompt) and "兴致高" not in str(cloud_prompt)
    work = "翻译这句话：你最近心情怎么样？"
    assert home_chat.answer(service, work, "work") is None
    ask(client, work, "translate", routing="local_only")
    assert prompts[-1][-1]["content"] == work
    assert projected(prompts[-1]) is None
    ask(client, "我今天很难过", "feelings", routing="local_only")
    assert "conversation_tone" in str(prompts[-1])
    assert projected(prompts[-1]) is None


@pytest.mark.parametrize(
    "extra",
    [
        {"source_check": "verified"},
        {"focus": "继续相关的进行中目标"},
        {"query_subject": "assistant"},
        {"chat_capabilities": ["test"]},
        {"task": "reasoning"},
    ],
)
def test_focus_wins_without_mutating_expression(extra):
    expression = {"kind": "assistant_expression", "home_life": {"mood_7d": "想歇歇"}}
    messages, _ = ModelRouter.local_messages(
        CHAT,
        {"entries": [], "assistant_expression": expression, **extra},
        {"local_context_window": 16384, "local_max_output_tokens": 1024},
    )
    assert "home_life" not in str(messages)
    assert "home_life" in expression
