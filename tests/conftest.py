import os

import pytest


def pytest_configure(config):
    if not os.getenv("FAIRY_TEST_POSTGRES_URL"):
        raise pytest.UsageError(
            "FAIRY_TEST_POSTGRES_URL must point to a disposable PostgreSQL database"
        )


@pytest.fixture(scope="session", autouse=True)
def cleanup_postgres_schemas():
    yield
    from tests.db import cleanup_schemas

    cleanup_schemas()


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    from fairy import live_priority

    monkeypatch.setattr(live_priority, "host_pressure", lambda: False)
    # Unit tests must never call the operator's real local/cloud model or credential store.
    monkeypatch.setenv("FAIRY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "")
    monkeypatch.setenv("FAIRY_EMBEDDING_MODEL", "")
    for name in ("FAIRY_CLOUD_BASE_URL", "FAIRY_CLOUD_MODEL", "FAIRY_CLOUD_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def owner_app(tmp_path):
    from fastapi.testclient import TestClient

    from fairy.app import create_app
    from tests.db import postgres_url

    app = create_app(postgres_url(tmp_path), token="owner")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer owner"
    return app, client


@pytest.fixture
def record_mobile_call():
    from uuid import uuid4

    def record(client, topic):
        path = "/v2/duplex/mobile"
        call = client.post(path, json={"session_id": topic, "history_id": str(uuid4()),
                                       "call_mode": "video"}).raise_for_status().json()
        call_path = f"{path}/{call['session_id']}"
        client.post(f"{call_path}/audio", json={"sequence": 0, "pcm": "AAA="}).raise_for_status()
        client.delete(call_path).raise_for_status()
        messages = client.get(f"/v2/sessions/{topic}/messages").raise_for_status().json()
        assert messages[-1]["type"] == "call_video"

    return record
