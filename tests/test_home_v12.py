"""English on-disk layout keeps media references and owner scopes stable."""

import hashlib
import json
import stat
from pathlib import Path

import pytest
from fastapi import HTTPException

from fairy import storage_layout
from fairy.home import HomeService
from fairy.home_desktop import _media_file
from fairy.home_policy import Action, HomePreferences
from fairy.home_storage import FairyHome
from fairy.store import Record, Store
from tests.db import postgres_url
from tests.test_home import setup

ROOT = "/v2/home"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    root = tmp_path / "relocated" / "Fairy"
    root.mkdir(parents=True)
    storage_layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    return root


@pytest.mark.parametrize(
    "space,old",
    [
        ("life", "书房/课程.txt"),
        ("work", "书房/工作空间/课程.txt"),
        ("research", "书房/研究空间/课程.txt"),
    ],
)
def test_same_legacy_source_id_in_separate_spaces(folder, space, old):
    home = HomeService(None)
    assert home.storage.root == folder
    item = home.storage.save_source("read", "课程.txt", b"test", space=space)
    path = folder / "resources/library" / space / "课程.txt"
    assert item["path"] == str(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    key = hashlib.sha256(old.encode()).hexdigest()
    assert home._sources(space) == {key: item}
    assert all(not home._sources(s) for s in storage_layout.SPACES if s != space)
    assert home.storage.read_source(path) == b"test"
    assert _media_file("read", path, [], home.storage)["inode"] == path.stat().st_ino
    with pytest.raises(ValueError, match="home_source_exists"):
        home.storage.save_source("read", "课程.txt", b"new", space=space)


def test_discovery_and_reopen_reject_wrong_shelf_links_and_ambiguous_life_ids(folder, tmp_path):
    home = FairyHome()
    home.ensure()
    for old in ("书房", "文档", "视频", "音乐", "设置", "使用说明.txt"):
        assert not (folder / old).exists()
    allowed = {
        "resources/library/life/科幻/星空.txt",
        "resources/documents/life/报告.pdf",
        "resources/music/life/歌曲.mp3",
        "resources/videos/life/电影.mov",
    }
    denied = {
        "resources/library/life/工作空间/课程.txt",
        "resources/library/life/研究空间/课程.txt",
        "resources/library/other/课程.txt",
        "resources/library/life/歌曲.mp3",
        "resources/library/secret.txt",
        "resources/documents/life/.hidden.txt",
        "identity/secret.txt",
        "书房/课程.txt",
    }
    for name in allowed | denied:
        path = folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"content")
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"private")
    (folder / "resources/library/life/link.txt").symlink_to(outside)
    (folder / "resources/library/life/alias.txt").hardlink_to(outside)
    denied.update(("resources/library/life/link.txt", "resources/library/life/alias.txt"))
    assert {Path(x["path"]).relative_to(folder).as_posix() for x in home.discover_sources()} == allowed
    for name in denied:
        path = folder / name
        with pytest.raises(ValueError, match="home_source_unavailable"):
            home.read_source(path)
        with pytest.raises(HTTPException):
            _media_file("read", path, [], home)
    lost = folder / "resources/library/work"
    lost.rmdir()
    lost.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="home_source_unavailable"):
        home.save_source("read", "draft.txt", b"no", space="work")
    assert not (tmp_path / "draft.txt").exists()


def test_upload_rechecks_the_pinned_v12_folder(folder):
    storage = FairyHome()
    target = folder / "resources/videos/research"
    moved = folder / "moved"
    with pytest.raises(ValueError, match="home_source_unavailable"):
        with storage.stage_source("video", "draft.mov", b"test", space="research") as publish:
            target.rename(moved)
            target.mkdir()
            publish()
    assert not list(moved.iterdir()) and not list(target.iterdir())


