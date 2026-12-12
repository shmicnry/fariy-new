"""A shelf upload belongs to the home and space policies that accepted its first byte."""

import os
import stat
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fairy.home_storage import FairyHome
from fastapi import Request

from tests.test_home import setup

ROOT = "/v2/home"


def test_stop_then_restart_while_streaming_does_not_restore_upload(owner_app, monkeypatch):
    app, client = owner_app
    setup(client)
    stream = Request.stream

    async def interrupted(request):
        async for chunk in stream(request):
            yield chunk
            if chunk and request.url.path.endswith("/shelf/read"):
                app.state.home.stop()
                setup(client)

    monkeypatch.setattr(Request, "stream", interrupted)
    response = client.post(ROOT + "/shelf/read?filename=old.txt", content=b"old grant")
    assert response.status_code == 409 and response.json()["detail"] == "home_stopped"
    assert not list((app.state.home.storage.root / "书房").iterdir())


@pytest.mark.parametrize(
    "kind,name,folder,change",
    [
        ("video", "clip.mp4", "视频", "home"),
        ("music", "tune.wav", "音乐", "space"),
        ("read", "paper.md", "书房", "none"),
    ],
)
def test_fsync_outside_owner_lock_then_check_both_revisions_before_publish(
    owner_app,
    monkeypatch,
    kind,
    name,
    folder,
    change,
):
    app, client = owner_app
    setup(client)
    storage = app.state.home.storage
    directory = storage.root / folder / "工作空间"
    data = b"only a complete private file may be published"
    ready, proceed = Event(), Event()
    original = os.fsync

    def hold(fd):
        original(fd)
        if os.fstat(fd).st_size == len(data):
            ready.set()
            assert proceed.wait(8)

    monkeypatch.setattr(os, "fsync", hold)

    def change_settings():
        if change == "home":
            app.state.home.stop()
            setup(client)
        else:
            # Changing another space does not revoke this upload.
            space = "work" if change == "space" else "research"
            path = ROOT + "/spaces/" + space
            for revision, tools in enumerate(([], ["import"])):
                client.put(
                    path, json={"revision": revision, "tools": tools, "goal": "测试"}
                ).raise_for_status()

    with ThreadPoolExecutor(max_workers=2) as pool:
        saving = pool.submit(
            client.post, ROOT + f"/shelf/{kind}?space=work&filename={name}", content=data
        )
        try:
            assert ready.wait(5)
            (hidden,) = list(directory.iterdir())
            assert hidden.name.startswith(".") and hidden.read_bytes() == data
            assert stat.S_IMODE(hidden.stat().st_mode) == 0o600
            assert storage.discover_sources(space="work") == []
            pool.submit(change_settings).result(timeout=4)
        finally:
            proceed.set()
        response = saving.result(timeout=5)
    if change == "none":
        assert response.status_code == 200
        assert list(directory.iterdir()) == [directory / name]
        assert (directory / name).read_bytes() == data
    else:
        assert response.status_code == 409
        assert response.json()["detail"] == (
            "home_stopped" if change == "home" else "home_space_changed"
        )
        assert not list(directory.iterdir())


def test_publication_rechecks_directory_and_never_overwrites_a_new_file(tmp_path, monkeypatch):
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    storage = FairyHome(tmp_path)
    folder = storage.root / "书房"
    original = tmp_path / "moved"
    with pytest.raises(ValueError, match="home_source_unavailable"):
        with storage.stage_source("read", "draft.txt", b"not accepted") as publish:
            folder.rename(original)
            folder.mkdir()
            publish()
    assert not list(original.iterdir()) and not list(folder.iterdir())
    with pytest.raises(ValueError, match="home_source_exists"):
        with storage.stage_source("read", "draft.txt", b"not accepted") as publish:
            (folder / "draft.txt").write_text("original")
            publish()
    assert list(folder.iterdir()) == [folder / "draft.txt"]
    assert (folder / "draft.txt").read_text() == "original"


def test_staging_rejects_replaced_temporary_and_withdraws_failed_commit(tmp_path, monkeypatch):
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    storage = FairyHome(tmp_path)
    folder = storage.root / "书房"
    with pytest.raises(ValueError, match="home_source_unavailable"):
        with storage.stage_source("read", "owner.txt", b"draft") as publish:
            (temporary,) = folder.iterdir()
            temporary.unlink()
            temporary.write_bytes(b"other")
            publish()
    assert not list(folder.iterdir())
    with pytest.raises(RuntimeError, match="commit failed"):
        with storage.stage_source("read", "owner.txt", b"draft") as publish:
            item = publish()
            # The next owner transaction must see a regular private file immediately.
            assert storage.discover_sources() == [item]
            assert storage.read_source(item["path"]) == b"draft"
            raise RuntimeError("commit failed")
    assert not list(folder.iterdir())
