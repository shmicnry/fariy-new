"""The Mac home contains private, replaceable views and owner-supplied media."""

import json
import stat
from pathlib import Path

import pytest
from fairy.home_storage import FairyHome
from fairy.store import Record, Store

from tests.db import postgres_url


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    return FairyHome()


def test_home_uses_bound_root_and_preserves_user_files(home, tmp_path, monkeypatch):
    assert home.root == tmp_path / "fairy"
    home.ensure()
    for name in (
        "书房",
        "音乐",
        "视频",
        "文档",
        "设置",
        "个人档案",
        "技能",
        "知识",
        "学习成果",
        "经历",
        "兴趣",
    ):
        assert (home.root / name).is_dir()
        assert stat.S_IMODE((home.root / name).stat().st_mode) == 0o700
    my_note = home.root / "知识/笔记.txt"
    my_note.write_text("备忘")
    (home.root / "音乐").rmdir()
    home.ensure()
    assert (home.root / "音乐").is_dir()
    assert my_note.read_text() == "备忘"
    guide = (home.root / "使用说明.txt").read_text()
    assert all(label in guide for label in ("书房", "MP3", "WebM", "64 MiB", "5 分钟", "导入"))
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(home.root))
    assert FairyHome().root == home.root
    monkeypatch.delenv("FAIRY_DATA_ROOT")
    assert FairyHome().root == tmp_path / "state/fairy"


def test_life_views_include_only_public_post_ids_and_nonprivate_progress(home):
    db = Store(postgres_url())
    with db.tx() as s:
        db.add(s, "owner", "home_activity", {"activity": "douyin", "post_ids": ["333", "444"],
            "observation": "private text", "url": "https://example.org/?account=user"}, "completed")
        db.add(s, "owner", "home_media_preference", {"source": "f" * 64, "score": 1, "path": "/Users/name"})
        db.add(s, "owner", "home_activity", {"activity": "read", "media": {
            "state": "reading", "start": 0, "end": 908, "total": 1111, "quote": "private text"}}, "completed")
        db.add(s, "owner", "home_activity", {"activity": "douyin", "post_ids": ["private text"]}, "completed")
    home.sync(db)
    history = (home.root / "经历/当前记录.json").read_text()
    prefs = (home.root / "兴趣/当前记录.json").read_text()
    assert "333" in history and "444" in history and "908" in history
    assert "private text" not in history and "account=user" not in history
    assert "文件偏好" in prefs and "f" * 64 in prefs and "/Users/name" not in prefs


def test_discovery_and_read_are_scoped_to_media_not_other_mac_paths(home, tmp_path):
    home.ensure()
    folder = home.root / "书房/科幻"
    folder.mkdir()
    for relative in (
        "书房/科幻/星图.TXT",
        "文档/报告.pdf",
        "音乐/春天.mp3",
        "视频/水鸟.mov",
        "设置/隐私.txt",
        "书房/脚本.command",
        "文档/.隐藏.txt",
        "音乐/错位.pdf",
    ):
        (home.root / relative).write_bytes(b"data")
    target = tmp_path / "outside.txt"
    target.write_bytes(b"private")
    (folder / "link.txt").symlink_to(target)
    (folder / "hardlink.txt").hardlink_to(target)
    (folder / "escape").symlink_to(tmp_path, target_is_directory=True)
    sources = home.discover_sources()
    assert {(row["kind"], row["title"]) for row in sources} == {
        ("read", "星图"),
        ("read", "报告"),
        ("music", "春天"),
        ("video", "水鸟"),
    }
    assert all(Path(row["path"]).is_absolute() and row["size"] == 4 for row in sources)
    assert all(home.read_source(row["path"]) == b"data" for row in sources)
    assert len(home.discover_sources(limit=2)) == 2
    assert home.discover_sources(limit=0) == []
    for bad in (
        target,
        folder / "link.txt",
        folder / "hardlink.txt",
        folder / "escape/outside.txt",
        home.root / "文档/../设置/隐私.txt",
        home.root / "设置/隐私.txt",
        home.root / "文档/.隐藏.txt",
    ):
        with pytest.raises(ValueError, match="home_source_unavailable"):
            home.read_source(bad)
    with pytest.raises(ValueError, match="home_source_too_large"):
        home.read_source(sources[0]["path"], max_bytes=2)
    source = Path(sources[0]["path"])
    source.unlink()
    source.symlink_to(target)
    with pytest.raises(ValueError, match="home_source_unavailable"):
        home.read_source(source)


@pytest.mark.parametrize("folder", [".", "设置", "书房"])
def test_home_fails_closed_on_directory_links(home, tmp_path, folder):
    outside = tmp_path / "other"
    outside.mkdir()
    path = home.root / folder
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        home.ensure()
    assert not list(outside.iterdir())


