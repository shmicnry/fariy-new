import json

from fairy import embodiment
from fairy.store import Record
from tests.test_v18_cognition import send


def mind(c):
    return c.get("/v2/cognition/snapshot").raise_for_status().json()["embodiment"]


def test_independent_self_and_host(owner_app, monkeypatch):
    app, c = owner_app
    before = mind(c)
    assert before["identity"] and before["host"] and before["health"]
    assert before["state"] == "运行中"
    assert "主机" in send(c, "你现在在哪台机器上？")["reply"]
    monkeypatch.setattr(embodiment, "host_id", lambda: "another")
    later = mind(c)
    assert later["identity"] == before["identity"] and later["state"] == "只读核对"
    assert c.post("/v2/sessions", json={}).status_code == 409
    monkeypatch.setattr(embodiment, "host_id", lambda: None)
    assert mind(c)["state"] == "只读核对"


def test_shared_experience_needs_review_and_can_be_forgotten(owner_app):
    app, c = owner_app
    db = app.state.db
    embodiment.propose(db, "《西风》第二版", "iPhone 后置镜头")
    entry = mind(c)["experiences"][0]
    assert entry["state"] == "待确认"
    assert "西风" not in send(c, "还记得那天我们在书店看的书吗")["reply"]
    url = "/v2/cognition/continuity/" + entry["id"]
    change = dict(action="confirm", title="《南风》", revision=1)
    assert c.post(url, json=change).status_code == 200
    assert c.post(url, json=change).status_code == 409
    reply = send(c, "还记得那天我们在书店看的书吗")["reply"]
    assert "南风" in reply and "后置" in reply and "西风" not in reply
    assert c.post(url, json={"action":"forget","revision":2}).status_code == 200
    assert not mind(c)["experiences"]
    assert "南风" not in send(c, "还记得那天我们在书店看的书吗")["reply"]
    with db.sessions() as s:
        assert "南风" not in s.get(Record, entry["id"]).payload


def test_continuity_cannot_revise_other_records(owner_app):
    app, c = owner_app
    turn = send(c, "你现在在哪台机器上")
    assert c.post("/v2/cognition/continuity/" + turn["id"], json={"action":"forget","revision":1}).status_code == 404
    assert mind(c)["experiences"] == []


def test_sensors_are_not_opened_to_explain_capabilities(owner_app,monkeypatch):
    from fairy import mac_bridge_camera
    app,c=owner_app
    def forbidden(*args,**kwargs):
        raise AssertionError("read-only inquiry cannot sample camera")
    monkeypatch.setattr(mac_bridge_camera,"capture",forbidden)
    text=send(c,"你能看到外接摄像头吗")["reply"]
    assert "单独" in text and "没有" in text
    entry=embodiment.propose(app.state.db,"不允许其他设备看到","iPhone 前置镜头")
    device=c.post("/v2/devices",headers={"Idempotency-Key":"pair"},json={"name":"聊天设备"}).json()
    headers={"Authorization":"Bearer "+device["token"]}
    assert not c.get("/v2/cognition/snapshot",headers=headers).json().get("embodiment")
    assert c.get("/v2/cognition/cameras",headers=headers).status_code==403
    url="/v2/cognition/continuity/"+entry
    assert c.post(url,headers=headers,json=dict(action="confirm",revision=1)).status_code==403
    assert mind(c)["experiences"][0]["state"]=="待确认"


def test_expired_unconfirmed_scene_is_erased_and_off_mode_does_not_archive(owner_app):
    from datetime import UTC, datetime, timedelta
    import pytest
    from fastapi import HTTPException
    app,c=owner_app
    db=app.state.db
    rid=embodiment.propose(db,"未确认摘要","iPhone 后置镜头")
    with db.tx() as s:
        s.get(Record,rid).created_at=(datetime.now(UTC)-timedelta(hours=25)).isoformat()
    assert not mind(c)["experiences"]
    embodiment.expire_drafts(db)
    with db.tx() as s:
        assert "未确认摘要" not in s.get(Record,rid).payload
        cfg=app.state.model_settings.record(s)
        cfg.payload=json.dumps({**json.loads(cfg.payload),"memory_mode":"off"})
    with pytest.raises(HTTPException) as error:
        embodiment.propose(db,"别保存","iPhone 后置镜头")
    assert error.value.status_code==403


def test_sensor_answer_rechecks_local_calls_and_external_permission(owner_app, monkeypatch):
    from fairy import mac_bridge_camera
    app, c = owner_app
    status = dict(local_asr=False, local_tts=False)
    device = dict(supported=True, permission="denied", cameras=[])
    monkeypatch.setattr(app.state.voice, "status", lambda: status)
    monkeypatch.setattr(mac_bridge_camera, "inventory", lambda: device)
    monkeypatch.setattr(mac_bridge_camera, "capture", lambda *a, **k: 1 / 0)
    first = send(c, "你支持主动陪看吗？")["reply"]
    assert "本地语音" in first and "暂时" in first
    assert "系统设置" in send(c, "你能看外接摄像头吗？")["reply"]
    status.update(local_asr=True, local_tts=True)
    device.update(permission="granted", cameras=[{"id": "private-id"}])
    later = send(c, "你能看外接摄像头吗？")["reply"]
    assert "1 台" in later and "private-id" not in later
    assert "主动交流" in send(c, "你支持主动陪看吗？")["reply"]
