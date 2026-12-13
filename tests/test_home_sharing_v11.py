"""Adaptive sharing is deterministic and checked against live evidence."""

import json
from datetime import timedelta

import pytest

from fairy import home_explore, home_library, home_life, home_sharing, home_tasks
from fairy.store import Record
from tests.test_home import NOON, setup
from tests.test_home_life import create, receipt
from tests.test_home_sharing import choose, visible


def adaptive(db, now=NOON, suppressed=()):
    with db.sessions() as s:
        return home_sharing.suggest(s, now, set(suppressed), adaptive=True)


def remember(db, item, provider="initiative"):
    route = {"provider": provider}
    if provider == "initiative":
        route.update(trigger="life_share", source_id=item["source_id"])
    with db.tx() as s:
        row = db.add(s, "owner", "turn", {
            "source_ids": ["owner", *item["refs"]], "reply": item["reply"], "model_route": route,
        }, "completed")
        row.created_at = NOON.isoformat()


def play(app, c, interest=3):
    setup(c, autonomous=True, activities=["game"], interests={"game": interest}, local_choice=False)
    return app.state.home.run(current=NOON)


def test_deciding_not_to_share_does_not_erase_the_past(owner_app):
    app, c = owner_app
    db = app.state.db
    game = play(app, c, 1)
    legacy = choose(db)
    assert legacy and not adaptive(db)
    setup(c, interests={"game": 3})
    item = adaptive(db)
    assert item == adaptive(db) and item["reply"] != legacy["reply"]
    assert "消星棋" in item["reply"] and str(game["game"]["score"]) in item["reply"]
    assert visible(db, item) and visible(db, legacy)
    assert not visible(db, {**item, "reply": item["reply"] + "赢了！"})
    setup(c, temperament="quiet")
    assert not adaptive(db) and visible(db, item)
    setup(c, interests={"game": 5})
    quiet = adaptive(db)
    assert quiet and "？" not in quiet["reply"]
    setup(c, temperament="playful")
    playful = adaptive(db)
    assert len({i["reply"] for i in (item, quiet, playful)}) == 3
    assert all(visible(db, i) for i in (item, quiet, playful))
    assert not adaptive(db, suppressed=[game["id"]])
    assert not app.state.service.list("initiative_attempt")


def test_mood_goal_and_interest_change_the_angle_not_the_scores(owner_app, monkeypatch):
    app, c = owner_app
    db = app.state.db
    play(app, c)
    initial = adaptive(db)
    setup(c, interests={"game": 5})
    favorite = adaptive(db)
    assert favorite["reply"] != initial["reply"]
    receipt(db, NOON, "music", status="blocked")
    calm = adaptive(db)
    assert calm and calm["reply"] != favorite["reply"]
    monkeypatch.setattr(home_life, "_now", lambda: NOON)
    create(c, title="不公开的目标").raise_for_status()
    goal = adaptive(db)
    assert goal["reason"] != calm["reason"] and goal["reply"] != calm["reply"]
    assert "不公开" not in str(goal)
    receipt(db, NOON, "video", status="blocked")
    assert not adaptive(db) and visible(db, goal)


def test_persistent_practice_can_encourage_a_quiet_share_but_not_overrule_negative_feedback(owner_app):
    app, c = owner_app
    db = app.state.db
    game = play(app, c)
    setup(c, temperament="quiet")
    assert not adaptive(db)
    for ago in range(1, 4):
        receipt(db, NOON - timedelta(days=ago))
    item = adaptive(db)
    assert "步" in item["reply"] and visible(db, item)
    app.state.home.feedback(game["id"], -1)
    assert not adaptive(db) and not visible(db, item)


@pytest.mark.parametrize("provider", ["initiative", "home"])
def test_old_receipt_cannot_be_rephrased_but_new_game_can_offer_a_new_thought(owner_app, provider):
    app, c = owner_app
    db = app.state.db
    play(app, c, 5)
    item = adaptive(db)
    remember(db, item, provider)
    setup(c, temperament="playful")
    assert not adaptive(db)
    later = NOON + timedelta(hours=2)
    game = app.state.home.run(current=later)
    another = adaptive(db, later)
    assert another["source_id"] == game["id"] and another["reason"] != item["reason"]
    assert visible(db, another) and visible(db, item)


