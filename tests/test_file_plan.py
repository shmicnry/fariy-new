from pathlib import Path
import json
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from fairy import file_plan, storage_layout
from fairy.app import create_app
from fairy.store import Record
from tests.db import postgres_url


@pytest.fixture
def managed(tmp_path, monkeypatch):
    root = tmp_path / "Fairy"
    storage_layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    monkeypatch.setenv("FAIRY_STATE_DIR", str(root / "storage/state"))
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root / "storage/files"))
    app = create_app(postgres_url(), token="owner")
    with TestClient(app, headers={"Authorization": "Bearer owner"}) as client:
        yield root, app.state.db, client


API = "/v2/files/organization"


def test_owner_catalog_restores_in_place(managed):
    root, db, client = managed
    target = root / "workspace/downloads/旧任务.txt"
    target.parent.mkdir(exist_ok=True)
    target.write_text("private content")
    hidden = root / "workspace/.credentials"
    hidden.write_text("secret")
    (root / "workspace/redirection").symlink_to(hidden)
    os.link(hidden, root / "workspace/hardlink")
    (root / "workspace/loop").symlink_to(root)
    original = target.stat()
    assert client.get(API, headers={"Authorization": "Bearer bad"}).status_code == 401
    response = client.get(API)
    assert response.headers["cache-control"].endswith("no-store")
    assert "private content" not in response.text and str(root) not in response.text
    doc = response.json()
    assert len(doc["zones"]) == 10 and sum(x["count"] for x in doc["zones"]) == doc["total"]
    assert [r["name"] for r in doc["items"] if r["area"] == "workspace"] == ["旧任务.txt"]
    assert target.stat() == original
    assert client.get(API, params={"zone": "outside"}).status_code == 422


def test_ledger_idempotence_and_changed_file(managed):
    root, db, client = managed
    output = file_plan.destination("旅程.md")
    assert output == root / "workspace/results/旅程.md"
    output.write_text("one")
    with db.tx() as tx:
        task = db.add(tx, "owner", "skill_invocation", {}, "completed")
        for _ in range(2):
            file_plan.produced(db, tx, output, origin="desktop", task_id=task.id)
    def current():
        return next(r for r in client.get(API).json()["items"] if r["name"] == "旅程.md")
    assert current()["references"] == 1 and current()["stage"] == "已完成"
    with db.sessions() as tx:
        assert len(tx.scalars(select(Record).where(Record.kind == "managed_file")).all()) == 1
    output.write_text("two")
    assert current()["references"] == 0 and current()["stage"] == "待确认"
    assert output.read_text() == "two"


def test_refuse_untrusted_destination(managed, tmp_path):
    root, db, client = managed
    for invalid in ["../a", "/etc", ".secrets", "abc/def", "bad\\x"]:
        with pytest.raises(ValueError):
            file_plan.destination(invalid)
    (root / "workspace/results").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        file_plan.destination("unsafe.md")


def put(client, name, body=b"test"):
    client.put("/v2/files/content", params={"path": name}, content=body).raise_for_status()


def find(client, name):
    rows = client.get(API, params={"limit": 200}).raise_for_status().json()["items"]
    return next(item for item in rows if item["name"] == name)


def test_real_memory_changes_plan_and_withdrawal_is_live(managed):
    import hashlib
    from fairy.memories import MemoryService

    root, db, client = managed
    name = "附件.txt"
    put(client, name)
    service = MemoryService(db)
    note = "周末在图书馆查资料"
    turn = service.start_turn(note, "input", media_type="file", media_ref=name, owner_chat=True)
    service.finish_turn(turn["id"], text="已阅读", metadata={
        "attachment_source_turn_id": turn["id"], "attachment_sha256": hashlib.sha256(b"test").hexdigest()})
    assert find(client, name)["zone"] == "senses"
    service.memory(note, [turn["evidence_id"]], "approved")
    item = find(client, name)
    assert item["zone"] == "mind" and item["references"] == 2
    assert note not in json.dumps(item, ensure_ascii=False)
    state = root / "storage/state"
    assert file_plan.organize(db, state)["counts"]["mind"] >= 1
    assert file_plan.organize(db, state)["counts"]["mind"] >= 1
    with db.tx() as tx:
        receipt = tx.scalar(file_plan.RECORDS)
        assert receipt.revision == 2 and json.loads(receipt.payload)["plan"]["references"] == 2
        policy = service.policy(tx)
        policy.payload = json.dumps({"suppressed_source_ids": [turn["evidence_id"]]})
    assert find(client, name)["references"] == 0
    client.delete("/v2/files/item", params={"path": name}).raise_for_status()
    put(client, name)
    with db.tx() as tx:
        service.policy(tx).payload = json.dumps({"suppressed_source_ids": []})
    assert find(client, name)["references"] == 0
    assert find(client, name)["zone"] == "work"