def test_life_review_questions_follow_permissions_and_withdrawal_on_disk(owner_app):
    from tests.test_home_curiosity import _learn
    from tests.test_home import setup

    app, client = owner_app
    lesson = _learn(app, client)
    storage = app.state.home.storage

    def saved():
        storage.sync(app.state.db)
        return (storage.root / "学习成果" / "当前记录.json").read_text()

    assert lesson["self_question"] in saved() and '"question_reviews": 0' in saved()
    setup(client, autonomous=False)
    assert "self_question" not in saved()
    setup(client, autonomous=True)
    assert lesson["self_question"] in saved()
    client.delete("/v2/home/knowledge/" + lesson["source_ids"][0]).raise_for_status()
    assert lesson["self_question"] not in saved()


def test_views_are_private_idempotent_and_source_aware(home, tmp_path):
    store = Store(postgres_url())
    (tmp_path / "identity").mkdir()
    (tmp_path / "identity/persona.yaml").write_text(
        "status: confirmed\nidentity:\n  name: 小凌\nprivate:\n  token: hidden-profile\n"
    )
    with store.tx() as session:

        def add(kind, data, status="active"):
            return store.add(session, "owner", kind, data, status)

        material = add("material", {"title": "鸟类笔记", "text": "燕子"})
        refs = {"source_ids": [material.id]}
        add("memory_policy", {"suppressed_source_ids": []})
        add("memory", {"category": "preference", "text": "爱看燕子", "reviewed": True, **refs})
        add("memory", {"category": "profile", "text": "喜欢小城", "reviewed": True, **refs})
        add("memory", {"text": "unreviewed", **refs})
        add("memory", {"text": "gone", "reviewed": True, **refs}, "deleted")
        add("memory_proposal", {"text": "proposed", **refs}, "pending")
        add("config", {"daily_minutes": 22, "mac_allowed_paths": ["/private/hidden-config"]})
        add("model_config", {"ollama_model": "qwen", "cloud_api_key": "hidden-key"})
        add("skill_package", {"name": "学习检索", "installed": True, "permissions": ["learning.read"]})
        add("acquired_skill", {"title": "飞行规律", "summary": "低飞", **refs})
        add("world_claim", {"subject": "燕子", "predicate": "是", "value": "候鸟", **refs})
        add("course", {"title": "识别鸟类", "notes": "剪刀尾", **refs})
        add("home_preferences", {"enabled": True, "temperament": "安静", "interests": {"read": 5}})
        add(
            "home_activity",
            {"activity": "read", "summary": "读了一章", "verification": "read"},
            "completed",
        )
        add("home_activity", {"activity": "read", "summary": "密码是hidden-message"}, "completed")
        add("home_help", {"activity": "read", "message": "请补充读物"})
        add("home_interest", {"activity": "read", "score": 5, "reason": "想了解雨林"})
        add("home_knowledge", {"title": "新知识", "text": "候鸟路线", "path": "hidden-absolute-path"})
        add("home_knowledge", {"title": "撤回的资料", "text": "withdrawn"}, "revoked")
        store.add(session, "other", "skill_package", {"name": "other-scope"})
    home.sync(store)

    def docs(name):
        return (home.root / name / "当前记录.json").read_text()

    for name, expected in (
        ("个人档案", "小凌"),
        ("个人档案", "喜欢小城"),
        ("兴趣", "爱看燕子"),
        ("设置", "qwen"),
        ("设置", "安静"),
        ("技能", "学习检索"),
        ("技能", "飞行规律"),
        ("知识", "候鸟"),
        ("知识", "候鸟路线"),
        ("学习成果", "剪刀尾"),
        ("经历", "读了一章"),
        ("兴趣", "想了解雨林"),
        ("求助", "请补充读物"),
    ):
        assert expected in docs(name)
    files = list(home.root.rglob("*.json"))
    assert '"read": 5' in docs("设置")
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in files)
    contents = "".join(path.read_text() for path in files)
    for name in ("hidden-", "unreviewed", "gone", "proposed", "other-scope", "withdrawn"):
        assert name not in contents
    stamps = [path.stat().st_mtime_ns for path in files]
    home.sync(store)
    assert stamps == [path.stat().st_mtime_ns for path in files]
    with store.tx() as session:
        source = session.get(Record, material.id)
        source.payload = json.dumps({"title": "鸟类笔记", "quality": {"rating": "rejected"}})
    home.sync(store)
    assert "燕子" not in docs("兴趣")
    assert "小城" not in docs("个人档案")
    assert "低飞" not in docs("技能")
    assert "剪刀尾" not in docs("学习成果")
    assert "鸟类笔记" not in docs("知识")
    assert "候鸟路线" in docs("知识")
    assert not list(home.root.rglob("*.tmp"))


