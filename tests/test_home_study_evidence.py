"""Study and research must use complete assertions, even on old indexes."""

import json

import pytest
from fairy import home_research, home_study
from fairy.store import Record, view

from tests.test_home import NOON
from tests.test_home_spaces import put
from tests.test_home_study import NOTE, PLAN, WORK, start, state


def boundary():
    clipped = "青鸟项目的预算为1"
    prefix = "青鸟项目。" * 90
    return prefix + "甲" * (511 - len(clipped) - len(prefix)) + "。" + clipped + "2万元。" + "乙" * 630


@pytest.fixture
def study(owner_app, monkeypatch):
    app, c = owner_app
    start(c)
    monkeypatch.setattr(home_study, "_now", lambda: NOON)
    c.put(WORK, json=PLAN).raise_for_status()
    return app, c


def answer(c, value):
    question = state(c)["question"]
    submission = {"id": question["id"], "revision": question["revision"], "answer": value}
    return c.post(WORK + "/answer", json=submission).raise_for_status().json()


@pytest.mark.parametrize("old_index", [False, True])
def test_split_number_is_never_a_fact_or_a_grading_key(study, old_index):
    app, c = study
    source = put(c, "work", boundary())
    if old_index:
        with app.state.db.tx() as s:
            for i in range(3):
                row = s.get(Record, f"{source['id']}:{i:06}")
                part = json.loads(row.payload)
                part.pop("bounds", None)
                row.payload = json.dumps(part)
    with app.state.db.sessions() as s:
        data = home_research.research(s, "青鸟项目的预算是多少？", space="work")
    assert data["answer"].splitlines() == ["[1] 青鸟项目的预算为12万元。"]
    assert home_study.study_tick(app.state.home, NOON)["result"] == "studied"
    result = answer(c, "12万元")
    assert result["correct"] and result["expected"] == "12万元"
    assert "12万元" in result["evidence"][0]["quote"]


@pytest.mark.parametrize("body", [
    "青鸟项目还在推进。白鲸项目的负责人是朱雀。",
    "青鸟项目的负责人是谁？白鲸项目的负责人是朱雀。",
    "青鸟项目的负责人是谁，白鲸项目的负责人是朱雀。",
    "青鸟项目的负责人是未知。",
    "青鸟项目的预算为三万元，实际已取消。",
    "青鸟项目的预算为12万元，后调整为15万元。",
    "青鸟项目的预算为三万元吗？青鸟项目的预算为待定。",
])
def test_no_unrelated_uncertain_or_superseded_answers(study, body):
    app, c = study
    put(c, "work", body, "青鸟项目")
    assert home_study.study_tick(app.state.home, NOON) is None
    assert not state(c)["question"]


def test_unrelated_source_cannot_confirm_a_recall_answer(study):
    app, c = study
    put(c, "work", NOTE)
    home_study.study_tick(app.state.home, NOON)
    put(c, "work", "青鸟项目仍待确认。白鲸项目的负责人是白鹭。", "另一版")
    assert len(answer(c, "白鹭")["evidence"]) == 1


def test_read_from_shelf_skips_cut_off_answer(study):
    app, c = study
    home = app.state.home
    home.storage.save_source("read", "青鸟项目.txt", boundary().encode(), space="work")
    revision = state(c)["plan"]["revision"]
    c.put(WORK, json=dict(PLAN, revision=revision, collect=True)).raise_for_status()
    assert home_study.study_tick(home, NOON)["result"] == "collected"
    assert answer(c, "12万元")["correct"]


def test_unusable_legacy_card_does_not_block_the_plan(study):
    app, c = study
    source = put(c, "work", "青鸟项目待定。白鲸项目的负责人是朱雀。")
    db = app.state.db
    plan = state(c)["plan"]
    with db.tx() as s:
        row = db.add(s, "owner", "home_recall", {
            "space": "work", "plan_id": plan["id"], "source_ids": [source["id"]],
            "passage_id": source["id"] + ":000000", "due": NOON.isoformat(),
            "attempts": 0, "correct": 0, "streak": 0,
        })
        old = view(row)
    assert state(c)["progress"]["total"] == 0
    submission = {"id": old["id"], "revision": old["revision"], "answer": "朱雀"}
    assert c.post(WORK + "/answer", json=submission).status_code == 409
    put(c, "work", NOTE, "纪要")
    assert home_study.study_tick(app.state.home, NOON)["result"] == "studied"
    assert answer(c, "白鹭")["correct"]


def test_trimmed_citations_still_point_to_their_exact_original_text(study):
    app, c = study
    body = "🪶" * 480 + "  句中" + "甲" * 35 + "。   " + NOTE
    put(c, "work", body)
    with app.state.db.sessions() as s:
        result = home_research.research(s, "青鸟项目的负责人是谁？", space="work")
    assert home_study.study_tick(app.state.home, NOON)["result"] == "studied"
    feedback = answer(c, "白鹭")
    for hit in [result["hits"][0], feedback["evidence"][0]]:
        offset = int(hit["location"].rsplit(" ", 1)[-1]) - 1
        assert body[offset:].lstrip().startswith(hit["quote"])
        assert NOTE in hit["quote"]


@pytest.mark.parametrize("number", ["12,000元", "1,234,500元"])
def test_grouping_separator_does_not_split_recall_value(study, number):
    app, c = study
    put(c, "work", f"青鸟项目的预算为{number}，白鲸项目的预算为8,000元。")
    assert home_study.study_tick(app.state.home, NOON)["result"] == "studied"
    assert answer(c, number)["correct"]


def test_review_does_not_assume_a_rejected_proposal_is_final(study):
    app, c = study
    put(c, "work", "青鸟项目的预算为12万元，提案未通过。")
    assert home_study.study_tick(app.state.home, NOON) is None
