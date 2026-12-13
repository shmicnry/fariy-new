"""Exercise owner actions while a manual import is stuck in extraction or HTTPS."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest
from fairy import home_library, link_fetch
from fairy.store import Record
from sqlalchemy import select

from tests.test_home import action, setup
from tests.test_home_spaces import ROOT

URL = "https://example.com/fixture"
KB = ROOT + "/knowledge"
OLD = "青鸟项目的地点是北楼。"
NEW = "青鸟项目的地点是南楼。"


class Import:
    """Serve synthetic web text in-process, or use the test home's confined book shelf."""

    def __init__(self, owner_app, monkeypatch, kind):
        app, self.client = owner_app
        self.home = app.state.home
        self.monkeypatch = monkeypatch
        setup(self.client)
        self.path = None
        self.url = URL
        if kind == "link":
            self.client.put(
                "/v2/config", json={"revision": 0, "source_allowed_hosts": ["example.com"]}
            ).raise_for_status()
            monkeypatch.setattr(link_fetch, "fetch_text", lambda url: self.content)
            self.content = OLD
        else:
            book = self.home.storage.save_source("read", "公告.txt", OLD.encode(), space="work")
            self.path = Path(book["path"])
            (self.key,) = self.home._sources("work")

    def change(self, content):
        if self.path:
            self.path.write_text(content)
        else:
            self.content = content

    def run(self):
        if self.path:
            return self.client.post(KB + "/import/" + self.key, params={"space": "work"})
        return self.client.post(KB + "/link", json={"space": "work", "title": "公告", "url": self.url})

    def catalog(self):
        with self.home.db.sessions() as s:
            return home_library.catalog(s, "work")

    @contextmanager
    def in_flight(self):
        ready, resume = Event(), Event()
        module, name = (home_library, "extract_source") if self.path else (link_fetch, "fetch_text")
        original = getattr(module, name)

        def hold(*args, **kwargs):
            result = original(*args, **kwargs)
            if not ready.is_set():
                ready.set()
                assert resume.wait(10)
            return result

        with self.monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(module, name, hold)
            pending = pool.submit(self.run)
            try:
                assert ready.wait(6)
                yield pending
            finally:
                resume.set()


@pytest.fixture(params=["file", "link"])
def source(owner_app, monkeypatch, request):
    return Import(owner_app, monkeypatch, request.param)


def test_withdrawal_wins_until_a_new_explicit_import(source):
    initial = source.run().raise_for_status().json()
    assert source.run().raise_for_status().json()["id"] == initial["id"]
    with source.in_flight() as pending:
        source.client.delete(KB + "/" + initial["id"], params={"space": "work"}).raise_for_status()
    result = pending.result()
    assert result.status_code == 409 and result.json()["detail"] == "source_revoked"
    assert not source.catalog()
    with source.home.db.sessions() as s:
        assert not s.scalar(select(Record).where(Record.kind == "home_passage"))
    restored = source.run().raise_for_status().json()
    assert restored["version"] == 2 and restored["id"] != initial["id"]


@pytest.mark.parametrize("existing", [False, True])
def test_newer_result_cannot_be_replaced_by_a_slow_request(source, existing):
    if existing:
        source.run().raise_for_status()
    with source.in_flight() as pending:
        source.change(NEW)
        winner = source.run().raise_for_status().json()
        # Revert the file so checking its bytes alone would accept the stale import.
        source.change(OLD)
    result = pending.result()
    assert result.status_code == 409 and result.json()["detail"] == "revision_conflict"
    (active,) = source.catalog()
    assert active["id"] == winner["id"] and active["version"] == (2 if existing else 1)
    body = source.client.get(KB + "/" + winner["id"], params={"space": "work"})
    assert body.raise_for_status().json()["text"] == NEW


@pytest.mark.parametrize("space", ["work", "research"])
def test_revoking_and_regranting_import_invalidates_only_that_space(source, space):
    with source.in_flight() as pending:
        for revision, tools in enumerate(([], ["import"])):
            source.client.put(
                ROOT + "/spaces/" + space,
                json={"revision": revision, "tools": tools, "goal": "测试"},
            ).raise_for_status()
    result = pending.result()
    if space == "research":
        assert result.status_code == 200 and len(source.catalog()) == 1
    else:
        assert result.status_code == 409 and result.json()["detail"] == "home_space_changed"
        assert not source.catalog()
        assert source.run().raise_for_status().json()["version"] == 1