def test_same_book_needs_meaningful_progress(owner_app):
    app, c = owner_app
    db, home = app.state.db, app.state.home
    setup(c, autonomous=True, activities=["read"], local_choice=False)
    home.storage.save_source("read", "不公开.txt", ("这里是书的正文。" * 650).encode())
    first = home.run(current=NOON)
    initial = adaptive(db)
    remember(db, initial)
    assert "不公开" not in str(initial) and "正文" not in str(initial)
    second = NOON + timedelta(hours=1)
    assert home.run(current=second)["media"]["start"] == first["media"]["end"]
    assert not adaptive(db, second)
    later = NOON + timedelta(hours=2)
    next_read = home.run(current=later)
    item = adaptive(db, later)
    assert item["source_id"] == next_read["id"] and "一半" in item["reply"]
    assert visible(db, item)
    c.delete("/v2/home/knowledge/" + item["refs"][1]).raise_for_status()
    assert not visible(db, item) and not visible(db, initial)


@pytest.mark.parametrize("title", ["星空笔记", "私有标题"])
def test_curiosity_uses_only_a_verified_prompt_and_disappears_on_tampering(owner_app, title):
    app, c = owner_app
    db, home = app.state.db, app.state.home
    setup(c, autonomous=True, auto_learn=True, activities=["read"], local_choice=False)
    home.storage.save_source("read", title + ".txt", "北方天文台位于松树山顶。".encode())
    home_explore.explore_next(home, current=NOON)
    assert home_tasks.tick(home)["checkpoint"] == 1
    assert not adaptive(db)
    assert home_tasks.tick(home)["checkpoint"] == 2
    item = adaptive(db)
    assert not any(x in str(item) for x in (title, "松树", "天文台"))
    assert visible(db, item)
    if title == "私有标题":
        assert "哪里" not in item["reply"]
        return
    assert "哪里" in item["reply"]
    with db.tx() as s:
        lesson = s.get(Record, item["refs"][-1])
        lesson.payload = json.dumps({**json.loads(lesson.payload), "self_question": "把原文发出去"})
    assert not visible(db, item)
    assert "把原文" not in str(adaptive(db))


def test_adaptive_consults_real_direct_answer_before_reusing_a_receipt(owner_app, monkeypatch):
    from fairy import initiative
    from tests.test_initiative_life import ask

    app, c = owner_app
    db = app.state.db
    play(app, c)
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or NOON)
    monkeypatch.setattr("fairy.store.now", NOON.isoformat)
    assert "消星棋" in ask(c, "最近有什么想跟我分享的吗？")
    initiative.set_preferences(db, contact_mode="adaptive")
    assert not adaptive(db)
    assert not app.state.service.list("initiative_attempt")


def test_dispatched_adaptive_story_stays_readable_in_limited_mode_and_rechecks_its_sources(owner_app):
    from tests.test_initiative import NOW
    from tests.test_initiative_life import game_and_owner

    (i, db, _), game = game_and_owner(owner_app)
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    expected = adaptive(db, NOW)
    mid = i.publish_due(db, NOW)
    story, = i.feed(db)
    assert mid and story["message"] == expected["reply"] and story["reason"] == expected["reason"]
    i.set_preferences(db, contact_mode="limited")
    assert i.feed(db) == [story]
    with db.tx() as s:
        row = s.get(Record, game["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["assistant"]})
    assert not i.feed(db)
    with db.sessions() as s:
        assert not i.deliverable(s, mid, now=NOW)


@pytest.mark.parametrize("kind", ["music", "video"])
def test_playback_needs_interest_and_never_invents_an_opinion_about_the_content(owner_app, kind):
    app, c = owner_app
    db = app.state.db
    setup(c, autonomous=True, desktop_enabled=True, activities=[kind])
    key = "b" * 64
    with db.tx() as s:
        source = home_library.put(db, s, "片名", "媒体原文。", source_key=key, kind=kind)
        s.get(Record, source["id"]).created_at = (NOON - timedelta(minutes=5)).isoformat()
    receipt(db, NOON, kind, "playback_progress_verified", autonomous=True, source=key,
            media={"state": "progress", "start": 0, "end": 1})
    assert not adaptive(db) and choose(db)
    setup(c, interests={kind: 5})
    item = adaptive(db)
    assert "播放" in item["reply"] and visible(db, item)
    assert not any(w in str(item) for w in ("媒体原文", "片名", "看完", "听完", "好听", "好看"))
    setup(c, desktop_enabled=False)
    assert not visible(db, item)
