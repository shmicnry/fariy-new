"""Public Douyin shares in owner chat, with no real URLs fetched or knowledge imported."""

import json
from uuid import uuid4

import pytest

from fairy import link_fetch
from fairy.models import ModelRouter
from tests.test_home import setup

SHORT = "https://v.douyin.com/Ab-Z_9/"
PAGE = "https://www.douyin.com/video/123"
SHARE = f"3.82 复制打开抖音，看看【某位作者的作品】联动「星光与海浪」... {SHORT} 05/25 :1pm X@m.qR GvF:/ "
QUESTION = "你能看到这个抖音吗，你觉得咋样"


def send(client, words, key=None, stream=False):
    response = client.post(
        "/v2/turns" + ("/stream" if stream else ""),
        json={"text": words, "routing": "local_only"},
        headers={"Idempotency-Key": key or str(uuid4())},
    ).raise_for_status()
    return json.loads(response.text.splitlines()[-1])["turn"] if stream else response.json()


@pytest.fixture
def chat(owner_app, monkeypatch):
    app, client = owner_app
    setup(client, activities=["douyin"])
    fetched, summaries = [], []

    def fetch(url):
        fetched.append(url)
        if url == SHORT:
            raise link_fetch.RedirectDenied(302, "https://www.iesdouyin.com/share/video/123/?private=discard")
        assert url == PAGE
        return "作者在海边收集了许多不同的贝壳，再按大小和颜色把它们排成了星星的形状。"

    async def summarize(router, question, hits):
        summaries.append((question, hits))
        return "把海边的贝壳拼成天上的星星，这个构思很有趣。", [0]

    monkeypatch.setattr(link_fetch, "fetch_text", fetch)
    monkeypatch.setattr(ModelRouter, "summarize_search", summarize)
    return app, client, fetched, summaries


def test_share_uses_public_text_only_and_retries_once(chat):
    app, client, fetched, summaries = chat
    first = send(client, SHARE + QUESTION, "same", stream=True)
    assert first["model_route"]["provider"] == "douyin"
    assert first["model_route"]["cloud_used"] is False
    assert first["model_route"]["douyin_status"] == "page_text"
    assert "贝壳" in first["reply"] and "文字" in first["reply"] and "音视频" in first["reply"]
    assert send(client, SHARE + QUESTION, "same")["id"] == first["id"]
    assert fetched == [SHORT, PAGE]
    assert len(summaries) == 1 and "贝壳" in str(summaries)
    for private in ("X@m.qR", "private", "某位作者", SHORT, QUESTION):
        assert private not in str(summaries) and private not in str(first["model_route"])
    assert not app.state.service.list("home_knowledge") and not app.state.service.list("home_activity")


@pytest.mark.parametrize(("content", "status"), [
    ("请先登录后查看这条作品和更多评论以及作者的个人资料", "login_required"),
    ("请开启 JavaScript 并完成安全验证才能继续访问", "unavailable"),
    ("", "unavailable"),
])
def test_unreadable_page_is_honest_about_caption_only(chat, monkeypatch, content, status):
    _, client, _, summaries = chat
    def fetch(url):
        if not content:
            raise ValueError("invalid_link_text")
        return content

    monkeypatch.setattr(link_fetch, "fetch_text", fetch)
    turn = send(client, SHARE + QUESTION)
    assert turn["model_route"]["douyin_status"] == status
    assert "分享文案" in turn["reply"] and "原视频" in turn["reply"]
    assert ("登录" in turn["reply"]) is (status == "login_required")
    assert "星光与海浪" in str(summaries) and "X@m.qR" not in str(summaries)
    assert "登录后查看" not in str(summaries) and "JavaScript" not in str(summaries)


def test_share_ignores_passive_text_quotes_negation_and_malformed_links(chat):
    _, client, fetched, summaries = chat
    for words in (SHARE, SHORT, "不要打开，" + SHARE + QUESTION, "她问：" + SHARE + QUESTION,
                  f"翻译：帮我看看 {SHORT}", f"看一下 {SHORT}?secret=1", f"帮我看看 {SHORT} {PAGE}",
                  "帮我看看 https://v.douyin.com.evil.example/abc/", f"请不要联网 {SHORT} 帮我总结",
                  f"帮我看看 https://example.org/?q={SHORT}", f"帮我看看 {SHORT}extra/path"):
        send(client, words)
    assert not fetched and not summaries