@pytest.mark.parametrize("change", ["replace", "delete"])
def test_file_must_still_match_the_extracted_bytes(owner_app, monkeypatch, change):
    source = Import(owner_app, monkeypatch, "file")
    with source.in_flight() as pending:
        if change == "replace":
            source.change(NEW)
        else:
            source.path.unlink()
    result = pending.result()
    assert result.status_code == 409 and result.json()["detail"] == "home_source_unavailable"
    assert not source.catalog()


ALIAS = "https://EXAMPLE.COM:443/fixture"


def legacy_article(source):
    with source.home.db.tx() as s:
        return home_library.put(
            source.home.db, s, "旧公告", OLD, kind="article", url=ALIAS, space="work",
            source_key="web:" + hashlib.sha256(ALIAS.encode()).hexdigest(),
        )


@pytest.mark.parametrize("original, alternate", [
    (URL, ALIAS),
    ("https://EXAMPLE.com", "https://example.com:443/"),
    (ALIAS, URL),
])
def test_equivalent_https_request_cannot_cross_withdrawal(owner_app, monkeypatch, original, alternate):
    source = Import(owner_app, monkeypatch, "link")
    source.url = original
    first = source.run().raise_for_status().json()
    source.url = alternate
    with source.in_flight() as pending:
        source.client.delete(KB + "/" + first["id"], params={"space": "work"}).raise_for_status()
    result = pending.result()
    assert result.status_code == 409 and result.json()["detail"] == "source_revoked"
    assert not source.catalog()
    assert source.run().raise_for_status().json()["version"] == 2


