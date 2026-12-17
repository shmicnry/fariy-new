"""Exercise real dispatch, using fake transports and isolated PostgreSQL only."""
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from fairy import growth, growth_storage, initiative, initiative_push, live_priority, outlook, worker
from fairy.autonomy import AutonomyService
from fairy.duplex import wav_wrap
from fairy.live_priority import host_pressure
from fairy.store import now
from tests.test_briefings import SUBSCRIBE, ask, diary, load_news
from tests.test_duplex import LOUD, SILENT, drain, fake_voice
from tests.test_p1 import classifier, enable, factory, is_classifier_request, local, post, routing_config


@pytest.mark.parametrize("memory,load,expected", [(511, 0, True), (512, 3, False), (2048, 3.1, True)])
def test_nonblocking_host_probe(monkeypatch, memory, load, expected):
    monkeypatch.setattr(live_priority.psutil, "virtual_memory", lambda: SimpleNamespace(available=memory * 1024**2))
    monkeypatch.setattr(live_priority.os, "cpu_count", lambda: 2)
    monkeypatch.setattr(live_priority.os, "getloadavg", lambda: (load, 0, 0))
    assert host_pressure() is expected


def test_missing_host_counters_do_not_block_work(monkeypatch):
    def unavailable():
        raise PermissionError

    monkeypatch.setattr(live_priority.psutil, "virtual_memory", unavailable)
    monkeypatch.setattr(live_priority.os, "getloadavg", unavailable)
    assert not host_pressure()


def test_load_probe_connection_failure_defers_optional_work():
    def unavailable():
        raise OperationalError(None, None, ConnectionError())

    assert live_priority.busy(SimpleNamespace(sessions=unavailable), include_load=True)


def test_busy_worker_keeps_deadlines_and_rechecks_between_jobs(owner_app, tmp_path, monkeypatch):
    db = owner_app[0].state.db
    seen = []
    autonomy = SimpleNamespace(enforce_budget=lambda: seen.append("budget") or [],
                               refresh=lambda: seen.append("refresh") or [])
    monkeypatch.setattr(worker, "tick", lambda db: seen.append("tick") or True)
    monkeypatch.setattr(worker, "refresh_due_source", lambda *a: seen.append("source"))
    monkeypatch.setattr(initiative, "reflect_idle", lambda db: seen.append("reflect"))
    monkeypatch.setattr(worker, "home_cycle", lambda *a, **kw: seen.append("home") or True)
    voice = SimpleNamespace(consider=lambda *args: seen.append("extra inference"))

    def due(db, current, decision, forecasts):
        seen.append("due")
        assert decision and not decision.consider(None, None, None, None)

    monkeypatch.setattr(initiative, "publish_due", due)
    with db.tx() as s:
        db.add(s, "owner", "card", {"subtype": "reminder", "remind_at": now()})
    monkeypatch.setattr(live_priority, "host_pressure", lambda: True)
    assert worker.run_cycle(db, autonomy, tmp_path, now(), 1, contact_voice=voice)
    assert worker.background_cycle(db, tmp_path)
    assert seen == ["budget", "due"]
    assert worker.read_status(tmp_path)["reminders_dispatched"] == 1

    monkeypatch.setattr(live_priority, "host_pressure", lambda: False)
    monkeypatch.setattr(worker, "tick", lambda db: live_priority._touch(db, "call", "start") or True)
    assert worker.run_cycle(db, autonomy, tmp_path, now(), 2, check_initiative=False)
    assert seen == ["budget", "due", "budget"]  # Call arrived while reading.
    live_priority._touch(db, "call", "close")
    monkeypatch.setattr(growth, "cycle", lambda db: live_priority._touch(db, "call", "start"))
    monkeypatch.setattr(outlook, "reflect", lambda db: seen.append("outlook"))
    monkeypatch.setattr(growth_storage, "sync", lambda *a: seen.append("sync"))
    assert worker.background_cycle(db, tmp_path)
    assert seen == ["budget", "due", "budget", "home"]


