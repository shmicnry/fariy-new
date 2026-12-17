from fairy import briefings
from tests.test_v18_brief import DAILY, SAVE, ask, diary, fix, ready, settings
from tests.test_v19_continuity import mind


def test_resume_preserves_start_date_but_requires_fresh_city_confirmation(diary):
    db, c, _ = diary
    ready(diary)
    original = ask(c, DAILY.replace("以后", "从明天起"), fix())
    start = original["model_route"]["weather_draft"]["start"]
    assert start
    resumed = ask(c, "继续上次的简报")
    assert resumed["model_route"]["weather_draft"]["start"] == start
    assert start in resumed["reply"] and "鄂尔多斯" not in resumed["reply"]
    ask(c, "杭州")
    assert not settings(db).get("brief_turn")
    saved = ask(c, SAVE)
    assert saved["model_route"]["brief_schedule"]["start"] == start
    assert settings(db)["brief_city"] == "杭州"


def test_declining_a_single_draft_keeps_the_other_draft_and_active_subscription(diary):
    db, c, _ = diary
    ready(diary)
    active = ask(c, "每天8点给我发新闻简报")
    assert settings(db)["brief_turn"] == active["id"]
    first = ask(c, DAILY)
    second = ask(c, DAILY.replace("9点", "10点"))
    assert len(mind(c)["goals"]) == 2
    declined = ask(c, "取消本次简报设置")
    assert declined["model_route"]["v18_task"]["state"] == "cancelled"
    assert not declined["model_route"].get("brief_cancelled")
    assert second["id"] in declined["source_ids"]
    remaining, = mind(c)["goals"]
    assert "09:00" in remaining["detail"]
    assert ask(c, "继续上次的简报")["model_route"]["resumed_from"] == first["id"]
    assert settings(db)["brief_turn"] == active["id"]
    assert ask(c, "取消每日简报")["model_route"]["brief_cancelled"]
    assert not settings(db).get("brief_turn") and not mind(c)["goals"]


def test_failed_cancellation_keeps_active_subscription_and_draft(diary, monkeypatch):
    db, c, _ = diary
    ready(diary)
    active = ask(c, "每天8点给我发新闻简报")
    ask(c, DAILY)
    monkeypatch.setattr(briefings, "_save", lambda *args: False)
    assert not ask(c, "取消每日简报")["model_route"].get("brief_cancelled")
    assert settings(db)["brief_turn"] == active["id"] and len(mind(c)["goals"]) == 1