def test_chat_checks_host_policy_on_each_hop_and_denies_hidden_pages(chat):
    _, client, fetched, summaries = chat
    client.put("/v2/config", json={"revision": 0, "source_allowed_hosts": ["v.douyin.com"]}).raise_for_status()
    result = send(client, f"帮我看看 {SHORT}")
    assert result["model_route"]["douyin_status"] == "not_allowed" and fetched == [SHORT]
    assert "来源" in result["reply"] and not summaries
    result = send(client, f"帮我看看 {PAGE}")
    assert result["model_route"]["douyin_status"] == "not_allowed" and fetched == [SHORT]


def test_disabled_or_paired_device_never_fetches(chat):
    _, client, fetched, summaries = chat
    setup(client, activities=["read"])
    result = send(client, SHARE + QUESTION)
    assert result["model_route"]["douyin_status"] == "not_allowed"
    setup(client, activities=["douyin"])
    paired = client.post("/v2/devices", json={"name": "test"}, headers={"Idempotency-Key": "pair"}).json()
    client.headers["Authorization"] = "Bearer " + paired["token"]
    send(client, SHARE + QUESTION)
    assert not fetched and not summaries


def test_unsafe_redirects_and_unsupported_model_claims_are_not_shown(chat, monkeypatch):
    _, client, _, _ = chat
    attempts = []

    def redirect(url):
        attempts.append(url)
        raise link_fetch.RedirectDenied(302, "https://evil.example/video/123")

    async def ungrounded(*args):
        return "我看完了视频，听到了歌声。", [0]

    monkeypatch.setattr(link_fetch, "fetch_text", redirect)
    monkeypatch.setattr(ModelRouter, "summarize_search", ungrounded)
    turn = send(client, SHARE + QUESTION)
    assert attempts == [SHORT] and turn["model_route"]["douyin_status"] == "unavailable"
    assert "看完了" not in turn["reply"] and "听到了" not in turn["reply"]
    assert "evil.example" not in turn["reply"] and "原视频" in turn["reply"]


def test_post_is_not_evidence_for_later_model_turns(chat):
    app, client, _, _ = chat
    turn = send(client, SHARE + QUESTION)
    context, snapshot = app.state.service.model_context("另一个问题", recalled=[])
    assert turn["id"] not in snapshot
    assert SHORT not in str(context) and "贝壳" not in str(context)


def test_local_summary_failure_still_explains_the_evidence(chat, monkeypatch):
    _, client, _, _ = chat

    async def failed(*args):
        return None

    monkeypatch.setattr(ModelRouter, "summarize_search", failed)
    turn = send(client, PAGE + " 总结一下")
    assert "没能" in turn["reply"] and "原视频" in turn["reply"]
    assert turn["model_route"]["douyin_status"] == "page_text"


def test_late_redirect_cannot_start_another_request(chat, monkeypatch):
    from fairy import chat_douyin
    from types import SimpleNamespace

    _, client, _, _ = chat
    calls = []

    clock = SimpleNamespace(monotonic=lambda: 0)

    def slow(url):
        calls.append(url)
        clock.monotonic = lambda: 20
        raise link_fetch.RedirectDenied(302, PAGE)

    monkeypatch.setattr(link_fetch, "fetch_text", slow)
    monkeypatch.setattr(chat_douyin, "time", clock)
    turn = send(client, f"{SHORT} 帮我看一下")
    assert turn["model_route"]["douyin_status"] == "unavailable"
    assert calls == [SHORT]


def desktop(client, allowed=True):
    setup(client, activities=["douyin", "desktop"], desktop_enabled=True)
    client.put("/v2/config", json={"revision": 0, "mac_execute": True,
                                   "mac_allowed_apps": ["Google Chrome" if allowed else "Safari"]}).raise_for_status()


