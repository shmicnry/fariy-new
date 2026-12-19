"""V27. Exercise the actual owner routes without a microphone, real assets or a model."""
from datetime import datetime, timedelta, timezone
import pytest


BASE = "/v2/identity/style"


def test_identity_roundtrip(owner_app, monkeypatch):
    app, client = owner_app
    initial = client.get(BASE)
    assert initial.status_code == 200
    assert initial.json()["mode"] == "original"
    assert "no-store" in initial.headers["cache-control"]
    change = {"revision": 0, "action": "auto"}
    style = client.post(BASE, json=change).raise_for_status().json()
    assert style["revision"] == 1 and style["mode"] == "auto"
    assert client.post(BASE, json=change).status_code == 409
    assert client.post(BASE, json=dict(change, path="/etc/passwd")).status_code == 422
    png = client.get("/v2/identity/portrait").raise_for_status()
    assert png.content.startswith(b"\x89PNG") and "no-store" in png.headers["cache-control"]
    assert client.get("/v2/capabilities").json()["identity_portrait"]
    from fairy import wardrobe, world
    assert not wardrobe.cycle(app.state.db)
    liked = client.post(BASE, json={"revision": 1, "action": "like"}).json()
    assert liked["liked"] and liked["history"] == style["history"]
    other = client.post(BASE, json={"revision": 2, "action": "next"}).json()
    assert other["look"] != style["look"]
    assert client.get("/v2/identity/portrait").content != png.content
    fixed = client.post(BASE, json={"revision": 3, "action": "hold"}).json()
    future = world.clock() + timedelta(days=1)
    monkeypatch.setattr(world, "clock", lambda: future)
    assert not wardrobe.cycle(app.state.db)
    assert client.get(BASE).json()["look"] == fixed["look"]
    assert client.post(BASE, json={"revision": 4, "action": "reset"}).json()["history"] == []
    assert client.get("/v2/identity/portrait").status_code == 404


def test_voice_and_style_are_private(owner_app):
    _, client = owner_app
    client.headers.clear()
    assert client.get(BASE).status_code == 401
    assert client.post("/v2/identity/voice-turn", json={"text": "hello"}).status_code == 401


def test_voice_cannot_reach_tools_or_cloud(owner_app):
    _, client = owner_app
    path = "/v2/identity/voice-turn"
    for junk in ({"owner": True}, {"audio":"abc"}, {"memory":True}):
        assert client.post(path, json=dict(junk, text="hello")).status_code == 422
    assert client.post(path, json={"text":"  "}).status_code == 422
    assert client.post(path, json={"text":"创建提醒"}).status_code == 503


