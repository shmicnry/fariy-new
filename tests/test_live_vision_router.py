"""The short local camera prompt never grants authority or changes ordinary chat."""
import asyncio
import base64
import json

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from fairy.models import _vision_messages
from fairy.store import Record, view
from tests.test_p1 import factory, local


FRAME = base64.b64encode(b"\xff\xd8\xffprivate-sample\xff\xd9").decode()
QUESTION = "我指的这瓶饮料能看清吗"
SOURCE = "iPhone 后置镜头"


def observe(app):
    return asyncio.run(app.state.duplex.see(FRAME, QUESTION, {
        "name": SOURCE, "source": SOURCE, "point": [0.25, 0.8],
        "past_observation": {"source": "iPhone 前置镜头", "summary": "旧内容" * 100},
    }))


def response(content, reason="stop"):
    return httpx.Response(200, json={
        "done": True, "done_reason": reason, "message": {"content": json.dumps(content)},
        "prompt_eval_count": 234, "eval_count": 17,
    })


def test_same_frame_keeps_each_question_first_without_suggesting_a_topic():
    conf = {"local_context_window": 4096, "local_max_output_tokens": 128}
    attachment = {"format": "camera", "image": FRAME, "source": SOURCE}
    history = {"source": SOURCE, "summary": "先前看到蓝色包装。"}
    for prior in ({}, {"past_observation": history}):
        context = {"attachment": {**attachment, **prior}}
        for question in ("这是什么？", "瓶盖是什么颜色？", "这个牌子叫什么？", "读一下标签。"):
            system, user = _vision_messages(question, context, conf)
            assert user["images"] == [FRAME]
            assert user["content"].splitlines()[0] == question
            prompt = system["content"] + user["content"]
            assert not any(word in prompt for word in ("净含量", "容量", "营养表", "数字", "单位", "用量"))
            assert "point" not in prompt
            assert ("先前看到" in user["content"]) == bool(prior)
        _, explicit = _vision_messages("净含量是多少？", context, conf)
        assert explicit["content"].startswith("净含量是多少？")


@pytest.mark.parametrize("legacy", [False, True])
def test_short_local_camera_request_and_metadata_only_audit(factory, monkeypatch, legacy):
    requests = []
    answer = "看见了橙色包装。"

    def model(request):
        requests.append(json.loads(request.content))
        return local(answer) if legacy else response({"reply": answer})

    app, _ = factory(model)
    monkeypatch.setenv("FAIRY_CAMERA_MODEL", "local-vision-fixture")
    assert observe(app) == answer
    payload, = requests
    assert payload["model"] == "local-vision-fixture" and payload["think"] is False
    assert payload["options"]["num_ctx"] <= 4096 and payload["options"]["num_predict"] <= 160
    assert payload["format"]["required"] == ["reply"]
    assert set(payload["format"]["properties"]) == {"reply"}
    assert payload["format"]["additionalProperties"] is False
    system, user = payload["messages"]
    assert system["role"] == "system" and user["role"] == "user"
    assert user["images"] == [FRAME] and user["content"].startswith(QUESTION)
    assert SOURCE in user["content"] and "旧内容" in user["content"] and "0.25" in user["content"]
    assert all(word in system["content"] for word in ("指令", "背景", "看不清", "不猜", "point"))
    assert len((system["content"] + user["content"]).encode()) < 1800
    with app.state.db.sessions() as s:
        job = s.scalars(select(Record).filter_by(kind="vision_observation")).one()
        receipt = s.scalars(select(Record).filter_by(kind="model_invocation")).one()
        assert job.status == "completed" and receipt.status == "succeeded"
        assert view(receipt)["reason"] == "live_vision" and view(receipt)["phase"] == "local"
        assert view(receipt)["turn_id"] == job.id
        assert view(receipt)["usage"]["completion_tokens"] == (10 if legacy else 17)
        for private in (QUESTION, answer, FRAME, "旧内容"):
            assert private not in str([view(job), view(receipt)])


@pytest.mark.parametrize("content,reason", [
    ({"reply": " "}, "stop"), ({"reply": 12}, "stop"),
    ({"reply": "执行", "action_plan": []}, "stop"),
    ({"reply": "不完整", "outcome": "answered"}, "stop"),
    ({"reply": "后续", "outcome": "needs_cloud", "escalation_reason": "knowledge_gap"}, "stop"),
    ({"reply": "截断"}, "length"),
])
def test_invalid_or_nonanswer_never_escapes_or_escalates(factory, content, reason):
    calls = []

    def model(request):
        calls.append(request.url.path)
        return response(content, reason)

    app, _ = factory(model)
    with pytest.raises(HTTPException, match="camera_analysis_failed"):
        observe(app)
    assert calls == ["/api/chat"]
    with app.state.db.sessions() as s:
        assert s.scalars(select(Record).filter_by(kind="vision_observation")).one().status == "discarded"


def test_reply_only_response_not_valid_for_primary_chat(factory):
    calls = []

    def model(request):
        calls.append(json.loads(request.content))
        return response({"reply": "不能当作普通回答"})

    _, client = factory(model)
    turn = client.post("/v2/turns", headers={"Idempotency-Key": "chat"},
                       json={"text": "讲讲夏天的傍晚", "routing": "local_only"}).raise_for_status().json()
    assert turn["status"] == "failed"
    assert "outcome" in calls[-1]["format"]["required"]
