"""External writers do not participate in Fairy's folder locks."""

from contextlib import nullcontext
import hashlib
import os

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fairy import file_plan, mobile_files as files
from fairy.mac_bridge import MacBridge


@pytest.mark.parametrize("write_error", [True, False])
def test_desktop_preserves_concurrent_finder_file(tmp_path, monkeypatch, write_error):
    bridge = MacBridge(None)
    monkeypatch.setattr(bridge, "_config", lambda: {"mac_file_write": True, "mac_allowed_paths": [str(tmp_path)]})
    target = tmp_path / "result.txt"
    replacement = tmp_path / "other.txt"
    replacement.write_bytes(b"owner")
    sync = os.fsync

    def swap(fd):
        sync(fd)
        replacement.replace(target)
        if write_error:
            raise OSError("sync failed")

    monkeypatch.setattr(os, "fsync", swap)
    with pytest.raises(HTTPException) as error:
        bridge.create_file(str(target), "generated")
    assert target.is_file() and target.read_bytes() == b"owner"
    assert list(tmp_path.iterdir()) == [target]
    assert error.value.status_code == (503 if write_error else 409)


def test_unpinned_receipt_must_match_current_contents(owner_app, tmp_path, monkeypatch):
    app, _ = owner_app
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path))
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"other")
    digest = hashlib.sha256(b"video").hexdigest()
    db = app.state.db
    with db.tx() as session:
        file_plan.produced(db, session, path, origin="video", task_id="copy", digest=digest)
    with db.sessions() as session:
        assert session.scalar(file_plan.RECORDS) is None


def client_for(root):
    app = FastAPI()
    files.register_mobile_files(app, root, lambda: None, lambda *_: nullcontext(), db=object())
    return TestClient(app, raise_server_exceptions=False)


def test_rename_failed_receipt_never_clobbers_recreated_original(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    old.write_bytes(b"first")

    def concurrent_write(*args):
        old.write_bytes(b"second")
        raise RuntimeError("receipt unavailable")

    monkeypatch.setattr(files.file_plan, "renamed", concurrent_write)
    result = client_for(tmp_path).post("/files/rename", json={"path": "old", "name": "new"})
    assert result.status_code == 409
    assert old.read_bytes() == b"second" and new.read_bytes() == b"first"


def test_rename_failed_receipt_never_rolls_back_another_file(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    old.write_bytes(b"first")

    def concurrent_swap(*args):
        new.rename(tmp_path / "saved")
        new.write_bytes(b"other")
        raise RuntimeError("receipt unavailable")

    monkeypatch.setattr(files.file_plan, "renamed", concurrent_swap)
    result = client_for(tmp_path).post("/files/rename", json={"path": "old", "name": "new"})
    assert result.status_code == 409
    assert new.read_bytes() == b"other" and not old.exists()


def test_upload_swap_before_receipt_never_attests_replacement(tmp_path, monkeypatch):
    seen = []
    publish = files.publish_upload

    def concurrent_swap(fd, stage, name):
        publish(fd, stage, name)
        (tmp_path / name).rename(tmp_path / "saved")
        (tmp_path / name).write_bytes(b"other")

    monkeypatch.setattr(files, "publish_upload", concurrent_swap)
    monkeypatch.setattr(files.file_plan, "uploaded", lambda *a, **kw: seen.append(a))
    result = client_for(tmp_path).put("/files/content", params={"path": "new"}, content=b"first")
    assert result.status_code == 409
    assert not seen and (tmp_path / "new").read_bytes() == b"other"


def test_upload_swap_while_waiting_for_db_never_awards_digest(tmp_path, monkeypatch):
    from fairy.store import Store
    from tests.db import postgres_url

    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path))
    db = Store(postgres_url())
    upload = files.file_plan.uploaded

    def replace_then_record(_db, root, path, digest, **options):
        (root / path).rename(root / "saved")
        (root / path).write_bytes(b"other")
        upload(db, root, path, digest, **options)

    monkeypatch.setattr(files.file_plan, "uploaded", replace_then_record)
    try:
        result = client_for(tmp_path).put("/files/content", params={"path": "new"}, content=b"first")
        assert result.status_code == 409
        with db.sessions() as session:
            assert session.scalar(files.file_plan.RECORDS) is None
    finally:
        db.engine.dispose()
