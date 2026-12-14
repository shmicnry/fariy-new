"""Today's review is an explicit, owner-only read, never a task action."""
from datetime import timedelta

import pytest

from tests.test_chat_todos import respond, send


def test_day_review_does_not_complete_cancel_or_expose_tomorrow(owner_app):
    app, client = owner_app
    send(client, "待办：取快递")
    send(client, "待办：交报告")
    send(client, "待办：订车票")
    send(client, "待办，明天下午三点开会")
    rows = {item["title"]: item for item in client.get("/v2/cards").json()}
    respond(client, rows["交报告"], "complete").raise_for_status()
    respond(client, rows["订车票"], "cancel").raise_for_status()
    before = client.get("/v2/cards").json()
    review = send(client, "今天待办复盘")
    assert review["model_route"]["provider"] == "reminders"
    assert "交报告" in review["reply"] and "取快递" in review["reply"]
    assert "订车票" not in review["reply"] and "开会" not in review["reply"]
    finished = send(client, "今天完成了哪些待办？")
    assert "交报告" in finished["reply"] and "取快递" not in finished["reply"]
    assert not finished.get("reminder")
    assert client.get("/v2/cards").json() == before
    assert "交报告" not in str(app.state.service.model_context("你好", recalled=[]))
    assert not app.state.service.list("model_invocation")


def test_review_stays_in_topic_unless_owner_explicitly_includes_all(owner_app):
    _, client = owner_app
    other = client.post("/v2/sessions", json={}).json()["session_id"]
    send(client, "待办：取快递")
    private = send(client, "待办：领取资料", sid=other)
    for row in client.get("/v2/cards").json():
        respond(client, row, "complete").raise_for_status()
    result = send(client, "我今天做完了哪些待办？")
    assert "取快递" in result["reply"] and "领取资料" not in result["reply"]
    result = send(client, "复盘一下今天所有话题的待办")
    assert "取快递" in result["reply"] and "领取资料" in result["reply"]
    client.delete(f"/v2/sessions/{other}/messages/{private['id']}-user").raise_for_status()
    result = send(client, "所有话题今天完成了哪些待办")
    assert "取快递" in result["reply"] and "领取资料" not in result["reply"]


@pytest.mark.parametrize("words", ["今天做完了", "你会复盘待办吗", "今天还剩多少个待办", "翻译：今天待办复盘",
                                   "别复盘今天的待办", "他说今天完成了哪些待办", "今天完成了哪些待办，明天再提醒"])
def test_review_requires_a_direct_question(words):
    from fairy.todo_review import answer_if_requested
    assert answer_if_requested(None, words, None) is None


def test_current_zone_excludes_prior_day_uses_actual_completion(owner_app, monkeypatch):
    from datetime import datetime, timezone
    from fairy import todo_review

    app, client = owner_app
    send(client, "待办，明天下午三点交报告")
    item, = client.get("/v2/cards").json()
    done = respond(client, item, "complete").raise_for_status().json()
    completed = datetime.fromisoformat(done["completed_at"])
    zone = timezone.utc

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (completed + timedelta(days=1)).astimezone(tz)

    monkeypatch.setattr(todo_review, "datetime", Clock)
    reply, sources = todo_review.answer_if_requested(app.state.service, "今天待办复盘", str(zone))
    assert "交报告" not in reply and not sources
    assert "时区" in todo_review.answer_if_requested(app.state.service, "今天待办复盘", "Bad/Zone")[0]


def test_summary_only_shows_first_ten_but_counts_all_today(owner_app):
    _, client = owner_app
    for index in range(11):
        send(client, f"待办：材料编号{index}")
    result = send(client, "今天复盘一下待办")
    assert "11 项" in result["reply"] and "前十项" in result["reply"]
    assert "材料编号0" in result["reply"] and "材料编号10" not in result["reply"]
