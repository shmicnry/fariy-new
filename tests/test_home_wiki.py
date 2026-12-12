"""Use an isolated database and invented sources. No model or network is involved."""

from datetime import UTC, datetime, timedelta

import pytest
from fairy import home_library, home_spaces, home_wiki
from fairy.home import HomeService
from fairy.home_policy import HomePreferences
from fairy.store import Event, Record, Store
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.db import postgres_url

BASE = "/home/wiki/life"


@pytest.fixture
def wiki():
    db = Store(postgres_url())
    home = HomeService(db)
    home.configure_home(HomePreferences(enabled=True))
    app = FastAPI()

    def owner(authorization: str = Header("")):
        if authorization != "owner":
            raise HTTPException(403)

    app.include_router(home_wiki.wiki_routes(home, owner))
    with TestClient(app, headers={"Authorization": "owner"}) as client:
        yield home, client
    db.engine.dispose()


def follow(client, name="潮汐观测"):
    return client.post(BASE, json={"topic": name}).raise_for_status().json()


def write(home, body, space="life"):
    with home.db.tx() as s:
        info = home_library.put(home.db, s, "航海日记", body, space=space)
        home_wiki.dirty(s, space)
        return info["id"]


def test_follow_is_explicit_private_idempotent_and_removable(wiki):
    home, client = wiki
    assert client.get(BASE, headers={"Authorization": "other"}).status_code == 403
    for topic in [" ", "\0", "a" * 121, "?", "a\nb"]:
        assert client.post(BASE, json={"topic": topic}).status_code == 422
    assert client.post(BASE, json={"topic": "海盐", "shared": ["foreign"]}).status_code == 422
    one = follow(client)
    assert follow(client, " 潮汐观测 ")["id"] == one["id"]
    assert client.get(BASE).json()["topics"] == [one]
    url = BASE + "/" + one["id"]
    assert client.get(url).json()["sections"] == []
    assert client.get(url.replace("life", "work")).status_code == 404
    assert client.delete(url.replace("life", "work")).status_code == 404
    client.delete(url).raise_for_status()
    assert client.get(url).status_code == 404
    assert client.get(BASE).json()["topics"] == []
    write(home, "潮汐观测站正在迁移。")
    assert home_wiki.refresh_due(home) is None


def test_live_page_never_caches_text_and_tracks_replacement_and_withdrawal(wiki):
    home, client = wiki
    write(home, "潮汐观测站的站长叫海蓝。")
    topic = follow(client)
    url = BASE + "/" + topic["id"]
    response = client.get(url)
    assert "no-store" in response.headers["Cache-Control"]
    assert "海蓝" in response.json()["sections"][0]["digest"]
    updated = write(home, "潮汐观测站的站长叫孟冬。")
    assert "海蓝" not in client.get(BASE).text
    result = client.get(url).json()
    assert result["previous_revision"] == topic["current_revision"] != result["current_revision"]
    assert "孟冬" in result["sections"][0]["digest"]
    assert result["sections"][0]["version"] == 2
    assert "海蓝" not in str(result)
    with home.db.tx() as s:
        home_library.revoke(s, s.get(Record, updated))
        home_wiki.dirty(s, "life")
    assert client.get(url).json()["sections"] == []
    with home.db.sessions() as s:
        stored = list(s.scalars(select(Record.payload).where(Record.kind == "home_wiki")))
        stored.extend(s.scalars(select(Event.payload).where(Event.type.like("home.wiki%"))))
        assert stored
        for word in ["航海日记", "海蓝", "孟冬", "digest", "sections"]:
            assert word not in str(stored)


def test_background_checks_one_topic_and_publishes_only_changes(wiki):
    home, client = wiki
    follow(client)
    follow(client, "午间天气")
    assert home_wiki.refresh_due(home) is None
    write(home, "潮汐观测站收到数据。午间天气晴朗。")
    assert all(item["dirty"] for item in client.get(BASE).json()["topics"])
    first = home_wiki.refresh_due(home)
    assert sum(item["dirty"] for item in client.get(BASE).json()["topics"]) == 1
    assert home_wiki.refresh_due(home)["id"] != first["id"]
    current = client.get(BASE).json()["topics"]
    assert all(item["revision"] == 2 for item in current)
    with home.db.tx() as s:
        home_wiki.dirty(s, "life")
    assert home_wiki.refresh_due(home) is None
    assert home_wiki.refresh_due(home) is None
    assert home_wiki.refresh_due(home, datetime.now(UTC) + timedelta(days=2)) is None
    assert all(item["revision"] == 2 for item in client.get(BASE).json()["topics"])


def test_scope_grants_permissions_and_stop(wiki):
    home, client = wiki
    rid = write(home, "潮汐观测站的机密资料。", "work")
    with home.db.tx() as s:
        home_spaces.grant(
            home.db, s, s.get(Record, rid), "work", home_spaces.Grant(target="life", allow=True)
        )
    topic = follow(client)
    url = BASE + "/" + topic["id"]
    assert client.get(url).json()["sections"] == []
    write(home, "潮汐观测站资料更新。")
    with home.db.tx() as s:
        home_spaces.configure(home.db, s, "life", home_spaces.Policy(revision=0, goal="暂停", tools=[]))
    assert client.get(BASE).status_code == client.get(url).status_code == 403
    assert home_wiki.refresh_due(home) is None
    home.stop()
    assert client.get(BASE).status_code == 409
    assert home_wiki.refresh_due(home) is None
