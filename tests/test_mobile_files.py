import os
from contextlib import contextmanager, nullcontext

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from fairy.mobile_files import register_mobile_files


@pytest.fixture
def files(tmp_path):
    root = tmp_path / "files"
    app = FastAPI()

    def require_owner(request: Request):
        if request.headers.get("Authorization") != "Bearer owner":
            raise HTTPException(403)

    register_mobile_files(app, root, require_owner, lambda *_: nullcontext())
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    return root, client


def test_folder_upload_range_and_management(files):
    _, client = files
    assert client.post("/files/folder", json={"path": "照片"}).status_code == 200
    path = "照片/假期 #1.txt"
    params = {"path": path}
    assert client.put("/files/content", params=params, content=b"abcdefgh").json()["size"] == 8
    listing = client.get("/files", params={"path": "照片"}).json()
    assert listing[0]["path"] == path
    assert client.get("/files/info", params=params).json() == listing[0]
    assert client.put("/files/content", params=params, content=b"new").status_code == 409
    full = client.get("/files/content", params=params)
    assert full.content == b"abcdefgh"
    partial = client.get("/files/content", params=params, headers={"Range": "bytes=2-4", "If-Range": full.headers["etag"]})
    assert partial.content == b"cde" and partial.status_code == 206
    assert partial.headers["Content-Range"] == "bytes 2-4/8"
    assert client.get("/files/content", params=params, headers={"Range": "bytes=-2"}).content == b"gh"
    assert client.get("/files/content", params=params, headers={"Range": "bytes=15-"}).status_code == 416
    assert client.get("/files/content", params=params, headers={"Range": "bytes=2-", "If-Range": '"stale"'}).content == full.content
    assert client.delete("/files/item", params={"path": "照片"}).status_code == 409
    assert client.post("/files/rename", json={"path": path, "name": "改名.txt"}).json()["path"] == "照片/改名.txt"
    assert client.delete("/files/item", params={"path": "照片/改名.txt"}).status_code == 200
    assert client.delete("/files/item", params={"path": "照片"}).status_code == 200


def test_owner_only_and_confined(files, tmp_path):
    root, client = files
    assert client.get("/files", headers={"Authorization": "Bearer device"}).status_code == 403
    root.mkdir()
    outside = tmp_path / "private.txt"
    outside.write_bytes(b"private")
    (root / "symlink").symlink_to(outside)
    (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    os.link(outside, root / "alias.txt")
    assert client.get("/files").json() == []
    for path in ("../private.txt", "/private.txt", "symlink", "outside/private.txt", "alias.txt", ".secret"):
        assert client.get("/files/content", params={"path": path}).status_code >= 400
    assert client.put("/files/content", params={"path": "outside/new"}, content=b"X").status_code >= 400
    assert not (tmp_path / "new").exists()


def test_html_served_as_inert_text(files):
    _, client = files
    params = {"path": "example.html"}
    assert client.put("/files/content", params=params, content=b"<title>test</title>").status_code == 200
    response = client.get("/files/content", params=params)
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_installed_route_owner_and_device_boundary(tmp_path, monkeypatch):
    from fairy.app import create_app
    from tests.db import postgres_url

    root = tmp_path / "owner-selected"
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root))
    app = create_app(postgres_url(tmp_path), token="owner-token")
    client = TestClient(app)
    assert client.get("/v2/files").status_code == 401
    client.headers["Authorization"] = "Bearer owner-token"
    device = client.post("/v2/devices", json={"name": "test"}, headers={"Idempotency-Key": "files-device"}).json()
    assert client.get("/v2/files", headers={"Authorization": "Bearer " + device["token"]}).status_code == 403
    assert client.put("/v2/files/content", params={"path": "notes.txt"}, content=b"okay").status_code == 200
    assert (root / "notes.txt").read_bytes() == b"okay"