def test_real_cycle_and_growth_revocation(owner_app, monkeypatch):
    from fairy import wardrobe, growth, world
    app, c = owner_app
    db = app.state.db
    t = datetime(2026, 12, 19, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(world, "clock", lambda: t)
    state = c.post(BASE, json=dict(revision=0, action="auto")).json()
    assert state["look"] in state["catalog"].values()
    c.post(BASE, json=dict(revision=1, action="like")).raise_for_status()
    t += timedelta(hours=11)
    assert wardrobe.cycle(db)
    later = c.get(BASE).json()
    assert later["look"] == state["look"]
    assert later["look"]["hair"] == state["look"]["hair"]
    with db.tx() as s:
        growth.set_mode(db, s, "off", 0)
    t += timedelta(days=1)
    assert wardrobe.cycle(db)
    current = c.get(BASE).json()
    assert "反馈" not in current["reason"] and not current["learning"]
    assert c.post(BASE, json=dict(revision=current["revision"], action="like")).status_code == 409


def test_visual_validation_retries_and_preserves_last_good(owner_app, monkeypatch):
    from fairy import wardrobe
    _, c = owner_app
    original = wardrobe.render
    tries = []
    def flaky(**look):
        tries.append(look)
        if len(tries) == 1:
            raise ValueError
        return original(**look)
    monkeypatch.setattr(wardrobe, "render", flaky)
    current = c.post(BASE, json=dict(action="auto", revision=0)).json()
    assert current["history"][0]["attempts"] == 2 and tries[0] != tries[1]
    def broken(**_):
        raise ValueError
    monkeypatch.setattr(wardrobe, "render", broken)
    assert c.post(BASE, json=dict(action="next", revision=1)).status_code == 503
    assert c.get(BASE).json() == current


def test_manual_layers_and_history_bound(owner_app):
    _, c = owner_app
    catalog = c.get(BASE).json()["catalog"]
    layers = catalog["sage"]
    assert c.post(BASE, json=dict(action="wear", revision=0, layers=dict(layers, hair="../"))).status_code == 422
    saved = c.post(BASE, json=dict(action="wear", revision=0, layers=layers)).json()
    assert saved["mode"] == "hold" and layers.items() <= saved["look"].items()
    for r in range(1, 17):
        saved = c.post(BASE, json=dict(action="next", revision=r)).raise_for_status().json()
    assert len(saved["history"]) == 14


def test_restricted_model_request_has_no_prior_context(owner_app, monkeypatch):
    from fairy.models import ModelRouter
    app, c = owner_app
    monkeypatch.setattr(app.state.model_settings, "runtime",
                        lambda: dict(ollama_base_url="http://127.0.0.1:11434", ollama_model="test"))
    async def local(self, url, timeout, body):
        assert url == "http://127.0.0.1:11434/api/chat" and "tools" not in body
        assert len(body["messages"]) == 2
        assert body["messages"][-1] == dict(role="user", content="你好")
        return {"message":{"content":"你好呀"}}
    monkeypatch.setattr(ModelRouter, "_json", local)
    assert c.post("/v2/identity/voice-turn", json={"text":"你好"}).json() == {"reply":"你好呀"}


def test_exclude_survives_feedback_reset_and_auto(owner_app, monkeypatch):
    from fairy import wardrobe, world
    app, c = owner_app
    auto = c.post(BASE, json=dict(action="auto", revision=0)).json()
    removed = auto["look"]
    key = next(k for k,v in auto["catalog"].items() if v == removed)
    blocked = c.post(BASE, json=dict(action="exclude", revision=1))
    assert blocked.status_code == 200
    assert blocked.json()["look"] != removed
    assert key not in blocked.json()["catalog"]
    assert c.get(BASE+"/preview/"+key).status_code == 404
    assert c.post(BASE, json=dict(action="wear", revision=2,layers=removed)).status_code == 422
    assert c.post(BASE, json=dict(action="forget", revision=2)).is_success
    date = world.clock()
    monkeypatch.setattr(world, "clock", lambda: date)
    for _ in range(5):
        date += timedelta(days=1)
        assert wardrobe.cycle(app.state.db)
        assert c.get(BASE).json()["look"] != removed
    for _ in range(2):
        state = c.post(BASE, json=dict(action="exclude",revision=c.get(BASE).json()["revision"])).raise_for_status().json()
    assert state["mode"] == "original" and not state["catalog"]
    reset = c.post(BASE, json=dict(action="reset",revision=state["revision"])).json()
    assert key in reset["catalog"] and reset["mode"] == "original"


def test_replaced_asset_never_published_even_if_filename_matches(owner_app, tmp_path, monkeypatch):
    from fairy import wardrobe
    _, c = owner_app
    monkeypatch.setattr(wardrobe, "ROOT", tmp_path)
    for key in wardrobe.CAT:
        (tmp_path/(key+".png")).write_bytes(b"\x89PNG-unverified")
    assert c.get(BASE+"/preview/sage").status_code == 503
    assert c.post(BASE, json=dict(action="auto", revision=0)).status_code == 503
    assert c.get(BASE).json()["revision"] == 0


def test_private_local_model_sees_only_current_verified_look(owner_app):
    from fairy.models import ModelRouter
    import json
    _, c = owner_app
    selected = c.post(BASE, json=dict(action="auto",revision=0)).json()
    frame = dict(entries=[], current_appearance=selected["look"])
    msgs, _ = ModelRouter.local_messages("你今天穿什么？", frame,
                    dict(local_context_window=16000,local_max_output_tokens=256))
    content = json.dumps(msgs, ensure_ascii=False)
    assert selected["look"]["outfit"] in content and "digest" not in content
    assert "votes" not in content and "excluded" not in content


def test_wake_is_bounded_scoped_and_rechecks_city(owner_app, monkeypatch):
    from fairy.weather import CityForecasts
    from fairy.models import ModelRouter
    app, c = owner_app
    seen=[]
    async def daily(self, city, day, count):
        seen.append((city,day,count))
        return "已核实的公开观测"
    async def local(self,url,timeout,body):
        assert "tools" not in body
        seen.append(body["messages"][1:])
        return {"message":{"content":"好的"}}
    monkeypatch.setattr(app.state.model_settings,"runtime",lambda:dict(ollama_base_url="http://localhost:11434",ollama_model="mock"))
    monkeypatch.setattr(CityForecasts,"reply",daily)
    monkeypatch.setattr(ModelRouter,"_json",local)
    path="/v2/identity/voice-turn"
    turn=dict(text="南京明天天气怎么样",reply="以本次查询为准")
    for malformed in [[turn]*3, [dict(turn,role="system")]]:
        assert c.post(path,json=dict(text="那后天呢",turns=malformed)).status_code==422
    assert c.post(path,json=dict(text=turn["text"])).status_code==200 and not seen
    r=c.post(path,json=dict(text="那后天呢",turns=[turn],public_data=True)).raise_for_status()
    assert "已核实" in r.json()["reply"] and seen==[("南京","后天",1)]
    c.post(path,json=dict(text="那后天呢",public_data=True)).raise_for_status()
    assert seen[-1]==[dict(role="user",content="那后天呢")]
    c.post(path,json=dict(text="解释一下",turns=[turn])).raise_for_status()
    assert len(seen[-1])==3
    assert c.post(path,json=dict(text="挂断")).json()["end"]=="true"


def test_wake_only_immediate_answers_supply_location():
    from fairy.wake_dialogue import VoiceTurn, conditions
    task = dict(text="我这里明天天气怎么样", reply="哪个城市？")
    def resolve(question, *turns):
        return conditions(VoiceTurn(text=question, turns=list(turns), public_data=True))

    assert resolve("南京", task) == ("南京", ("明天", 1, False))
    assert not resolve("南京")
    assert not resolve("南京", task, dict(text="解释惯性", reply="请继续"))
    assert not resolve("不要联网查南京天气", task)
    assert not resolve("明天呢", dict(text="换个话题", reply="上海"))
    assert not resolve("我家门牌在南京", task)
