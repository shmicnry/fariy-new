"""Portability checks use a disposable source database and a brand-new private cluster."""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from fairy.store import Store
from sqlalchemy.engine import make_url

from scripts import fairy_home as portable
from tests.db import postgres_database


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "source/fairy-data-v1"
    for filename in (
        "fairy/书房/诗集/山水.txt",
        "fairy/音乐/民歌.m4a",
        "fairy/兴趣/想学.txt",
        "files/a.txt",
        "transfers/b",
        "identity/persona.yaml",
        "skills/learn.md",
        "models/speech.bin",
        "models/mlx-env/venv.cfg",
        "state/credentials/cloud",
        "state/web-password.json",
        "database/global/control",
        ".fairy-storage",
        "backups/private.dump",
        "files/.shared-mac-folder",
    ):
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(filename)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    url = postgres_database()
    db = Store(url)
    with db.tx() as s:
        db.add(s, "owner", "home_preferences", {"enabled": True, "daily_limit": 4})
        db.add(s, "owner", "home_interest", {"activity": "read", "score": 4})
    db.engine.dispose()
    package = tmp_path / "portable"
    report = portable.export_home(root, url, package)
    return root, url, package, report["sha256"]


def test_portable_round_trip_private_fresh_cluster(archive, tmp_path):
    root, url, package, digest = archive
    manifest = portable.verify_home(package, digest)
    assert manifest["counts"]["records"] == 2
    assert url not in (package / portable.MANIFEST).read_text()
    assert (package / "书房/诗集/山水.txt").read_text() == "fairy/书房/诗集/山水.txt"
    for path in package.rglob("*"):
        assert not path.is_symlink()
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    for name in (
        "state",
        "database",
        "backups",
        ".fairy-storage",
        "files/.shared-mac-folder",
        "models/mlx-env",
    ):
        assert not (package / name).exists()
    selection = tmp_path / "restored"
    selection.mkdir()
    pg = _postgres_bin()
    target = portable.restore_home(package, selection, digest, pg)
    assert target == selection / "fairy"
    assert (target / "database/PG_VERSION").is_file()
    assert not (target / "database/postmaster.pid").exists()
    assert not (target / "fairy").exists()
    assert (target / ".fairy-storage").read_text() != (root / ".fairy-storage").read_text()
    for name in (
        "书房/诗集/山水.txt",
        "音乐/民歌.m4a",
        "兴趣/想学.txt",
        "identity/persona.yaml",
        "skills/learn.md",
        "files/a.txt",
        "transfers/b",
        "models/speech.bin",
    ):
        assert (target / name).read_bytes() == (package / name).read_bytes()
    assert (package / portable.DUMP).is_file()
    assert (root / "database/global/control").read_text() == "database/global/control"
    with pytest.raises(ValueError, match="target"):
        portable.restore_home(package, selection, digest, pg)
    with pytest.raises(ValueError, match="target"):
        portable.export_home(root, url, package)


def test_manifest_digest_contents_and_unsafe_entries_fail_closed(archive, tmp_path, monkeypatch):
    root, url, package, digest = archive
    monkeypatch.setattr(portable.local, "run", Mock(side_effect=AssertionError("database touched")))
    with pytest.raises(ValueError, match="digest"):
        portable.verify_home(package, "0" * 64)
    copy = package / "files/a.txt"
    copy.write_text("tampered")
    with pytest.raises(ValueError, match="integrity"):
        portable.restore_home(package, tmp_path, digest, Path("/pg"))
    assert not (tmp_path / "fairy").exists()
    copy.write_text("files/a.txt")
    link = package / "extra"
    link.symlink_to(root / "state")
    with pytest.raises(ValueError):
        portable.verify_home(package, digest)
    link.unlink()
    meta = package / portable.MANIFEST
    data = json.loads(meta.read_text())
    data["files"]["../overwrite"] = "a" * 64
    meta.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        portable.verify_home(package, portable.file_sha256(meta))
    assert not (tmp_path / "overwrite").exists()
    (root / "fairy/书房/link.txt").symlink_to(root / "state/credentials/cloud")
    with pytest.raises(ValueError):
        portable.export_home(root, url, tmp_path / "unsafe")
    with pytest.raises(ValueError, match="target"):
        portable.export_home(root, url, root / "inside")
    assert not (tmp_path / "unsafe").exists()


