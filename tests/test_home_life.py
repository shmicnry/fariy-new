"""Replays isolated owner histories against the same life policy used by the worker."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fairy import home_life
from fairy.store import Event, Record
from sqlalchemy import event, select

from tests.test_home import NOON, action, setup

PATH = "/v2/home/life"
GOALS = PATH + "/goals"


@pytest.fixture
def clock(monkeypatch):
    instant = [NOON]
    monkeypatch.setattr(home_life, "_now", lambda: instant[0])
    return instant


def receipt(
    db,
    when,
    activity="game",
    verification="game_finished",
    status="completed",
    scope="owner",
    **extra,
):
    with db.tx() as s:
        row = db.add(
            s,
            scope,
            "home_activity",
            {
                "activity": activity,
                "verification": verification,
                "action": "start",
                **extra,
            },
            status,
        )
        row.created_at = when.isoformat()
        return row.id


def create(c, activity="game", **kwargs):
    return c.post(GOALS, json={"activity": activity, "target_days": 2, **kwargs})


def snapshot(c, **params):
    result = c.get(PATH, params=params).raise_for_status()
    assert "no-store" in result.headers["cache-control"]
    return result.json()


def test_permissions_boundaries_and_writes(owner_app, clock):
    app, c = owner_app
    assert create(c).status_code == 409
    setup(c, activities=["game"])
    token = c.post(
        "/v2/devices", json={"name": "v9"}, headers={"Idempotency-Key": "pair"}
    ).json()
    headers = {"Authorization": "Bearer " + token["token"]}
    assert c.get(PATH, headers=headers).status_code == 403
    assert (
        c.post(
            GOALS, json={"activity": "game", "target_days": 2}, headers=headers
        ).status_code
        == 403
    )
    for params in [{"day": "2026-12-13"}, {"day": "2026-11-12"}, {"space": "work"}]:
        assert c.get(PATH, params=params).status_code == 422
    for fields in [
        {"target_days": 1},
        {"target_days": 31},
        {"target_days": True},
        {"space": "research"},
        {"activity": "desktop"},
        {"title": "家庭密码"},
    ]:
        assert create(c, **fields).status_code == 422
    assert create(c, "read").status_code == 403
    goal = create(c, title="私人的目标").raise_for_status().json()
    assert create(c).status_code == 409
    with app.state.db.sessions() as s:
        assert "私人的目标" not in str(list(s.scalars(select(Event.payload))))
    c.post("/v2/home/stop").raise_for_status()
    assert snapshot(c)["plan"]["items"] == []
    url = GOALS + "/" + goal["id"]
    assert c.post(url + "/pause", json={"revision": 1}).status_code == 200
    assert c.post(url + "/resume", json={"revision": 2}).status_code == 409
    assert c.post(url + "/cancel", json={"revision": 2}).status_code == 200
    assert c.post(url + "/resume", json={"revision": 3}).status_code == 409
    assert snapshot(c)["goals"] == []
    with app.state.db.sessions() as s:
        assert "私人的目标" not in s.get(Record, goal["id"]).payload


def test_distinct_shanghai_days_and_paused_windows(owner_app, clock):
    app, c = owner_app
    db = app.state.db
    setup(c)
    receipt(db, NOON - timedelta(hours=1))
    g = create(c).raise_for_status().json()
    url = GOALS + "/" + g["id"]
    assert g["progress_days"] == 0
    receipt(db, NOON + timedelta(minutes=1))
    receipt(db, NOON + timedelta(minutes=2))
    clock[0] = NOON + timedelta(hours=1)
    assert snapshot(c)["goals"][0]["progress_days"] == 1
    assert c.post(url + "/pause", json={"revision": 1}).status_code == 200
    assert c.post(url + "/cancel", json={"revision": 1}).status_code == 409
    receipt(db, NOON + timedelta(hours=12))  # Shanghai midnight
    clock[0] = NOON + timedelta(hours=13)
    assert snapshot(c)["goals"][0]["progress_days"] == 1
    assert c.post(url + "/resume", json={"revision": 2}).status_code == 200
    receipt(db, NOON + timedelta(hours=14))
    clock[0] = NOON + timedelta(hours=15)
    goal = snapshot(c)["goals"][0]
    assert goal["status"] == "completed" and goal["days"] == [
        "2026-12-12",
        "2026-12-13",
    ]
    assert snapshot(c, day="2026-12-12")["review"]["items"][0]["verified"] == 3
    assert snapshot(c)["review"]["items"][0]["verified"] == 2


def test_verified_receipts_only_with_decay_and_no_content_leaks(owner_app, clock):
    app, c = owner_app
    db = app.state.db
    setup(
        c, activities=["game", "music", "video", "douyin", "read"], desktop_enabled=True
    )
    create(c, "music").raise_for_status()
    receipt(db, NOON, scope="visitor")
    receipt(db, NOON, space="work")
    receipt(db, NOON, status="revoked")
    receipt(db, NOON, status="unknown")
    receipt(db, NOON, "video", "playback_unverified")
    receipt(db, NOON, "douyin", "feed_unverified", post_ids=["abc"])
    receipt(
        db, NOON, "douyin", "feed_verified", post_ids=["111", "111"], requested_count=2
    )
    receipt(db, NOON, "douyin", "feed_verified", post_ids=["111"], requested_count=2)
    receipt(db, NOON, "douyin", "feed_verified", post_ids=None, requested_count=2)
    receipt(
        db,
        NOON,
        "music",
        "playback_progress_verified",
        media={"state": "progress", "start": 3, "end": 3},
    )
    receipt(
        db,
        NOON,
        "read",
        "text_extracted",
        source_ids=["missing"],
        media={"state": "reading", "start": 0, "end": 20},
    )
    with db.tx() as s:
        other = db.add(s, "owner", "home_knowledge", {"space": "life", "sha256": "abc"})
    receipt(
        db,
        NOON,
        "read",
        "text_extracted",
        source_ids=[other.id],
        media={"state": "reading", "start": 0, "end": 20, "version": "stale"},
    )
    assert snapshot(c)["review"]["items"] == []
    for _ in range(5):
        receipt(
            db,
            NOON,
            "music",
            "playback_progress_verified",
            source="秘密文字",
            media={"state": "progress", "start": 3, "end": 7.5},
        )
    fresh = snapshot(c)
    assert "秘密文字" not in str(fresh)
    assert fresh["goals"][0]["progress_days"] == 1
    assert fresh["review"]["items"] == [
        {"activity": "music", "verified": 5, "blocked": 0}
    ]
    assert 0 < fresh["mood"]["score"] <= 100
    assert fresh["traits"]["music"]["days"] == 1
    clock[0] += timedelta(days=3)
    later = snapshot(c)
    assert 0 < later["mood"]["score"] < fresh["mood"]["score"]
    assert 0 < later["traits"]["music"]["score"] < fresh["traits"]["music"]["score"]
    clock[0] += timedelta(days=31)
    old = snapshot(c)
    assert old["mood"]["score"] == old["traits"]["music"]["score"] == 0
    assert old["goals"][0]["progress_days"] == 1


def test_actual_read_withdrawal_recomputes_all_projections(owner_app):
    _, c = owner_app
    setup(c)
    create(c, "read").raise_for_status()
    c.post(
        "/v2/home/shelf/read",
        params={"filename": "私人书籍.txt"},
        content="书里提到东边的花园。".encode(),
    ).raise_for_status()
    book = action(c, activity="read").raise_for_status().json()
    data = snapshot(c)
    assert "私人书籍" not in str(data) and "花园" not in str(data)
    assert data["goals"][0]["progress_days"] == 1
    assert data["traits"]["read"]["days"] == 1
    assert data["traits"]["read"]["feedback"] == 0
    c.delete("/v2/home/knowledge/" + book["source_ids"][0]).raise_for_status()
    data = snapshot(c)
    assert data["goals"][0]["progress_days"] == 0
    assert data["review"]["items"] == [] and data["mood"]["score"] == 0
    assert data["traits"]["read"]["days"] == 0


def test_worker_life_choice_revalidated_and_constrained(owner_app, clock, monkeypatch):
    from fairy import home_intent

    app, c = owner_app
    setup(c, activities=["read", "game"], autonomous=True, daily_limit=1)
    goal = create(c).raise_for_status().json()
    assert snapshot(c)["plan"]["items"][0]["activity"] == "game"
    first = app.state.home.tick(NOON)
    assert first["activity"] == "game" and "目标" in first["reason"]
    assert app.state.home.tick(NOON + timedelta(hours=4)) is None
    assert app.state.home.tick(NOON + timedelta(hours=13)) is None
    setup(c, interests={"game": 0})
    assert not any(i["activity"] == "game" for i in snapshot(c)["plan"]["items"])
    clock[0] += timedelta(days=2)
    setup(c, interests={"game": 5, "read": 2})

    def cancel(*args):
        c.post(
            GOALS + "/" + goal["id"] + "/cancel", json={"revision": 1}
        ).raise_for_status()
        return {"activity": "game", "wish": "旧目标"}

    app.state.home.storage.save_source("read", "alternative.txt", "候选读物。".encode())
    monkeypatch.setattr(home_intent, "prefer", cancel)
    result = app.state.home.tick(clock[0])
    assert result["activity"] == "read" and "旧目标" not in str(result)
    c.post("/v2/home/stop").raise_for_status()
    assert app.state.home.tick(clock[0] + timedelta(days=1)) is None


def test_personality_and_mood_replay_but_never_override_feedback(owner_app, clock):
    app, c = owner_app
    db = app.state.db
    setup(
        c,
        activities=["game", "read"],
        interests={"game": 4, "read": 3},
        autonomous=True,
        local_choice=False,
    )

    def options():
        with db.sessions() as s:
            return app.state.home._options(
                s, home_life.preferences(s)[0], clock[0], False
            )

    # Same prior at baseline. Positive mood favors an activity not yet tried.
    assert options()[0][1].activity == "game"
    receipt(db, NOON)
    assert options()[0][1].activity == "read"
    assert "兴致高" in options()[0][2]
    for days in (1, 2, 3):
        receipt(db, NOON - timedelta(days=days))
    data = snapshot(c)
    assert data["personality"]["persistence"]["days"] == 3
    assert data["personality"]["variety"]["days"] == 0
    assert data["mood"]["evidence"][0]["verified"] == ["game"]
    assert options()[0][1].activity == "game"
    assert "坚持" in options()[0][2]
    for days in (0, 1):
        receipt(
            db,
            NOON - timedelta(days=days),
            "douyin",
            "feed_verified",
            post_ids=["123456"],
            requested_count=1,
        )
    assert snapshot(c)["personality"]["variety"]["days"] == 2
    assert "多尝试" in next(
        reason for _, option, reason in options() if option.activity == "read"
    )
    latest = receipt(db, NOON)
    c.post(
        "/v2/home/actions/" + latest + "/feedback", json={"score": -1}
    ).raise_for_status()
    create(c).raise_for_status()
    assert all(
        "生活目标" not in reason
        for _, option, reason in options()
        if option.activity == "game"
    )
    clock[0] += timedelta(days=30)
    faded = snapshot(c)
    assert all(not item["score"] for item in faded["personality"].values())
    assert faded["traits"]["game"]["feedback"] == -1


def test_blocked_is_not_progress_and_manual_plan_stays_advisory(owner_app, clock):
    app, c = owner_app
    setup(c, activities=["video", "game"], desktop_enabled=True, autonomous=False)
    create(c).raise_for_status()
    for _ in range(10):
        receipt(app.state.db, NOON, status="blocked", verification="resource_low")
    data = snapshot(c)
    assert data["goals"][0]["progress_days"] == 0
    assert data["mood"]["score"] == -14
    assert data["plan"]["automatic"] is False
    assert data["plan"]["items"][0]["activity"] == "game"
    assert "减少桌面操作" in data["plan"]["items"][0]["reason"]
    assert app.state.home.tick(NOON) is None


def test_same_activity_race_and_batched_goal_projection(owner_app, clock):
    app, c = owner_app
    kinds = ["game", "read", "music", "video", "douyin"]
    setup(c, activities=kinds, desktop_enabled=True)
    with ThreadPoolExecutor(2) as pool:
        race = list(pool.map(lambda _: create(c), range(2)))
    assert sorted(r.status_code for r in race) == [200, 409]
    for name in kinds[1:]:
        create(c, name).raise_for_status()
    db = app.state.db
    receipt(db, NOON)
    receipt(
        db,
        NOON,
        "video",
        "playback_progress_verified",
        media={"state": "progress", "start": 1, "end": 4.3},
    )
    calls = []

    def inspect_query(connection, cursor, statement, *unused):
        if "home_activity" in statement:
            calls.append(statement)

    event.listen(db.engine, "before_cursor_execute", inspect_query)
    try:
        goals = snapshot(c)["goals"]
    finally:
        event.remove(db.engine, "before_cursor_execute", inspect_query)
    assert len(calls) <= 2
    assert len(goals) == len(kinds)
    assert {g["activity"] for g in goals if g["progress_days"]} == {"game", "video"}


def test_life_study_direction_suppresses_undirected_plan_until_removed(
    owner_app, clock
):
    _, c = owner_app
    setup(c, activities=["read"], autonomous=True)
    create(c, "read").raise_for_status()
    body = {"topic": "青鸟计划", "collect": False, "revision": 0}
    c.put("/v2/home/study/work", json=body).raise_for_status()
    assert snapshot(c)["plan"]["items"][0]["activity"] == "read"
    path = "/v2/home/study/life"
    c.put(path, json=body).raise_for_status()
    assert snapshot(c)["plan"]["items"] == []
    c.post(path + "/pause", json={"revision": 1}).raise_for_status()
    assert snapshot(c)["plan"]["items"] == []
    c.delete(path, params={"revision": 2}).raise_for_status()
    assert snapshot(c)["plan"]["items"][0]["activity"] == "read"


@pytest.mark.parametrize(
    "space,status",
    [("work", "completed"), ("research", "completed"), ("life", "revoked")],
)
def test_private_history_consumes_budget_but_cannot_bias_life(
    owner_app, clock, monkeypatch, space, status
):
    from fairy import home_chat, home_explore, home_intent

    app, c = owner_app
    home = app.state.home
    setup(
        c,
        activities=["read", "game", "music"],
        autonomous=True,
        auto_learn=True,
        daily_limit=1,
        interval_minutes=60,
    )
    receipt(
        home.db,
        NOON,
        "read",
        "source_indexed",
        status=status,
        space=space,
        autonomous=True,
        reason="其他方向",
        summary="不能进入生活上下文",
    )
    with home.db.sessions() as s:
        prefs, _ = home_life.preferences(s)
        assert not home._options(s, prefs, NOON + timedelta(hours=2), False)
        assert (
            home_explore._eligible(s, NOON + timedelta(hours=2), None, None, None)
            is None
        )
    setup(c, daily_limit=2)
    with home.db.sessions() as s:
        prefs, _ = home_life.preferences(s)
        assert not home._options(s, prefs, NOON + timedelta(minutes=30), False)
        assert (
            home_explore._eligible(s, NOON + timedelta(minutes=30), None, None, None)
            is None
        )
        assert (
            home._options(s, prefs, NOON + timedelta(hours=2), False)[0][1].activity
            == "read"
        )
        _, candidates = home_explore._eligible(
            s, NOON + timedelta(hours=2), None, None, None
        )
        assert candidates[0] == "read"
    assert snapshot(c)["plan"]["items"][0]["activity"] == "read"
    assert "latest" not in home_chat.expression(home.db)
    assert "不能进入生活" not in home_chat.answer(home, "居家活动记录", "r")[0]
    seen = []

    def choose(db, prefs, options, recent):
        seen.append(recent)
        return {"activity": "game", "wish": ""}

    monkeypatch.setattr(home_intent, "prefer", choose)
    assert home.run(current=NOON + timedelta(hours=2))["activity"] == "game"
    assert seen == [[]]


def test_other_space_feedback_cannot_replace_or_reactivate_life_ratings(
    owner_app, clock
):
    app, c = owner_app
    db = app.state.db
    setup(c)
    link = "/v2/home/actions/{}/feedback"
    local = receipt(db, NOON, "read", "source_indexed")
    foreign = receipt(db, NOON, "read", "source_indexed", space="work")
    c.post(link.format(local), json={"score": 1}).raise_for_status()
    assert c.post(link.format(foreign), json={"score": -2}).status_code == 404
    assert snapshot(c)["traits"]["read"]["feedback"] == 1
    c.post(link.format(local), json={"score": 0}).raise_for_status()
    with db.tx() as s:
        for rid in (local, foreign):
            db.add(
                s,
                "owner",
                "home_interest",
                {"activity": "read", "score": 2, "source_ids": [rid]},
            )
        s.get(Record, local).status = "revoked"
    assert snapshot(c)["traits"]["read"]["feedback"] == 0
    assert not app.state.home.status()["feedback"]


def test_withdrawal_during_local_selection_invalidates_old_context(
    owner_app, monkeypatch
):
    from fairy import home_intent

    app, c = owner_app
    setup(c, activities=["game", "read"], temperament="quiet", autonomous=True)
    source = c.post(
        "/v2/home/knowledge", json={"title": "周记", "text": "写下几行文字。"}
    ).json()
    rid = receipt(
        app.state.db,
        NOON - timedelta(days=40),
        "read",
        "text_extracted",
        autonomous=False,
        source_ids=[source["id"]],
    )

    def withdraw(db, prefs, options, recent):
        assert recent[0]["id"] == rid
        c.delete("/v2/home/knowledge/" + source["id"]).raise_for_status()
        return {"activity": "read", "wish": "旧上下文"}

    monkeypatch.setattr(home_intent, "prefer", withdraw)
    result = app.state.home.run(current=NOON)
    assert result["activity"] == "game" and result["decided_by"] == "interests"
