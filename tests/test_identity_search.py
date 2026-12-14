import asyncio

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fairy import web_search
from fairy.app import create_app
from fairy.voice import VoiceService
from tests.db import postgres_url


def test_search_sends_only_query_and_filters_non_web_results(monkeypatch):
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","8081")
    def respond(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 8081
        assert dict(request.url.params) == {"q":"Fairy", "format":"json"}
        return httpx.Response(200,json={"results":[{"url":"https://example.com/page", "title":"Example", "content":"Snippet"},
                                                 None, {"url": None}, {"url": "https://[invalid"}, {"url":"file:///private/demo"}, {"url":"javascript:void(0)"}],
                                        "unresponsive_engines":[["sample","timeout"]]})
    result = asyncio.run(web_search.search(" Fairy ",httpx.MockTransport(respond)))
    assert result == {"results":[{"url":"https://example.com/page","title":"Example","snippet":"Snippet"}],"partial":True}


def test_console_only_advertises_installed_character_layers(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_WEB_ROOT", str(tmp_path))
    client = TestClient(create_app(postgres_url(tmp_path), token="fixture"))
    client.headers["Authorization"] = "Bearer fixture"
    def available():
        return client.get("/v2/capabilities").raise_for_status().json()["character_art"]
    assert available() == {"character": False, "blink": False, "speak": False}
    (tmp_path / "fairy-character.png").write_bytes(b"mock")
    (tmp_path / "fairy-blink.png").write_bytes(b"blink")
    assert available() == {"character": True, "blink": True, "speak": False}


def test_private_portrait_and_voice_status(tmp_path,monkeypatch):
    monkeypatch.setenv("FAIRY_DATA_ROOT",str(tmp_path))
    client=TestClient(create_app(postgres_url(tmp_path),token="fixture"))
    assert client.get("/v2/identity/portrait").status_code==401
    assert client.post("/v2/search/web",json={"query":"fixture"}).status_code==401
    client.headers["Authorization"]="Bearer fixture"
    assert client.get("/v2/identity/portrait").status_code==404
    folder=tmp_path/"identity/avatar"
    folder.mkdir(parents=True)
    (folder/"portrait.png").write_bytes(b"fixture")
    assert client.get("/v2/capabilities").json()["identity_portrait"]
    assert client.get("/v2/identity/portrait").content==b"fixture"
    folder=tmp_path/"identity/voice"
    folder.mkdir()
    (folder/"reference.txt").write_text("fixture")
    voice=VoiceService()
    assert not voice.status()["local_tts"]
    with pytest.raises(HTTPException) as exc:
        voice.speak("fixture")
    assert exc.value.detail=="fairy_voice_assets_unavailable"

def test_unreadable_port_setting_does_not_break_capabilities(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("FAIRY_SEARXNG_PORT", raising=False)
    config = tmp_path / "integrations/searxng.port"
    config.parent.mkdir()
    config.write_bytes(bytes([255]))
    assert web_search.search_url() is None