def test_replay_revokes_only_matching_versions_and_rebuilds_views(archive, tmp_path, monkeypatch):
    from fairy.home_library import put, revoke, search
    from fairy.home_storage import FairyHome
    from fairy.store import Record

    root, url, _, _ = archive
    db = Store(url)
    with db.tx() as s:
        first = put(db, s, "再次收录", "保留的新版本")
    with db.tx() as s:
        revoke(s, s.get(Record, first["id"]))
    with db.tx() as s:
        second = put(db, s, "再次收录", "保留的新版本", restore=True)
        old = put(db, s, "撤回标题", "海棠的旧引文")
        db.add(
            s,
            "owner",
            "home_activity",
            {"summary": "海棠的旧引文", "source_ids": [old["id"]]},
            "completed",
        )
    FairyHome().sync(db)
    package = tmp_path / "earlier"
    digest = portable.export_home(root, url, package)["sha256"]
    with db.tx() as s:
        revoke(s, s.get(Record, old["id"]))
    path = tmp_path / "revoked.json"
    sha = portable.export_revocations(url, path)["sha256"]
    assert old["id"] in path.read_text() and second["id"] not in path.read_text()
    assert "海棠" not in path.read_text() and "撤回标题" not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        portable.export_revocations(url, path)
    selected = tmp_path / "restored"
    selected.mkdir()
    pg = Path("/unused")
    with pytest.raises(ValueError, match="digest"):
        portable.restore_home(
            package, selected, digest, pg, revocations=path, revocations_sha256="0" * 64
        )
    with pytest.raises(ValueError, match="required"):
        portable.restore_home(package, selected, digest, pg, revocations=path)
    assert not (selected / "fairy").exists()
    pg = _postgres_bin()
    actual = portable.FairyHome.sync

    def check_restore(home, store):
        with store.sessions() as s:
            assert s.get(Record, old["id"]).status == "revoked"
            assert not search(s, "海棠")
            assert s.get(Record, second["id"]).status == "active"
        return actual(home, store)

    monkeypatch.setattr(portable.FairyHome, "sync", check_restore)
    target = portable.restore_home(
        package, selected, digest, pg, revocations=path, revocations_sha256=sha
    )
    content = "".join(f.read_text() for f in target.glob("*/当前记录.json"))
    assert "海棠" not in content and "撤回标题" not in content and "保留的新版本" in content
    assert not list((target / "backups").glob("*.dump"))
    assert "海棠" in (package / "知识/当前记录.json").read_text()
    assert not (target / "database/postmaster.pid").exists()
    db.engine.dispose()


def _postgres_bin():
    pg = Path(shutil.which("pg_dump")).parent
    if not (pg / "initdb").exists() and shutil.which("pg_config"):
        pg = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    if not (pg / "initdb").exists():
        pytest.skip("requires PostgreSQL server binaries")
    return pg


def _task(db, session, status, *, desktop=False, url="", approved=False):
    return db.add(
        session,
        "owner",
        "home_task",
        {
            "kind": "explore" if url else "activity",
            "space": "life",
            "activity": "douyin",
            "desktop": desktop,
            "approved": approved,
            "checkpoint": 0,
            "code": "",
            "url": url,
        },
        status,
    )


def test_replay_revokes_exact_grant_recipe_and_cancelled_task(archive, tmp_path, monkeypatch):
    from fairy.home_library import put
    from fairy.home_spaces import grants
    from fairy.store import Record

    root, url, _, _ = archive
    db = Store(url)
    with db.tx() as s:
        source = put(db, s, "项目标题", "只有我可读的来源", space="work")
        ref = {"source": source["id"], "source_ids": [source["id"]], "origin": "work"}
        grant = db.add(s, "owner", "home_grant", dict(ref, space="life"))
        keep = db.add(s, "owner", "home_grant", dict(ref, space="research"))
        recipe = db.add(
            s,
            "owner",
            "home_recipe",
            {
                "source_ids": [source["id"]],
                "space": "work",
                "title": "不再使用的技能",
            },
        )
        task = _task(db, s, "queued", desktop=True, approved=True)
        plan = db.add(s, "owner", "home_study", {
            "space": "work", "enabled": True, "topic": "旧研读方向", "collect": True,
            "activity_id": None, "task_ids": [], "skipped": [],
        })
        card = db.add(s, "owner", "home_recall", {
            "plan_id": plan.id, "source_ids": [source["id"]], "space": "work",
        })
        goal = db.add(s, "owner", "home_life_goal", {
            "title": "旧生活目标", "activity": "game", "windows": [["2026-01-01T00:00:00Z", None]],
        })
    portable.FairyHome().sync(db)
    package = tmp_path / "with-permissions"
    digest = portable.export_home(root, url, package)["sha256"]
    with db.tx() as s:
        for row, status in [(grant, "revoked"), (recipe, "rejected"), (task, "cancelled"),
                            (plan, "revoked"), (goal, "cancelled")]:
            s.get(Record, row.id).status = status
    path = tmp_path / "latest.json"
    exported = portable.export_revocations(url, path)
    assert exported["count"] == 5
    assert all(row.id in path.read_text() for row in (grant, recipe, task, plan, goal))
    assert "旧研读方向" not in path.read_text() and "旧生活目标" not in path.read_text()
    assert keep.id not in path.read_text() and source["id"] not in path.read_text()
    assert "项目标题" not in path.read_text() and "不再使用的技能" not in path.read_text()
    sync = portable.FairyHome.sync

    def check_restore(home, store):
        with store.sessions() as s:
            assert not grants(s, "life")
            assert [r["id"] for r in grants(s, "research")] == [source["id"]]
            assert s.get(Record, grant.id).status == "revoked"
            assert s.get(Record, recipe.id).status == "rejected"
            assert s.get(Record, plan.id).status == "revoked"
            assert s.get(Record, card.id).status == "revoked"
            assert s.get(Record, goal.id).status == "cancelled"
            assert "旧生活目标" not in s.get(Record, goal.id).payload
            cancelled = s.get(Record, task.id)
            assert cancelled.status == "cancelled" and not json.loads(cancelled.payload)["approved"]
            assert s.get(Record, source["id"]).status == "active"
        return sync(home, store)

    monkeypatch.setattr(portable.FairyHome, "sync", check_restore)
    target = portable.restore_home(
        package,
        tmp_path,
        digest,
        _postgres_bin(),
        revocations=path,
        revocations_sha256=exported["sha256"],
    )
    assert "不再使用的技能" not in (target / "技能/当前记录.json").read_text()
    assert "不再使用的技能" in (package / "技能/当前记录.json").read_text()
    assert not list((target / "backups").glob("*.dump"))
    db.engine.dispose()