def test_transfer_rename_and_scope(managed):
    root, db, client = managed
    client.post("/v2/files/folder", json={"path": "收件"}).raise_for_status()
    put(client, "收件/a.md")
    put(client, "b.md")
    client.post("/v2/files/rename", json={"path": "收件", "name": "收件箱"}).raise_for_status()
    item = find(client, "a.md")
    assert item["source"] == "文件中心上传" and item["path"] == "收件箱/a.md"
    reply = client.post("/v2/transfers", json={"filename": "文档.txt", "content_base64": "aGk="},
                        headers={"Idempotency-Key": "transfer"}).raise_for_status().json()
    assert find(client, reply["sha256"])["area"] == "transfers"
    pages = [client.get(API, params={"zone": "work", "offset": i, "limit": 1}).json() for i in range(3)]
    assert len({p["items"][0]["id"] for p in pages}) == 3
    assert all(p["total"] == 3 for p in pages)
    assert client.get(API, params={"limit": 300}).status_code == 422
    assert client.get(API, params={"offset": -1}).status_code == 422


def test_pending_no_implicit_delete_and_private_paths(managed):
    root, db, client = managed
    for f in ("workspace/credentials/api", "workspace/api-token", "storage/state/secrets", "integrations/key"):
        path = root / f
        path.parent.mkdir(exist_ok=True)
        path.write_text("never")
    put(client, "a.txt")
    current = root / "storage/files/a.txt"
    current.write_text("newer")
    stamp = current.stat()
    doc = client.get(API).json()
    assert doc["pending"] == 1
    assert not any(n in str(doc) for n in ("credentials", "api-token", "secrets", "integrations"))
    file_plan.organize(db, root / "storage/state")
    # The test's own read can advance atime across a second boundary.
    current_stat = current.stat()
    assert current.read_text() == "newer"
    for field in ("st_dev", "st_ino", "st_ctime_ns", "st_mtime_ns", "st_size", "st_mode", "st_nlink", "st_uid", "st_gid"):
        assert getattr(current_stat, field) == getattr(stamp, field)
    assert current.name in str(doc)


def test_archive_is_logical_and_completed_tasks_only(managed, monkeypatch):
    root, db, client = managed
    path = file_plan.destination("审计.txt")
    path.write_bytes(b"ok")
    with db.tx() as tx:
        task = db.add(tx, "owner", "skill_invocation", {}, "completed")
        file_plan.produced(db, tx, path, origin="desktop", task_id=task.id)
    from datetime import datetime, timedelta

    class Future(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=32)
    monkeypatch.setattr(file_plan, "datetime", Future)
    assert find(client, path.name)["zone"] == "archive"
    with db.tx() as tx:
        tx.get(Record, task.id).status = "paused"
    assert find(client, path.name)["zone"] == "work"
    assert path.read_bytes() == b"ok"


def test_legacy_middle_link_hidden(tmp_path, monkeypatch, owner_app):
    app, client = owner_app
    data = tmp_path / "legacy"
    data.mkdir()
    other = tmp_path / "private/知识"
    other.mkdir(parents=True)
    (other / "canary.txt").write_text("test")
    (data / "fairy").symlink_to(other.parent)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(data))
    result = client.get(API).raise_for_status().json()
    assert "canary" not in str(result) and result["partial"]


def test_same_name_cannot_inherit_voice_history(managed, monkeypatch):
    from tests.test_chat_voice import wav

    root, db, client = managed
    monkeypatch.setattr(client.app.state.voice, "speak", lambda _: wav())
    turn = client.post("/v2/turns", json={"text": "发条语音说晚安"},
                       headers={"Idempotency-Key": "voice"}).raise_for_status().json()
    name = turn["model_route"]["reply_media_ref"]
    assert "_file_proof" not in str(turn) and str(root) not in str(turn)
    assert find(client, name)["source"] == "语音回复"
    client.delete("/v2/files/item", params={"path": name}).raise_for_status()
    put(client, name, wav())
    assert find(client, name)["references"] == 0


