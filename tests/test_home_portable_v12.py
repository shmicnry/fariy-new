"""The portable archive has an explicit format independent of the on-disk layout."""

import json
import os

import pytest

from fairy import home_library, storage_layout as layout
from fairy.store import Record, Store
from scripts import fairy_home as portable
from tests.db import postgres_database
from tests.test_home_portable import _postgres_bin, _task


def _write(root, name):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name)
    return path


def _seal(package, version):
    """Build a self-consistent checksum list without relying on the verifier."""
    meta = package / portable.MANIFEST
    paths = {
        str(p.relative_to(package)): None if p.is_dir() else portable.file_sha256(p)
        for p in package.rglob("*")
        if p != meta
    }
    meta.write_text(
        json.dumps({"format": version, "counts": {"records": 2, "schema_version": 1}, "files": paths})
    )
    return portable.file_sha256(meta)


def test_v12_package_distinguishes_storage_files_from_legacy_files(tmp_path):
    package = tmp_path / "portable"
    _write(package, "storage/files/照片.jpg")
    _write(package, "resources/library/work/资料.txt")
    _write(package, "workspace/整理/资料.txt")
    _write(package, portable.DUMP)
    manifest = portable.verify_home(package, _seal(package, 2))
    assert manifest["format"] == 2
    with pytest.raises(ValueError):
        portable.verify_home(package, _seal(package, 1))
    _write(package, "files/照片.jpg")
    with pytest.raises(ValueError):
        portable.verify_home(package, _seal(package, 2))


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("extra", [
    "models/mlx-env/bin/python", "identity/.secret", "models/.tmp/x", "workspace/folder/Credentials.JSON",
])
def test_verifier_rejects_private_paths_even_if_checksum_matches(tmp_path, version, extra):
    package = tmp_path / "portable"
    _write(package, portable.DUMP)
    _write(package, "storage/files/a" if version == 2 else "files/a")
    _write(package, extra)
    with pytest.raises(ValueError):
        portable.verify_home(package, _seal(package, version))


@pytest.mark.parametrize(
    "extra",
    [
        "storage/database/base/x",
        "storage/state/credentials/provider",
        "storage/files/.shared-mac-folder",
        "workspace/.env",
        "workspace/.git/config",
        "workspace/credentials/service",
        "workspace/archive/web-password.json",
        "workspace/api-token",
        "models/MLX-ENV/python",
        "integrations/token",
        "backups/full.dump",
        "书房/私人.txt",
        "manifest.json",
        "resources/documents/私人.txt",
    ],
)
def test_v12_whitelist_applies_before_starting_a_cluster(tmp_path, extra):
    package = tmp_path / "portable"
    _write(package, portable.DUMP)
    _write(package, "storage/files/a")
    _write(package, extra)
    with pytest.raises(ValueError):
        portable.verify_home(package, _seal(package, 2))


def test_v1_cannot_be_relabelled_as_v2_or_use_a_boolean_version(tmp_path):
    package = tmp_path / "portable"
    _write(package, portable.DUMP)
    _write(package, "skills/ask.md")
    for version in (True, 1.0, "1", 2, 3):
        with pytest.raises(ValueError):
            portable.verify_home(package, _seal(package, version))


@pytest.mark.parametrize(
    "name", ["knowledge/WORK/a", "settings/CURRENT.JSON", "knowledge/work/CURRENT.JSON"]
)
def test_v12_does_not_merge_data_with_generated_files_on_a_case_insensitive_disk(tmp_path, name):
    package = tmp_path / "portable"
    _write(package, portable.DUMP)
    _write(package, "storage/files/a")
    _write(package, name)
    with pytest.raises(ValueError, match="collision"):
        portable.verify_home(package, _seal(package, 2))


@pytest.mark.parametrize("name", ["files/old", "书房/旧版.txt", "fairy/书房/旧版.txt"])
def test_export_does_not_silently_omit_a_second_library(tmp_path, name):
    root = tmp_path / "Fairy"
    layout.create_v12(root)
    _write(root, name)
    with pytest.raises(ValueError, match="(mixed|ambiguous)_storage_layout"):
        portable.export_home(root, "unused", tmp_path / "package")
    assert not (tmp_path / "package").exists()
    assert (root / name).read_text() == name


def test_v12_archive_restores_files_and_fences_work_in_a_fresh_cluster(tmp_path, monkeypatch):
    root = tmp_path / "new" / "Fairy"
    root.mkdir(parents=True)
    layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    keep = (
        "resources/library/life/山水.txt",
        "resources/library/work/山水.txt",
        "resources/music/research/音乐.m4a",
        "workspace/项目/计划.md",
        "identity/persona.yaml",
        "storage/files/chat/file.txt",
        "transfers/a",
        "models/speech.bin",
        "skills/learn.md",
        "profile/手册.md",
        "memory/记事.txt",
    )
    omit = (
        "storage/database/base/private",
        "storage/state/web-password.json",
        "storage/state/credentials/key",
        "storage/files/.shared-mac-folder",
        "workspace/.env",
        "workspace/nested/.git/config",
        "models/mlx-env/bin/python",
        "integrations/token",
        "backups/private.dump",
        ".fairy-storage",
        "workspace/credentials/service",
        "workspace/archive/web-password.json",
        "workspace/api-token",
    )
    for name in (*keep, *omit):
        _write(root, name)

    url = postgres_database()
    db = Store(url)
    with db.tx() as session:
        note = home_library.put(db, session, "旧原文", "将要撤回的内容", space="work")
        task = _task(db, session, "queued", desktop=True, approved=True)
    portable.FairyHome().sync(db)
    package = tmp_path / "export"
    digest = portable.export_home(root, url, package)["sha256"]
    manifest = portable.verify_home(package, digest)
    assert manifest["format"] == 2
    assert not any((package / name).exists() for name in (*omit, "storage/state", "storage/database"))
    assert not (package / "files").exists()
    assert "将要撤回的内容" in (package / "knowledge/work/current.json").read_text()
    with db.tx() as session:
        home_library.revoke(session, session.get(Record, note["id"]))
    revocations = tmp_path / "revocations.json"
    checksum = portable.export_revocations(url, revocations)["sha256"]
    sync = portable.FairyHome.sync
    checks = []

    def after_fence(home, store):
        with store.sessions() as session:
            assert session.get(Record, note["id"]).status == "revoked"
            restored = session.get(Record, task.id)
            assert restored.status == "paused" and not json.loads(restored.payload)["approved"]
        checks.append(True)
        return sync(home, store)

    monkeypatch.setattr(portable.FairyHome, "sync", after_fence)
    target = portable.restore_home(
        package,
        tmp_path,
        digest,
        _postgres_bin(),
        revocations=revocations,
        revocations_sha256=checksum,
    )
    assert checks and target == tmp_path / "Fairy" and layout.is_v12(target)
    assert os.environ["FAIRY_DATA_ROOT"] == str(root)
    assert (target / "storage/database/PG_VERSION").is_file()
    assert not (target / "storage/database/postmaster.pid").exists()
    assert not any((target / name).exists() for name in ("database", "files", "state", "书房", "知识"))
    assert (target / "README.md").is_file()
    for name in keep:
        assert (target / name).read_bytes() == (root / name).read_bytes()
    assert "将要撤回的内容" not in (target / "knowledge/work/current.json").read_text()
    assert not list((target / "backups").glob("*.dump"))
    assert portable.verify_home(package, digest)
    db.engine.dispose()