@pytest.mark.parametrize(
    "kind,name,directory",
    [
        ("read", "春天.txt", "书房"),
        ("music", "夜.MP3", "音乐"),
        ("video", "天空.mp4", "视频"),
    ],
)
def test_upload_is_atomic_private_and_never_replaces(home, tmp_path, kind, name, directory):
    item = home.save_source(kind, name, b"owner media")
    assert item == home.discover_sources()[0]
    target = home.root / directory / name
    assert item["path"] == str(target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with pytest.raises(ValueError, match="home_source_exists"):
        home.save_source(kind, name, b"changed")
    assert home.read_source(target) == b"owner media"
    other = tmp_path / "other"
    target.unlink()
    target.symlink_to(other)
    with pytest.raises(ValueError, match="home_source_exists"):
        home.save_source(kind, name, b"changed")
    assert not other.exists()
    assert not list(home.root.rglob("*.tmp"))


def test_upload_rejects_traversal_disguised_extensions_and_wrong_kinds(home):
    for name in (
        "",
        "../out.txt",
        "a/b.txt",
        "/tmp/out.txt",
        r"A\B.txt",
        "x:y.txt",
        "a\n.txt",
        ".txt",
        "x.command",
        "空白.txt ",
        "隐藏.txt.exe",
        ".隐藏.txt",
        "图.mp4",
        "文档" * 100 + ".txt",
    ):
        with pytest.raises(ValueError, match="invalid_home_source"):
            home.save_source("read", name, b"test")
    for kind in ("other", "../", "desktop", "video", "music"):
        with pytest.raises(ValueError, match="invalid_home_source"):
            home.save_source(kind, "new.txt", b"test")
    with pytest.raises(ValueError, match="invalid_home_source"):
        home.save_source("read", "empty.txt", b"")
    with pytest.raises(ValueError, match="home_source_too_large"):
        home.save_source("read", "huge.txt", b"x" * (8 * 1024 * 1024 + 1))
    assert not home.root.exists()


def test_nested_feedback_and_memory_are_removed_on_withdrawal(home):
    db = Store(postgres_url())
    with db.tx() as session:
        source = db.add(session, "owner", "home_knowledge", {"title": "观星", "text": "金星"})
        activity = db.add(
            session,
            "owner",
            "home_activity",
            {"summary": "读过观星笔记", "source_ids": [source.id]},
            "completed",
        )
        db.add(
            session,
            "owner",
            "home_interest",
            {"reason": "喜欢观星", "score": 5, "source_ids": [activity.id]},
        )
        quote = db.add(session, "owner", "evidence", {"text": "去过南方"})
        db.add(
            session, "owner", "memory", {"text": "去过南方", "reviewed": True, "source_ids": [quote.id]}
        )
    home.sync(db)
    files = list(home.root.rglob("当前记录.json"))
    assert all(word in "".join(f.read_text() for f in files) for word in ("喜欢观星", "去过南方"))
    with db.tx() as session:
        session.get(Record, source.id).status = "revoked"
        db.add(session, "owner", "memory_policy", {"suppressed_source_ids": [quote.id]})
    home.sync(db)
    text = "".join(f.read_text() for f in files)
    assert not any(word in text for word in ("观星", "金星", "南方"))


def test_existing_unrelated_file_cannot_be_replaced_by_mirror(home):
    home.ensure()
    collision = home.root / "知识/当前记录.json"
    collision.write_text('{"owner": "资料原件"}')
    with pytest.raises(OSError, match="home_file_conflict"):
        home.sync(Store(postgres_url()))
    assert "资料原件" in collision.read_text()


def test_batch_sources_do_not_trigger_one_query_per_book(home):
    from sqlalchemy import event

    db = Store(postgres_url())
    with db.tx() as session:
        for i in range(35):
            book = db.add(
                session, "owner", "home_knowledge", {"text": "书" * 10000, "title": f"书本{i}"}
            )
            activity = db.add(
                session,
                "owner",
                "home_activity",
                {"summary": "读完了", "source_ids": [book.id]},
                "completed",
            )
            db.add(session, "owner", "home_interest", {"score": 5, "source_ids": [activity.id]})
            quote = db.add(session, "owner", "evidence", {"text": "去过南方"})
            db.add(
                session,
                "owner",
                "memory",
                {"text": "去过南方", "reviewed": True, "source_ids": [quote.id]},
            )
    queries = []

    @event.listens_for(db.engine, "before_cursor_execute")
    def count_queries(*args):
        queries.append(1)

    try:
        for _ in range(2):
            queries.clear()
            counts = FairyHome().sync(db)
            assert all(counts[k] == 35 for k in ("知识", "经历", "兴趣", "个人档案"))
            assert len(queries) <= 8
    finally:
        event.remove(db.engine, "before_cursor_execute", count_queries)


def test_unrelated_file_conflict_cannot_block_withdrawal_from_other_shelves(home):
    store = Store(postgres_url())
    with store.tx() as session:
        note = store.add(session, "owner", "home_knowledge", {"title": "待撤回", "text": "旧版"})
    home.sync(store)
    destination = home.root / "知识/当前记录.json"
    assert "待撤回" in destination.read_text()
    conflict = home.root / "设置/当前记录.json"
    conflict.write_text("用户资料")
    with store.tx() as session:
        session.get(Record, note.id).status = "revoked"
    with pytest.raises(OSError, match="home_file_conflict"):
        home.sync(store)
    assert conflict.read_text() == "用户资料"
    assert "待撤回" not in destination.read_text()