@pytest.mark.parametrize("legacy", [False, True])
def test_restore_fences_pending_tasks_even_without_new_manifest(archive, tmp_path, monkeypatch, legacy):
    from fairy.home_library import put
    from fairy.store import Record

    root, url, _, _ = archive
    db = Store(url)
    with db.tx() as s:
        private = put(db, s, "旧资料", "旧档原文")
        desktop = _task(db, s, "queued", desktop=True, approved=True)
        awaiting = _task(db, s, "awaiting_approval", desktop=True)
        web = _task(db, s, "running", url="https://www.douyin.com/video/12345", approved=True)
        uncertain = _task(db, s, "running", desktop=True, approved=True)
        done = _task(db, s, "completed")
    package = tmp_path / "with-tasks"
    digest = portable.export_home(root, url, package)["sha256"]
    options = {}
    if legacy:
        path = tmp_path / "legacy.json"
        path.write_text(json.dumps({"format": "fairy-revocations-v1", "ids": [private["id"]]}))
        options = {"revocations": path, "revocations_sha256": portable.file_sha256(path)}
    sync = portable.FairyHome.sync
    checked = []

    def check_restore(home, store):
        assert home.root != root and store.engine.url != db.engine.url
        with store.sessions() as s:
            assert s.get(Record, private["id"]).status == ("revoked" if legacy else "active")
            for row in (desktop, awaiting, web, uncertain):
                restored = s.get(Record, row.id)
                assert restored.status == ("unknown" if row is uncertain else "paused")
                assert not json.loads(restored.payload)["approved"]
                assert restored.revision > row.revision
            assert s.get(Record, done.id).status == "completed"
        checked.append(True)
        return sync(home, store)

    monkeypatch.setattr(portable.FairyHome, "sync", check_restore)
    target = portable.restore_home(package, tmp_path, digest, _postgres_bin(), **options)
    assert checked and os.environ["FAIRY_DATA_ROOT"] == str(root)
    assert not (target / "database/postmaster.pid").exists()
    assert not list((target / "backups").glob("*.dump"))
    with db.sessions() as s:
        assert s.get(Record, desktop.id).status == "queued"
        assert s.get(Record, web.id).status == "running"
        assert s.get(Record, private["id"]).status == "active"
    db.engine.dispose()


@pytest.mark.parametrize(
    "patch",
    [
        {"format": "fairy-revocations-v1"},  # Legacy manifests may not change grants or tasks.
        {"grants": "all"},
        {"recipes": ["bad-id"]},
        {"tasks": [None]},
        {"operation": "resume"},
    ],
)
def test_manifest_rejects_invalid_typed_ids_before_restoring(tmp_path, monkeypatch, patch):
    data = {"format": "fairy-revocations-v2", "ids": [], "grants": [], "recipes": [], "tasks": []}
    path = tmp_path / "revocations.json"
    path.write_text(json.dumps({**data, **patch}))
    monkeypatch.setattr(portable.local, "run", Mock(side_effect=AssertionError("database touched")))
    with pytest.raises(ValueError, match="invalid_revocations"):
        portable.restore_home(
            tmp_path / "unused",
            tmp_path,
            "0" * 64,
            Path("/pg"),
            revocations=path,
            revocations_sha256=portable.file_sha256(path),
        )
    assert not (tmp_path / "fairy").exists()


def test_failed_fence_does_not_publish_or_touch_source(archive, tmp_path, monkeypatch):
    root, url, package, digest = archive
    selected = tmp_path / "new"
    selected.mkdir()
    binding = tmp_path / "binding.json"
    binding.write_text("untouched")
    monkeypatch.setattr(portable.local, "CONFIG", binding)

    def block_sync(home, store):
        assert home.root.is_relative_to(selected)
        assert store.engine.url.database != make_url(url).database
        raise OSError("staged_sync_failed")

    monkeypatch.setattr(portable.FairyHome, "sync", block_sync)
    with pytest.raises(OSError, match="staged_sync_failed"):
        portable.restore_home(package, selected, digest, _postgres_bin())
    assert not list(selected.iterdir())
    assert binding.read_text() == "untouched" and os.environ["FAIRY_DATA_ROOT"] == str(root)
    assert portable.verify_home(package, digest)
