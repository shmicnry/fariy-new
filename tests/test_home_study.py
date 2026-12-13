"""One direction per space, tested on disposable data with no desktop or network."""

from datetime import timedelta
from pathlib import Path

import pytest
from fairy import home_library, home_tasks
from fairy.home import HomeService
from fairy.store import Record, view
from sqlalchemy import select

from tests.test_home import NOON, setup
from tests.test_home_spaces import ROOT, put

API = ROOT + "/study/"
WORK = API + "work"
NOTE = "青鸟项目的负责人是白鹭。"
PLAN = {"topic": "青鸟项目", "revision": 0, "collect": False}


def start(client, **options):
    setup(client, auto_learn=True, autonomous=True, activities=["read"], **options)


def state(client):
    response = client.get(WORK).raise_for_status()
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def tools(client, allowed):
    client.put(
        ROOT + "/spaces/work",
        json={"revision": 0, "goal": "工作资料", "tools": allowed},
    ).raise_for_status()


def test_opt_in_by_space_and_permission_before_discovery(owner_app, monkeypatch):
    from fairy.home_study import study_tick

    app, c = owner_app
    home = app.state.home
    start(c)
    assert c.get(WORK, headers={"Authorization": "Bearer bad"}).status_code == 401
    assert state(c)["plan"] is None
    monkeypatch.setattr(
        home, "_sources", lambda *a, **k: pytest.fail("unexpected shelf access")
    )
    assert study_tick(home, NOON) is None
    assert c.put(WORK, json=dict(PLAN, topic="  ")).status_code == 422
    assert c.put(WORK, json=dict(PLAN, url="https://example.com")).status_code == 422
    put(c, "life", NOTE)
    put(c, "work", "丁香花开在五月。")
    tools(c, ["search", "learn"])
    assert c.put(WORK, json=dict(PLAN, collect=True)).status_code == 403
    c.put(WORK, json=PLAN).raise_for_status()
    assert c.put(WORK, json=PLAN).status_code == 409
    assert study_tick(home, NOON) is None
    assert state(c)["question"] is None
    assert c.get(API + "life").json()["plan"] is None


def test_collect_one_topic_book_with_daily_budget_restart_and_revocation(owner_app):
    from fairy.home_study import study_tick

    app, c = owner_app
    home = app.state.home
    start(c, daily_limit=1)
    for space, title, body in [
        ("life", "青鸟项目", "不可跨空间。"),
        ("work", "其他项目", NOTE),
        ("work", "青鸟项目一", NOTE),
        ("work", "青鸟项目二", "青鸟项目的交付地点是松林。"),
    ]:
        home.storage.save_source("read", title + ".txt", body.encode(), space=space)
    c.put(WORK, json=dict(PLAN, collect=True)).raise_for_status()
    assert study_tick(home, NOON - timedelta(hours=11)) is None
    assert study_tick(home, NOON)["result"] == "collected"
    assert study_tick(home, NOON + timedelta(hours=2)) is None
    assert not home.status()["knowledge"]
    assert "青鸟" not in str(home.status()["recent"])
    with app.state.db.sessions() as s:
        (source,) = home_library.catalog(s, "work")
        (task,) = [
            view(r) for r in s.scalars(select(Record).where(Record.kind == "home_task"))
        ]
        assert task["knowledge_id"] == source["id"] and task["space"] == "work"
    assert home_tasks.tick(home)["checkpoint"] == 1
    assert home_tasks.tick(home)["status"] == "completed"
    assert (
        study_tick(HomeService(app.state.db), NOON + timedelta(days=1))["result"]
        == "collected"
    )
    assert state(c)["progress"]["total"] == 2
    c.delete(ROOT + "/knowledge/" + source["id"] + "?space=work").raise_for_status()
    assert study_tick(home, NOON + timedelta(days=2)) is None
    assert state(c)["progress"]["total"] == 1


