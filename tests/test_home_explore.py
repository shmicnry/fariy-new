"""Opt-in exploration uses synthetic files and stubbed public pages only."""

import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from fairy import home_library, media_extract
from fairy.home_storage import FairyHome
from fairy.store import Record, view
from fastapi import HTTPException
from sqlalchemy import select

from tests.test_home import NOON, setup
from tests.test_media_extract import wav_bytes


@pytest.fixture
def shelf(tmp_path, monkeypatch):
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    return FairyHome(tmp_path)


def test_audio_knowledge_uses_actual_spans_without_boilerplate(shelf, monkeypatch):
    transcript = (
        "[00:00:00.000 --> 00:00:01.120]  第一声铃响。\n"
        "[00:00:01.120 --> 00:00:02.000]  [MUSIC]\n"
        "[00:00:02.310 --> 00:00:03.850]  揭晓最后的谜底。"
    )
    monkeypatch.setattr(media_extract, "_listen", lambda _: (transcript, ""))
    source = shelf.save_source("music", "游戏录音.wav", wav_bytes(seconds=4))
    result = home_library.extract_source(shelf, source)
    assert result["text"] == "第一声铃响。\n揭晓最后的谜底。"
    one, two = result["segments"]
    assert "00:00:00.000" in one["label"] and "00:00:01.120" in one["label"]
    assert "00:00:02.310" in two["label"] and "00:00:03.850" in two["label"]
    assert result["text"][two["start"] : two["end"]] == "揭晓最后的谜底。"


@pytest.mark.parametrize(
    "transcript",
    [
        "[00:00:01.000 --> 00:00:02.000] [BLANK_AUDIO]",
        "[00:00:00.000 --> 00:00:01.000] (音乐)",
        "♪ ♫ ...",
    ],
)
def test_metadata_or_silence_is_not_knowledge(shelf, monkeypatch, transcript):
    source = shelf.save_source("music", "安静.wav", wav_bytes())
    monkeypatch.setattr(media_extract, "_listen", lambda _: (transcript, ""))
    with pytest.raises(HTTPException, match="no_media_evidence"):
        home_library.extract_source(shelf, source)


def test_video_keeps_frame_presentation_time_and_speech_as_separate_citations(
    shelf, tmp_path, monkeypatch
):
    exe = media_extract._ffmpeg()
    if not exe:
        pytest.skip("FFmpeg unavailable")
    movie = tmp_path / "fixture.mp4"
    # With 3 fps the first requested sample (0.5s) is actually decoded at 0.667s.
    subprocess.run(
        [
            exe,
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:r=3:d=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=550:duration=4",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(movie),
        ],
        check=True,
        timeout=10,
    )
    monkeypatch.setattr(media_extract, "extract_image", lambda *a, **k: {"text": "海鸟迁徙"})
    monkeypatch.setattr(
        media_extract, "_listen", lambda _: ("[00:00:01.500 --> 00:00:02.250] 沿海岸向南飞。", "")
    )
    source = shelf.save_source("video", "迁徙.mp4", movie.read_bytes())
    result = home_library.extract_source(shelf, source)
    fragments = {p["label"]: result["text"][p["start"] : p["end"]] for p in result["segments"]}
    assert any("00:00:00.667" in k and v == "海鸟迁徙" for k, v in fragments.items())
    assert any("00:00:01.500" in k and v == "沿海岸向南飞。" for k, v in fragments.items())
    assert "视频约" not in result["text"] and "取样时间" not in result["text"]


def test_shelf_exploration_advances_and_skips_withdrawn_and_unsupported(owner_app):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    assert explore_next(home, current=NOON) is None
    setup(client, autonomous=True, activities=["read"])
    home.storage.save_source("read", "01.epub", b"unsupported")
    home.storage.save_source("read", "02.txt", "红杉的叶片呈条形。".encode())
    home.storage.save_source("read", "03.txt", "年轮记录树木的生长。".encode())
    assert explore_next(home, current=NOON) is None
    setup(client, auto_learn=True, autonomous=True, activities=["read"])
    assert explore_next(home, current=NOON - timedelta(hours=11)) is None
    assert explore_next(home, current=NOON, activity="music") is None
    first = explore_next(home, current=NOON)
    assert first["status"] == "completed" and first["verification"] == "source_indexed"
    assert first["action"] == "explore" and first["autonomous"]
    assert first["source_ids"] == [home.lookup("红杉")["results"][0]["id"]]
    assert explore_next(home, current=NOON + timedelta(minutes=5)) is None
    client.delete("/v2/home/knowledge/" + first["source_ids"][0]).raise_for_status()
    second = explore_next(home, current=NOON + timedelta(hours=1))
    assert second["source_ids"] == [home.lookup("年轮")["results"][0]["id"]]
    assert home.lookup("红杉")["results"] == []
    # Already indexed or withdrawn sources never get a new automatic version.
    assert second["source"] != first["source"]
    assert len(home.status()["knowledge"]) == 1


