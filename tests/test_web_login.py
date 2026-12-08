import stat

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fairy.app import create_app
from fairy.web_login import WebLogin
from tests.db import postgres_url


@pytest.fixture
def client(tmp_path, monkeypatch):
    password_file = tmp_path / "password.json"
    monkeypatch.setenv("FAIRY_WEB_PASSWORD_FILE", str(password_file))
    with TestClient(create_app(postgres_url(), token="owner-token", secrets_dir=tmp_path / "vault")) as client:
        yield client, password_file


def test_password_setup_session_and_logout(client):
    web, password_file = client
    origin = {"Origin": "http://testserver"}
    password = "use a site-specific password"
    assert web.get("/auth/session").json()["setup_required"]
    assert web.get("/v2/capabilities").status_code == 401
    assert web.post("/auth/login", json={"password": password}, headers=origin).status_code == 503
    assert not password_file.exists()
    WebLogin(str(password_file)).set_password(password)
    request = {"password": password}
    assert web.post("/auth/login", json=request).status_code == 403
    response = web.post("/auth/login", json=request, headers=origin)
    assert response.status_code == 200
    assert "httponly" in response.headers["set-cookie"].lower()
    assert "samesite=strict" in response.headers["set-cookie"].lower()
    assert password not in password_file.read_text()
    assert stat.S_IMODE(password_file.stat().st_mode) == 0o600
    assert web.get("/auth/session").json()["authenticated"]
    assert web.get("/v2/capabilities").status_code == 200
    assert web.post("/v2/mac/runs").status_code == 403
    assert web.post("/v2/mac/runs", headers=origin).status_code == 501
    with web.websocket_connect("/v2/duplex/ws", headers=origin) as ws:
        ws.send_json({"type": "auth", "token": ""})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
    with pytest.raises(WebSocketDisconnect) as rejected:
        with web.websocket_connect("/v2/duplex/ws", headers={"Origin": "http://testserver:9000"}) as ws:
            ws.send_json({"type": "auth", "token": ""})
            ws.receive_json()
    assert rejected.value.code == 4403
    assert web.post("/auth/logout", headers=origin).status_code == 200
    assert web.get("/v2/capabilities").status_code == 401
    assert web.post("/auth/login", json={"password": password}, headers=origin).status_code == 200
    assert web.get("/v2/capabilities", headers={"Authorization": "Bearer owner-token"}).status_code == 200
    WebLogin(str(password_file)).set_password("next-password", replace=True)
    assert web.get("/v2/capabilities").status_code == 401
    assert web.post("/auth/login", json={"password": "next-password"}, headers=origin).status_code == 200


def test_password_brute_force_rate_limited(client):
    web, password_file = client
    origin = {"Origin": "http://testserver"}
    WebLogin(str(password_file)).set_password("demo-pass")
    for _ in range(6):
        assert web.post("/auth/login", json={"password": "wrong"}, headers=origin).status_code == 401
    assert web.post("/auth/login", json={"password": "wrong"}, headers=origin).status_code == 429


def test_mobile_token_rotation_and_revocation(client):
    web, password_file = client
    WebLogin(str(password_file)).set_password("test-fixture")
    response = web.post("/api/v1/auth/login", json={"password":"test-fixture"},
                        headers={"Origin":"http://testserver"})
    response.raise_for_status()
    assert "set-cookie" not in response.headers
    auth = {"Authorization":"Bearer " + response.json()["access_token"]}
    assert web.get("/api/v1/health", headers=auth).status_code == 200
    new = web.post("/api/v1/auth/refresh", headers=auth).json()["access_token"]
    assert web.get("/api/v1/health", headers=auth).status_code == 401
    auth = {"Authorization":"Bearer " + new}
    with web.websocket_connect("/ws/v1/chat") as ws:
        ws.send_json({"type":"auth","token":new})
        assert ws.receive_json()["type"] == "ready"
    assert web.post("/api/v1/auth/logout", headers=auth).status_code == 200
    assert web.get("/api/v1/health", headers=auth).status_code == 401