def test_previous_raw_url_hash_is_fenced_and_not_reintroduced(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    first = legacy_article(source)
    with source.in_flight() as pending:
        source.client.delete(KB + "/" + first["id"], params={"space": "work"}).raise_for_status()
    result = pending.result()
    assert result.status_code == 409 and result.json()["detail"] == "source_revoked"
    assert not source.catalog()
    with source.home.db.sessions() as s:
        data = json.loads(s.get(Record, first["id"]).payload)
        assert "url" not in data and "text" not in data and "example.com" not in str(data).lower()
    assert source.run().raise_for_status().json()["version"] == 2


def test_old_raw_key_updates_one_revision_but_different_http_paths_remain_separate(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    first = legacy_article(source)
    assert source.run().raise_for_status().json()["id"] == first["id"]
    source.change(NEW)
    changed = source.run().raise_for_status().json()
    assert changed["version"] == 2 and len(source.catalog()) == 1
    source.url = ALIAS
    assert source.run().raise_for_status().json()["id"] == changed["id"]
    for path in ("/Fixture", "/fixture/"):
        source.url = "https://example.com" + path
        assert source.run().raise_for_status().json()["version"] == 1
    assert len(source.catalog()) == 3


def test_equivalent_https_request_cannot_overwrite_newer_first_import(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    with source.in_flight() as pending:
        source.url = ALIAS
        source.change(NEW)
        current = source.run().raise_for_status().json()
    result = pending.result()
    assert result.status_code == 409 and result.json()["detail"] == "revision_conflict"
    assert [r["id"] for r in source.catalog()] == [current["id"]]


def test_active_legacy_alias_and_higher_revoked_canonical_version(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    source.run().raise_for_status()
    source.change(NEW)
    second = source.run().raise_for_status().json()
    source.client.delete(KB + "/" + second["id"], params={"space": "work"}).raise_for_status()
    # A pre-upgrade installation could have kept this spelling in a different chain.
    legacy_article(source)
    changed = source.run().raise_for_status().json()
    assert changed["version"] == 3
    assert source.run().raise_for_status().json()["id"] == changed["id"]
    assert len(source.catalog()) == 1


def test_erased_legacy_url_still_matches_its_original_raw_hash(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    first = legacy_article(source)
    source.client.delete(KB + "/" + first["id"], params={"space": "work"}).raise_for_status()
    with source.home.db.tx() as s:
        row = s.get(Record, first["id"])
        old = json.loads(row.payload)
        old["source_key"] = "web:" + hashlib.sha256(ALIAS.encode()).hexdigest()
        row.payload = json.dumps(old)
    source.url = ALIAS
    newer = source.run().raise_for_status().json()
    assert newer["version"] == 2
    source.url = URL
    assert source.run().raise_for_status().json()["id"] == newer["id"]


@pytest.mark.parametrize("content", [OLD, NEW], ids=["unchanged", "updated"])
def test_reimport_retires_all_active_legacy_spellings_of_one_request(owner_app, monkeypatch, content):
    source = Import(owner_app, monkeypatch, "link")
    first = source.run().raise_for_status().json()
    second = legacy_article(source)
    db = source.home.db
    with db.tx() as s:
        # An upgrade may find both spellings live, each with its own dependents.
        recipes = {
            item["id"]: db.add(s, "owner", "home_recipe", {
                "space": "work", "source_ids": [item["id"]], "title": "旧方法",
            }).id
            for item in (first, second)
        }
        note = home_library.put(db, s, "手工副本", OLD, space="work")
        other_space = home_library.put(
            db, s, "研究公告", OLD, kind="article", space="research",
            url=URL, source_key=home_library.web_key(URL),
        )
        other_path = home_library.put(
            db, s, "另一公告", OLD, kind="article", space="work",
            url=URL + "/", source_key=home_library.web_key(URL + "/"),
        )
    source.content = content
    current = source.run().raise_for_status().json()
    assert current["version"] == (1 if content == OLD else 2)
    assert {item["id"] for item in source.catalog()} == {current["id"], note["id"], other_path["id"]}
    assert source.run().raise_for_status().json()["id"] == current["id"]
    with db.sessions() as s:
        assert s.get(Record, other_space["id"]).status == "active"
        for rid, recipe_id in recipes.items():
            recipe = s.get(Record, recipe_id)
            if rid == current["id"]:
                assert recipe.status == "active"
                continue
            assert recipe.status == "revoked" and "title" not in json.loads(recipe.payload)
            assert s.get(Record, rid + ":000000") is None
    source.client.delete(KB + "/" + current["id"], params={"space": "work"}).raise_for_status()
    assert {item["id"] for item in source.catalog()} == {note["id"], other_path["id"]}


def test_reimport_checks_the_active_url_even_if_a_collector_used_a_shared_key(owner_app, monkeypatch):
    source = Import(owner_app, monkeypatch, "link")
    db = source.home.db
    with db.tx() as s:
        # Automatic collection can key a public post without its trailing slash.
        original = home_library.put(
            db, s, "公开贴文", OLD, kind="article", space="work",
            url=URL + "/", source_key=home_library.web_key(URL),
        )
    source.content = NEW
    current = source.run().raise_for_status().json()
    assert current["version"] == 1
    assert {item["id"] for item in source.catalog()} == {original["id"], current["id"]}


@pytest.mark.parametrize("change", ["first_import", "update", "regrant"])
def test_slow_reader_cannot_replace_a_new_import_or_cross_an_import_regrant(owner_app, monkeypatch, change):
    app, client = owner_app
    setup(client, activities=["read"])
    home = app.state.home
    book = home.storage.save_source("read", "公告.txt", OLD.encode())
    (key,) = home._sources()
    path = KB + "/import/" + key
    if change == "update":
        client.post(path).raise_for_status()
    finish = home._finish
    winner = []

    def intervene(rid, revision, details, code, **kwargs):
        if "_book" in details:
            if change == "regrant":
                for version, tools in enumerate(([], ["import"])):
                    client.put(ROOT + "/spaces/life", json={
                        "revision": version, "tools": tools, "goal": "测试",
                    }).raise_for_status()
            else:
                Path(book["path"]).write_text(NEW)
                winner.append(client.post(path).raise_for_status().json()["id"])
                Path(book["path"]).write_text(OLD)
        return finish(rid, revision, details, code, **kwargs)

    monkeypatch.setattr(home, "_finish", intervene)
    result = action(client, activity="read", source=key).raise_for_status().json()
    assert result["status"] == "cancelled" and "source_ids" not in result
    with home.db.sessions() as s:
        assert [item["id"] for item in home_library.catalog(s)] == winner


def test_media_selection_uses_the_restored_version_after_clock_rollback(owner_app):
    app, client = owner_app
    setup(client, activities=["read"])
    home = app.state.home
    home.storage.save_source("read", "公告.txt", OLD.encode())
    (key,) = home._sources()
    path = KB + "/import/" + key
    first = client.post(path).raise_for_status().json()
    client.delete(KB + "/" + first["id"]).raise_for_status()
    with home.db.tx() as s:
        s.get(Record, first["id"]).created_at = "2099-01-01T00:00:00+00:00"
    restored = client.post(path).raise_for_status().json()
    result = action(client, activity="read", source=key).raise_for_status().json()
    assert result["verification"] == "text_extracted"
    assert result["source_ids"] == [restored["id"]]
