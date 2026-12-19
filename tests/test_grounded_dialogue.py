"""Cross-turn regressions use the real API and synthetic observations."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fairy import weather, world


@pytest.fixture
def ask(owner_app, monkeypatch):
    app, client = owner_app

    async def unexpected(*a, **kw):
        raise AssertionError("an ungrounded model response would have escaped")

    monkeypatch.setattr(app.state.router, "answer", unexpected)

    def send(text, *, zone="Asia/Shanghai", stream=False, **body):
        response = client.post(
            "/v2/turns" + ("/stream" if stream else ""),
            headers={"Idempotency-Key": uuid4().hex, "X-Fairy-Timezone": zone},
            json={"text": text, "routing": "local_only", **body},
        ).raise_for_status()
        turn = (
            json.loads(response.text.splitlines()[-1])["turn"]
            if stream
            else response.json()
        )
        assert turn["status"] == "completed", turn.get("error")
        return turn

    return send


def test_clock_from_real_zone_and_calendar(ask, monkeypatch):
    monkeypatch.setattr(
        world, "clock", lambda: datetime(2028, 2, 29, 17, 30, tzinfo=UTC)
    )
    assert "2028年3月1日" in ask("今天几号", stream=True)["reply"]
    assert "星期四" in ask("明天星期几？")["reply"]
    assert "2月29日" in ask("今天几月几号", zone="America/New_York")["reply"]
    assert "时区" in ask("明天是几号", zone="bad/timezone")["reply"]
    assert "模型" in ask("你现在用的哪个模型？")["reply"]


def test_identity_provenance_and_correction(ask, owner_app):
    _, c = owner_app
    name = "星" + chr(0x4E01 + int(uuid4().hex[:2], 16))
    old = ask("嗯，小名" + name)
    assert name in old["reply"]
    sid = c.post("/v2/sessions", json={"title": "另一个话题"}).json()["session_id"]

    def recall(words):
        return ask(words, session_id=sid, stream=True)

    hit = recall("你小名是啥")
    assert name in hit["reply"] and old["id"] in hit["source_ids"]
    recall("以后叫你青禾")
    assert (
        "青禾"
        in recall("引用我：「嗯，小名" + name + "」\n\n不是说小名" + name + "吗")[
            "reply"
        ]
    )
    assert "青禾" in recall("你的小名是什么？")["reply"]
    recall("忘掉你的小名")
    assert "青禾" not in recall("你的小名是什么？")["reply"]


def test_weather_dialogue_with_interruption(ask, monkeypatch):
    calls = []

    async def reply(self, city, day, count=1):
        calls.append((city, day, count))
        return f"{city}{day}预计晴，最低 -12°C，最高 -4°C。"

    monkeypatch.setattr(weather.CityForecasts, "reply", reply)
    assert "城市" in ask("明天我这天气咋样，穿搭有啥要注意的吗")["reply"]
    assert "定位" in ask("怎么给你授权")["reply"]
    assert "权限" in ask("我授权给你了啊")["reply"]
    assert not calls
    t = ask("昆明")
    assert calls == [("昆明", "明天", 1)] and "保暖" in t["reply"]
    t = ask("后天的天气怎么样，该穿什么？")
    assert calls[-1] == ("昆明", "后天", 1) and "保暖" in t["reply"]
    ask("明天杭州天气如何，穿什么合适")
    assert calls[-1] == ("杭州", "明天", 1)


def test_city_only_and_failed_observation(ask, monkeypatch):
    seen = []

    async def reply(self, city, day, count=1):
        seen.append(city)

    monkeypatch.setattr(weather.CityForecasts, "reply", reply)
    r = ask(
        "明天我这里天气怎样，穿衣有什么建议",
        device_location={
            "purpose": "weather",
            "status": "city",
            "city": "天津",
            "measured_at": datetime.now(UTC).isoformat(),
        },
    )
    assert seen == ["天津"] and "°" not in r["reply"]
    ask("不要联网查询明天杭州天气，穿什么")
    assert seen == ["天津"]


@pytest.mark.parametrize(
    "text",
    [
        "我叫你打开资料",
        "引用我：「小名松果」",
        "如果你小名叫星河",
        "小名是什么意思",
        "小名叫啥？",
        "叫你去买菜",
        "别叫你的小名了",
        "你的小名是做什么用的",
    ],
)
def test_no_incidental_identity_writes(text):
    from fairy import grounding

    assert grounding.assignment(text) is None


def test_model_contradiction_is_stopped(ask, owner_app, monkeypatch):
    from types import SimpleNamespace

    app, _ = owner_app

    async def fictional(*args, **kw):
        return SimpleNamespace(
            reply="今天是1998年5月1日，气温38°C。",
            route={"provider": "ollama", "cloud_used": False},
            error=None,
            proposals=[],
        )

    monkeypatch.setattr(app.state.router, "answer", fictional)
    turn = ask("今天出门冷不冷，顺便说下日期", stream=True)
    assert "1998" not in turn["reply"] and "38°C" not in turn["reply"]


def test_independent_read_set_and_recheck_clock(ask, monkeypatch):
    ask("以后叫你月白")
    monkeypatch.setattr(
        world, "clock", lambda: datetime(2031, 12, 31, 15, 59, tzinfo=UTC)
    )
    result = ask("你的小名是什么，今天几号？")
    assert "月白" in result["reply"] and "12月31日" in result["reply"]
    monkeypatch.setattr(
        world, "clock", lambda: datetime(2031, 12, 31, 16, 1, tzinfo=UTC)
    )
    fresh = ask("再核实一下")
    assert "月白" in fresh["reply"] and "2032年1月1日" in fresh["reply"]


def test_explicit_city_after_permission_interruption_and_offline(ask, monkeypatch):
    ledger = []

    async def fetch(self, city, day, count=1):
        ledger.append((city, day))
        if len(ledger) == 1:
            return None
        return f"{city}{day}预计晴，最低 19°C，最高 22°C。"

    monkeypatch.setattr(weather.CityForecasts, "reply", fetch)
    ask("后天这里天气如何，怎么穿")
    ask("怎么授权")
    missing = ask("长沙")
    assert "°" not in missing["reply"] and missing["model_route"]["forecast_missing"]
    answer = ask("再核实一下")
    assert ledger == [("长沙", "后天")] * 2
    assert "22°C" in answer["reply"] and "轻便" in answer["reply"]


def test_withdrawing_latest_source_does_not_revive_old_value(ask, owner_app):
    from fairy.store import Record

    app, _ = owner_app
    ask("以后叫你青松")
    newer = ask("你的昵称改成飞雪")
    assert "飞雪" in ask("你的昵称是什么")["reply"]
    with app.state.service.db.tx() as session:
        record = session.get(Record, newer["id"])
        record.payload = json.dumps(
            {**json.loads(record.payload), "hidden_roles": ["user"]}
        )
        record.revision += 1
    response = ask("你的昵称是什么")
    assert response["source_ids"] == [response["evidence_id"]]
    assert all(name not in response["reply"] for name in ("青松", "飞雪"))


def test_no_replay_after_topic_change_or_expiry(ask, owner_app):
    from datetime import timedelta

    from fairy.grounding import recent
    from fairy.store import Record

    app, client = owner_app
    source = ask("明天这里天气咋样，怎么穿")
    topic = client.post("/v2/sessions", json={"title": "另一个话题"}).json()[
        "session_id"
    ]
    db = app.state.service.db
    with db.sessions() as s:
        row = s.get(Record, source["id"])
        at = datetime.fromisoformat(row.created_at)

    def turn(minutes, sid):
        return {
            "id": uuid4().hex,
            "session_id": sid,
            "created_at": (at + timedelta(minutes=minutes)).isoformat(),
        }

    assert recent(db, turn(1, source.get("session_id")))
    assert not recent(db, turn(1, topic))
    assert not recent(db, turn(11, source.get("session_id")))
