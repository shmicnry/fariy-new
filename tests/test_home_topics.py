"""Topic drafts always project live evidence; notes have independent revisions."""

import pytest
from fairy import home_library
from fairy.home import HomeService
from fairy.home_policy import HomePreferences
from fairy.home_topics import topic_routes
from fairy.store import Record, Store
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from tests.db import postgres_url


@pytest.fixture
def topics(tmp_path, monkeypatch):
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    monkeypatch.setattr("fairy.home.machine_id", lambda: "test-host")
    home = HomeService(Store(postgres_url(tmp_path)))
    api = FastAPI()

    def owner(authorization: str = Header("")):
        if authorization != "Bearer owner":
            raise HTTPException(403)

    api.include_router(topic_routes(home, owner))
    with TestClient(api, headers={"Authorization": "Bearer owner"}) as client:
        yield home, client


def test_topics_require_owner_enabled_and_current_host(topics, monkeypatch):
    home, client = topics
    assert client.get("/home/topics").status_code == 409
    home.configure_home(HomePreferences(enabled=True))
    assert client.get("/home/topics").json() == [
        {"id": "initiative", "title": "主动联系"},
        {"id": "memory", "title": "记忆与遗忘"},
    ]
    assert client.get("/home/topics/missing").status_code == 404
    device = {"Authorization": "Bearer fd_example"}
    for path in ["", "/memory", "/initiative/export"]:
        assert client.get("/home/topics" + path, headers=device).status_code == 403
    assert (
        client.put(
            "/home/topics/memory/notes", headers=device, json={"notes": "x", "revision": 0}
        ).status_code
        == 403
    )
    monkeypatch.setattr("fairy.home.machine_id", lambda: "other-host")
    assert client.get("/home/topics/memory").status_code == 409
    assert client.get("/home/topics/memory/export").status_code == 409


def test_live_draft_matches_source_version_and_exact_segment(topics):
    home, client = topics
    home.configure_home(HomePreferences(enabled=True))
    path = "/home/topics/initiative"
    first = client.get(path).raise_for_status().json()
    assert first["draft"] == first["changes"] == [] and first["revision"] == 0
    prefix, excerpt = "第一段无匹配。", "主动联系前先看对方是不是在休息。"
    with home.db.tx() as s:
        entry = home_library.put(
            home.db,
            s,
            "共处规则",
            prefix + excerpt,
            segments=[
                {"start": 0, "end": len(prefix), "label": "page:1"},
                {"start": len(prefix), "end": len(prefix + excerpt), "label": "page:2"},
            ],
        )
        home_library.put(home.db, s, "另册", "记忆应支持遗忘。")
    draft = client.get(path).raise_for_status()
    assert "no-store" in draft.headers["cache-control"]
    (row,) = draft.json()["draft"]
    assert row == {
        "source_id": entry["id"],
        "title": "共处规则",
        "version": 1,
        "passage_id": entry["id"] + ":000001",
        "location": f"page:2 · 字符 {len(prefix) + 1}",
        "quote": excerpt,
    }
    export = client.get(path + "/export").raise_for_status()
    assert export.headers["content-type"].startswith("text/markdown")
    assert "no-store" in export.headers["cache-control"]
    for field in (excerpt, row["passage_id"], row["location"], "第 1 版", "共处规则"):
        assert field in export.text
    assert "另册" not in export.text


def test_updates_and_revocation_remove_old_citations_but_not_manual_notes(topics):
    home, client = topics
    home.configure_home(HomePreferences(enabled=True))
    path = "/home/topics/memory"
    note = "手写的主动联系提醒，不作为资料检索。"
    saved = client.put(path + "/notes", json={"revision": 0, "notes": note}).raise_for_status().json()
    assert saved["revision"] == 1 and saved["notes"] == note and not saved["draft"]
    assert client.put(path + "/notes", json={"revision": 0, "notes": "覆盖"}).status_code == 409
    assert (
        client.put(path + "/notes", json={"revision": 1, "notes": "x", "draft": []}).status_code == 422
    )
    assert not client.get("/home/topics/initiative").json()["draft"]
    with home.db.tx() as s:
        old = home_library.put(home.db, s, "手册", "记忆里的旧内容")
    assert "旧内容" in client.get(path + "/export").text
    with home.db.tx() as s:
        new = home_library.put(home.db, s, "手册", "遗忘之后的新内容")
    result = client.get(path).raise_for_status().json()
    assert result["revision"] == 1 and result["notes"] == note
    (change,) = result["changes"]
    assert change["version"] == 2 and change["previous_version"] == 1
    assert change["locations"] == [result["draft"][0]["location"]]
    exported = client.get(path + "/export").text
    assert "新内容" in exported and "旧内容" not in exported and old["id"] not in exported
    assert note in exported.split("## 手写批注")[1]
    with home.db.tx() as s:
        home_library.revoke(s, s.get(Record, new["id"]))
    result = client.get(path).json()
    assert result["notes"] == note and result["draft"] == result["changes"] == []
    exported = client.get(path + "/export").text
    assert "新内容" not in exported and new["id"] not in exported and note in exported
    assert client.put(path + "/notes", json={"revision": 1, "notes": ""}).json()["revision"] == 2