def test_shelf_media_uses_local_extraction_and_shared_budget(owner_app, monkeypatch):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(
        client,
        autonomous=True,
        auto_learn=True,
        daily_limit=1,
        activities=["read", "music", "game"],
        interests={"read": 0},
        desktop_enabled=False,
    )
    home.storage.save_source("read", "跳过.txt", "读物内容".encode())
    home.storage.save_source("music", "讲座.wav", wav_bytes())
    monkeypatch.setattr(
        media_extract, "_listen", lambda _: ("[00:00:00.000 --> 00:00:00.800] 黑尾鸥回来了。", "")
    )
    receipt = explore_next(home, current=NOON)
    assert receipt["activity"] == "music" and receipt["status"] == "completed"
    (hit,) = home.lookup("黑尾鸥")["results"]
    assert hit["quote"] == "黑尾鸥回来了。" and "00:00:00.800" in hit["location"]
    # The regular autonomous action loop shares this budget. The queue has its own work.
    assert home.run(current=NOON + timedelta(hours=2)) is None
    home.storage.save_source("music", "另一段录音.wav", wav_bytes(seconds=2))
    assert explore_next(home, current=NOON + timedelta(hours=2)) is None
    assert explore_next(home, current=NOON + timedelta(days=1))["status"] == "completed"


def test_exploration_queues_learning_once_and_never_restores_revoked_source(owner_app):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    home.storage.save_source("read", "山谷.txt", "山谷的北麓生长着一片樟树林。".encode())
    first = explore_next(home, current=NOON)
    (knowledge_id,) = first["source_ids"]
    tasks = select(Record).where(Record.kind == "home_task", Record.scope == "owner")
    with home.db.sessions() as s:
        (task,) = [view(row) for row in s.scalars(tasks)]
        assert task["kind"] == "learn" and task["space"] == "life"
        assert task["status"] == "queued" and task["knowledge_id"] == knowledge_id
    assert explore_next(home, current=NOON + timedelta(hours=1)) is None
    client.delete("/v2/home/knowledge/" + knowledge_id).raise_for_status()
    assert explore_next(home, current=NOON + timedelta(hours=2)) is None
    with home.db.sessions() as s:
        assert [row.id for row in s.scalars(tasks)] == [task["id"]]
    assert home.lookup("樟树")["results"] == []


def test_index_and_learning_roll_back_together_if_queue_rejects_source(owner_app, monkeypatch):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    home.storage.save_source("read", "山谷.txt", "这里生长着一片黄槐。".encode())

    def blocked(*args):
        raise HTTPException(409, "home_stopped")

    monkeypatch.setattr("fairy.home_tasks.enqueue_learning", blocked)
    assert explore_next(home, current=NOON)["status"] == "cancelled"
    assert home.status()["knowledge"] == [] and home.lookup("黄槐")["results"] == []


@pytest.mark.parametrize("invalidate", ["stop", "withdrawn", "changed"])
def test_changes_during_extraction_fence_commit(owner_app, monkeypatch, invalidate):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    item = home.storage.save_source("read", "book.txt", "提取后撤回".encode())
    (key,) = home._sources()
    original = home_library.extract_source

    def change(storage, source):
        result = original(storage, source)
        if invalidate == "stop":
            home.stop()
        elif invalidate == "changed":
            Path(item["path"]).write_text("其他内容")
        else:
            with home.db.tx() as session:
                record = home_library.put(home.db, session, "book", result["text"], source_key=key)
                home_library.revoke(session, session.get(Record, record["id"]))
        return result

    monkeypatch.setattr(home_library, "extract_source", change)
    receipt = explore_next(home, current=NOON)
    assert receipt["status"] in ("blocked", "cancelled")
    assert not home.status()["knowledge"] and "source_ids" not in receipt


