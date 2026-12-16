import pytest
from fastapi import HTTPException
from fairy import embodiment, handover
from fairy.store import Record, view
from tests.test_v19_continuity import mind

B = "b"*64


def blocked(fn):
    with pytest.raises(HTTPException) as exc:
        fn()
    assert exc.value.status_code == 409


def test_no_double_dispatch_old_permissions_or_resurrection(owner_app,monkeypatch):
    app,c=owner_app
    db=app.state.db
    a=embodiment.host_id()
    initial=handover.status(db)
    entry=embodiment.propose(db,"《青山》","iPhone 后置镜头")
    url="/v2/cognition/continuity/"+entry
    c.post(url,json=dict(action="confirm",revision=1)).raise_for_status()
    with db.tx() as s:
        peer=db.add(s,"owner","resource_peer",dict(host=a,epoch=1))
        lookup=db.add(s,"owner","resource_lookup",dict(title="private",peer=peer.id),"running")
        dev=db.add(s,"owner","device",dict(name="old"))
    with handover.serving(db):
        blocked(lambda:handover.prepare(db,B,1))
    pending=handover.prepare(db,B,1)
    assert pending["next_host"]==B and mind(c)["state"]=="只读核对"
    blocked(lambda:handover.accept(db,pending["ticket"]))
    monkeypatch.setattr(embodiment, "host_id", lambda:B)
    blocked(lambda:handover.accept(db,"old ticket"))
    active=handover.accept(db,pending["ticket"])
    assert active["identity"]==initial["identity"] and active["epoch"]==2
    assert mind(c)["experiences"][0]["title"]=="《青山》"
    with db.sessions() as s:
        assert s.get(Record,dev.id).status=="revoked"
        assert s.get(Record,peer.id).status=="revoked"
        assert s.get(Record,lookup.id).status=="unknown" and "private" not in s.get(Record,lookup.id).payload
    blocked(lambda:handover.accept(db,pending["ticket"]))
    c.post(url,json=dict(action="forget",revision=2)).raise_for_status()
    monkeypatch.setattr(embodiment,"host_id",lambda:a)
    assert c.post("/v2/sessions",json={}).status_code==409
    monkeypatch.setattr(embodiment,"host_id",lambda:B)
    back=handover.prepare(db,a,2)
    monkeypatch.setattr(embodiment,"host_id",lambda:a)
    assert handover.accept(db,back["ticket"])["epoch"]==3
    assert mind(c)["experiences"]==[]


def test_transfer_abort_and_restore_fence(owner_app,monkeypatch):
    app,c=owner_app
    db=app.state.db
    pending=handover.prepare(db,B,1)
    assert handover.abort(db,pending["ticket"])["epoch"]==2
    with monkeypatch.context() as target:
        target.setattr(embodiment, "host_id", lambda: B)
        blocked(lambda: handover.accept(db, pending["ticket"]))
    with db.tx() as s:
        handover.isolate(db,s)
    assert mind(c)["state"]=="只读核对"
    blocked(lambda:handover.prepare(db,B,2))
