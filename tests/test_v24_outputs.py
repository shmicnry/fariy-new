"""File receipts must refer to real, verified outputs, never input text or temporary files."""
import hashlib

import pytest

from fairy import resource_install, storage_layout
from fairy.store import Record, view
from tests.test_audit_round2 import install_and_grant
from tests.test_v19_resources import await_result, ffmpeg, sample, say


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "home"
    storage_layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root / "storage/files"))
    monkeypatch.setenv("FAIRY_STATE_DIR", str(root / "storage/state"))
    return root


def outputs(app, origin):
    with app.state.db.sessions() as s:
        rows = s.query(Record).filter_by(scope="file_audit", kind="managed_file", status="active")
        return [view(row) for row in rows if view(row)["origin"] == origin]


def test_video_output_linked_to_copy_and_nested_source(home, owner_app, tmp_path, ffmpeg):
    app, client = owner_app
    client.post("/v2/files/folder", json={"path": "剪辑"}).raise_for_status()
    path = "剪辑/片段.mp4"
    client.put("/v2/files/content", params={"path": path},
               content=sample(ffmpeg, tmp_path / "clip.mp4")).raise_for_status()
    turn = say(client, "压缩视频到1MB以内", media_type="video", media_ref=path)
    await_result(client, turn)
    with app.state.db.sessions() as s:
        receipt = view(s.query(Record).filter_by(kind="resource_copy", status="completed").one())
    [output] = outputs(app, "video")
    assert output["task_id"] == receipt["id"] and output["area"] == "files"
    assert output["source_id"] == turn["id"] and output["sha256"] == receipt["output_sha256"]
    assert output["path"] == "剪辑/" + receipt["filename"]
    assert (home / "storage/files" / output["path"]).stat().st_size == receipt["size"]
    assert not any(p.is_dir() for p in (home / "workspace/.fairy-tmp").iterdir())

    def copy():
        inventory = client.get("/v2/files/organization").raise_for_status().json()
        return next(r for r in inventory["items"] if r["path"] == output["path"])

    assert copy()["references"] == 1
    client.delete("/v2/files/item", params={"path": path}).raise_for_status()
    assert copy()["references"] == 0 and copy()["stage"] == "待确认"
    assert (home / "storage/files" / output["path"]).is_file()


def test_explicit_desktop_path_respected_and_external_file_not_catalogued(home, owner_app, tmp_path):
    app, client = owner_app
    workspace = home / "workspace"
    other = tmp_path / "private"
    other.mkdir()
    client.put("/v2/config", json={"revision": 0, "mac_file_write": True,
               "mac_allowed_paths": [str(workspace), str(other)]}).raise_for_status()
    skill = install_and_grant(client, "mac_create_file", ["mac.write_file"])
    url = f"/v2/skills/registry/{skill}/invoke"
    for folder in (other, workspace):
        target = folder / "计划.txt"
        args = {"path": str(target), "content": "正文不入索引"}
        result = client.post(url, json=args).raise_for_status().json()
        assert target.read_text() == args["content"]
        assert client.post(url, json=args).status_code == 409
    [output] = outputs(app, "desktop")
    assert output["task_id"] == result["invocation"]["id"]
    assert (output["area"], output["path"]) == ("workspace", "计划.txt")
    assert str(tmp_path) not in str(output) and args["content"] not in str(output)


def test_plan_by_name_respects_allowlist_and_never_overwrites(home, owner_app):
    app, client = owner_app
    files = home / "workspace"
    grants = {"revision": 0, "mac_file_write": True, "mac_allowed_paths": [str(home / "resources")]}
    current = client.put("/v2/config", json=grants).raise_for_status().json()
    skill = install_and_grant(client, "mac_create_file", ["mac.write_file"])
    registry = client.get("/v2/skills/registry").json()
    assert ".md" in next(i for i in registry if i["id"] == skill)["planned_extensions"]
    url = f"/v2/skills/registry/{skill}/invoke"
    body = {"path": None, "query": "项目.md", "content": "成果"}
    assert client.post(url, json=body).status_code == 403
    assert not outputs(app, "desktop")
    grants.update(revision=current["revision"], mac_allowed_paths=[str(files)])
    client.put("/v2/config", json=grants).raise_for_status()
    for name in ("../不安全.md", "运行.command", ".hidden.txt", "目录/文件.txt"):
        assert client.post(url, json={**body, "query": name}).status_code == 422
    client.post(url, json=body).raise_for_status()
    assert client.post(url, json={**body, "content": "覆盖"}).status_code == 409
    [output] = outputs(app, "desktop")
    assert output["path"] == "results/项目.md"
    assert (files / output["path"]).read_text() == "成果"
    assert output["sha256"] == hashlib.sha256(body["content"].encode()).hexdigest()


@pytest.mark.parametrize("changed", [False, True])
def test_tool_only_registered_after_hash_check_and_install(home, owner_app, monkeypatch, changed):
    app, client = owner_app
    payload = b"inert fixture"
    monkeypatch.setenv("FAIRY_FFMPEG_SOURCE", "https://downloads.example.org/bin")
    monkeypatch.setenv("FAIRY_FFMPEG_SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(resource_install, "_download", lambda path, *_: path.write_bytes(payload))
    item = client.post("/v2/resources/installation").raise_for_status().json()
    endpoint = "/v2/resources/installation/" + item["id"]
    download = client.post(endpoint, json={"action": "download", "revision": item["revision"]}).raise_for_status().json()
    assert download["status"] == "downloaded" and not outputs(app, "tool")
    if changed:
        (resource_install._directory(item["id"]) / "candidate").write_bytes(b"different")
    result = client.post(endpoint, json={"action": "install", "revision": download["revision"]}).raise_for_status().json()
    if changed:
        assert result["status"] == "failed" and not outputs(app, "tool")
    else:
        assert result["status"] == "installed"
        [output] = outputs(app, "tool")
        assert output["task_id"] == item["id"] and output["path"].endswith(item["id"] + "/ffmpeg")
        assert output["sha256"] == hashlib.sha256(payload).hexdigest()