@pytest.mark.parametrize("reason", ["home_source_unavailable", "resource_low", "no_media_evidence"])
def test_failed_exploration_creates_one_help_request_and_no_fake_content(
    owner_app, monkeypatch, reason
):
    from fairy import home_explore

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["music"])
    if reason != "home_source_unavailable":
        home.storage.save_source("music", "录音.wav", wav_bytes())
    if reason == "resource_low":
        monkeypatch.setattr(home_explore, "resources", lambda root: {"memory_mib": 0, "free_mib": 500})
    monkeypatch.setattr(media_extract, "_listen", lambda _: ("[BLANK_AUDIO]", ""))
    receipt = home_explore.explore_next(home, current=NOON)
    assert receipt["status"] == "blocked" and receipt["verification"] == reason
    assert home_explore.explore_next(home, current=NOON + timedelta(hours=2)) is None
    (issue,) = home.status()["help"]
    assert issue["code"] == reason and not home.status()["knowledge"]


@pytest.mark.parametrize(
    ("url", "body", "code"),
    [
        ("https://www.douyin.com/video/123?token=hidden", "", "public_https_url_required"),
        ("https://evil.example/video/123", "", "public_https_url_required"),
        ("https://www.douyin.com/video/123", "登录后查看更多内容", "login_required"),
        (
            "https://www.douyin.com/note/456",
            "请开启 JavaScript 后使用本服务",
            "public_article_unavailable",
        ),
        ("https://v.douyin.com/Abcd3/", "", "public_article_unavailable"),
        (
            "https://v.douyin.com/Abcd3/",
            "即将跳转到作品页面，若未自动跳转，请点击下方按钮继续访问。",
            "public_article_unavailable",
        ),
        (
            "https://v.douyin.com/Abcd3/",
            "打开抖音，观看精彩视频，寻找更多合你心意的短视频。",
            "public_article_unavailable",
        ),
    ],
)
def test_public_douyin_requires_supported_page_body(owner_app, monkeypatch, url, body, code):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["douyin"])
    calls = []

    def offline(address):
        calls.append(address)
        if not body:
            raise ValueError("link_http_status_302")
        return body

    monkeypatch.setattr("fairy.link_fetch.fetch_text", offline)
    result = explore_next(home, current=NOON, url=url)
    assert result["status"] == "blocked" and result["verification"] == code
    assert calls == ([] if code == "public_https_url_required" else [url])
    assert not home.status()["knowledge"]
    assert "hidden" not in str(result) and url not in str(result)


def test_public_douyin_ingests_text_once_and_honors_host_policy(owner_app, monkeypatch):
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["douyin"])
    client.put(
        "/v2/config", json={"revision": 0, "source_allowed_hosts": ["www.douyin.com"]}
    ).raise_for_status()
    url = "https://www.douyin.com/video/123"
    calls = []

    def offline(address):
        calls.append(address)
        return "海鸟观察日记\n当地的红嘴鸥会在冬季聚集在河口寻找食物，春季沿着海岸向北迁移。"

    monkeypatch.setattr("fairy.link_fetch.fetch_text", offline)
    record = explore_next(home, url=url, current=NOON)
    assert record["status"] == "completed" and record["activity"] == "douyin"
    assert "视频播放" not in record["summary"] and "文字" in record["summary"]
    assert home.lookup("红嘴鸥")["results"][0]["id"] == record["source_ids"][0]
    assert explore_next(home, url=url, current=NOON + timedelta(hours=1)) is None
    client.delete("/v2/home/knowledge/" + record["source_ids"][0]).raise_for_status()
    assert explore_next(home, url=url + "/", current=NOON + timedelta(hours=1)) is None
    blocked = explore_next(home, url="https://v.douyin.com/test/", current=NOON + timedelta(hours=2))
    assert blocked["verification"] == "source_host_not_allowed"
    assert calls == [url]


@pytest.mark.parametrize("tools", [["import", "search"], ["learn", "search"]])
def test_both_life_tools_required_before_any_file_discovery(owner_app, monkeypatch, tools):
    from fairy.home_explore import explore_next
    from fairy.home_spaces import Policy, configure

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    with home.db.tx() as s:
        configure(home.db, s, "life", Policy(revision=0, goal="测试权限", tools=tools))
    monkeypatch.setattr(home, "_sources", lambda: pytest.fail("No discovery without both tools"))
    assert explore_next(home, current=NOON) is None


