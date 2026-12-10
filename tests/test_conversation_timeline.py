from fastapi.testclient import TestClient
import pytest

from fairy.app import create_app
from tests.db import postgres_url


HISTORY = "/v2/conversation/messages"
WHEN = "2026-01-02T12:00:00+00:00"


@pytest.fixture
def chat(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner")
    return TestClient(app, headers={"Authorization": "Bearer owner"}), app.state.db


def add_turn(db, turn_id, sid=None, *, at=WHEN, scope="owner", status="completed", **fields):
    data = {"text": turn_id, "reply": "收到", **fields}
    if sid is not None:
        data["session_id"] = sid
    with db.tx() as tx:
        row = db.add(tx, scope, "turn", data, status)
        row.id = turn_id
        row.created_at = at


def test_merged_history_uses_stable_cursor_across_sessions_and_equal_timestamps(chat):
    c, db = chat
    assert c.get(HISTORY).json() == {"messages": [], "next_before": None}
    sid = c.post("/v2/sessions", json={"title":"工作"}).json()["session_id"]
    add_turn(db, "a")
    add_turn(db, "b", sid, media_type="audio", asr_text="日程", media_ref="voice/test")
    add_turn(db, "c")
    expected = sorted(
        c.get("/v2/sessions/legacy/messages").json() + c.get(f"/v2/sessions/{sid}/messages").json(),
        key=lambda m: (m["created_at"], m["turn_id"], m["role"] == "assistant"),
    )
    first = c.get(HISTORY, params={"limit": 3}).json()
    assert [m["msg_id"] for m in first["messages"]] == ["b-assistant", "c-user", "c-assistant"]
    assert [m["position"] for m in first["messages"]] == [0, 1, 2]
    # A cursor survives deletion of its boundary message and ignores newer arrivals.
    c.delete(f"/v2/sessions/{sid}/messages/b-assistant").raise_for_status()
    add_turn(db, "d", sid, at="2026-01-03T12:00:00+00:00")
    older = c.get(HISTORY, params={"limit": 3, "before": first["next_before"]}).json()
    assert older["next_before"] is None
    assert [m["position"] for m in older["messages"]] == [0, 1, 2]
    for actual, prior in zip(older["messages"] + first["messages"], expected, strict=True):
        assert actual == {**prior, "position": actual["position"]}


def test_timeline_honors_role_turn_session_and_scope_visibility(chat):
    c, db = chat
    sid = c.post("/v2/sessions", json={"title":"昨晚"}).json()["session_id"]
    add_turn(db, "explicit", sid)
    add_turn(db, "orphan", "missing-topic")
    add_turn(db, "other", scope="other")
    add_turn(db, "invalid", status="invalidated")
    add_turn(db, "erased", status="deleted")
    add_turn(db, "old", hidden_roles=["user"], reminder={"options":["隐藏的问题"]})
    assert c.get(f"/v2/sessions/{sid}").json() == next(
        row for row in c.get("/v2/sessions").json() if row["session_id"] == sid
    )
    assert c.get("/v2/sessions/missing-topic").status_code == 404
    assert c.get("/v2/sessions/legacy").json()["message_count"] == 1
    c.delete(f"/v2/sessions/{sid}").raise_for_status()
    assert c.get(f"/v2/sessions/{sid}").status_code == 410
    messages = c.get(HISTORY).json()["messages"]
    assert [(m["msg_id"], m["reminder_options"]) for m in messages] == [("old-assistant", None)]
    c.delete("/v2/sessions/legacy").raise_for_status()
    assert c.get(HISTORY).json() == {"messages": [], "next_before": None}


def test_timeline_owner_authorization_and_cursor_validation(chat):
    c, db = chat
    d = c.post("/v2/devices", json={"name":"iPad"}, headers={"Idempotency-Key":"pair"}).json()
    for url in (HISTORY, "/v2/sessions/legacy"):
        assert c.get(url, headers={"Authorization":"Bearer " + d["token"]}).status_code == 403
        assert c.get(url, headers={"Authorization":""}).status_code == 401
    for params in ({"limit": 0}, {"limit": 101}, {"before":"bad"}, {"before":"W10="}):
        assert c.get(HISTORY, params=params).status_code == 422