def test_v12_projections_filter_sensitive_memory_and_follow_withdrawals(folder):
    storage = FairyHome()
    store = Store(postgres_url())
    with store.tx() as session:
        material = store.add(session, "owner", "material", {"title": "课程来源", "text": "课程正文"})
        refs = {"source_ids": [material.id]}
        for words, reviewed in [("喝绿茶", True), ("密码是秘密", True), ("未复核", False)]:
            store.add(session, "owner", "memory", {"text": words, "reviewed": reviewed, **refs})
        store.add(session, "owner", "home_knowledge", {"text": "默认资料", "title": "文档"})
        store.add(session, "owner", "home_knowledge", {"text": "越界", "space": "unknown"})
    storage.sync(store)
    memory = folder / "memory/current.json"
    assert "喝绿茶" in memory.read_text()
    assert "默认资料" in (folder / "knowledge/life/current.json").read_text()
    assert "默认资料" not in (folder / "knowledge/current.json").read_text()
    assert "课程来源" in (folder / "knowledge/current.json").read_text()
    files = list(folder.rglob("current.json"))
    text = "".join(p.read_text() for p in files)
    assert not any(w in text for w in ("秘密", "未复核", "越界"))
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files)
    stamps = [p.stat().st_mtime_ns for p in files]
    storage.sync(store)
    assert stamps == [p.stat().st_mtime_ns for p in files]
    with store.tx() as session:
        session.get(Record, material.id).status = "revoked"
    storage.sync(store)
    assert "喝绿茶" not in memory.read_text()
    assert "课程来源" not in (folder / "knowledge/current.json").read_text()


def test_v12_work_upload_import_and_withdrawal_stay_private(folder, owner_app):
    app, client = owner_app
    setup(client)
    path = ROOT + "/shelf/read?space=work&filename=project.txt"
    client.post(path, content="年度预算十二万".encode()).raise_for_status()
    assert not app.state.home._sources()
    (source,) = client.get(ROOT + "/spaces/work").raise_for_status().json()["sources"]
    import_path = ROOT + "/knowledge/import/" + source["id"]
    assert client.post(import_path).status_code == 404
    note = client.post(import_path + "?space=work").raise_for_status().json()
    dest = folder / "knowledge/work/current.json"
    assert "年度预算十二万" in dest.read_text()
    for path in (folder / "knowledge").rglob("current.json"):
        if path != dest:
            assert "年度预算十二万" not in path.read_text()
    conflict = folder / "settings/current.json"
    conflict.write_text("owner data")
    with app.state.db.tx() as session:
        session.get(Record, note["id"]).status = "revoked"
    with pytest.raises(OSError, match="home_file_conflict"):
        app.state.home.storage.sync(app.state.db)
    assert conflict.read_text() == "owner data"
    assert json.loads(dest.read_text())["记录"] == []


def test_bookmark_and_live_source_version_survive_relocation(folder, tmp_path, monkeypatch):
    db = Store(postgres_url())
    data = ("窗外正在下雨。" * 530).encode()
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    old = HomeService(db)
    old.configure_home(HomePreferences(enabled=True, activities=["read"]))
    old.storage.save_source("read", "读物.txt", data)
    first = old.run(Action(activity="read"))
    assert 0 < first["media"]["end"] < first["media"]["total"]
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(folder))
    new = HomeService(db)
    new.storage.save_source("read", "读物.txt", data)
    second = new.run(Action(activity="read", source=first["source"]))
    assert second["media"]["start"] == first["media"]["end"]
    assert second["source_ids"] == first["source_ids"]


def test_desktop_grant_cannot_reopen_non_media_files_via_external_alias(folder, tmp_path):
    home = FairyHome()
    private = folder / "identity/not-a-book.txt"
    private.write_bytes(b"private")
    alias = tmp_path / "alias.txt"
    alias.symlink_to(private)
    with pytest.raises(HTTPException):
        _media_file("read", alias, [str(tmp_path)], home)


def test_compromised_view_directory_does_not_block_an_unrelated_withdrawal(folder, tmp_path):
    home = FairyHome()
    store = Store(postgres_url())
    with store.tx() as session:
        note = store.add(session, "owner", "home_knowledge", {"text": "旧资料", "space": "work"})
    home.sync(store)
    work = folder / "knowledge/work/current.json"
    assert "旧资料" in work.read_text()
    private = tmp_path / "private"
    private.mkdir()
    (folder / "profile").rename(folder / "original")
    (folder / "profile").symlink_to(private)
    with store.tx() as session:
        session.get(Record, note.id).status = "revoked"
    with pytest.raises(OSError):
        home.sync(store)
    assert not list(private.iterdir())
    assert "旧资料" not in work.read_text()
