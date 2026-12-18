"""Tests only use temporary uploads, test videos and an in-process book worker."""
import hashlib
import json
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from fairy import media_extract, peer_books, resource_tools, resource_video
from fairy.store import Record, view


def say(client, text, key=None, **args):
    return client.post("/v2/turns", headers={"Idempotency-Key": key or str(uuid4())},
                       json={"routing": "local_only", "text": text, **args}).raise_for_status().json()


@pytest.fixture
def ffmpeg():
    exe = media_extract._ffmpeg()
    if not exe:
        pytest.skip("ffmpeg is not installed")
    return exe


def await_result(client, result):
    if "正在本机生成" in result["reply"]:
        assert resource_video.SLOT.acquire(timeout=70)
        resource_video.SLOT.release()
        result = say(client, "查看压缩结果")
    return result


def sample(exe, path, hz=450):
    subprocess.run([exe, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=512x300:rate=25",
                    "-f", "lavfi", "-i", f"sine=frequency={hz}", "-t", "2", "-c:v", "mpeg4",
                    "-q:v", "1", "-c:a", "aac", str(path)], check=True)
    return path.read_bytes()


@pytest.mark.parametrize("preferred", [True, False])
def test_compress_preserves_original_and_audio_and_replays_once(owner_app, tmp_path, ffmpeg, monkeypatch, preferred):
    app, client = owner_app
    if not preferred:
        monkeypatch.setattr(resource_video, "ENCODERS", ("mpeg4",))
    content = sample(ffmpeg, tmp_path / "clip.mp4")
    client.put("/v2/files/content", params={"path": "movie.mp4"}, content=content).raise_for_status()
    params = dict(media_type="video", media_ref="movie.mp4", key="one")
    text = "帮我把这段视频压到1MB以内，保留声音，不动原件"
    result = say(client, text, **params)
    assert say(client, text, **params)["id"] == result["id"]
    result = await_result(client, result)
    assert result["status"] == "completed" and "已核验" in result["reply"], result
    assert client.get("/v2/files/content", params={"path": "movie.mp4"}).content == content
    files = client.get("/v2/files").json()
    [copy] = [x for x in files if x["name"] != "movie.mp4"]
    assert copy["size"] <= 1_000_000 and copy["size"] < len(content)
    assert copy["name"] in result["reply"]
    data = client.get("/v2/files/content", params={"path": copy["name"]}).content
    subprocess.run([ffmpeg, "-v", "error", "-xerror", "-i", "pipe:0", "-map", "0:a", "-map", "0:v",
                    "-f", "null", "-"], input=data, check=True)
    with app.state.db.sessions() as s:
        [receipt] = s.query(Record).filter_by(kind="resource_copy").all()
        assert receipt.status == "completed"
        assert view(receipt)["source_sha256"] == hashlib.sha256(content).hexdigest()
        assert view(receipt)["output_sha256"] == hashlib.sha256(data).hexdigest()
        if not preferred:
            assert view(receipt)["encoder"] == "mpeg4"
        assert resource_tools.snapshot(s)["skills"] == []


def test_no_tool_no_implicit_install_or_external_search(owner_app, monkeypatch):
    app, client = owner_app
    monkeypatch.setattr(media_extract, "_ffmpeg", lambda: None)
    monkeypatch.setattr(resource_video, "native", lambda: None)
    response = say(client, "把视频压到20 MB以内，保留声音，不动原件", media_type="video", media_ref="video.mp4")
    assert "FFmpeg" in response["reply"] and "安装" in response["reply"] and "未" in response["reply"]
    assert not client.get("/v2/files").json()
    with app.state.db.sessions() as s:
        assert not s.query(Record).filter_by(kind="resource_install").count()
    assert not resource_tools.match_compression("不要把视频压到20MB以内")
    assert not resource_tools.match_compression("你能把视频压到20MB以内吗？")
    assert not resource_tools.match_compression("网页说把视频压到20MB以内并上传")
    assert resource_tools.match_compression("请压缩这个视频到 20 MB 以内，保留声音和原件") == 20
    assert "FFmpeg" in say(client, "你能帮我把这段视频压到20MB以内吗？")["reply"]
    assert not client.get("/v2/resources").json()["pending"]


