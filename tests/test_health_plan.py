"""Synthetic signals. No HealthKit data or voice samples in server fixtures."""
import pytest
from sqlalchemy import select, func

from fairy import initiative, live_priority
from fairy.store import Record

PATH = "/v2/cognition/health/plan"
SAMPLE = dict(trends=["shorterSleep", "lessMovement"], coverage="sufficient", preference="gentle")


def test_owner_only_no_health_history_or_delivery(owner_app, monkeypatch):
    app, client = owner_app
    from fairy import health_plan
    monkeypatch.setattr(health_plan, "availability", lambda db: None)
    device = client.post("/v2/devices", json={"name":"test"}, headers={"Idempotency-Key":"v35-device"}).json()
    for prefix in ("/v2", "/api/v1"):
        path = prefix + PATH[3:]
        for token, status in [("", 401), ("Bearer "+device["token"], 403)]:
            assert client.post(path, json=SAMPLE, headers={"Authorization":token}).status_code == status
    def count():
        with app.state.service.db.sessions() as s:
            return s.scalar(select(func.count()).select_from(Record))
    before = count()
    for _ in range(2):
        r = client.post(PATH, json=SAMPLE)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-store"
        assert r.json() == {"decision":"reflect","reason":"combined","focus":"shorterSleep"}
    assert before == count()
    assert "shorterSleep" not in client.get("/v2/cognition/snapshot").text


@pytest.mark.parametrize("bad", [
    {"measurements":[123]}, {"trends":["sensitive text"]}, {"coverage":0.8}, {"preference":"diagnose"},
    {"trends":["shorterSleep"]*2}, {"trends":[{"pulse":120}]}, {"trends":["moreExertion","lessMovement"]*12},
    {"date":"2025-12-01"}, {"preference":True}, {"consent":False}
])
def test_rejects_arbitrary_or_identifying_payloads(owner_app,bad):
    response = owner_app[1].post(PATH,json={**SAMPLE,**bad})
    assert response.status_code == 422
    assert "sensitive text" not in response.text


@pytest.mark.parametrize("overrides,decision,reason", [
    ({"coverage":"partial"},"hold","insufficient"),
    ({"coverage":"stale"},"hold","insufficient"),
    ({"preference":"quiet"},"hold","preference"),
    ({"trends":[]},"hold","stable"),
    ({"trends":["lessMovement"]},"reflect","single"),
    ({"trends":["lessMovement","moreExertion"]},"verify","mixed"),
])
def test_evidence_before_action(owner_app, monkeypatch, overrides, decision, reason):
    from fairy import health_plan
    monkeypatch.setattr(health_plan,"availability",lambda db: None)
    result = owner_app[1].post(PATH,json={**SAMPLE,**overrides}).json()
    assert (result["decision"],result["reason"]) == (decision,reason)


def test_existing_pause_and_live_priority_prevail(owner_app, monkeypatch):
    _,client = owner_app
    assert client.post(PATH,json=SAMPLE).json()["decision"] == "hold"
    monkeypatch.setattr(live_priority,"busy",lambda db: True)
    assert client.post(PATH,json=SAMPLE).json()["reason"] == "busy"
    monkeypatch.setattr(live_priority,"busy",lambda db: False)
    for reason in ["quiet","daily","weekly","snoozed","cooldown"]:
        monkeypatch.setattr(initiative,"contact_status",lambda db: ({},reason))
        assert client.post(PATH,json=SAMPLE).json()["reason"] == "paused"
