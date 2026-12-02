import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from fairy.store import Record
from tests.db import postgres_url
from tests.test_p1 import local, post


def connect(url, transport=None):
    app = create_app(url, token="owner", transport=transport)
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer owner"
    return client


def play(client, text="羽毛球陪练", key=None):
    response = post(client, "turns", {"text": text}, key or uuid4().hex)
    assert response.status_code == 200, response.text
    return response.json()


def feedback(client, turn, value, key=None):
    return post(
        client,
        "turns/" + turn["id"] + "/practice-feedback",
        {"outcome": value},
        key or uuid4().hex,
    )


def test_causal_replay_with_independent_stores_and_retraction():
    a_url, b_url = postgres_url(), postgres_url()
    a, b = connect(a_url), connect(b_url)
    first_a, first_b = play(a), play(b, key="start")
    assert first_a["practice"] == first_b["practice"]
    assert play(b, key="start")["id"] == first_b["id"]
    assert feedback(a, first_a, "encouraging").status_code == 200
    with ThreadPoolExecutor(2) as pool:
        copies = list(
            pool.map(lambda _: feedback(b, first_b, "mocking").json(), range(2))
        )
    assert copies[0]["id"] == copies[1]["id"]
    assert feedback(b, first_b, "encouraging").status_code == 409
    a_turn = play(a, "羽毛球回放")
    b = connect(b_url)
    b_turn = play(b, "羽毛球回放")
    assert a_turn["focus"] == b_turn["focus"] == "先向右接球"
    assert a_turn["practice"]["choice"] == "继续练习"
    assert b_turn["practice"]["choice"] == "澄清话意"
    assert a_turn["reply"] != b_turn["reply"]
    assert feedback(b, b_turn, "encouraging").status_code == 409
    assert play(b, "羽毛球回放")["practice"] == b_turn["practice"]
    recovery = play(b)
    assert feedback(b, recovery, "encouraging").status_code == 200
    assert play(b)["practice"]["choice"] == "继续练习"
    path = "/v2/records/" + copies[0]["id"] + "?revision=1"
    assert b.delete(path).status_code == 200
    next_turn = play(b, "羽毛球回放")
    assert next_turn["practice"] == a_turn["practice"]
    snapshot = b.get("/v2/cognition/snapshot").json()
    assert snapshot["last_decision"]["turn_id"] == next_turn["id"]
    assert len(snapshot["practice_observations"]) == 1
    assert copies[0]["id"] not in json.dumps(snapshot)
    assert feedback(b, first_b, "mocking").status_code == 409


def test_fairy_verifies_faded_memory_without_a_lookup_command(monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    prompts = []

    def model(request):
        prompts.append(json.loads(request.content)["messages"])
        return local()

    c = connect(postgres_url(), httpx.MockTransport(model))
    svc = c.app.state.service
    quote = "球拍的握把是蓝色"
    material = svc.material("器材", quote, "material")["material"]
    memory = svc.memory(quote, [material["id"]], "memory")
    with svc.db.tx() as s:
        row = s.get(Record, memory["id"])
        data = json.loads(row.payload)
        data["valid_from"] = "2020-01-01T00:00:00+00:00"
        row.payload = json.dumps(data)
    assert play(c, "我买了个新的球拍")["status"] == "completed"
    assert memory["id"] not in prompts[-1][1]["content"]
    result = play(c, "球拍的握把是什么颜色")
    assert result["focus"] == "核对已有记录"
    entry = prompts[-1][1]["content"]
    assert memory["id"] in entry and "source_lookup" in entry and "2020-01-01" in entry
    # No question mark, date word or lookup command: a strong cue to a faded record suffices.
    assert play(c, "把球拍握把的颜色告诉我")["focus"] == "核对已有记录"
    assert memory["id"] in prompts[-1][1]["content"]
    assert play(c, "查原文，球拍的握把是什么颜色")["focus"] == "核对已有记录"
    assert c.delete("/v2/memories/" + memory["id"] + "?revision=1").status_code == 200
    play(c, "再查原文，球拍握把是什么颜色")
    assert memory["id"] not in prompts[-1][1]["content"]


def test_live_balance_and_relevant_active_goal(monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    prompts = []

    def model(request):
        prompts.append(json.loads(request.content)["messages"])
        return local()

    c = connect(postgres_url(), httpx.MockTransport(model))
    assert "实时账户" in play(c, "我当前余额是多少？")["reply"]
    assert not prompts
    svc = c.app.state.service
    material = svc.material("教案", "学习面积算法", "lesson")["material"]
    with svc.db.tx() as session:
        goal = svc.db.add(
            session,
            "owner",
            "goal",
            {"title": "学习面积算法", "source_ids": [material["id"]]},
            "active",
        )
    turn = play(c, "继续学习面积算法")
    assert turn["focus"] == "继续相关的进行中目标"
    assert goal.id in turn["source_ids"] and "active_goal" in prompts[-1][1]["content"]


def test_corrected_feedback_stops_training_and_new_request_cannot_duplicate_it():
    c = connect(postgres_url())
    played = play(c)
    report = feedback(c, played, "mocking").json()
    assert report["kind"] == "memory" and report["reviewed"] is True
    c.app.state.service.correct(
        report["id"], report["revision"], "当时没有听清。", "重新核对", "correct"
    )
    assert play(c, "羽毛球回放")["practice"]["examples"] == 0
    assert feedback(c, played, "mocking").status_code == 409


def test_explicit_lookup_keeps_old_cue_match_in_bounded_semantic_candidates():
    c = connect(postgres_url())
    svc = c.app.state.service
    old_text = "训练那天用的是一支蓝色球拍"
    original = svc.material("训练笔记", old_text, "source")["material"]
    memory = svc.memory(old_text, [original["id"]], "old")
    for i in range(6):
        text = f"符号编号 {i}"
        source = svc.material(text, text, f"recent-source-{i}")["material"]
        svc.memory(text, [source["id"]], f"memory-{i}")
    candidates = svc.recall_candidates("蓝色球拍", limit=4, lookup=True)
    assert len(candidates) == 4 and candidates[0]["id"] == memory["id"]
    assert len({item["id"] for item in candidates}) == 4


def test_precise_question_rechecks_current_evidence_and_drops_unsupported_quote(monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    prompts = []

    def model(request):
        prompts.append(json.loads(request.content)["messages"])
        return local()

    c = connect(postgres_url(), httpx.MockTransport(model))
    svc = c.app.state.service
    quote = "练习集合时间是周六下午三点"
    material = svc.material("练习通知", quote, "notice")["material"]
    memory = svc.memory(quote, [material["id"]], "time")
    question = "练习集合时间是几点"
    assert play(c, question)["focus"] == "核对已有记录"
    assert '"recall_mode": "source_lookup"' in prompts[-1][1]["content"]
    with svc.db.tx() as session:
        source = session.get(Record, material["id"])
        data = json.loads(source.payload)
        data["text"] = "集合时间待通知。"
        source.payload = json.dumps(data)
        source.revision += 1
    result = play(c, question)
    entries = json.loads(prompts[-1][1]["content"].split("：", 1)[1])
    assert not any(e.get("id") == memory["id"] or memory["id"] in e.get("source_ids", []) for e in entries)
    assert "no_matching_original" in prompts[-1][0]["content"].split("本轮角色与意图：")[-1]
    assert result["focus"] != "核对已有记录"