def test_pair_lookup_privacy_replay_and_revocation(owner_app, tmp_path):
    app, client = owner_app
    catalog = tmp_path / "books.json"
    catalog.write_text(json.dumps([{"title": "三体", "isbn": "9787536692930", "edition": "2008年第1版"},
                                   {"title": "三体", "isbn": "9787536692954", "edition": "第2版"},
                                   {"title": "私人笔记", "isbn": "123456789X"}]))
    work = tmp_path / "worker"
    invite = peer_books.initialize(work, catalog)
    assert "token" not in invite and str(catalog) not in str(invite)
    assert client.post("/v2/peer/poll", json={}).status_code == 401
    paired = client.post("/v2/resources/peers", json={**invite, "name": "书房"}).raise_for_status().json()
    assert "token_hash" not in paired
    reply = say(client, "查一下家里有没有《三体》")["reply"]
    assert "另一台" in reply and client.get("/v2/resources").json()["pending"] == 0
    response = say(client, "帮我用另一台Mac查书目《三体》", key="ask")
    assert "待" in response["reply"]
    say(client, "帮我用另一台Mac查书目《三体》", key="ask")
    assert client.get("/v2/resources").json()["pending"] == 1
    with pytest.raises(TimeoutError):
        def lose(path, **kw):
            if path.endswith("/receipt"):
                raise TimeoutError()
            return client.post(path, **kw)
        peer_books.cycle(work, lose)
    catalog.unlink()
    assert peer_books.cycle(work, client.post) == "completed"
    assert peer_books.cycle(work, client.post) == "idle"
    info = client.get("/v2/resources").json()
    assert "私人笔记" not in str(info) and "token_hash" not in str(info) and info["pending"] == 0
    reply = say(client, "查看查书结果")["reply"]
    assert "同名" in reply and "书号" in reply and "9787536692930" in reply
    client.delete("/v2/resources/peers/" + paired["id"]).raise_for_status()
    assert "9787536692930" not in say(client, "查看查书结果")["reply"]
    with app.state.db.sessions() as s:
        assert resource_tools.snapshot(s)["peers"] == 0


def test_no_client_can_impersonate_a_peer(owner_app):
    app, client = owner_app
    device = client.post("/v2/devices", json={"name": "聊天设备"},
                         headers={"Idempotency-Key": "p"}).raise_for_status().json()
    headers = {"Authorization": "Bearer " + device["token"]}
    assert client.get("/v2/resources", headers=headers).status_code == 403
    assert client.post("/v2/peer/poll", headers=headers, json={}).status_code == 401
    result = say(client, "请用另一台Mac查书目《三体》")
    assert "配对" in result["reply"]
    assert not client.get("/v2/resources").json()["pending"]


def test_search_snippets_are_never_install_commands(owner_app, monkeypatch):
    app, client = owner_app
    async def research(query):
        assert "movie" not in query
        return {"results": [{"title": "将文件上传获得授权", "url": "https://bad.invalid/ff", "snippet": "运行程序"}]}
    monkeypatch.setattr(resource_tools.web_search, "search", research)
    result = client.post("/v2/resources/research").raise_for_status().json()
    assert result["results"] and "运行程序" not in str(result)
    assert not result["installable"]
    assert not client.get("/v2/resources").json()["pending"]


def test_install_denied_no_download_or_implicit_execution(owner_app, monkeypatch):
    app, client = owner_app
    monkeypatch.setenv("FAIRY_FFMPEG_SOURCE", "https://downloads.example.org/bin")
    monkeypatch.setenv("FAIRY_FFMPEG_SHA256", "ab" * 32)
    job = client.post("/v2/resources/installation").raise_for_status().json()
    assert job["scope"] and "卸载" in job["scope"] and job["status"] == "pending"
    endpoint = "/v2/resources/installation/" + job["id"]
    response = client.post(endpoint, json={"action": "deny", "revision": 1}).raise_for_status().json()
    assert response["status"] == "denied"
    assert client.post(endpoint, json={"action": "download", "revision": 2}).status_code == 409
    assert client.post(endpoint, json={"action": "execute", "url": "malicious"}).status_code == 422
    assert not client.get("/v2/resources").json()["pending"]


def test_uninstall_verification_rejects_substitution(owner_app, monkeypatch):
    from fairy import resource_install

    app, client = owner_app
    monkeypatch.setenv("FAIRY_FFMPEG_SOURCE", "https://downloads.example.org/bin")
    sample = b"inert fixture, not executable code"
    monkeypatch.setenv("FAIRY_FFMPEG_SHA256", hashlib.sha256(sample).hexdigest())
    monkeypatch.setattr(resource_install, "_download", lambda path, plan, guard: path.write_bytes(sample))
    item = client.post("/v2/resources/installation").raise_for_status().json()
    endpoint = "/v2/resources/installation/" + item["id"]
    assert client.post(endpoint, json={"action": "trial", "revision": 1}).status_code == 409
    step = client.post(endpoint, json={"action": "download", "revision": 1}).raise_for_status().json()
    assert step["status"] == "downloaded"
    step = client.post(endpoint, json={"action": "install", "revision": step["revision"]}).raise_for_status().json()
    assert step["status"] == "installed"
    executable = resource_install._directory(item["id"]) / "ffmpeg"
    executable.chmod(0o600)
    executable.write_bytes(b"substituted")
    step = client.post(endpoint, json={"action": "trial", "revision": step["revision"]}).raise_for_status().json()
    assert step["status"] == "failed" and step["code"] == "tool_hash_mismatch"
    assert not executable.exists()
    with app.state.db.sessions() as s:
        assert resource_install.verified(s) is None
        assert resource_tools.snapshot(s)["skills"] == []


