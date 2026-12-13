"""Chat suggestions are ephemeral until a deliberate, scoped owner decision."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from fairy import home_clips
from fairy.store import Record
from tests.test_home import setup

CLIPS = "/v2/home/clips"
KB = "/v2/home/knowledge"
PLAN = "我明天准备整理个人知识库。"
PREFERENCE = "我更喜欢用铅笔画素描。"
FACT = "我常用的编辑器是 VS Code。"


def speak(app, words=PLAN, *, owner=True, provider="ollama", **kw):
    service = app.state.service
    turn = service.start_turn(words, str(uuid4()), owner_chat=owner, **kw)
    service.finish_turn(turn["id"], text="我喜欢读山水诗。", metadata={"provider": provider})
    return turn


def review(client, space="life"):
    r = client.get(CLIPS, params={"space": space}).raise_for_status()
    assert "no-store" in r.headers["cache-control"]
    return r.json()["items"]


def action(item, verb="save"):
    return f"{CLIPS}/{item['turn_id']}/{verb}"


def decision(item, **kwargs):
    return {"review": item["review"], "space": item["space"], "confirmed": True, **kwargs}


def test_preview_only_reads_visible_verified_plain_owner_statements(owner_app):
    app, c = owner_app
    setup(c)
    for bad in (
        "我喜欢喝咖啡吗？", "我喜欢这个口令 abcd", "我计划更新ＡＰＩ＿ＫＥＹ。",
        "我喜欢这个，别保存。", "我喜欢蓝色，提醒我明天再来。",
        "我喜欢青色，验证码 857900。", "我准备开会，请帮我整理文档。",
        "我喜欢「白茶」这句话", "请记住我喜欢茶。", "你觉得呢？",
    ):
        speak(app, bad)
    for kwargs in (
        {"owner": False}, {"owner": None}, {"call_only": True},
        {"perception_channel": "audio"}, {"provider": "initiative"},
        {"provider": "home"}, {"media_type": "audio", "media_ref": "abc"},
    ):
        speak(app, **kwargs)
    for flag in ("private", "old", "changed", "hidden", "suppressed"):
        turn = speak(app)
        with app.state.db.tx() as s:
            row = s.get(Record, turn["evidence_id"])
            if flag == "old":
                s.get(Record, turn["id"]).created_at = (datetime.now(UTC) - timedelta(days=31)).isoformat()
            if flag == "private":
                row.payload = json.dumps({**json.loads(row.payload), "visibility": "private"})
            if flag == "changed":
                row.payload = json.dumps({**json.loads(row.payload), "text": FACT})
            if flag == "suppressed":
                app.state.db.add(s, "owner", "memory_policy", {"suppressed_source_ids": [row.id]})
            if flag == "hidden":
                t = s.get(Record, turn["id"])
                t.payload = json.dumps({**json.loads(t.payload), "hidden_roles": ["user"]})
    for text in (PLAN, PREFERENCE, FACT):
        speak(app, text)
    records = select(Record).where(Record.kind.in_(["home_clip", "home_knowledge"]))
    with app.state.db.sessions() as s:
        assert not s.scalar(records)
    items = review(c)
    assert [(i["text"], i["category"]) for i in items] == [(FACT, "事实"), (PREFERENCE, "偏好"), (PLAN, "计划")]
    assert all(i["created_at"] and i["space"] == "life" and i["title"] for i in items)
    with app.state.db.sessions() as s:
        assert not s.scalar(records)


def test_owner_only_space_fenced_confirmed_and_idempotent(owner_app):
    app, c = owner_app
    speak(app)
    assert c.get(CLIPS).status_code == 409
    setup(c)
    token = c.post("/v2/devices", headers={"Idempotency-Key": "p"}, json={"name": "phone"}).json()["token"]
    device = {"Authorization": f"Bearer {token}"}
    assert c.get(CLIPS, headers=device).status_code == 403
    item, = review(c, "work")
    url, body = action(item), decision(item, title="白鹭手记")
    assert c.post(url, json=body, headers=device).status_code == 403
    for extra in ({"confirmed": False}, {"confirmed": "true"}, {"text": "偷换"}, {"title": "  "},
                  {"title": "密 码提示"}):
        assert c.post(url, json={**body, **extra}).status_code == 422
    assert c.post(url, json={k: v for k, v in body.items() if k != "confirmed"}).status_code == 422
    assert c.post(url, json={**body, "space": "life"}).status_code == 409
    assert c.post(url, json={**body, "review": "0"*64}).status_code == 409
    assert review(c, "work") == [item]
    saved = c.post(url, json=body).raise_for_status().json()
    assert saved == c.post(url, json=body).json()
    assert saved["title"] == "白鹭手记" and saved["version"] == 1
    assert c.post(url, json={**body, "title": "重命名"}).status_code == 409
    assert review(c) == review(c, "work") == []
    path = f"{KB}/{saved['id']}"
    assert c.get(path).status_code == 404
    assert c.get(path, params={"space": "work"}).json()["text"] == PLAN
    with app.state.db.sessions() as s:
        marker = s.scalar(select(Record).where(Record.kind == "home_clip"))
        assert PLAN not in marker.payload and saved["title"] not in marker.payload
        data = json.loads(s.get(Record, saved["id"]).payload)
        assert data["source_type"] == "chat" and data["source_key"] == "chat:" + item["turn_id"]
        assert "聊天原话" in data["locations"][0]["label"]
    c.delete(path, params={"space": "work"}).raise_for_status()
    assert c.post(url, json=body).status_code == 410
    assert not review(c, "work")


def test_ignore_only_marks_decision_and_changed_sources_cannot_be_confirmed(owner_app):
    app, c = owner_app
    setup(c)
    turn = speak(app)
    item, = review(c)
    with app.state.db.tx() as s:
        s.get(Record, turn["evidence_id"]).revision += 1
    assert c.post(action(item), json=decision(item)).status_code == 409
    current, = review(c)
    for _ in range(2):
        ignored = c.post(action(current, "ignore"), json=decision(current)).raise_for_status().json()
        assert ignored["ignored"]
    assert c.post(action(current), json=decision(current)).status_code == 409
    assert not review(c)
    with app.state.db.sessions() as s:
        assert not s.scalar(select(Record).where(Record.kind == "home_knowledge"))
        assert PLAN not in s.scalar(select(Record).where(Record.kind == "home_clip")).payload


def test_permission_changes_and_hidden_after_preview_cannot_save(owner_app):
    app, c = owner_app
    setup(c)
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    turn = speak(app, session_id=sid)
    work, = review(c, "work")
    c.put("/v2/home/spaces/work", json={"goal": "目标", "tools": ["search"], "revision": 0}).raise_for_status()
    assert c.get(CLIPS, params={"space": "work"}).status_code == 403
    assert c.post(action(work), json=decision(work)).status_code == 403
    life, = review(c)
    c.delete(f"/v2/sessions/{sid}/messages/{turn['id']}-user").raise_for_status()
    assert c.post(action(life), json=decision(life)).status_code == 409
    assert not review(c)


@pytest.mark.parametrize("withdraw", ["hide", "topic", "evidence", "forget"])
def test_withdrawal_removes_source_passages_grants_and_disk_projection(owner_app, withdraw):
    app, c = owner_app
    setup(c)
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    turn = speak(app, session_id=sid)
    item, = review(c)
    saved = c.post(action(item), json=decision(item)).raise_for_status().json()
    path = f"{KB}/{saved['id']}"
    c.put(f"/v2/home/spaces/life/grants/{saved['id']}", json={"target": "research", "allow": True}).raise_for_status()
    current = app.state.home.storage.root / "知识" / "当前记录.json"
    assert PLAN in current.read_text()
    if withdraw == "hide":
        c.delete(f"/v2/sessions/{sid}/messages/{turn['id']}-user").raise_for_status()
    elif withdraw == "topic":
        c.delete(f"/v2/sessions/{sid}").raise_for_status()
    elif withdraw == "evidence":
        c.delete(f"/v2/records/{turn['evidence_id']}?revision=1").raise_for_status()
    else:
        memory = app.state.service.memory(PLAN, [turn["evidence_id"]], "m1")
        c.delete(f"/v2/memories/{memory['id']}?revision={memory['revision']}").raise_for_status()
    assert c.get(path).status_code == 410
    assert PLAN not in current.read_text()
    assert not c.get("/v2/home/spaces/research").json()["shared"]
    assert not review(c)
    assert c.post(action(item), json=decision(item)).status_code == 410
    with app.state.db.sessions() as s:
        assert PLAN not in s.get(Record, saved["id"]).payload
        assert not s.scalar(select(Record).where(Record.kind == "home_passage", Record.status == "active"))


def test_secrets_do_not_reach_categorizer_and_imperatives_are_not_facts(owner_app, monkeypatch):
    app, c = owner_app
    setup(c)
    secrets = ["我的密 码是测试值", "我习惯用ＡＰＩ＿ＫＥＹ", "我准备重置验证码。"]
    for words in secrets + ["请查询白鹭项目的负责人是陆老师。", "我喜欢民谣，请播放音乐。", "我计划画画。关闭窗口。", PLAN]:
        speak(app, words)
    seen = []
    classify = home_clips._category
    monkeypatch.setattr(home_clips, "_category", lambda words: seen.append(words) or classify(words))
    items = review(c)
    assert not set(secrets).intersection(seen)
    assert [item["text"] for item in items] == [PLAN]


def test_parallel_save_and_ignore_cannot_split_a_decision_between_spaces(owner_app):
    app, c = owner_app
    setup(c)
    speak(app)
    a, = review(c, "work")
    b, = review(c, "life")
    with ThreadPoolExecutor(max_workers=2) as pool:
        saving = pool.submit(c.post, action(a), json=decision(a))
        ignoring = pool.submit(c.post, action(b, "ignore"), json=decision(b))
        result = saving.result()
        assert sorted([result.status_code, ignoring.result().status_code]) == [200, 409]
    with app.state.db.sessions() as s:
        kinds = s.scalars(select(Record.kind).where(Record.kind.in_(["home_clip", "home_knowledge"]))).all()
    assert kinds.count("home_clip") == 1
    assert kinds.count("home_knowledge") == int(result.status_code == 200)
    assert review(c, "life") == review(c, "work") == []


def test_recheck_evaluates_only_the_reviewed_message(owner_app, monkeypatch):
    app, c = owner_app
    setup(c)
    speak(app)
    item, = review(c)
    speak(app, FACT)
    classify = home_clips._category
    seen = []
    monkeypatch.setattr(home_clips, "_category", lambda words: seen.append(words) or classify(words))
    c.post(action(item), json=decision(item)).raise_for_status()
    assert seen == [PLAN]


def test_chat_privacy_changed_during_review_and_topic_deletion_are_scoped(owner_app):
    app, c = owner_app
    setup(c)
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    speak(app, session_id=sid)
    old, = review(c)
    with app.state.db.tx() as s:
        session = s.get(Record, sid)
        session.payload = json.dumps({**json.loads(session.payload), "private": True})
    assert not review(c)
    assert c.post(action(old), json=decision(old)).status_code == 409
    speak(app, PREFERENCE)
    other, = review(c)
    saved = c.post(action(other), json=decision(other)).raise_for_status().json()
    c.delete(f"/v2/sessions/{sid}").raise_for_status()
    assert c.get(f"{KB}/{saved['id']}").json()["text"] == PREFERENCE
    c.delete("/v2/sessions/legacy").raise_for_status()
    assert c.get(f"{KB}/{saved['id']}").status_code == 410