def test_life_space_only_and_policy_rechecked_after_extraction(owner_app, monkeypatch):
    from fairy.home_explore import explore_next
    from fairy.home_spaces import Policy, configure

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    home.storage.save_source("read", "00.txt", "工作文稿".encode(), space="work")
    home.storage.save_source("read", "01.txt", "生活文稿".encode())
    original = home_library.extract_source

    def disable(storage, source):
        assert source["title"] == "01"
        result = original(storage, source)
        with home.db.tx() as s:
            configure(
                home.db, s, "life", Policy(revision=0, goal="暂停学习", tools=["import", "search"])
            )
        return result

    monkeypatch.setattr(home_library, "extract_source", disable)
    assert explore_next(home, current=NOON)["status"] == "cancelled"
    assert not home.status()["knowledge"]


def test_cancelled_task_during_extraction_cannot_index_or_request_help(owner_app, monkeypatch):
    from datetime import UTC, datetime

    from fairy.home import _change
    from fairy.home_explore import explore_next
    from fairy.home_tasks import HomeTaskInput, enqueue

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    home.storage.save_source("read", "book.txt", "暂停后不应收录".encode())
    queued = enqueue(home, HomeTaskInput(kind="explore", activity="read"), "pause-exploration-test")
    with home.db.tx() as s:
        row = s.get(Record, queued["id"])
        _change(row, "running", lease_until=(datetime.now(UTC) + timedelta(minutes=2)).isoformat())
        task = view(row)
    original = home_library.extract_source

    def pause(storage, source):
        result = original(storage, source)
        with home.db.tx() as s:
            _change(s.get(Record, task["id"]), "paused")
        return result

    monkeypatch.setattr(home_library, "extract_source", pause)
    receipt = explore_next(home, activity="read", current=NOON, task=task)
    assert receipt["status"] == "cancelled"
    assert not home.status()["knowledge"] and not home.status()["help"]
    with pytest.raises(HTTPException, match="task_interrupted"):
        explore_next(home, activity="read", current=NOON + timedelta(hours=1), task=task)


@pytest.mark.parametrize(
    ("location", "target"),
    [
        ("https://www.douyin.com/video/1357?share_token=discard", "https://www.douyin.com/video/1357"),
        ("https://www.iesdouyin.com/share/video/1357/?ignored=1", "https://www.douyin.com/video/1357"),
        ("https://v.douyin.com/Again/", None),
        ("https://unrelated.example/video/1357", None),
    ],
)
def test_short_link_resolves_once_to_an_approved_public_post(owner_app, monkeypatch, location, target):
    from unittest.mock import Mock

    from fairy import link_fetch
    from fairy.home_explore import explore_next

    app, client = owner_app
    home = app.state.home
    setup(client, autonomous=True, auto_learn=True, activities=["douyin"])
    calls = []

    def connect(host, ip):
        calls.append(host)
        conn = Mock()
        response = conn.getresponse.return_value
        if host == "v.douyin.com":
            response.status = 302
            response.getheader.return_value = location
        else:
            response.status = 200
            response.getheader.side_effect = lambda key, default="": (
                "text/plain" if key == "Content-Type" else default
            )
            response.read1.side_effect = [
                "候鸟每年秋天都会飞到温暖的南方越冬，春天会迁回北方。".encode(),
                b"",
            ]
        conn.request.side_effect = lambda method, path, headers: calls.append(path)
        return conn

    monkeypatch.setattr(link_fetch, "public_addresses", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(link_fetch, "PinnedHTTPS", connect)
    result = explore_next(home, current=NOON, url="https://v.douyin.com/ABC/")
    if not target:
        assert calls == ["v.douyin.com", "/ABC/"] and result["status"] == "blocked"
        return
    assert calls == ["v.douyin.com", "/ABC/", "www.douyin.com", "/video/1357"]
    assert result["status"] == "completed"
    (rid,) = result["source_ids"]
    assert client.get("/v2/home/knowledge/" + rid).json()["url"] == target
    client.delete("/v2/home/knowledge/" + rid).raise_for_status()
    assert explore_next(home, current=NOON + timedelta(hours=2), url=target) is None