@pytest.mark.parametrize("kind", ["frame", "cover"])
def test_visual_preview_is_local_only_after_official_mapping(chat, monkeypatch, kind):
    from fairy import douyin_vision
    _, client, fetched, summaries = chat
    desktop(client)
    viewed = []

    def capture(url):
        viewed.append(url)
        return kind, "encoded_image"

    async def local(router, url, timeout, body):
        assert url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:")
        assert body["messages"][-1]["images"] == ["encoded_image"]
        assert "某位作者" not in str(body) and SHORT not in str(body) and PAGE not in str(body)
        return {"message": {"content": "蓝色背景中有一颗金色星星，颜色对比很鲜明。"}}

    monkeypatch.setattr(douyin_vision, "capture", capture)
    monkeypatch.setattr(ModelRouter, "_json", local)
    first = send(client, SHARE, "a1", stream=True)
    route = first["model_route"]
    assert route["browser_status"] == kind and route["cloud_used"] is False
    assert "金色星星" in first["reply"] and ("封面" if kind == "cover" else "一帧") in first["reply"]
    assert "encoded_image" not in str(first)
    assert send(client, SHARE, "a1")["id"] == first["id"] and viewed == [PAGE] and not summaries
    assert fetched == [SHORT, PAGE]


def test_browser_respects_policy_passive_shares_and_login(chat, monkeypatch):
    from fairy import douyin_vision
    _, client, fetched, _ = chat
    desktop(client, allowed=False)
    monkeypatch.setattr(douyin_vision, "capture", lambda *_: pytest.fail("browser disabled"))
    send(client, SHARE)
    assert not fetched
    assert "文字" in send(client, SHARE + QUESTION)["reply"]
    client.put("/v2/config", json={"revision": 1, "mac_execute": True,
                                   "mac_allowed_apps": ["Google Chrome"]}).raise_for_status()
    for words in ("不要打开 " + SHORT, "不要看，" + SHARE, "她说：" + SHARE):
        send(client, words)
    assert fetched == [SHORT, PAGE]
    for message in ("登录后查看", "请完成安全验证"):
        monkeypatch.setattr(link_fetch, "fetch_text", lambda url: message)
        assert "星星" not in send(client, PAGE)["reply"]


def test_browser_uses_dynamic_page_but_stops_at_verification(chat, monkeypatch):
    from fairy import douyin_vision
    _, client, _, _ = chat
    desktop(client)
    def fetch(url):
        if url == SHORT:
            raise link_fetch.RedirectDenied(302, PAGE)
        raise ValueError("invalid_link_text")
    monkeypatch.setattr(link_fetch, "fetch_text", fetch)
    monkeypatch.setattr(douyin_vision, "capture", lambda target: ("verification", None))
    first = send(client, SHARE + QUESTION)
    assert first["model_route"]["browser_status"] == "verification"
    assert "验证" in first["reply"] and "文案" in first["reply"] and "看到了" not in first["reply"]


def test_visual_revocation_prevents_inference(chat, monkeypatch):
    from fairy import douyin_vision
    _, client, _, _ = chat
    desktop(client)
    def revoke(target):
        setup(client, activities=["douyin"], desktop_enabled=False)
        return "frame", "encoded_image"
    monkeypatch.setattr(douyin_vision, "capture", revoke)
    monkeypatch.setattr(ModelRouter, "_json", lambda *_: pytest.fail("vision after revoke"))
    assert send(client, "你看这个 " + SHORT)["model_route"]["douyin_status"] == "not_allowed"


def test_browser_rejects_unsafe_or_invalid_images_and_unsupported_claims(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from fairy import douyin_vision
    from fairy.chat_douyin import request

    assert request(SHARE + "这个抖音总结下")[0] == SHORT
    assert douyin_vision.capture("https://example.org/video/123") == ("mismatch", None)
    with pytest.raises(ValueError):
        douyin_vision._unpack(json.dumps({"status": "frame", "image": "a" * 3000}))
    assert douyin_vision._unpack('{"status":"login","image":"not used"}') == ("login", None)
    cfg = {"ollama_base_url": "https://example.org"}
    calls = []
    async def wrong(*args):
        calls.append(True)
        return {"message": {"content": "我听到了歌声。"}}

    router = SimpleNamespace(settings=SimpleNamespace(runtime=lambda: cfg), _json=wrong)
    assert asyncio.run(douyin_vision.describe(router, "img", False)) is None
    assert not calls
    cfg["ollama_base_url"] = "http://127.0.0.1:11434"
    assert asyncio.run(douyin_vision.describe(router, "img", True)) is None
    assert len(calls) == 1
