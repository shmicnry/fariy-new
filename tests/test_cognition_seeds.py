import json

import pytest
from sqlalchemy import func, select

from fairy.app import create_app
from fairy.seeds import project_seeds
from fairy.store import Event, Record, view
from tests.db import postgres_url


QUOTE = "我喜欢先看例子"


@pytest.fixture
def svc(tmp_path):
    return create_app(postgres_url(tmp_path), token="fixture").state.service


def note(svc, key, text=QUOTE, subject="owner"):
    turn = svc.start_turn(text, "turn:" + key)
    svc.finish_turn(turn["id"], text="收到")
    proposal = svc.propose(text, turn["evidence_id"], "propose:" + key)
    reviewed = svc.review(proposal["id"], proposal["revision"], "approve", "review:" + key, subject)
    return reviewed["memory_id"], turn["evidence_id"]


def project(svc, visible=None):
    with svc.db.sessions() as session:
        memories = [view(row) for row in svc.rows(session, "memory")]
        suppressed = json.loads(svc.policy(session).payload)["suppressed_source_ids"]
        before = session.scalar(select(func.count()).select_from(Event))
        result = project_seeds(session, svc, memories, suppressed, visible_source_ids=visible)
        assert not session.new and not session.dirty and not session.deleted
        assert before == session.scalar(select(func.count()).select_from(Event))
        return result


def test_reviewed_repetition_is_source_bound_and_read_only(svc):
    a, source_a = note(svc, "a")
    svc.memory(QUOTE, [source_a], "manually-resave")
    note(svc, "contrast", "我不喜欢先看例子")
    assert project(svc) == []
    b, source_b = note(svc, "b")
    seed, = project(svc)
    assert seed["basis"] == "repeated_reviewed_statement"
    assert seed["subject"] == "owner" and seed["statement"] == "用户喜欢先看例子"
    assert seed["memory_count"] == seed["source_count"] == 2
    assert b in seed["memory_ids"] and set(seed["source_ids"]) == {source_a, source_b}
    assert project(svc) == [seed]
    assert project(svc, visible={source_b}) == []
    svc.correct(a, 1, "我习惯先读定义", "纠正之前的说法", "fix")
    # Suppression applies to any other memory that still points at a's old source.
    assert project(svc) == []
    c, _ = note(svc, "c")
    assert project(svc)[0]["id"] == seed["id"]
    svc.invalidate(c, 1)
    assert project(svc) == []


def test_subject_and_review_are_required(svc):
    note(svc, "me")
    note(svc, "assistant", subject="assistant")
    note(svc, "someone", subject="other")
    note(svc, "someone-else", subject="other")
    turn = svc.start_turn(QUOTE, "pending")
    svc.propose(QUOTE, turn["evidence_id"], "pending-proposal")
    assert project(svc) == []


@pytest.mark.parametrize("quality", [
    {"rating": "rejected"}, {"expires_at": "2000-01-01T00:00:00Z"}
])
def test_distinct_imports_and_current_eligible_sources(svc, quality):
    for key in ("a", "b"):
        material = svc.material(key, QUOTE, key)["material"]
        svc.memory(QUOTE, [material["id"]], "remember:" + key)
    assert project(svc) == []  # Two uploads of the identical document.
    material = svc.material("c", "日记：" + QUOTE, "c")["material"]
    svc.memory(QUOTE, [material["id"]], "remember:c")
    assert project(svc)[0]["source_count"] == 2
    with svc.db.tx() as session:
        row = session.get(Record, material["id"])
        payload = json.loads(row.payload)
        payload["quality"] = quality
        row.payload = json.dumps(payload)
        row.revision += 1
    assert project(svc) == []


def test_snapshot_samples_eight_witnesses_and_retains_real_count(svc):
    from fairy.cognition_snapshot import cognition_snapshot

    for index in range(10):
        note(svc, str(index))
    snapshot = cognition_snapshot(svc)
    seed, = snapshot["seeds"]
    assert seed["memory_count"] == seed["source_count"] == 10
    assert len(seed["memory_ids"]) == len(seed["source_ids"]) == 8
    memories = {item["id"]: item for item in snapshot["memories"]}
    visible = {item["id"] for item in snapshot["sources"]}
    for mid, sid in zip(seed["memory_ids"], seed["source_ids"], strict=True):
        assert sid in visible and sid in memories[mid]["source_ids"]


def test_mirrors_imports_and_revisions_share_one_provenance_cluster(svc):
    # A and B contain the same article, C revises B's URL. The pasted copy of
    # C's new text is also in this cluster, even though A and C differ.
    for key, address, body in [
        ("a", "https://first.example/note", QUOTE),
        ("b", "https://second.example/note#part1", QUOTE),
        ("c", "https://SECOND.example:443/note#part2", "修订：" + QUOTE),
        ("file", None, "修订：" + QUOTE),
    ]:
        source = svc.material(key, body, key)["material"]
        if address:
            with svc.db.tx() as session:
                row = session.get(Record, source["id"])
                row.payload = json.dumps(dict(json.loads(row.payload), url=address))
        svc.memory(QUOTE, [source["id"]], "remember:" + key)
    assert project(svc) == []
    note(svc, "independent-owner-statement")
    seed, = project(svc)
    assert seed["memory_count"] == seed["source_count"] == 2


def test_flow_carries_only_a_seed_backed_by_its_working_evidence(svc):
    from fairy.cognition_snapshot import cognition_snapshot

    note(svc, "owner-statement")
    result = svc.material("练习资料", QUOTE + "。例题在下一段。", "work")
    material_id = result["material"]["id"]
    mid = svc.memory(QUOTE, [material_id], "reviewed-note")["id"]
    with svc.db.tx() as session:
        course = session.get(Record, result["course"]["id"])
        course.payload = json.dumps(dict(json.loads(course.payload), stage="needs_practice"))
    pending = svc.start_turn("我现在能看一个例子吗？", "a-new-question")
    snapshot = cognition_snapshot(svc)
    seed, = snapshot["seeds"]
    attention = snapshot["attention"]
    assert attention["focus"]["node_id"] == pending["id"]
    assert attention["focus"]["flow"]["seed_ids"] == []
    assert attention["focus"]["flow"]["next_step"] == "inspect_turn"
    course_focus, = attention["alternatives"]
    assert course_focus["node_id"] == result["course"]["id"]
    assert course_focus["flow"] == {
        "source_ids": [material_id], "related_memory_ids": [mid],
        "seed_ids": [seed["id"]], "next_step": "practice",
    }
