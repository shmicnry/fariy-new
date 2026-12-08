from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


@pytest.mark.parametrize("terminal", ["failed", "interrupted"])
def test_explicit_local_retry_keeps_one_input_and_replays_once(tmp_path, terminal):
    app = create_app(postgres_url(tmp_path), token="test")
    service = app.state.service
    with TestClient(app, headers={"Authorization": "Bearer test"}) as client:
        topic = client.post("/v2/sessions", json={"title": "重试"}).json()["session_id"]
        other = client.post("/v2/sessions", json={"title": "其他"}).json()["session_id"]
        body = dict(text="我的余额多少", session_id=topic, routing="local_only",
                    media_type="audio", media_ref="clip.wav", asr_text="我的余额多少")
        original = service.start_turn(key="first", **body)
        if terminal == "interrupted":
            service.cancel(original["id"])
        else:
            service.finish_turn(original["id"], error="model_failed")
        failed_row = client.get(f"/v2/sessions/{topic}/messages").json()[0]
        assert failed_row["turn_status"] == terminal and failed_row["retryable"] is True
        retry = {**body, "retry_of": original["id"]}
        def post(data, key):
            return client.post("/v2/turns", json=data, headers={"Idempotency-Key": key})

        assert post(body, "first").json()["status"] == terminal
        for field, changed in [("text", "改写"), ("session_id", other), ("media_ref", "another.wav"),
                               ("routing", "cloud_assist"), ("asr_text", "另一句话")]:
            assert post({**retry, field: changed}, str(uuid4())).status_code == 409
        result = post(retry, "second")
        assert result.status_code == 200 and result.json()["status"] == "completed"
        assert post(retry, "second").json()["id"] == result.json()["id"]
        assert post(retry, "third").status_code == 409
        assert post({**retry, "retry_of": result.json()["id"]}, "fourth").status_code == 409
        assert result.json()["evidence_id"] == original["evidence_id"]
        messages = client.get(f"/v2/sessions/{topic}/messages").json()
        assert [msg["role"] for msg in messages] == ["user", "assistant"]
        assert messages[0]["media_ref"] == "clip.wav"
