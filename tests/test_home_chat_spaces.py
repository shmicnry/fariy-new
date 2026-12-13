"""Explicit, per-space chat authorization with no implicit union of indexes."""
import json
from uuid import uuid4

import pytest

from tests.test_home import setup
from tests.test_home_spaces import ROOT, put


def ask(client, text):
    response = client.post(
        "/v2/turns", json={"text": text}, headers={"Idempotency-Key": str(uuid4())}
    ).raise_for_status().json()
    assert response["model_route"]["provider"] == "home"
    assert response["model_route"]["cloud_used"] is False
    return response


def allow(c, space, enabled, *, tools=None):
    url = ROOT + "/spaces/" + space
    old = c.get(url).raise_for_status().json()
    return c.put(url, json={"revision": old["revision"], "goal": old["goal"],
                            "tools": old["tools"] if tools is None else tools,
                            "chat_search": enabled}).raise_for_status().json()


@pytest.mark.parametrize("space,name", [("work", "工作"), ("research", "研究")])
def test_only_the_named_space_is_used_even_with_grants(owner_app, space, name):
    app, c = owner_app
    setup(c)
    life = put(c, "life", "海棠项目的预算为一万元。")
    doc = put(c, space, "海棠项目的预算为九万元。")
    c.put(ROOT + "/spaces/life/grants/" + life["id"], json={"target": space, "allow": True}).raise_for_status()
    query = f"查{name}知识库 海棠项目的预算是多少？"
    blocked = ask(c, query)
    assert "空间设置" in blocked["reply"] and "万元" not in blocked["reply"]
    assert doc["id"] not in blocked["source_ids"]
    assert allow(c, space, True)["chat_search"] is True
    for wording in [query, f"请查询我的{name}空间知识库：海棠项目的预算是多少？", f"查{name}知识库 整理海棠项目专题"]:
        found = ask(c, wording)
        assert doc["id"] in found["source_ids"] and life["id"] not in found["source_ids"]
        assert "九万元" in found["reply"] and "一万元" not in found["reply"]
        assert name + "空间" in found["reply"]
    default = ask(c, "查我的知识库 海棠项目的预算是多少？")
    assert "一万元" in default["reply"] and "九万元" not in default["reply"]
    missing = ask(c, "查" + name + "知识库 缺失记录")
    assert "万元" not in missing["reply"]
    context, _ = app.state.service.model_context("海棠项目", session_id=found.get("session_id"))
    assert "九万元" not in str(context)
    allow(c, space, False)
    current = app.state.home.storage.root / "设置" / "当前记录.json"
    rows = json.loads(current.read_text())["记录"]
    config, = [r for r in rows if r["类别"] == "知识空间" and r["space"] == space]
    assert config["chat_search"] is False
    assert "九万元" not in ask(c, query)["reply"]
    assert c.post(ROOT + "/search", json={"space": space, "query": "海棠项目"}).json()["results"]
    c.delete(ROOT + "/knowledge/" + doc["id"] + "?space=" + space).raise_for_status()
    assert "九万元" not in c.get("/v2/conversation/messages").raise_for_status().text


def test_life_can_be_disabled_and_older_clients_do_not_reenable_it(owner_app):
    _, c = owner_app
    setup(c)
    put(c, "life", "海棠项目的预算为一万元。")
    assert "一万元" in ask(c, "查知识库 海棠项目")["reply"]
    policy = allow(c, "life", False)
    url = ROOT + "/spaces/life"
    body = {k: policy[k] for k in ("revision", "tools", "goal")}
    assert c.put(url, json=body).raise_for_status().json()["chat_search"] is False
    assert "一万元" not in ask(c, "查生活知识库 海棠项目")["reply"]
    assert c.put(url, json={**body, "chat_search": True}).status_code == 409
    assert c.put(url, json={**body, "chat_search": "false"}).status_code == 422


def test_space_chat_requires_owner_and_search_and_never_falls_back(owner_app):
    _, c = owner_app
    setup(c)
    put(c, "life", "柳树项目的负责人是夏雨。")
    put(c, "work", "柳树项目的负责人是秋月。")
    pair = c.post("/v2/devices", headers={"Idempotency-Key": "pair"}, json={"name": "device"}).json()
    auth = {"Authorization": "Bearer " + pair["token"]}
    assert c.put(ROOT + "/spaces/work", headers=auth, json={
        "revision": 0, "tools": ["search"], "chat_search": True, "goal": "工作"
    }).status_code == 403
    allow(c, "work", True)
    device = c.post("/v2/turns", headers={**auth, "Idempotency-Key": "blocked"},
                    json={"text": "查工作知识库 柳树项目"})
    assert "秋月" not in device.text
    assert not allow(c, "work", True, tools=[])["chat_search"]
    assert not allow(c, "work", False, tools=["search"])["chat_search"]
    for query in ("查工作知识库 柳树项目", "查工作和生活知识库 柳树项目", "查全部知识库 柳树项目"):
        reply = ask(c, query)["reply"]
        assert "秋月" not in reply and "夏雨" not in reply


