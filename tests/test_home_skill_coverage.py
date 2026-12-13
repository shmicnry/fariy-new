"""Source coverage follows an excerpt through learning, reuse and withdrawal."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fairy import home_learning, home_library, home_study
from fairy.store import Record

from tests.test_home import NOON, setup
from tests.test_home_growth import EXAMPLES, advance, growth, request
from tests.test_home_spaces import ROOT


def add(db, kind, partial, body=EXAMPLES):
    with db.tx() as s:
        return home_library.put(
            db, s, "录音纪要", body, kind=kind, partial=partial,
            segments=[{"label": "片段 00:03", "start": 0, "end": len(body)}],
        )["id"]


def legacy(db, rid, kind="music"):
    # Previously indexed passages have a raw location without a coverage prefix.
    with db.tx() as s:
        row = s.get(Record, rid)
        old = json.loads(row.payload)
        old.update(source_type=kind)
        old.pop("partial", None)
        row.payload = json.dumps(old)


def mirrored(app, category):
    path = app.state.home.storage.root / category / "当前记录.json"
    return [row for row in json.loads(path.read_text())["记录"] if row.get("title") == "录音纪要"]


@pytest.mark.parametrize("kind,partial,hint,limited", [
    ("music", False, "语音转写", False),
    ("music", None, "范围未知", True),
    ("music", True, "部分识别", True),
    ("video", False, "画面抽样", True),
    ("video", True, "部分识别", True),
])
def test_only_complete_transcripts_can_induce_methods(owner_app, kind, partial, hint, limited):
    app, c = owner_app
    setup(c)
    rid = add(app.state.db, kind, partial)
    request(c, rid, "life").raise_for_status()
    assert advance(app)["checkpoint"] == 1
    assert advance(app)["status"] == "completed"
    result = growth(c, "life")
    lesson, = result["lessons"]
    assert lesson["partial"] is limited and lesson["sample_truncated"] is False
    assert lesson["verified"] is not limited
    assert hint in lesson["location"] and "00:03" in lesson["location"]
    assert lesson["location"].count(hint) == 1
    if limited:
        assert result["skills"] == []
    else:
        skill, = result["skills"]
        assert "语音转写" in skill["coverage"]
        path = ROOT + "/growth/life/skills/" + skill["id"] + "/run"
        trial = c.post(path, json={"text": "7 箱"}).raise_for_status().json()
        assert trial["output"] == "84 支" and "语音转写" in trial["coverage"]
        reply, refs = home_learning.apply_in_chat(app.state.home, None, "7 箱")
        assert "语音转写" in reply and "84 支" in reply and rid in refs
        assert "语音转写" in mirrored(app, "技能")[0]["识别范围"]
    c.delete(ROOT + "/knowledge/" + rid).raise_for_status()
    assert growth(c, "life") == {"lessons": [], "skills": []}


def test_pre_upgrade_draft_rechecks_live_source_during_verification(owner_app):
    app, c = owner_app
    setup(c)
    rid = add(app.state.db, "note", None)
    request(c, rid, "life").raise_for_status()
    assert advance(app)["checkpoint"] == 1
    legacy(app.state.db, rid)
    assert advance(app)["status"] == "completed"
    data = growth(c, "life")
    assert not data["skills"] and not data["lessons"][0]["verified"]
    assert "范围未知" in data["lessons"][0]["location"]


def test_pre_upgrade_recipe_excluded_from_chat_and_trial_before_first_review(owner_app):
    app, c = owner_app
    setup(c, auto_learn=True, autonomous=True)
    rid = add(app.state.db, "note", None)
    request(c, rid, "life").raise_for_status()
    advance(app)
    advance(app)
    skill, = growth(c, "life")["skills"]
    legacy(app.state.db, rid, "video")
    path = ROOT + "/growth/life/skills/" + skill["id"] + "/run"
    assert c.post(path, json={"text": "7 箱"}).status_code == 404
    for title in ("录音纪要", None):
        reply, refs = home_learning.apply_in_chat(app.state.home, title, "7 箱")
        assert not refs and "84 支" not in reply
    recent = c.post(
        "/v2/turns",
        json={"text": "你最近在家学到了什么"},
        headers={"Idempotency-Key": "recent-legacy"},
    ).raise_for_status().json()["reply"]
    assert "画面抽样" in recent and "通过了样例验证" not in recent
    data = growth(c, "life")
    assert not data["skills"] and not data["lessons"][0]["verified"]
    assert "画面抽样" in data["lessons"][0]["location"]
    assert data["lessons"][0]["partial"]
    app.state.home.storage.sync(app.state.db)
    assert not mirrored(app, "技能")
    lesson, = mirrored(app, "学习成果")
    assert not lesson["verified"] and "范围未知" in lesson["识别范围"]
    assert "画面抽样" in mirrored(app, "知识")[0]["识别范围"]
    due = (datetime.now(UTC) + timedelta(days=2)).replace(hour=4, minute=0)
    assert home_learning.review_due(app.state.home, due)["reviewed"]
    with app.state.db.sessions() as s:
        stale = s.get(Record, skill["id"])
        assert stale.status == "rejected" and json.loads(stale.payload)["uses"] == 0
    assert len(growth(c, "life")["lessons"]) == 1


def test_legacy_location_is_annotated_without_breaking_recall_or_mutating_index(owner_app):
    app, c = owner_app
    setup(c, autonomous=True, auto_learn=True, activities=["read"])
    body = "记忆的存放地点是南楼。"
    rid = add(app.state.db, "note", None, body)
    legacy(app.state.db, rid, "video")
    query = {"query": "记忆"}
    hit, = c.post(ROOT + "/search", json=query).raise_for_status().json()["results"]
    assert "范围未知" in hit["location"] and hit["quote"] == body
    wiki = c.post(ROOT + "/research", json={**query, "mode": "wiki"}).raise_for_status().json()
    assert "范围未知" in wiki["wiki"]["sections"][0]["location"]
    topic = ROOT + "/topics/memory"
    draft = c.get(topic).raise_for_status().json()
    assert "范围未知" in draft["draft"][0]["location"]
    assert "范围未知" in draft["changes"][0]["locations"][0]
    assert "范围未知" in c.get(topic + "/export").raise_for_status().text
    path = ROOT + "/study/life"
    c.put(path, json={"topic": "记忆", "collect": False, "revision": 0}).raise_for_status()
    assert home_study.study_tick(app.state.home, NOON)["result"] == "studied"
    question = c.get(path).raise_for_status().json()["question"]
    response = c.post(path + "/answer", json={
        "id": question["id"], "revision": question["revision"], "answer": "南楼",
    }).raise_for_status().json()
    assert "范围未知" in response["evidence"][0]["location"]
    with app.state.db.sessions() as s:
        passage = s.get(Record, rid + ":000000")
        assert json.loads(passage.payload)["location"] == "片段 00:03 · 字符 1"
    c.delete(ROOT + "/knowledge/" + rid).raise_for_status()
    assert not c.get(topic).json()["draft"] and not c.get(path).json()["question"]
    assert body not in c.get(topic + "/export").text