def test_local_competition_yields_until_expiry_without_creating_a_call(owner_app, monkeypatch):
    db = owner_app[0].state.db
    stamp = live_priority.clock()
    with db.tx() as s:
        for phase, status, seconds in (("cloud", "started", 60), ("local", "succeeded", 60),
                                       ("local", "started", 10)):
            deadline = (stamp + timedelta(seconds=seconds)).isoformat()
            db.add(s, "owner", "model_invocation", {"phase": phase, "deadline_at": deadline}, status)
    assert not live_priority.busy(db)
    assert live_priority.busy(db, include_load=True)
    monkeypatch.setattr(live_priority, "clock", lambda: stamp + timedelta(seconds=10))
    assert not live_priority.busy(db, include_load=True)


def test_pressure_keeps_scheduled_brief_once(diary, tmp_path, monkeypatch):
    db, c, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    ask(c, SUBSCRIBE)
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or clock[0])
    monkeypatch.setattr(initiative_push, "deliver_pending", lambda *_: None)
    monkeypatch.setattr(live_priority, "host_pressure", lambda: True)
    voice = SimpleNamespace(consider=lambda *a: pytest.fail("optional inference"))
    for cycle in (1, 2):
        assert worker.run_cycle(db, AutonomyService(db), tmp_path, now(), cycle, contact_voice=voice)
        assert worker.read_status(tmp_path)["initiative_created"] is (cycle == 1)


def test_competition_uses_one_configured_chat_model_then_restores_routing(factory):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return classifier("code") if is_classifier_request(request) else local()

    app, c = factory(handler)
    c.put("/v2/models/config", json=routing_config(c)).raise_for_status()
    before = c.get("/v2/models/config").json()
    live_priority._touch(app.state.db, "call", "start")
    chat = {"text": "帮我看看这段东西哪里不对", "routing": "local_only"}
    assert post(c, "turns", chat).json()["reply"] == "本地回答"
    assert [p["model"] for p in seen] == ["fixture"]
    assert seen[0]["options"]["num_predict"] == 768
    post(c, "turns", {**chat, "text": "帮我写个 python 函数"}, "code").raise_for_status()
    assert seen[-1]["model"] == "coder-fixture"
    assert seen[-1]["options"]["num_predict"] == 1536
    live_priority._touch(app.state.db, "call", "close")
    post(c, "turns", chat, "restored").raise_for_status()
    assert [p["model"] for p in seen[2:]] == ["fixture", "coder-fixture"]
    assert c.get("/v2/models/config").json() == before


def test_pressure_does_not_raise_owner_limit_or_change_cloud_eligible_auto(factory, monkeypatch):
    seen = []
    app, c = factory(lambda r: seen.append(json.loads(r.content)) or local())
    monkeypatch.setattr(live_priority, "host_pressure", lambda: True)
    enable(c, local_max_output_tokens=1800)
    post(c, "turns", {"text": "聊会天吧"}).raise_for_status()
    enable(c, local_max_output_tokens=220)
    post(c, "turns", {"text": "聊会天吧", "routing": "local_only"}, "limited").raise_for_status()
    assert [p["options"]["num_predict"] for p in seen] == [1800, 220]


def test_busy_local_chat_changes_only_output_budget(factory, monkeypatch):
    seen = []
    app, c = factory(lambda r: seen.append(json.loads(r.content)) or local())
    limited = [False]
    monkeypatch.setattr(live_priority, "host_pressure", lambda: limited[0])
    for key in ("idle", "busy"):
        post(c, "turns", {"text": "聊会天吧", "routing": "local_only"}, key).raise_for_status()
        limited[0] = True
    assert [p["options"].pop("num_predict") for p in seen] == [1536, 768]
    assert seen[0]["options"] == seen[1]["options"]
    assert seen[0]["model"] == seen[1]["model"]


def test_voice_cap_without_extra_model(factory, monkeypatch):
    monkeypatch.delenv("FAIRY_CALL_MODEL", raising=False)
    seen = []
    app, c = factory(lambda r: seen.append(json.loads(r.content)) or local())
    fake_voice(app, transcript="这周过得有点快。")
    app.state.voice.speak = lambda text: wav_wrap(LOUD)
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy",
                      "routing": "local_only", "mobile_call": True})
        assert ws.receive_json()["mobile_call"]
        ws.send_bytes(LOUD * 32)
        ws.send_bytes(SILENT * 35)
        drain(ws, lambda m: m["type"] == "speech")
    assert [p["model"] for p in seen] == ["fixture"]
    assert seen[0]["options"]["num_predict"] == 384