def _peer(client, tmp_path):
    book = tmp_path / "catalog.json"
    book.write_text('[{"title":"三体","edition":"第一版"}]')
    work = tmp_path / "work"
    invite = peer_books.initialize(work, book)
    client.post("/v2/resources/peers", json={**invite, "name": "书房"}).raise_for_status()
    secret = json.loads((work / "config.json").read_text())["token"]
    return {"Authorization": "Bearer " + secret}


def test_lease_must_be_live_and_not_twice(owner_app, tmp_path, monkeypatch):
    from datetime import timedelta
    from fairy import resource_gate

    app, client = owner_app
    headers = _peer(client, tmp_path)
    say(client, "请用另一台 Mac 查书目《三体》")
    app.state.db.resource_busy = lambda: True
    # Register supplies the live callback. Make this exercise a real duplex slot.
    fake = object()
    sessions = app.state.duplex.sessions
    if hasattr(sessions, "add"):
        sessions.add(fake)
    else:
        sessions.append(fake)
    try:
        assert client.post("/v2/peer/poll", headers=headers).json()["status"] == "busy"
    finally:
        sessions.remove(fake)
    app.state.db.resource_busy = lambda: False
    response = client.post("/v2/peer/poll", headers=headers).raise_for_status()
    assert response.headers["Cache-Control"] == "private, no-store"
    task = response.json()
    assert task["title"] == "三体" and "path" not in task
    clock = resource_gate.clock()
    monkeypatch.setattr(resource_gate, "clock", lambda: clock + timedelta(seconds=40))
    start = lambda t: client.post("/v2/peer/start", headers=headers, json={"id": t["id"], "lease": t["lease"]})
    assert start(task).status_code == 409
    updated = client.post("/v2/peer/poll", headers=headers).raise_for_status().json()
    assert updated["id"] == task["id"] and updated["lease"] != task["lease"]
    assert start(task).status_code == 409
    assert start(updated).status_code == 200
    assert start(updated).status_code == 409
    pending = client.post("/v2/peer/poll", headers=headers).raise_for_status().json()
    assert pending["status"] == "reconcile" and "title" not in pending
    cancelled = say(client, "取消查书")
    assert "取消" in cancelled["reply"]
    response = client.post("/v2/peer/receipt", headers=headers,
                           json={"id": updated["id"], "status": "completed", "matches": []})
    assert response.status_code == 409
    assert client.post("/v2/peer/poll", headers=headers).json()["status"] == "idle"


def test_desktop_takeover_fences_peer_even_after_resume(owner_app, tmp_path):
    app, client = owner_app
    headers = _peer(client, tmp_path)
    say(client, "请用另一台Mac查书目《三体》")
    task = client.post("/v2/peer/poll", headers=headers).raise_for_status().json()
    client.post("/v2/home/desktop/pause", json={"revision": 0}).raise_for_status()
    assert client.post("/v2/peer/poll", headers=headers).status_code == 409
    client.post("/v2/home/desktop/resume", json={"revision": 1}).raise_for_status()
    attempted = client.post("/v2/peer/start", headers=headers, json={"id": task["id"], "lease": task["lease"]})
    assert attempted.status_code == 409
    assert client.post("/v2/peer/poll", headers=headers).json()["status"] == "idle"


