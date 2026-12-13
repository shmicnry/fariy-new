"""Withdrawal, citation identity and the final authorization check for knowledge chat."""

from pathlib import Path
from uuid import uuid4

import pytest

from fairy import home_library
from tests.test_documents_assessment import docx_bytes
from tests.test_home import setup
from tests.test_home_import_fence import KB, NEW, OLD, ROOT, URL, Import, legacy_article


@pytest.mark.parametrize("delete_legacy", [True, False])
def test_withdraw_aliases_of_one_request_and_their_grants(owner_app, monkeypatch, delete_legacy):
    source = Import(owner_app, monkeypatch, "link")
    c, db = source.client, source.home.db
    source.content = NEW
    current = source.run().raise_for_status().json()
    legacy = legacy_article(source)
    for item in (current, legacy):
        c.put(ROOT + "/spaces/work/grants/" + item["id"],
              json={"target": "research", "allow": True}).raise_for_status()
    with db.tx() as s:
        other_space = home_library.put(db, s, "生活公告", OLD, kind="article", url=URL,
                                       source_key=home_library.web_key(URL))
        note = home_library.put(db, s, "手记", OLD, space="work")
        # An older collector used the same key for paths with and without a slash.
        sibling = home_library.put(
            db, s, "另一篇", NEW, kind="article", url=URL + "/", space="work",
            source_key=home_library.web_key(URL),
            previous_article=home_library.article_revision(s, "work", URL + "/"),
        )
    target = legacy if delete_legacy else current
    c.delete(KB + "/" + target["id"], params={"space": "work"}).raise_for_status()
    assert {row["id"] for row in source.catalog()} == {note["id"], sibling["id"]}
    assert c.get(KB + "/" + other_space["id"]).status_code == 200
    assert not c.get(ROOT + "/spaces/research").json()["shared"]
    for item in (current, legacy):
        assert c.get(KB + "/" + item["id"], params={"space": "work"}).status_code == 410
        body = {"space": "research", "query": "青鸟项目", "shared": [item["id"]]}
        assert c.post(ROOT + "/research", json=body).status_code == 403
    restored = source.run().raise_for_status().json()
    assert restored["version"] == 2
    assert not c.get(ROOT + "/spaces/research").json()["shared"]


def test_malformed_legacy_url_is_still_withdrawable(owner_app):
    app, client = owner_app
    setup(client)
    db = app.state.db
    with db.tx() as s:
        item = home_library.put(db, s, "旧链接", OLD, kind="article", url="invalid",
                                source_key=home_library.web_key("invalid"))
    client.delete(KB + "/" + item["id"]).raise_for_status()
    assert client.get(KB + "/" + item["id"]).status_code == 410


def test_withdrawn_collector_version_belongs_to_the_actual_request(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    db = source.home.db
    with db.tx() as s:
        old = home_library.put(
            db, s, "旧收录", OLD, kind="article", space="work",
            url=URL + "/", source_key=home_library.web_key(URL),
        )
    source.client.delete(KB + "/" + old["id"], params={"space": "work"}).raise_for_status()
    source.url = URL + "/"
    assert source.run().raise_for_status().json()["version"] == 2
    source.url = URL
    assert source.run().raise_for_status().json()["version"] == 1


def test_same_docx_text_at_a_different_paragraph_is_new_evidence(owner_app):
    app, client = owner_app
    setup(client)
    home = app.state.home
    book = home.storage.save_source("read", "课本.docx", docx_bytes())
    key, = home._sources()
    path = KB + "/import/" + key
    first = client.post(path).raise_for_status().json()
    Path(book["path"]).write_bytes(docx_bytes(
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p/><w:p><w:r><w:t>植物需要水分。</w:t></w:r></w:p></w:body></w:document>'
    ))
    second = client.post(path).raise_for_status().json()
    assert first["sha256"] == second["sha256"] and second["version"] == 2
    assert client.post(path).raise_for_status().json()["id"] == second["id"]
    assert client.get(KB + "/" + first["id"]).status_code == 410
    result, = home.lookup("植物")["results"]
    assert result["id"] == second["id"] and "paragraph:2" in result["location"]


@pytest.mark.parametrize("change,query", [
    ("disable", "青鸟项目"), ("stop", "青鸟项目"), ("regrant", "整理青鸟项目"),
    ("restart", "核对青鸟项目"), ("withdraw", "青鸟项目"), ("other_space", "青鸟项目"),
])
def test_chat_commit_revalidates_home_and_life_search(owner_app, monkeypatch, change, query):
    app, client = owner_app
    setup(client)
    source = client.post(KB, json={"title": "公告", "text": OLD}).raise_for_status().json()
    service = app.state.service
    finish = service.finish_turn

    def intervene(*args, **kwargs):
        assert kwargs["metadata"]["provider"] == "home" and OLD in kwargs["text"]
        if change in ("disable", "regrant", "other_space"):
            target = "research" if change == "other_space" else "life"
            for revision, tools in enumerate(([], ["search"]) if change == "regrant" else ([],)):
                client.put(ROOT + "/spaces/" + target, json={
                    "revision": revision, "goal": "测试", "tools": tools,
                }).raise_for_status()
        elif change == "withdraw":
            client.delete(KB + "/" + source["id"]).raise_for_status()
        else:
            client.post(ROOT + "/stop").raise_for_status()
            if change == "restart":
                setup(client)
        return finish(*args, **kwargs)

    monkeypatch.setattr(service, "finish_turn", intervene)
    result = client.post("/v2/turns", json={"text": "查知识库 " + query},
                         headers={"Idempotency-Key": str(uuid4())}).raise_for_status().json()
    if change == "other_space":
        assert OLD in result["reply"] and result["status"] == "completed"
        assert set(result["source_ids"]) == {source["id"], result["evidence_id"]}
    else:
        assert result["error"] == "context_snapshot_invalidated" and not result["reply"]
        assert OLD not in client.get("/v2/conversation/messages").raise_for_status().text