def test_restore_revalidates_same_hash_and_uninstall(managed):
    import hashlib

    root, db, client = managed
    path = root / "storage/state/resource-tools/resource/ffmpeg"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"123")
    with db.tx() as tx:
        task = db.add(tx, "owner", "resource_install", {}, "installed")
        file_plan.produced(db, tx, path, origin="tool", task_id=task.id,
                           digest=hashlib.sha256(b"123").hexdigest())
    path.unlink()
    path.write_bytes(b"123")
    assert find(client, "ffmpeg")["references"] == 1
    path.write_bytes(b"456")
    assert find(client, "ffmpeg")["stage"] == "待确认"
    path.unlink()
    file_plan.organize(db, root / "storage/state")
    with db.sessions() as tx:
        assert not tx.scalar(file_plan.RECORDS.where(Record.status == "active"))



def test_media_preferences_follow_original_keys(managed):
    root, db, client = managed
    book = root / "resources/library/life/旅行.txt"
    book.write_text("index only")
    source = file_plan.FairyHome().source_key(book)
    with db.tx() as tx:
        preference = db.add(tx, "owner", "home_media_preference", {"source": source, "score": -1})
    assert find(client, book.name)["stage"] == "仅手动选择"
    with db.tx() as tx:
        tx.get(Record, preference.id).payload = json.dumps({"source": source, "score": 1})
    assert find(client, book.name)["stage"] == "优先使用"
    with db.tx() as tx:
        db.add(tx, "owner", "home_knowledge", {"source_key": source, "version": 1}, "revoked")
    assert find(client, book.name)["stage"] == "保留"


def test_owner_projection_counts_only_and_worker_reentry(managed):
    root, db, client = managed
    put(client, "private-name.txt")
    state = root / "storage/state"
    for _ in range(2):
        summary = file_plan.organize(db, state)
        assert summary["counts"]["work"] == 1
    snapshot = client.get("/v2/cognition/snapshot").raise_for_status().json()
    assert snapshot["file_overview"]["work"] == 1
    assert "private-name.txt" not in json.dumps(snapshot)
    assert all((root / "workspace" / name).is_dir() for name in file_plan.WORK)
    with db.sessions() as s:
        assert s.scalar(select(Record).filter_by(kind="file_overview")).revision == 1


def test_paired_device_cannot_see_file_counts_or_paths(managed):
    root, db, client = managed
    put(client, "仅主人可见.txt")
    file_plan.organize(db, root / "storage/state")
    token = client.post("/v2/devices", json={"name": "paired"},
                        headers={"Idempotency-Key": "pair"}).raise_for_status().json()["token"]
    headers = {"Authorization": "Bearer " + token}
    assert client.get(API, headers=headers).status_code == 403
    view = client.get("/v2/cognition/snapshot", headers=headers).raise_for_status().json()
    assert view.get("file_overview") is None and "仅主人可见" not in str(view)


def test_worker_can_not_create_in_standby(managed, monkeypatch):
    root, db, client = managed
    from fairy import worker, file_scratch, growth, growth_storage, outlook

    monkeypatch.setattr(db, "standby", True)
    monkeypatch.setattr(worker.live_priority, "busy", lambda *a, **kw: False)
    monkeypatch.setattr(worker, "home_cycle", lambda *a, **kw: True)
    for module, action in [(growth, "cycle"), (growth_storage, "sync"), (outlook, "reflect")]:
        monkeypatch.setattr(module, action, lambda *args: None)
    reaped = []
    monkeypatch.setattr(file_scratch, "reap", lambda: reaped.append(True))
    assert worker.background_cycle(db, root / "storage/state")
    assert not (root / "workspace/results").exists() and not reaped
    monkeypatch.setattr(db, "standby", False)
    assert worker.background_cycle(db, root / "storage/state")
    assert (root / "workspace/results").is_dir() and reaped == [True]


def test_transfer_link_or_unknown_collision_never_overwrites(managed, tmp_path):
    import hashlib

    root, db, client = managed
    destination = root / "transfers"
    destination.rmdir()
    destination.symlink_to(tmp_path)
    request = {"filename": "a.txt", "content_base64": "aGk="}
    digest = hashlib.sha256(b"hi").hexdigest()
    headers = {"Idempotency-Key": "transfer"}
    assert client.post("/v2/transfers", headers=headers, json=request).status_code == 409
    assert not (tmp_path / digest).exists()
    destination.unlink()
    destination.mkdir()
    (destination / digest).write_text("other")
    assert client.post("/v2/transfers", headers=headers, json=request).status_code == 409
    assert (destination / digest).read_text() == "other"
