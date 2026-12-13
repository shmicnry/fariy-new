"""The owner opts into a small goal. Receiving a suggestion can never schedule a task."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from fairy import home_life
from fairy.store import Record
from tests.test_home import NOON, setup
from tests.test_home_life import PATH, receipt, snapshot

SUGGEST = PATH + "/suggestions/"
RATING = "/v2/home/actions/{}/feedback"


@pytest.fixture
def history(owner_app, monkeypatch):
    app, c = owner_app
    clock = [NOON]
    monkeypatch.setattr(home_life, "_now", lambda: clock[0])
    setup(c, activities=["game"], autonomous=True)
    db = app.state.db
    first = receipt(db, NOON - timedelta(days=1), title="不应显示的私人标题")
    assert snapshot(c).get("suggestion") is None
    receipt(db, NOON)
    receipt(db, NOON, space="work")
    receipt(db, NOON, status="revoked")
    second = receipt(db, NOON)
    assert (
        snapshot(c).get("suggestion") is None
    )  # Repetition alone is not consent or preference.
    c.post(RATING.format(second), json={"score": 1}).raise_for_status()
    return db, c, first, second, clock


def test_owner_acceptance_is_atomic_not_an_activity(history):
    db, c, _, _, _ = history
    info = snapshot(c)
    candidate = info["suggestion"]
    assert candidate["activity"] == "game" and candidate["days"] == 2
    assert candidate["target_days"] == 3 and "私人标题" not in str(candidate)
    assert snapshot(c)["suggestion"] == candidate and info["goals"] == []
    payload = {"token": candidate["token"]}
    assert (
        c.post(SUGGEST + "accept", json=dict(payload, activity="douyin")).status_code
        == 422
    )
    assert (
        c.post(
            SUGGEST + "accept",
            headers={"Authorization": "Bearer invalid"},
            json=payload,
        ).status_code
        == 401
    )
    with ThreadPoolExecutor(2) as pool:
        responses = list(
            pool.map(lambda _: c.post(SUGGEST + "accept", json=payload), range(2))
        )
    assert sorted(r.status_code for r in responses) == [200, 409]
    data = snapshot(c)
    (goal,) = data["goals"]
    assert goal["activity"] == "game" and goal["target_days"] == 3
    assert goal["progress_days"] == 0
    assert data["suggestion"] is None
    with db.sessions() as s:
        assert (
            s.scalar(
                select(func.count())
                .select_from(Record)
                .where(Record.kind == "home_task")
            )
            == 0
        )
    c.post(
        PATH + "/goals/" + goal["id"] + "/cancel", json={"revision": goal["revision"]}
    ).raise_for_status()
    assert snapshot(c)["suggestion"] is None


@pytest.mark.parametrize(
    "change", ["withdraw", "negative", "expiry", "autonomy", "busy"]
)
def test_stale_suggestion_cannot_create_goal(history, change):
    db, c, first, second, clock = history
    payload = {"token": snapshot(c)["suggestion"]["token"]}
    if change == "withdraw":
        with db.tx() as s:
            s.get(Record, first).status = "revoked"
    elif change == "negative":
        c.post(RATING.format(second), json={"score": -1}).raise_for_status()
    elif change == "autonomy":
        setup(c, activities=["game"], autonomous=False)
    elif change == "busy":
        with db.tx() as s:
            db.add(
                s, "owner", "home_help", {"activity": "game", "code": "resource_low"}
            )
    else:
        clock[0] += timedelta(days=8)
    assert snapshot(c)["suggestion"] is None
    assert c.post(SUGGEST + "accept", json=payload).status_code == 409
    assert snapshot(c)["goals"] == []


def test_dismiss_suppresses_proposal_across_clients(history):
    _, c, _, _, clock = history
    payload = {"token": snapshot(c)["suggestion"]["token"]}
    c.post(SUGGEST + "dismiss", json=payload).raise_for_status()
    clock[0] += timedelta(days=1)
    state = c.get("/api/v1/home/life").raise_for_status().json()
    assert not state["goals"] and state["suggestion"] is None
    assert c.post(SUGGEST + "accept", json=payload).status_code == 409


def test_cancelled_manual_goal_does_not_resurface_as_a_suggestion(history):
    _, c, _, _, _ = history
    decision = {"token": snapshot(c)["suggestion"]["token"]}
    created = (
        c.post(PATH + "/goals", json={"activity": "game", "target_days": 3})
        .raise_for_status()
        .json()
    )
    c.post(
        PATH + "/goals/" + created["id"] + "/cancel",
        json={"revision": created["revision"]},
    ).raise_for_status()
    assert snapshot(c)["suggestion"] is None
    assert c.post(SUGGEST + "accept", json=decision).status_code == 409


def test_same_day_replacement_of_rating_invalidates_suggestion(history):
    db, c, _, _, _ = history
    proposal = snapshot(c)["suggestion"]
    other = receipt(db, NOON)
    c.post(RATING.format(other), json={"score": 1}).raise_for_status()
    assert snapshot(c)["suggestion"]["token"] != proposal["token"]
    assert (
        c.post(SUGGEST + "accept", json={"token": proposal["token"]}).status_code == 409
    )