def test_recall_correction_cross_reference_and_spaced_review(owner_app, monkeypatch):
    from fairy import home_study

    app, c = owner_app
    start(c)
    now = NOON
    monkeypatch.setattr(home_study, "_now", lambda: now)
    source = put(c, "work", NOTE)
    c.put(WORK, json=PLAN).raise_for_status()
    assert home_study.study_tick(app.state.home, NOON)["result"] == "studied"
    question = state(c)["question"]
    assert "负责人" in question["prompt"] and "白鹭" not in str(state(c))
    assert c.post(WORK + "/evidence", json={"id": question["id"]}).status_code == 409
    put(c, "work", "青鸟项目的负责人是黄鹂。", "另一版纪要")
    put(c, "life", "青鸟项目的负责人是孔雀。")
    payload = {k: question[k] for k in ("id", "revision")}
    wrong = dict(payload, answer="我猜是白鹭或黄鹂")
    assert c.post(API + "life/answer", json=wrong).status_code == 404
    response = c.post(WORK + "/answer", json=wrong).raise_for_status().json()
    assert not response["correct"] and response["expected"] == "白鹭"
    assert "孔雀" not in str(response) and "黄鹂" in str(response)
    assert "差异" in response["relation"]
    assert response["evidence"][0]["quote"] == NOTE
    assert response["evidence"][0]["source_id"] == source["id"]
    assert "字符" in response["evidence"][0]["location"]
    assert state(c)["question"] is None
    assert c.post(WORK + "/answer", json=wrong).status_code == 409
    due = NOON + timedelta(minutes=10)
    for days in (1, 3, 7):
        now = due
        question = state(c)["question"]
        right = dict(payload, revision=question["revision"], answer="白鹭")
        result = c.post(WORK + "/answer", json=right).raise_for_status().json()
        due = now + timedelta(days=days)
        assert result["correct"] and result["next_due"] == due.isoformat()
    assert state(c)["progress"]["attempts"] == 4
    with app.state.db.sessions() as s:
        rows = s.scalars(
            select(Record).where(Record.kind.in_(["home_recall", "home_study"]))
        )
        assert all("白鹭" not in r.payload and "我猜" not in r.payload for r in rows)
    c.delete(ROOT + "/knowledge/" + source["id"] + "?space=work").raise_for_status()
    assert state(c)["progress"]["total"] == 0
    assert c.post(WORK + "/evidence", json={"id": payload["id"]}).status_code == 404
    assert c.post(WORK + "/answer", json=right).status_code == 404


@pytest.mark.parametrize("invalidate", ["stop", "pause", "tools", "change", "withdraw"])
def test_extraction_fence(owner_app, monkeypatch, invalidate):
    from fairy.home_study import study_tick

    app, c = owner_app
    home = app.state.home
    start(c)
    book = home.storage.save_source("read", "青鸟项目.txt", NOTE.encode(), space="work")
    c.put(WORK, json=dict(PLAN, collect=True)).raise_for_status()
    original = home_library.extract_source

    def revoke_during_read(storage, source):
        result = original(storage, source)
        if invalidate == "stop":
            home.stop()
        elif invalidate == "pause":
            c.post(
                WORK + "/pause", json={"revision": state(c)["plan"]["revision"]}
            ).raise_for_status()
        elif invalidate == "tools":
            tools(c, ["search"])
        elif invalidate == "withdraw":
            key = next(iter(home._sources("work")))
            with home.db.tx() as s:
                item = home_library.put(
                    home.db, s, "青鸟", NOTE, source_key=key, space="work"
                )
                home_library.revoke(s, s.get(Record, item["id"]))
        else:
            Path(book["path"]).write_text("替换了文件")
        return result

    monkeypatch.setattr(home_library, "extract_source", revoke_during_read)
    study_tick(home, NOON)
    with home.db.sessions() as s:
        assert not home_library.catalog(s, "work")
        assert not s.scalar(
            select(Record).where(Record.kind.in_(["home_recall", "home_task"]))
        )


