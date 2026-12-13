import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from fairy.app import create_app
from fairy.store import Record
from tests.db import postgres_url


@pytest.fixture
def owner(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner-test")
    return TestClient(app, headers={"Authorization": "Bearer owner-test"}), app.state.service.db


def statement(db, topic="legacy", words="旧话题松林绘画用的纸是松烟灰。", speaker="owner", **fields):
    with db.tx() as s:
        evidence = db.add(s, "owner", "evidence", {"text":words, "source_type":"user_statement", "speaker":speaker})
        turn = db.add(s, "owner", "turn", {"session_id":topic, "text":words, "reply":"好。", "evidence_id":evidence.id,
                                          "source_ids":[evidence.id], **fields}, "completed")
    return turn.id, evidence.id


BASE = "/v2/history-claims"


def test_claim_preview_choose_apply_revoke_and_retry(owner):
    c, db = owner
    t1, e1 = statement(db)
    t2, _ = statement(db, words="第二种纸是天蓝色。")
    statement(db, owner_chat=True)
    statement(db, owner_chat=False)
    statement(db, speaker="guest")
    statement(db, hidden_roles=["assistant"])
    statement(db, words="密码是一个秘密。")
    statement(db, words="你觉得这是什么颜色？")
    statement(db, words="这份资料需要删除。", private=True)
    topic, = c.get(BASE+"/sessions").json()
    assert topic["eligible_count"] == 2 and topic["claimed_count"] == 0
    selection = {"session_id":"legacy", "cutoff":topic["cutoff"]}
    page = c.get(BASE+"/sessions/legacy/messages", params={"cutoff":topic["cutoff"]}).json()
    assert {r["turn_id"] for r in page} == {t1,t2}

    def apply(claim, sel):
        return c.post(BASE + "/apply", json={"claim": claim, "selections": [sel]})

    assert apply(True, {**selection, "turn_ids":[t1]}).json() == {"changed":1}
    assert apply(True, {**selection, "turn_ids":[t1]}).json() == {"changed":0}
    with db.sessions() as s:
        turn = json.loads(s.get(Record, t1).payload)
        assert "owner_chat" not in turn
        claim = s.get(Record, turn["history_claim"])
        assert claim.status == "active" and json.loads(claim.payload)["evidence_id"] == e1
        assert not s.scalar(select(Record).where(Record.kind.in_(("initiative_delivery","chat_reflection"))))
    topic, = c.get(BASE+"/sessions").json()
    assert topic["claimed_count"] == 1
    revoke = {**selection, "cutoff":topic["cutoff"]}
    assert apply(False, revoke).json() == {"changed":1}
    assert apply(False, revoke).json() == {"changed":0}
    assert apply(True, selection).status_code == 409
    with db.sessions() as s:
        assert s.get(Record, claim.id).status == "revoked"
        assert "history_claim" not in json.loads(s.get(Record,t1).payload)


def test_stale_preview_or_foreign_ids_cannot_claim_new_messages(owner):
    c, db = owner
    t1, _ = statement(db)
    item, = c.get(BASE+"/sessions").json()
    statement(db, words="新的旧格式导入语句。")
    sel = {"session_id":"legacy", "cutoff":item["cutoff"]}
    assert c.post(BASE+"/apply",json={"claim":True,"selections":[sel]}).status_code == 409
    item, = c.get(BASE+"/sessions").json()
    sel["cutoff"] = item["cutoff"]
    assert c.post(BASE+"/apply",json={"claim":True,"selections":[{**sel,"turn_ids":[t1,str(uuid4())]}]}).status_code == 409
    assert c.get(BASE+"/sessions").json()[0]["claimed_count"] == 0


def test_claims_need_owner_and_eligible_evidence(owner):
    c, db = owner
    for quality in ({"rating":"rejected"},{"expires_at":"yesterday"},{"expires_at":"2020-01-01T00:00:00+00:00"}):
        _, eid = statement(db)
        with db.tx() as s:
            ev=s.get(Record,eid)
            ev.payload=json.dumps({**json.loads(ev.payload),"quality":quality})
    _, eid=statement(db)
    with db.tx() as s:
        db.add(s,"owner","memory_proposal",{"source_ids":[eid]}, "rejected")
    assert c.get(BASE+"/sessions").json()==[]
    dev=c.post("/v2/devices",json={"name":"paired"},headers={"Idempotency-Key":str(uuid4())}).json()
    assert c.get(BASE+"/sessions",headers={"Authorization":"Bearer "+dev["token"]}).status_code == 403


def test_multi_topic_atomicity_stable_paging_and_deleted_topic(owner):
    c, db = owner
    sid = "old-not-a-uuid"
    with db.tx() as s:
        db.add(s, "owner", "chat_session", {"title":"纸张"}).id = sid
    t1, _ = statement(db)
    ids = [statement(db, topic=sid, words=f"松烟灰纸张，第{i}种。")[0] for i in range(5)]
    topics = c.get(BASE+"/sessions").json()
    selections = [{"session_id":r["session_id"], "cutoff":r["cutoff"]} for r in topics]
    selected = next(r for r in topics if r["session_id"]==sid)
    ids_seen = []
    for offset in [0,2,4]:
        page = c.get(f"{BASE}/sessions/{sid}/messages", params={"offset":offset,"limit":2,"cutoff":selected["cutoff"]}).json()
        ids_seen.extend(r["turn_id"] for r in page)
    assert set(ids_seen)==set(ids) and len(ids_seen)==len(ids)
    stale = {**selections[1],"cutoff": "0"*32+selections[1]["cutoff"][32:]}
    assert c.post(BASE+"/apply",json={"claim":True,"selections":[selections[0],stale]}).status_code == 409
    assert c.get(BASE+"/sessions").json()[0]["claimed_count"] == 0
    assert c.post(BASE+"/apply",json={"claim":True,"selections":selections}).json() == {"changed":6}
    assert c.post(BASE+"/apply",json={"claim":True,"selections":selections}).json() == {"changed":0}
    assert c.delete("/v2/sessions/"+sid).is_success
    assert c.get(BASE+"/sessions").json()[0]["session_id"] == "legacy"
    assert c.get(f"{BASE}/sessions/{sid}/messages",params={"cutoff":selected["cutoff"]}).status_code == 409


def test_claim_excludes_suppressed_sources_and_paired_principals(owner):
    c, db = owner
    _, eid = statement(db)
    statement(db, principal="device")
    with db.tx() as s:
        policy=s.scalar(select(Record).where(Record.scope=="owner",Record.kind=="memory_policy"))
        policy.payload=json.dumps({"suppressed_source_ids":[eid]})
        policy.revision+=1
    assert c.get(BASE+"/sessions").json()==[]


def test_claim_record_must_match_evidence_and_respect_suppressed_or_rejected_sources(owner):
    client, db = owner
    turn_id, _ = statement(db)
    topic, = client.get(BASE + "/sessions").json()
    selection = {"session_id": "legacy", "cutoff": topic["cutoff"]}
    assert client.post(BASE + "/apply", json={"claim": True, "selections": [selection]}).json() == {"changed": 1}
    with db.tx() as s:
        claim_id = json.loads(s.get(Record, turn_id).payload)["history_claim"]
        claim = s.get(Record, claim_id)
        original = claim.payload
        claim.payload = json.dumps({**json.loads(original), "evidence_revision": "1"})
    topic, = client.get(BASE + "/sessions").json()
    assert topic["claimed_count"] == 0
    with db.tx() as s:
        s.get(Record, claim_id).payload = original
        policy = s.scalar(select(Record).where(Record.scope == "owner", Record.kind == "memory_policy"))
        policy.payload = json.dumps({"suppressed_source_ids": [claim_id]})
    assert client.get(BASE + "/sessions").json() == []
    with db.tx() as s:
        policy = s.scalar(select(Record).where(Record.scope == "owner", Record.kind == "memory_policy"))
        policy.payload = json.dumps({"suppressed_source_ids": []})
        db.add(s, "owner", "memory_proposal", {"source_ids": [turn_id]}, "rejected")
    assert client.get(BASE + "/sessions").json() == []
