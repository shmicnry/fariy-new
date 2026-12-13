"""Continuity of home permissions and derived data across owner sessions and restores."""

import json

from fairy import home_library
from fairy.home import HomeService
from fairy.store import Record, view
from scripts import fairy_home as portable
from tests.test_home import NOON, setup


def test_knowledge_withdrawal_clears_recall_and_mirror(owner_app):
    app, client = owner_app
    setup(client)
    home = app.state.home
    with home.db.tx() as s:
        source = home.db.add(
            s,
            "owner",
            "home_knowledge",
            {
                "title": "冬天",
                "text": "不再可见",
                "space": "work",
            },
        )
        card = home.db.add(
            s,
            "owner",
            "home_recall",
            {
                "source_ids": [source.id],
                "space": "work",
                "attempts": 3,
                "correct": 2,
                "streak": 2,
                "due": NOON.isoformat(),
                "passage_id": "sensitive-example",
            },
        )
        sid, cid = source.id, card.id
    home.storage.sync(home.db)
    path = home.storage.root / "学习成果" / "当前记录.json"
    snapshot = path.read_text()
    assert cid in snapshot and "sensitive-example" not in snapshot
    with home.db.tx() as s:
        home_library.revoke(s, s.get(Record, sid))
    with home.db.sessions() as s:
        row = s.get(Record, cid)
        assert row.status == "revoked"
        assert json.loads(row.payload) == {"source_ids": [sid], "space": "work"}
    home.storage.sync(home.db)
    assert cid not in path.read_text()


def test_worker_honors_study_direction_and_does_not_fall_back(owner_app, monkeypatch):
    from fairy import home_explore, home_learning

    app, client = owner_app
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    home = app.state.home
    endpoint = "/v2/home/study/life"
    client.put(
        endpoint, json=dict(topic="书房", revision=0, collect=False)
    ).raise_for_status()
    plan = client.get(endpoint).raise_for_status().json()["plan"]
    client.post(
        endpoint + "/pause", json={"revision": plan["revision"]}
    ).raise_for_status()
    seen = []
    monkeypatch.setattr(home_learning, "review_due", lambda *_: None)
    monkeypatch.setattr(
        home_explore, "explore_next", lambda *a, **kw: seen.append("unscoped")
    )
    monkeypatch.setattr(HomeService, "run", lambda *a, **kw: None)
    home.tick(NOON)
    assert not seen


def test_migration_does_not_restart_study_or_resurrect_withdrawals(owner_app):
    app, _ = owner_app
    db = app.state.home.db
    with db.tx() as s:
        plan = db.add(
            s,
            "owner",
            "home_study",
            {
                "space": "life",
                "enabled": True,
                "collect": True,
                "topic": "过期方向",
                "activity_id": None,
                "task_ids": [],
                "skipped": [],
            },
        )
        activity = db.add(
            s,
            "owner",
            "home_activity",
            {
                "activity": "read",
                "action": "study",
                "space": "life",
                "study_plan_id": plan.id,
            },
            "running",
        )
        plan.payload = json.dumps(
            {**json.loads(plan.payload), "activity_id": activity.id}
        )
        card = db.add(
            s,
            "owner",
            "home_recall",
            {
                "space": "life",
                "plan_id": plan.id,
                "source_ids": ["one"],
                "due": NOON.isoformat(),
            },
        )
        goal = db.add(
            s,
            "owner",
            "home_life_goal",
            {
                "space": "life",
                "title": "过期目标",
                "target_days": 3,
                "activity": "read",
                "windows": [[NOON.isoformat(), None]],
            },
        )
        aid, pid, cid, gid = activity.id, plan.id, card.id, goal.id
    with db.tx() as s:
        portable._fence_tasks(db, s)
    with db.tx() as s:
        assert s.get(Record, aid).status == "cancelled"
        assert not view(s.get(Record, pid))["enabled"]
        goal = s.get(Record, gid)
        assert goal.status == "paused" and view(goal)["windows"][-1][1]
        portable._apply_withdrawals(db, s, {"study": [pid], "life_goals": [gid]})
    with db.sessions() as s:
        assert s.get(Record, pid).status == "revoked"
        assert "过期方向" not in s.get(Record, pid).payload
        assert s.get(Record, cid).status == "revoked"
        assert s.get(Record, gid).status == "cancelled"
        assert "过期目标" not in s.get(Record, gid).payload


def test_old_withdrawal_list_is_accepted_without_new_categories(tmp_path):
    path = tmp_path / "withdrawn.json"
    groups = dict(ids=[], grants=[], tasks=[], recipes=[])
    path.write_text(json.dumps({"format": "fairy-revocations-v2", **groups}))
    assert portable._revocations(path, portable.file_sha256(path)) == groups


def test_new_home_reads_are_owner_only_and_not_cacheable(owner_app):
    _, client = owner_app
    setup(client)
    for path in ("life", "study/life", "continuity?space=life", "compare/life"):
        endpoint = "/v2/home/" + path
        method, body = (
            ("POST", {"query": "测试"})
            if path.startswith("compare/")
            else ("GET", None)
        )
        assert (
            client.request(
                method, endpoint, json=body, headers={"Authorization": "Bearer invalid"}
            ).status_code
            == 401
        )
        response = client.request(method, endpoint, json=body).raise_for_status()
        assert "no-store" in response.headers["cache-control"]