def test_pause_delete_and_lost_permission(owner_app):
    from fairy.home_study import study_tick

    app, c = owner_app
    start(c)
    put(c, "work", NOTE)
    c.put(WORK, json=PLAN).raise_for_status()
    study_tick(app.state.home, NOON)
    question = state(c)["question"]
    revision = state(c)["plan"]["revision"]
    c.post(WORK + "/pause", json={"revision": revision}).raise_for_status()
    assert not state(c)["plan"]["enabled"]
    assert home_tasks.tick(app.state.home) is None
    assert study_tick(app.state.home, NOON + timedelta(days=1)) is None
    tools(c, ["learn"])
    assert not state(c)["question"] and not state(c)["ready"]
    assert c.post(WORK + "/evidence", json={"id": question["id"]}).status_code == 403
    c.delete(WORK, params={"revision": state(c)["plan"]["revision"]}).raise_for_status()
    assert state(c)["plan"] is None


def test_old_collector_fenced_by_life_direction_during_extraction(
    owner_app, monkeypatch
):
    from fairy.home_explore import explore_next

    app, c = owner_app
    home = app.state.home
    start(c)
    home.storage.save_source("read", "其他书.txt", NOTE.encode())
    original = home_library.extract_source

    def opt_in(storage, source):
        result = original(storage, source)
        c.put(API + "life", json=PLAN).raise_for_status()
        return result

    monkeypatch.setattr(home_library, "extract_source", opt_in)
    assert explore_next(home, current=NOON)["status"] == "cancelled"
    assert not home.status()["knowledge"]
    assert explore_next(home, current=NOON + timedelta(days=1)) is None


def test_renamed_copy_of_withdrawn_document_is_not_recollected(owner_app):
    from fairy.home_study import study_tick

    app, c = owner_app
    home = app.state.home
    start(c)
    source = put(c, "work", NOTE)
    c.delete(ROOT + "/knowledge/" + source["id"] + "?space=work").raise_for_status()
    home.storage.save_source("read", "青鸟项目副本.txt", NOTE.encode(), space="work")
    c.put(WORK, json=dict(PLAN, collect=True)).raise_for_status()
    study_tick(home, NOON)
    assert state(c)["progress"]["total"] == 0
    assert study_tick(home, NOON + timedelta(days=1)) is None
    with home.db.sessions() as s:
        assert not home_library.catalog(s, "work")


def test_replace_topic_rejects_stale_pause_and_delete_and_preserves_manual_task(
    owner_app,
):
    from fairy.home_study import study_tick

    app, c = owner_app
    home = app.state.home
    start(c)
    source = put(c, "work", NOTE)
    job = (
        c.post(
            ROOT + "/tasks",
            headers={"Idempotency-Key": source["id"]},
            json={"kind": "learn", "knowledge_id": source["id"], "space": "work"},
        )
        .raise_for_status()
        .json()
    )
    c.put(WORK, json=PLAN).raise_for_status()
    study_tick(home, NOON)
    old = state(c)["plan"]["revision"]
    c.put(WORK, json=dict(PLAN, revision=old, topic="白云项目")).raise_for_status()
    assert c.post(WORK + "/pause", json={"revision": old}).status_code == 409
    assert c.delete(WORK, params={"revision": old}).status_code == 409
    assert state(c)["plan"]["topic"] == "白云项目" and not state(c)["progress"]["total"]
    assert home_tasks.tick(home)["id"] == job["id"]


def test_duplicate_existing_clue_is_not_counted_twice(owner_app):
    from fairy.home_study import study_tick

    app, c = owner_app
    start(c)
    put(c, "work", NOTE)
    put(c, "work", NOTE, "复印件")
    c.put(WORK, json=PLAN).raise_for_status()
    study_tick(app.state.home, NOON)
    assert study_tick(app.state.home, NOON + timedelta(days=1)) is None
    assert state(c)["progress"]["total"] == 1


def test_life_direction_blocks_generic_autoread_but_allows_the_owners_manual_read(
    owner_app,
):
    from fairy.home_policy import Action

    app, c = owner_app
    home = app.state.home
    start(c, local_choice=False)
    home.storage.save_source("read", "其他文档.txt", "蜻蜓的翅膀是透明的。".encode())
    revision = c.put(API + "life", json=PLAN).raise_for_status().json()["revision"]
    assert home.run(current=NOON) is None
    c.post(API + "life/pause", json={"revision": revision}).raise_for_status()
    assert home.tick(NOON) is None
    assert not home.status()["knowledge"]
    result = home.run(Action(activity="read"), current=NOON)
    assert result["status"] == "completed" and len(home.status()["knowledge"]) == 1


