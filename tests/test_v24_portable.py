"""Legacy workspace and growth files stay paired with their records across moves."""

import json

import pytest

from fairy import file_plan, storage_layout as layout, storage_migration as migration
from fairy.store import Record, Store
from scripts import fairy_home as portable
from tests.db import postgres_database
from tests.test_home_portable import _postgres_bin, _task
from tests.test_home_portable_v12 import _write


@pytest.mark.parametrize("name", ["fairy-data-v1", "fairy", "Fairy"])
def test_portable_work_and_task_keep_relative_identity(tmp_path, monkeypatch, name):
    root = tmp_path / "src" / name
    root.mkdir(parents=True)
    if name == "Fairy":
        layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    history = {"fairy-data-v1": "fairy/", "fairy": "", "Fairy": "workspace/"}[name]
    growth = _write(root, history + "evolution/lessons/手记.txt")
    work = _write(root, "workspace/results/项目/报告.txt")
    _write(root, "workspace/.fairy-tmp/pending.bin")
    _write(root, "workspace/downloads/credentials/key")
    _write(root, "workspace/downloads/Credentials.JSON")
    url = postgres_database()
    db = Store(url)
    with db.tx() as session:
        task = _task(db, session, "queued")
        file_plan.produced(db, session, work, origin="desktop", task_id=task.id, digest=portable.file_sha256(work))
        item = session.scalars(file_plan.RECORDS).one()
    db.engine.dispose()

    package = tmp_path / "export"
    digest = portable.export_home(root, url, package)["sha256"]
    assert not (package / "workspace/.fairy-tmp").exists()
    assert not (package / "workspace/downloads/credentials").exists()
    assert not (package / "workspace/downloads/Credentials.JSON").exists()
    sync = portable.FairyHome.sync
    checked = []

    def check_link(home, restored):
        with restored.sessions() as s:
            row = s.get(Record, item.id)
            assert row.scope == "file_audit" and row.kind == "managed_file"
            data = json.loads(row.payload)
            assert data["task_id"] == task.id and s.get(Record, task.id).status == "paused"
            assert data["area"] == "workspace" and data["path"] == "results/项目/报告.txt"
            assert data["sha256"] == portable.file_sha256(work)
            assert (home.data_root / data["area"] / data["path"]).read_bytes() == work.read_bytes()
            checked.append(row.id)
        return sync(home, restored)

    monkeypatch.setattr(portable.FairyHome, "sync", check_link)
    target = portable.restore_home(package, tmp_path, digest, _postgres_bin())
    assert checked == [item.id]
    restored_history = target / "workspace" if name == "Fairy" else target
    assert (restored_history / "evolution/lessons/手记.txt").read_bytes() == growth.read_bytes()
    assert not (target / "workspace/.fairy-tmp/pending.bin").exists()


@pytest.mark.parametrize("name", ["fairy-data-v1", "fairy", "Fairy"])
def test_move_only_omits_marked_scratch_and_keeps_legacy_growth(tmp_path, name):
    root = tmp_path / "src" / name
    root.mkdir(parents=True)
    if name == "Fairy":
        layout.create_v12(root)
    history = {"fairy-data-v1": "fairy/", "fairy": "", "Fairy": "workspace/"}[name]
    old = _write(root, history + "evolution/lessons/手记.txt")
    result = _write(root, "workspace/results/总结.txt")
    scratch = _write(root, "workspace/.fairy-tmp/draft.txt")
    _write(root, "workspace/tmp/曾经的资料.txt")
    rel = scratch.relative_to(root)
    assert rel in migration.inventory(root)
    marker = scratch.parent / ".managed"
    marker.write_text("other program")
    assert rel in migration.inventory(root)
    marker.write_text("fairy-tmp-v1\n")
    target = tmp_path / "out"
    migration.stage_files(root, target)
    assert (target / "workspace/evolution/lessons/手记.txt").read_bytes() == old.read_bytes()
    assert (target / "workspace/results/总结.txt").read_bytes() == result.read_bytes()
    assert (target / "workspace/tmp/曾经的资料.txt").is_file()
    assert not (target / rel).exists() and scratch.is_file()


@pytest.mark.parametrize("prefix", ["workspace/results", "fairy/evolution", "workspace/.fairy-tmp"])
def test_legacy_workspace_does_not_follow_links(tmp_path, prefix):
    root = tmp_path / "fairy-data-v1"
    link = root / prefix / ".managed"
    link.parent.mkdir(parents=True)
    victim = tmp_path / "outside"
    victim.write_text("fairy-tmp-v1\n")
    link.symlink_to(victim)
    with pytest.raises(ValueError, match="链接"):
        migration.inventory(root)
    if prefix != "workspace/.fairy-tmp":
        link.rename(link.with_name("link"))
        with pytest.raises(ValueError, match="unsafe_package_link"):
            portable._transfer(root, version=1, exporting=True)
    assert victim.read_text() == "fairy-tmp-v1\n"


def test_two_legacy_growth_trees_never_silently_overwrite(tmp_path):
    old = tmp_path / "fairy-data-v1"
    _write(old, "fairy/evolution/notes/a")
    _write(old, "workspace/evolution/notes/a")
    target = tmp_path / "target"
    with pytest.raises(ValueError, match="冲突"):
        migration.stage_files(old, target)
    assert not target.exists()


@pytest.mark.parametrize("action", ["added", "removed", "replaced"])
def test_export_stops_if_results_change_while_dumping(tmp_path, monkeypatch, action):
    source = tmp_path / "Fairy"
    layout.create_v12(source)
    original = _write(source, "workspace/results/草稿.txt")

    def concurrent_write(_url, dump):
        if action == "added":
            _write(source, "storage/files/新附件")
        elif action == "removed":
            original.unlink()
        else:
            replacement = tmp_path / "replacement"
            replacement.write_text("x" * original.stat().st_size)
            replacement.replace(original)
        dump.write_bytes(b"database")
        return {"records": 0, "schema_version": 1}, portable.file_sha256(dump)

    monkeypatch.setattr(portable, "_backup", concurrent_write)
    package = tmp_path / "package"
    with pytest.raises(ValueError, match="source_changed_during_export"):
        portable.export_home(source, "unused", package)
    assert not package.exists()