def test_regrant_during_query_invalidates_only_the_affected_snapshot(owner_app, monkeypatch):
    app, c = owner_app
    setup(c)
    put(c, "research", "珊瑚计划的地址是西楼。")
    allow(c, "research", True)
    service = app.state.service
    finish = service.finish_turn

    def intervene(*args, **kwargs):
        assert "西楼" in kwargs["text"]
        allow(c, "research", False)
        allow(c, "research", True)
        return finish(*args, **kwargs)

    monkeypatch.setattr(service, "finish_turn", intervene)
    reply = ask(c, "查研究知识库 珊瑚计划")
    assert reply["error"] == "context_snapshot_invalidated" and not reply.get("reply")
    assert "西楼" not in c.get("/v2/conversation/messages").text


def test_home_view_refresh_follows_commit_only(owner_app, monkeypatch):
    app, _ = owner_app
    db = app.state.db
    calls = []
    monkeypatch.setattr(app.state.home.storage, "sync", lambda current: calls.append(current))
    with pytest.raises(ValueError), db.tx() as s:
        s.info["sync_home_views"] = True
        raise ValueError("rollback")
    assert not calls
    with db.tx() as s:
        s.info["sync_home_views"] = True
        assert not calls
    assert calls == [db]


@pytest.mark.parametrize("initial", [False, True])
def test_enabling_discovery_mid_search_cannot_collect_an_earlier_question(owner_app, monkeypatch, initial):
    app, c = owner_app
    setup(c, autonomous=True, auto_learn=True, activities=["read"])
    allow(c, "work", True)
    path = ROOT + "/gaps/work"
    if initial:
        c.put(path, json={"enabled": True, "revision": 0}).raise_for_status()
    finish = app.state.service.finish_turn

    def intervene(*args, **kwargs):
        if initial:
            c.put(path, json={"enabled": False, "revision": 1}).raise_for_status()
        c.put(path, json={"enabled": True, "revision": 2 if initial else 0}).raise_for_status()
        return finish(*args, **kwargs)

    monkeypatch.setattr(app.state.service, "finish_turn", intervene)
    question = "查工作知识库 白杨项目的预算是多少？"
    assert ask(c, question)["status"] == "completed"
    assert not c.get(path).json()["items"]
    monkeypatch.setattr(app.state.service, "finish_turn", finish)
    ask(c, question)
    assert [item["topic"] for item in c.get(path).json()["items"]] == ["白杨项目的预算"]


@pytest.mark.parametrize("title", ["内部纪要", "预算纪要"])
def test_course_to_worker_review_and_chat_recall_then_full_withdrawal(owner_app, monkeypatch, title):
    from fairy import home_study
    from fairy.knowledge import KnowledgeService
    from datetime import UTC, datetime, timedelta
    from tests.test_home_courses import confirm

    app, c = owner_app
    setup(c, autonomous=True, auto_learn=True, activities=["read"], local_choice=False)
    idle = (datetime.now(UTC) + timedelta(days=1)).replace(hour=4)
    monkeypatch.setattr(home_study, "_now", lambda: idle)
    allow(c, "work", True)
    c.put(ROOT + "/gaps/work", json={"enabled": True, "revision": 0}).raise_for_status()
    query = "查工作知识库 白杨项目的预算是多少？"
    assert "没找到" in ask(c, query)["reply"]
    source = KnowledgeService(app.state.db).material(title, "白杨项目的预算为八万元。", "budget")["material"]
    path = ROOT + "/study/work"
    assert c.get(path).json()["plan"] is None
    imported = confirm(c, ROOT + "/courses/" + source["id"])
    if title == "内部纪要":
        assert not home_study.study_tick(app.state.home, idle)
        assert c.get(path).json()["plan"] is None
        return
    app.state.home.tick(idle)
    data = c.get(path).raise_for_status().json()
    assert data["plan"]["topic"] == "白杨项目的预算"
    q = data["question"]
    answer = c.post(path + "/answer", json={
        "id": q["id"], "revision": q["revision"], "answer": "八万元",
    }).raise_for_status().json()
    assert answer["correct"] and answer["evidence"][0]["source_id"] == imported["id"]
    assert "八万元" in ask(c, query)["reply"]
    c.delete("/v2/records/" + source["id"], params={"revision": source["revision"]}).raise_for_status()
    assert "八万元" not in c.get("/v2/conversation/messages").text
    assert not c.get(path).json()["progress"]["total"]
    assert not c.get(path).json()["plan"]
    assert not c.get(ROOT + "/spaces/work").json()["knowledge"]
    assert "八万元" not in ask(c, query)["reply"]