def test_generic_read_in_flight_cannot_index_after_direction_is_set(
    owner_app, monkeypatch
):
    app, c = owner_app
    home = app.state.home
    start(c, local_choice=False)
    home.storage.save_source("read", "其他文档.txt", "蜻蜓的翅膀是透明的。".encode())
    original = home_library.extract_source

    def switch(storage, source):
        extracted = original(storage, source)
        c.put(API + "life", json=PLAN).raise_for_status()
        return extracted

    monkeypatch.setattr(home_library, "extract_source", switch)
    result = home.run(current=NOON)
    assert result["status"] == "cancelled" and "蜻蜓" not in str(result)
    assert not home.status()["knowledge"]


def test_changed_direction_during_study_cannot_write_another_space(
    owner_app, monkeypatch
):
    from fairy.home_study import study_tick

    app, c = owner_app
    home = app.state.home
    start(c)
    home.storage.save_source("read", "青鸟项目.txt", NOTE.encode(), space="work")
    revision = (
        c.put(WORK, json=dict(PLAN, collect=True)).raise_for_status().json()["revision"]
    )
    original = home_library.extract_source

    def switch(storage, source):
        result = original(storage, source)
        c.put(API + "research", json=dict(PLAN, collect=True)).raise_for_status()
        c.put(
            WORK, json=dict(PLAN, revision=revision, topic="云海档案")
        ).raise_for_status()
        return result

    monkeypatch.setattr(home_library, "extract_source", switch)
    study_tick(home, NOON)
    with home.db.sessions() as s:
        for space in ("work", "research", "life"):
            assert not home_library.catalog(s, space)
        receipt = view(s.scalar(select(Record).where(Record.kind == "home_activity")))
        assert receipt["space"] == "work" and receipt["status"] == "cancelled"
        assert "青鸟" not in str(receipt)


@pytest.mark.parametrize(
    "original,other,answer,correct,relation,evidence_count",
    [
        ("代号是abc", "通知。青鸟项目的代号是ABC", "ABC", False, "差异", 2),
        ("代号是AB C", "通知。青鸟项目的代号是ABC", "ABC", False, "差异", 2),
        ("预算：12 万元", "通知。青鸟项目的预算：12万元", "12万元", True, "一致", 2),
        ("预算：12 万元", "青鸟项目的预算: 12万元", "12万元", True, "一份", 1),
        (
            "截止日为2026年1月2日",
            "通知。青鸟项目的截止日为2026/01/02",
            "2026-01-02",
            True,
            "一致",
            2,
        ),
    ],
)
def test_grading_and_relations_follow_comparison_rules(
    owner_app, original, other, answer, correct, relation, evidence_count
):
    from fairy.home_study import study_tick

    app, c = owner_app
    start(c)
    put(c, "work", "青鸟项目的" + original + "。")
    c.put(WORK, json=PLAN).raise_for_status()
    study_tick(app.state.home, NOON)
    question = state(c)["question"]
    put(c, "work", other + "。", "另一版")
    response = (
        c.post(
            WORK + "/answer",
            json={
                "id": question["id"],
                "revision": question["revision"],
                "answer": answer,
            },
        )
        .raise_for_status()
        .json()
    )
    assert response["correct"] is correct
    assert relation in response["relation"]
    assert len(response["evidence"]) == evidence_count
    if evidence_count == 1:
        assert study_tick(app.state.home, NOON + timedelta(days=1)) is None


def test_questions_negation_and_uncertainty_are_not_turned_into_facts(owner_app):
    from fairy.home_study import study_tick

    app, c = owner_app
    start(c)
    put(
        c,
        "work",
        "青鸟项目的预算是否为12万元。青鸟项目的负责人不是甲。青鸟项目的预算：不确定。",
    )
    c.put(WORK, json=PLAN).raise_for_status()
    assert study_tick(app.state.home, NOON) is None
    assert not state(c)["question"]
