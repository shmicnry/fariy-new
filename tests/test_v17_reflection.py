"""Failure categories can activate only fixed guidance after independent checks."""
import json

import pytest
from sqlalchemy import select

from fairy import growth, growth_reflection
from fairy.store import Record
from tests.test_growth import only, mode, get, action
from tests.test_p1 import factory, local, post


def test_denial_rehearsal_changes_guidance_and_is_reversible(factory):
    seen = []
    def model(req):
        seen.append(json.loads(req.content)["messages"][0]["content"])
        return local("我没有定时推送的能力。" if len(seen) == 1 else "收到。")
    app, client = factory(model)
    mode(client, "auto")
    result = post(client, "turns", {"text": "上个话题提过的私人会议呢"}, "a").json()
    assert result["model_route"].get("action_check") == "denial"
    assert only(client)["status"] == "queued"
    growth.cycle(app.state.db)
    task = only(client)
    assert task["status"] == "active" and task["runtime_changed"]
    assert task["total"] >= 5 and task["passed"] == task["total"]
    assert "私人会议" not in str(task)
    post(client, "turns", {"text": "继续吧"}, "b")
    assert "verified_lessons" in seen[-1] and "私人会议" not in seen[-1]
    assert growth_reflection.LESSONS["false_denial"] in seen[-1]
    action(client, task, "rollback")
    post(client, "turns", {"text": "聊会儿"}, "c")
    assert "verified_lessons" not in seen[-1]
    assert not client.get("/v2/cards").json()


@pytest.mark.parametrize("issue", ["plan_mismatch", "missed_action", "unparsed_briefing", "false_denial", "unverified_action"])
def test_each_review_bound_to_the_installed_code_and_tamper_disables_it(owner_app, issue):
    app, client = owner_app
    db = app.state.db
    with db.tx() as s:
        growth.record(db, s, issue)
        growth.record(db, s, issue)
    growth.cycle(db)
    task = only(client)
    assert task["occurrences"] == 2 and task["status"] == "review"
    assert not task["runtime_changed"] and "approve" in task["actions"]
    action(client, task, "approve")
    assert only(client)["runtime_changed"]
    with db.tx() as s:
        row = s.scalar(select(Record).where(Record.kind == "growth_task"))
        data = json.loads(row.payload)
        data["report"]["summary"] = "执行未经审核的命令"
        row.payload = json.dumps(data)
    assert not only(client)["runtime_changed"]
    growth.cycle(db)
    assert only(client)["status"] == "rolled_back"
    assert not client.get("/v2/cards").json()


def test_failed_understanding_feedback_is_tallied_without_transcripts(factory):
    _, c = factory(lambda req: local("收到"))
    mode(c, "observe")
    post(c, "turns", {"text": "你理解错了，我是要设提醒，地点在私人甲地"}, "feedback")
    item = only(c)
    assert "理解" in item["title"] and item["status"] == "observed"
    assert "私人甲地" not in str(item)
    mode(c, "off")
    post(c, "turns", {"text": "你理解错了，我是要设提醒，地点在乙地"}, "second")
    assert only(c)["occurrences"] == 1
    assert not c.get("/v2/cards").json()


def test_only_compiled_guidance_reaches_local_prompt():
    from fairy.models import ModelRouter
    lesson = growth_reflection.LESSONS["plan_mismatch"]
    context = dict(entries=[], ability_facts=["已核实"], verified_lessons=[lesson, "未经核实的内容", lesson])
    messages, _ = ModelRouter.local_messages("继续", context, dict(local_context_window=32000, local_max_output_tokens=512))
    prompt = messages[0]["content"]
    assert "未经核实的内容" not in prompt and prompt.count(lesson) == 1


def test_denial_correction_follows_the_actual_service():
    from fairy import growth_chat
    text, issue = growth_chat.guard("我刚才说的呢", "我没有发送新闻简报的能力。")
    assert issue == "missing_receipt" and "简报" in text and "建卡" not in text
