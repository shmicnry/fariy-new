import json
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from fairy.models import ModelRouter
from tests.db import postgres_url


def test_stream_continues_with_latest_correction_from_same_topic(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "local-fixture")
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        calls.append(payload["messages"])
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply": "按周三的安排继续。", "outcome": "answered", "escalation_reason": "none",
        })}})

    app = create_app(postgres_url(tmp_path), token="owner", transport=httpx.MockTransport(respond))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    topic = client.post("/v2/sessions", json={"title": "排练"}).json()["session_id"]
    private = client.post("/v2/sessions", json={"title": "面试"}).json()["session_id"]

    def say(sid, text, reply):
        turn = app.state.service.start_turn(text, str(uuid4()), session_id=sid)
        return app.state.service.finish_turn(turn["id"], text=reply)

    say(topic, "帮我看看这个旧稿", "旧" * 11865)
    say(topic, "排练原定周二", "周二下午可以。")
    corrected = say(topic, "说错了，是周三", "好，按周三排。")
    say(private, "另一话题的机密", "面试是周一")
    current = "那就照这个时间继续吧"
    response = client.post("/v2/turns/stream", headers={"Idempotency-Key": str(uuid4())},
                           json={"text": current, "routing": "local_only", "session_id": topic})
    response.raise_for_status()
    turn = json.loads(response.text.splitlines()[-1])["turn"]
    assert turn["status"] == "completed", turn
    messages, = calls
    assert messages[-5:] == [
        {"role": "user", "content": "排练原定周二"},
        {"role": "assistant", "content": "周二下午可以。"},
        {"role": "user", "content": "说错了，是周三"},
        {"role": "assistant", "content": "好，按周三排。"},
        {"role": "user", "content": current},
    ]
    prompt = json.dumps(messages, ensure_ascii=False)
    assert all(value not in prompt for value in ("机密", "面试", corrected["evidence_id"]))
    assert corrected["id"] in turn["source_ids"]


def test_tight_model_window_preserves_recent_dialogue_over_earlier_turns():
    conf = {"local_context_window": 10000, "local_max_output_tokens": 512}
    old = {"kind": "recent_dialogue", "user": "原安排", "assistant": "a" * 3600}
    latest = {"kind": "recent_dialogue", "user": "改到周三", "assistant": "b" * 3600}
    messages, omitted = ModelRouter.local_messages("按这个时间继续", {"entries": [old, latest]}, conf)
    assert omitted == 1
    assert messages[-3:] == [
        {"role": "user", "content": latest["user"]},
        {"role": "assistant", "content": latest["assistant"]},
        {"role": "user", "content": "按这个时间继续"},
    ]


def test_oversized_latest_turn_does_not_revive_superseded_history(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    first = service.start_turn("原定周五", "first")
    service.finish_turn(first["id"], text="好")
    changed = service.start_turn("改为周六", "changed")
    service.finish_turn(changed["id"], text="很长的解释" * 3000)

    context, _ = service.model_context("现在是哪天？", recalled=[])
    assert context["omitted"] == 2
    assert not context["entries"]

    # A turn can also pass the character cap but exceed a model's byte budget.
    context = {"entries": [
        {"kind": "recent_dialogue", "user": "原定周五", "assistant": "好"},
        {"kind": "recent_dialogue", "user": "改为周六", "assistant": "细节" * 1800},
    ]}
    messages, omitted = ModelRouter.local_messages("现在是哪天？", context,
                                                    {"local_context_window": 10000, "local_max_output_tokens": 512})
    assert omitted == 2
    assert all("原定周五" not in message["content"] for message in messages)