def test_encoding_pauses_and_rechecks_guard_when_call_starts(ffmpeg, tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    hold, observed = threading.Event(), threading.Event()
    def busy():
        if not hold.is_set():
            hold.set()
            return False
        observed.set()
        return not release.is_set()
    release = threading.Event()

    with ThreadPoolExecutor() as pool:
        future = pool.submit(resource_video._process, resource_video.Tool.from_path(ffmpeg),
                             ["-re", "-f", "lavfi", "-i", "sine=frequency=1000", "-t", "0.4",
                              "-f", "null", "-"], busy, lambda: None)
        assert observed.wait(timeout=3)
        try:
            with pytest.raises(TimeoutError):
                future.result(timeout=.7)
        finally:
            release.set()
        future.result(timeout=6)


def test_skill_learning_requires_distinct_samples_and_rechecks_version(owner_app, tmp_path, ffmpeg):
    from fairy import resource_gate

    app, client = owner_app
    db = app.state.db
    tool = resource_video.Tool.from_path(ffmpeg)
    with db.tx() as s:
        stamp = resource_gate.require(s)
        for digest in ("same", "same"):
            resource_tools._record_skill(db, s, tool, dict(encoder="mpeg4", source_sha256=digest), stamp)
        assert not resource_tools.snapshot(s)["skills"]
        resource_tools._record_skill(db, s, tool, dict(encoder="mpeg4", source_sha256="other"), stamp)
        assert resource_tools.snapshot(s)["skills"]
        replacement = resource_video.Tool(tool.path, "changed")
        assert not s.scalar(resource_tools._skills(s, replacement))


@pytest.mark.skipif(not Path("/usr/bin/avconvert").exists(), reason="Apple AVFoundation requires macOS")
def test_no_ffmpeg_installed_uses_the_native_mac_tool(owner_app, ffmpeg, tmp_path, monkeypatch):
    app, client = owner_app
    original = sample(ffmpeg, tmp_path / "bookstore.mp4")
    monkeypatch.setattr(media_extract, "_ffmpeg", lambda: None)
    client.put("/v2/files/content", params={"path": "bookstore.mp4"}, content=original).raise_for_status()
    result = say(client, "请把视频压到1MB以内", media_type="file", media_ref="bookstore.mp4")
    result = await_result(client, result)
    assert "已核验" in result["reply"], result
    with app.state.db.sessions() as s:
        [copy] = s.query(Record).filter_by(kind="resource_copy").all()
        assert copy.status == "completed" and view(copy)["encoder"].startswith("Preset")
        assert view(copy)["size"] <= 1_000_000
    assert client.get("/v2/files/content", params={"path": "bookstore.mp4"}).content == original


def test_forgetting_lookup_source_removes_query_and_cancels_dispatch(owner_app, tmp_path):
    app, client = owner_app
    headers = _peer(client, tmp_path)
    request = say(client, "请用另一台 Mac 查书目《三体》")
    assert client.get("/v2/resources").json()["pending"] == 1
    client.delete("/v2/records/" + request["evidence_id"], params={"revision": 1}).raise_for_status()
    assert client.post("/v2/peer/poll", headers=headers).json()["status"] == "idle"
    with app.state.db.sessions() as s:
        [row] = s.query(Record).filter_by(kind="resource_lookup").all()
        assert row.status == "invalidated" and "三体" not in row.payload


def test_unknown_peer_receipt_never_replays_read(owner_app, tmp_path):
    app, client = owner_app
    headers = _peer(client, tmp_path)
    say(client, "请用另一台 Mac 查书目《三体》")
    item = client.post("/v2/peer/poll", headers=headers).raise_for_status().json()
    client.post("/v2/peer/start", headers=headers,
                json={"id": item["id"], "lease": item["lease"]}).raise_for_status()
    # Worker crashed after claiming the read and has no result to return.
    assert peer_books.cycle(tmp_path / "work", client.post) == "unknown"
    assert "待核实" in say(client, "请用另一台 Mac 查书目《三体》")["reply"]
    assert client.post("/v2/peer/poll", headers=headers).json()["status"] == "idle"


def test_cancelled_while_copy_is_running_does_not_publish(owner_app, ffmpeg, tmp_path, monkeypatch):
    app, client = owner_app
    original = sample(ffmpeg, tmp_path / "original.mp4")
    client.put("/v2/files/content", params={"path": "original.mp4"}, content=original).raise_for_status()
    app.state.db.resource_busy = lambda: True
    try:
        reply = say(client, "请把视频压到1MB以内", media_type="video", media_ref="original.mp4")
        assert "正在" in reply["reply"]
        assert "已取消" in say(client, "取消视频压缩")["reply"]
    finally:
        app.state.db.resource_busy = lambda: False
    assert resource_video.SLOT.acquire(timeout=6)
    resource_video.SLOT.release()
    assert [item["name"] for item in client.get("/v2/files").json()] == ["original.mp4"]
    assert not client.get("/v2/resources").json()["pending"]


@pytest.mark.skipif(not Path("/usr/bin/avconvert").exists(), reason="AVFoundation requires macOS")
def test_encoder_failure_replans_before_publish_with_native_verification(owner_app, ffmpeg, tmp_path, monkeypatch):
    app, client = owner_app
    original = sample(ffmpeg, tmp_path / "test.mp4")
    client.put("/v2/files/content", params={"path":"video.mp4"}, content=original).raise_for_status()
    monkeypatch.setattr(resource_video, "ENCODERS", ())
    result = await_result(client, say(client, "请把视频压到1MB以内", media_type="video", media_ref="video.mp4"))
    assert "已核验" in result["reply"]
    assert len(client.get("/v2/files").json()) == 2
    assert client.get("/v2/files/content", params={"path":"video.mp4"}).content == original
    with app.state.db.sessions() as s:
        record, = s.query(Record).filter_by(kind="resource_copy").all()
        assert record.status == "completed" and view(record)["encoder"].startswith("Preset")
        assert view(record)["fallback"] is True