def test_phone_session_upload_and_preview(tmp_path, monkeypatch):
    from fairy.app import create_app
    from fairy.web_login import WebLogin
    from tests.db import postgres_url

    password_file = tmp_path / "web-password"
    WebLogin(password_file).set_password("sample-passphrase")
    monkeypatch.setenv("FAIRY_WEB_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "uploads"))
    client = TestClient(create_app(postgres_url(tmp_path), token="test-token"))
    headers = {"Origin": "http://testserver"}
    login = client.post("/auth/login", json={"password": "sample-passphrase"}, headers=headers)
    assert login.status_code == 200
    params = {"path": "照片+手记 #1.txt"}
    assert client.put("/v2/files/content", params=params, content=b"abcdef").status_code == 403
    assert client.put("/v2/files/content", params=params, content=b"abcdef", headers=headers).status_code == 200
    response = client.get("/v2/files/content", params=params, headers={"Range": "bytes=1-3"})
    assert response.status_code == 206 and response.content == b"bcd"


def test_resume_binds_same_path_to_current_version(files):
    root, client = files
    params = {"path": "version.txt"}
    first = client.put("/files/content", params=params, content=b"first").json()
    initial = client.get("/files/content", params=params)
    original_time = (root / "version.txt").stat().st_mtime_ns
    (root / "version.txt").write_bytes(b"later")
    os.utime(root / "version.txt", ns=(original_time, original_time))
    headers = {"Range": "bytes=1-", "If-Range": initial.headers["etag"]}
    changed = client.get("/files/content", params=params, headers=headers)
    assert changed.status_code == 200 and changed.content == b"later"
    assert changed.headers["etag"] != initial.headers["etag"]
    assert first["version"] == initial.headers["etag"]
    stale = client.get("/files/content", params=params, headers={"If-Match": first["version"]})
    assert stale.status_code == 412
    dated = client.get("/files/content", params=params, headers={**headers, "If-Range": initial.headers["last-modified"]})
    assert dated.status_code == 200
    current = {"Range": "bytes=1-", "If-Match": changed.headers["etag"]}
    assert client.get("/files/content", params=params, headers=current).content == b"ater"


def test_delete_audit_records_success_only(tmp_path, monkeypatch):
    import json
    from sqlalchemy import select
    from fairy.app import create_app
    from fairy.store import Event
    from tests.db import postgres_url

    root = tmp_path / "files"
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root))
    app = create_app(postgres_url(tmp_path), token="owner-token")
    client = TestClient(app, headers={"Authorization": "Bearer owner-token"}, raise_server_exceptions=False)
    params = {"path": "notes.txt"}
    client.put("/v2/files/content", params=params, content=b"private file body")
    client.delete("/v2/files/item", params=params, headers={"Authorization": "Bearer invalid"})
    assert client.delete("/v2/files/item", params={"path": "missing"}).status_code == 404
    client.post("/v2/files/folder", json={"path": "folder"})
    client.put("/v2/files/content", params={"path": "folder/child"}, content=b"child")
    assert client.delete("/v2/files/item", params={"path": "folder"}).status_code == 409

    def records():
        with app.state.db.sessions() as session:
            return [json.loads(row.payload) for row in session.scalars(
                select(Event).where(Event.scope == "file_audit", Event.type == "file.deleted")
            )]

    assert records() == []
    with monkeypatch.context() as patch:
        def audit_unavailable(*args):
            raise RuntimeError("test audit unavailable")
        patch.setattr(app.state.db, "emit", audit_unavailable)
        assert client.delete("/v2/files/item", params=params).status_code >= 500
        assert (root / "notes.txt").read_bytes() == b"private file body"
    assert records() == []
    with monkeypatch.context() as patch:
        original_tx = app.state.db.tx
        calls = 0

        @contextmanager
        def failing_commit():
            nonlocal calls
            calls += 1
            with original_tx() as transaction:
                yield transaction
                if calls == 2:
                    raise RuntimeError("test failure after filesystem mutation")

        patch.setattr(app.state.db, "tx", failing_commit)
        assert client.delete("/v2/files/item", params=params).status_code >= 500
        assert (root / "notes.txt").read_bytes() == b"private file body"
    assert records() == []
    assert client.delete("/v2/files/item", params=params).status_code == 200
    assert client.delete("/v2/files/item", params=params).status_code == 404
    [deleted] = records()
    assert len(deleted.pop("operation")) == 32
    assert deleted == {"actor": "owner", "path": "notes.txt", "is_dir": False}
    assert all(e["type"] != "file.deleted" for e in client.get("/v2/events").json())


def test_second_mac_share_uses_its_own_root_and_keeps_stale_paths_invalid(files, tmp_path, monkeypatch):
    root, client = files
    assert client.get("/files/roots").json() == [{"path": "", "name": "Fairy 共享目录"}]
    root.mkdir()
    mac_folder = tmp_path / "项目文件"
    mac_folder.mkdir()
    monkeypatch.setattr("fairy.mac_file_shares.sources", lambda: {"disk": (tmp_path, "测试磁盘", False)})
    assert client.get("/files/locations").json() == [{"name": "测试磁盘", "path": "disk", "can_select": False}]
    assert client.get("/files/locations", params={"path": "disk"}).json() == [
        {"name": "项目文件", "path": "disk/项目文件", "can_select": True}]
    assert client.post("/files/location", json={"path": "disk"}).status_code == 422
    assert client.post("/files/location", json={"path": "disk/项目文件"}).status_code == 200
    shared = client.get("/files/roots").json()[1]
    assert shared["name"] == "项目文件"
    base = shared["path"]
    assert client.post("/files/folder", json={"path": base + "/资料"}).status_code == 200
    path = base + "/资料/测试 +.txt"
    params = {"path": path}
    assert client.put("/files/content", params=params, content=b"roundtrip").json()["path"] == path
    assert (mac_folder / "资料" / "测试 +.txt").read_bytes() == b"roundtrip"
    assert client.get("/files", params={"path": base + "/资料"}).json()[0]["path"] == path
    assert client.get("/files/preview", params=params).content == b"roundtrip"
    assert client.get("/files/download", params=params).content == b"roundtrip"
    assert client.delete("/files/item", params={"path": base}).status_code >= 400
    assert client.get("/files/roots", headers={"Authorization": "Bearer device"}).status_code == 403
    assert client.get("/files").json() == []
    assert client.get("/files", params={"path": base + "/../"}).status_code >= 400
    renamed = client.post("/files/rename", json={"path": path, "name": "新.txt"}).json()["path"]
    assert client.delete("/files/item", params={"path": renamed}).status_code == 200
    (tmp_path / "换一个目录").mkdir()
    assert client.post("/files/location", json={"path": "disk/换一个目录"}).status_code == 200
    assert client.put("/files/content", params=params, content=b"stale").status_code == 404
    assert list((tmp_path / "换一个目录").iterdir()) == []
