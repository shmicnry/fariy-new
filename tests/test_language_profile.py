"""No real audio, location, credentials or machine identifiers in these tests."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from fairy import embodiment, language_profile as profile
from fairy.store import Event, Record, Store
from tests.db import postgres_url


URL = "/v2/cognition/language"


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(embodiment, "host_id", lambda: "test")
    store = Store(postgres_url())
    assert embodiment.bind(store)
    yield store
    store.engine.dispose()


@pytest.fixture
def api(db):
    def owner(authorization: str = Header(default="")):
        if authorization != "Bearer owner":
            raise HTTPException(403 if authorization else 401)

    app, router = FastAPI(), FastAPI()
    profile.register(router, db, owner)
    app.mount("/v2", router)
    with TestClient(app) as client:
        yield client


def change(client, action, revision, status=200, **values):
    response = client.post(URL, json=dict(action=action, revision=revision, **values),
                           headers={"Authorization": "Bearer owner"})
    assert response.status_code == status, response.text
    if status == 200:
        assert "no-store" in response.headers["cache-control"]
    return response.json()


def test_owner_only_no_store_and_revision(db, api):
    for method in ("GET", "POST"):
        body = {} if method == "GET" else {"json": dict(action="disable", revision=0)}
        assert api.request(method, URL, **body).status_code == 401
        assert api.request(method, URL, headers={"Authorization": "Bearer device"}, **body).status_code == 403
    response = api.get(URL, headers={"Authorization": "Bearer owner"})
    assert response.json() == profile.snapshot(db) == dict(
        enabled=True, revision=0, corrections=[], samples=0, continuations=0,
        syllables_per_second=0.0, pause_ms=0, endpoint_ms=600)
    assert "no-store" in response.headers["cache-control"]
    for action, revision, values in (("teach", 0, {}), ("forget", 0, {}), ("reset_rhythm", 0, {"correct": "书"}),
                                     ("enable", True, {}), ("disable", 0, {"raw_audio": "ignored"})):
        change(api, action, revision, 422, **values)
    data = change(api, "teach", 0, heard=" 二多斯 ", correct="鄂尔多斯", domain="place")
    item, = data["corrections"]
    assert item["heard"] == "二多斯" and item["status"] == "active"
    assert item["confirmations"] == 1 and datetime.fromisoformat(item["updated_at"]).tzinfo
    change(api, "forget", 0, 409, id=item["id"])
    assert not profile.forget(db, item["id"], 0)
    assert profile.forget(db, item["id"], data["revision"])
    assert not profile.snapshot(db)["corrections"]
    change(api, "forget", profile.snapshot(db)["revision"], 404, id=item["id"])


def test_disabled_stops_learning_but_allows_removal(db, api):
    item = profile.teach(db, "开元", "开源", "general")
    assert profile.observe(db, 8, 1800, None)
    state = change(api, "disable", profile.snapshot(db)["revision"])
    assert not state["enabled"] and state["corrections"] == [item]
    assert not profile.observe(db, 12, 2400, 210)
    assert profile.teach(db, "开元", "开源", "general") is None
    assert state == profile.snapshot(db)
    change(api, "teach", state["revision"], 409, heard="云团", correct="云端", domain="general")
    state = change(api, "forget", state["revision"], id=item["id"])
    state = change(api, "reset_rhythm", state["revision"])
    assert not state["corrections"] and not state["samples"]
    assert change(api, "enable", state["revision"])["enabled"]


def test_sensitive_candidates_need_explicit_confirmation(db, api):
    for heard, correct, domain in [("陈鱼", "陈瑜", "person"), ("青罗", "青螺", "project"),
                                  ("城西炉", "城西路", "place"), ("春风陆", "春风路", "general")]:
        item = profile.teach(db, heard, correct, domain)
        assert item["status"] == "pending"
        assert profile.teach(db, heard, correct, domain) == item
        state = change(api, "confirm", profile.snapshot(db)["revision"], id=item["id"])
        confirmed = next(c for c in state["corrections"] if c["id"] == item["id"])
        assert confirmed["status"] == "active" and confirmed["confirmations"] == 1
        change(api, "confirm", state["revision"], 409, id=item["id"])
    with db.sessions() as s:
        assert not s.scalar(select(Record).filter_by(scope="owner"))
        assert not s.scalar(select(Event))


def test_unlabelled_names_require_review_without_delaying_public_terms(db):
    for heard, correct in [("章山", "张三"), ("里小明", "李小明"), ("王五", "网舞"),
                           ("欧阳宇", "欧阳雨"), ("陳明", "晨鸣"), ("小王", "小汪")]:
        assert profile.teach(db, heard, correct, "general")["status"] == "pending"
    for heard, correct, domain in [
        ("呼伦贝耳", "呼伦贝尔市", "place"), ("章家口", "张家口", "place"),
        ("佳心", "嘉兴", "place"), ("红楼蒙", "红楼梦", "book"),
        ("白鹿原著", "白鹿原", "book"), ("潮籍", "潮汐", "general"),
        ("星环", "星寰", "general"), ("飞舒", "飞书", "app"),
    ]:
        assert profile.teach(db, heard, correct, domain)["status"] == "active", correct
    assert profile.teach(db, "小城", "衣春", "place")["status"] == "pending"


def test_duplicate_and_conflicting_targets_stay_scoped(db, api):
    first = profile.teach(db, "泡沫", "泡馍", "general")
    again = profile.teach(db, "泡沫", "泡馍", "general")
    assert first["id"] == again["id"] and again["confirmations"] == 2
    book = profile.teach(db, "泡沫", "泡墨", "book")
    assert book["status"] == "active"
    candidate = profile.teach(db, "泡沫", "泡模", "general")
    assert candidate["status"] == "pending"
    current = profile.snapshot(db)
    assert [c for c in current["corrections"] if c["status"] == "active"] == [book]
    assert profile.forget(db, candidate["id"], current["revision"])
    assert again in profile.snapshot(db)["corrections"]
    candidate = profile.teach(db, "泡沫", "泡模", "general")
    state = change(api, "confirm", profile.snapshot(db)["revision"], id=candidate["id"])
    assert {c["correct"] for c in state["corrections"]} == {"泡墨", "泡模"}


def test_pending_expiry_cannot_be_replayed(db, api, monkeypatch):
    item = profile.teach(db, "新扭", "星纽", "project")
    deadline = datetime.now(UTC) + timedelta(days=2)
    monkeypatch.setattr(profile, "_now", lambda: deadline)
    state = profile.snapshot(db)
    assert not state["corrections"]
    change(api, "confirm", state["revision"], 404, id=item["id"])
    assert profile.observe(db, 10, 2400, 100)
    with db.sessions() as s:
        assert all("星纽" not in r.payload for r in s.scalars(select(Record)))
    assert profile.snapshot(db)["revision"] == state["revision"]
    fresh = profile.teach(db, "新扭", "星纽", "project")
    assert fresh["id"] != item["id"]


def test_app_names_not_confused_with_english_control_verbs(db, api):
    for heard, correct in [("欧喷", "OpenAI"), ("阮微", "Runway"), ("ＡＩ工具", "AI Lab"),
                           ("室内设计", "Sweet-Home"), ("风暴计划", "Storm·Studio")]:
        assert profile.teach(db, heard, correct, "app")["status"] == "active"
    for term in ("Open Safari", "delete-files", "call police", "AI - Lab", "AI  Lab"):
        assert profile.teach(db, "应用", term, "app") is None


def test_no_secret_control_or_sentences_persist(db, api):
    for term in ("", "123", "１３８００００００００", "一三八零零零零零零零零", "账号", "验证码", "密码",
                 "sk-secret", "api key", "挂断", "掛斷", "请帮我发短信", "删除记录", "打开微信", "帮我查一下",
                 "现在我想知道我这里的气温", "我明天去公司", "明天早上八点去学校", "帮忙打开浏览器",
                 "上传照片", "支付账单", "接管鼠标", "关掉相机", "分享文件", "朗读验证码",
                 "first\nsecond", "hello;", "Ａ" * 25, "秘密"):
        assert not profile.teach(db, "苹果", term, "general")
        assert not profile.teach(db, term, "苹果", "book")
        response = change(api, "teach", 0, 422, heard=term, correct="苹果", domain="general")
        assert not term or term not in json.dumps(response, ensure_ascii=False)
    assert not profile.teach(db, "Ｆａｉｒｙ", "fairy", "app")
    assert not profile.teach(db, "风云", "浮云", "unknown")
    assert profile.snapshot(db)["revision"] == 0
    with db.sessions() as s:
        assert not s.scalar(select(Record).where(Record.scope != "runtime"))


def test_aggregate_rhythm_is_bounded_and_does_not_stale_controls(db, api):
    for sample in [(0, 500, None), (2, 0, 30), (300, 1000, 100), (4, 1100, -10), (3, 700, 2000),
                   (4, 1200, False), (True, 1000, None)]:
        assert not profile.observe(db, *sample)
    for _ in range(8):
        assert profile.observe(db, 6, 2000, 480)
    slow = profile.snapshot(db)
    assert slow["samples"] == 8 and slow["syllables_per_second"] == 3 and slow["pause_ms"] == 480
    assert 600 < slow["endpoint_ms"] <= 1000 and slow["endpoint_ms"] % 20 == 0
    state = change(api, "reset_rhythm", 0)
    assert state["samples"] == 0 and state["endpoint_ms"] == 600 and not state["pause_ms"]
    for _ in range(8):
        assert profile.observe(db, 14, 2000, None)
    fast = profile.snapshot(db)
    assert 480 <= fast["endpoint_ms"] < 600 and fast["revision"] == state["revision"]


def test_concurrent_first_writes_are_serialized(db, api):
    with ThreadPoolExecutor(max_workers=4) as pool:
        operations = [pool.submit(profile.observe, db, 8, 2000, 120) for _ in range(6)]
        operations += [pool.submit(profile.teach, db, "江南", "姜楠", "person") for _ in range(4)]
        assert all(op.result() for op in operations)
    state = profile.snapshot(db)
    assert len(state["corrections"]) == 1 and state["samples"] == 6
    assert state["revision"] == 1


def test_host_handover_requires_reactivation_and_drops_unreviewed_data(db, api, monkeypatch):
    active = profile.teach(db, "听云", "停云", "book")
    profile.teach(db, "蓝星", "蓝芯", "project")
    profile.observe(db, 12, 3000, 210)
    old = profile.snapshot(db)
    with db.tx() as s:
        row = embodiment.authority(s)
        fields = json.loads(row.payload)
        fields.update(host="new", epoch=2)
        row.payload = json.dumps(fields)
    assert profile.snapshot(db)["enabled"] is False
    assert profile.snapshot(db)["corrections"] == []
    assert not profile.observe(db, 12, 3000, 210)
    assert profile.teach(db, "拼图", "拼途", "app") is None
    monkeypatch.setattr(embodiment, "host_id", lambda: "new")
    current = profile.snapshot(db)
    assert not current["enabled"] and current["corrections"] == [active] and not current["samples"]
    change(api, "enable", old["revision"], 409)
    restored = change(api, "enable", current["revision"])
    assert restored["enabled"] and restored["corrections"] == [active]


def test_public_place_target_cannot_implicitly_approve_a_person(db):
    assert profile.teach(db, "张三", "北京", "place")["status"] == "pending"
