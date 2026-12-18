from uuid import uuid4

from fastapi.testclient import TestClient
from fairy.app import create_app
from tests.db import postgres_url


def test_phone_contact_endpoints_are_owner_scoped(tmp_path):
    client = TestClient(create_app(postgres_url(tmp_path), token="test-owner"))
    base = "/v2/initiative"
    assert client.get(base + "/messages").status_code == 401
    client.headers["Authorization"] = "Bearer test-owner"
    assert client.get(base + "/messages").json() == []
    assert client.get(base + "/preferences").json()["enabled"] is False
    assert client.patch(base + "/preferences", json={"enabled": True}).json()["enabled"] is True
    assert client.patch(base + "/preferences", json={"daily_limit": 4}).status_code == 422
    assert client.post(base + "/snooze", json={}).json()["snoozed"]
    device_id = str(uuid4())
    body = {"device_id": device_id, "token": "ab"*32, "environment": "sandbox"}
    for _ in range(2):
        assert client.put(base + "/devices", json=body).json() == {"registered": True}
    assert client.put(base + "/devices", json={**body, "token": "zzz"}).status_code == 422
    assert client.delete(base + "/devices/" + device_id).is_success
    paired = client.post("/v2/devices", json={"name":"test"}, headers={"Idempotency-Key":"new-device"}).json()
    client.headers["Authorization"] = "Bearer " + paired["token"]
    assert client.get(base + "/messages").status_code == 403
    assert client.put(base + "/devices", json=body).status_code == 403


def test_recent_contact_delivery_is_claimed_once_per_installation(monkeypatch, tmp_path):
    from datetime import timedelta
    from fairy import initiative, initiative_push
    from fairy.store import Store, Record
    from tests.test_initiative import NOW, chat

    db = Store(postgres_url(tmp_path))
    with db.tx() as s:
        sid = db.add(s, "owner", "chat_session", {"title":"练琴"}).id
    source = chat((initiative, db, sid))
    initiative.set_preferences(db, enabled=True)
    initiative.reflect_idle(db, NOW)
    install = str(uuid4())
    initiative_push.register(db, install, "sandbox", "ab"*32)
    with db.tx() as s:
        s.get(Record, initiative_push._id(install)).created_at = (NOW - timedelta(days=1)).isoformat()
    turn = initiative.publish_due(db, NOW)
    queued = initiative_push._claim(db, NOW)
    assert queued and queued[4]["initiative_id"] == turn and queued[4]["session_id"] == sid
    assert queued[4]["aps"]["mutable-content"] == 1
    assert source not in str(queued[4]) and "钢琴" not in str(queued[4])
    assert not initiative_push._claim(db, NOW)
    initiative.snooze_today(db, now=NOW)
    assert not initiative_push._claim(db, NOW + timedelta(minutes=3))


def test_apns_uses_matching_environment_and_distinguishes_rejected_devices(monkeypatch):
    from types import SimpleNamespace
    from fairy import initiative_push

    responses = iter(['\n200', '{"reason":"Unregistered"}\n410', '{"reason":"TooManyRequests"}\n429'])
    def run(args, **kwargs):
        assert args[-1] == "https://api.sandbox.push.apple.com/3/device/" + "ab"*32
        assert "--http2" in args and "apns-expiration: 0" in args
        assert "apns-id: sample" in args and kwargs["input"] == '{"aps": {}}'
        return SimpleNamespace(returncode=0, stdout=next(responses))

    monkeypatch.setattr(initiative_push.subprocess, "run", run)

    def send():
        return initiative_push._send(
            "cert", "key", {"environment": "sandbox", "token": "ab" * 32}, {"aps": {}}, "sample"
        )

    assert [send(), send(), send()] == ["sent", "invalid", "retry"]
