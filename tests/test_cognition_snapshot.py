import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from fairy.app import create_app
from fairy.store import Event, Record, ScopeLock
from tests.db import postgres_url


@pytest.fixture
def mind(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer owner"
    return app.state.service, client


def snapshot(client):
    response = client.get("/v2/cognition/snapshot")
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def counters(db):
    with db.sessions() as session:
        return (session.scalar(select(func.count()).select_from(Record)),
                session.scalar(select(func.count()).select_from(Event)),
                session.get(ScopeLock, "owner").version)


def test_empty_mind_never_creates_some_work(mind):
    service, client = mind
    before = counters(service.db)
    for _ in range(2):
        data = snapshot(client)
        assert data["attention"] == {"focus": None, "alternatives": []}
        assert data["sources"] == data["seeds"] == []
    assert counters(service.db) == before
    client.headers.pop("Authorization")
    assert client.get("/v2/cognition/snapshot").status_code == 401


def test_priority_and_only_grounded_related_memories(mind):
    service, client = mind
    original = "用圆周率估算面积。"
    result = service.material("面积估算", original, "material")
    material, course = result["material"]["id"], result["course"]["id"]
    prop = service.propose(original, material, "propose")
    memory = service.review(prop["id"], prop["revision"], "approve", "review")["memory_id"]
    with service.db.tx() as session:
        r = session.get(Record, course)
        r.payload = json.dumps(dict(json.loads(r.payload), stage="needs_practice"))
        goal = service.db.add(session, "owner", "goal", {
            "title": "复习估算", "source_ids": [course],
        }, "active").id
    turn = service.start_turn("用圆周率估算面积。", "turn")
    before = counters(service.db)
    data = snapshot(client)
    items = [data["attention"]["focus"], *data["attention"]["alternatives"]]
    assert [(item["node_id"], item["kind"]) for item in items] == [
        (turn["id"], "pending_turn"), (goal, "active_goal"), (course, "practice_course")
    ]
    assert items[0]["flow"]["related_memory_ids"] == []  # Matching words have distinct origins.
    assert items[1]["flow"]["source_ids"] == items[2]["flow"]["source_ids"] == [material]
    assert items[1]["flow"]["related_memory_ids"] == items[2]["flow"]["related_memory_ids"] == [memory]
    assert {s["id"] for s in data["sources"]} == {turn["evidence_id"], material}
    assert all("text" not in src for src in data["sources"])
    assert data["goals"][0]["evidence_ids"] == [material]
    assert snapshot(client)["attention"] == data["attention"]
    assert counters(service.db) == before
    service.cancel(turn["id"])
    assert snapshot(client)["attention"]["focus"]["node_id"] == goal


@pytest.mark.parametrize("fault", ["expired", "disputed", "deleted", "suppressed", "cross_scope"])
def test_unusable_source_excludes_entire_chain(mind, fault):
    service, client = mind
    result = service.material("private-title", "private quote", "material")
    material, course = result["material"]["id"], result["course"]["id"]
    prop = service.propose("private quote", material, "propose")
    service.review(prop["id"], prop["revision"], "approve", "review")
    with service.db.tx() as session:
        r = session.get(Record, course)
        r.payload = json.dumps(dict(json.loads(r.payload), stage="needs_practice"))
        service.db.add(session, "owner", "goal", {"title":"private goal", "source_ids":[course]}, "active")
        source = session.get(Record, material)
        if fault in ("expired", "disputed"):
            quality = {"expires_at":"2020-01-01T00:00:00+00:00"} if fault == "expired" else {"rating":"disputed"}
            source.payload = json.dumps(dict(json.loads(source.payload), quality=quality))
        elif fault == "deleted":
            source.status = "deleted"
        elif fault == "suppressed":
            service.bump_policy(session, [material])
        else:
            source.scope = "other"
    data = snapshot(client)
    assert data["attention"]["focus"] is None
    assert all(data[key] == [] for key in ("memories", "courses", "goals", "sources", "seeds"))
    assert "private" not in json.dumps(data)


def test_only_recent_four_and_no_focus_on_mastered_or_paused_work(mind):
    service, client = mind
    m = service.material("基线", "材料原文", "material")["material"]["id"]
    with service.db.tx() as s:
        for i in range(7):
            row = service.db.add(s, "owner", "course", {"title":str(i),"stage":"awaiting_assessment","source_ids":[m]})
            row.created_at = f"2025-01-0{i + 1}T00:00:00+00:00"
        service.db.add(s, "owner", "course", {"title":"已学","stage":"mastered","source_ids":[m]})
        service.db.add(s, "owner", "goal", {"title":"暂停","source_ids":[m]}, "paused")
    data = snapshot(client)
    labels = {r["id"]:r["title"] for r in data["courses"]}
    attention = data["attention"]
    assert [labels[item["node_id"]] for item in [attention["focus"], *attention["alternatives"]]] == ["6", "5", "4", "3"]


def test_owner_topic_has_no_synthetic_source(mind):
    service, client = mind
    with service.db.tx() as s:
        candidate = service.db.add(s, "owner", "autonomy_candidate", {"origin":"owner_topic","status":"accepted","source_ids":[]})
        service.db.add(s,"owner","goal",{"candidate_id":candidate.id,"title":"研究选题","source_ids":[]}, "active")
        service.db.add(s,"owner","goal",{"title":"孤立记录","source_ids":[]}, "active")
    data = snapshot(client)
    assert data["attention"]["focus"]["flow"]["source_ids"] == []
    assert data["attention"]["focus"]["kind"] == "active_goal"
    assert [r["title"] for r in data["goals"]] == ["研究选题"]
    assert not data["sources"]


def test_correction_and_forgetting_remove_old_paths(mind):
    service, client = mind
    old = "我喜欢苦茶。"
    turn = service.start_turn(old, "first")
    service.finish_turn(turn["id"], text="收到。", proposals=[{"quote": old}])
    prop = service.list("memory_proposal")[0]
    mid = service.review(prop["id"], prop["revision"], "approve", "approve", "owner")["memory_id"]
    before = snapshot(client)
    assert before["memories"][0]["source_ids"] == [turn["evidence_id"]]
    corrected = service.correct(mid, before["memories"][0]["revision"], "我喜欢清茶。", "纠正口味", "correct", "owner")
    after = snapshot(client)
    assert [record["text"] for record in after["memories"]] == ["我喜欢清茶。"]
    assert turn["evidence_id"] not in json.dumps(after)
    assert old not in json.dumps(after, ensure_ascii=False)
    service.invalidate(mid, corrected["revision"])
    final = snapshot(client)
    assert not final["memories"] and not final["sources"] and not final["seeds"]
