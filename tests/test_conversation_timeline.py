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


SEARCH = "/v2/conversation/search"
CONTEXT = "/v2/conversation/context"


def message_ids(page):
    return [m["msg_id"] for m in page["messages"]]


def test_search_returns_individual_matching_messages_newest_first(chat):
    c, db = chat
    sid = c.post("/v2/sessions", json={"title": "工作"}).json()["session_id"]
    add_turn(db, "a", text="Meeting 50%_")
    add_turn(db, "b", sid, media_type="audio", text="录音", asr_text="MEETING 50%_",
             favorite_roles=["user"], reply="归档")
    add_turn(db, "c", text="meeting 50ab", reply="meeting 50%_")
    add_turn(db, "d", at="2026-01-03T16:00:00+00:00", text="Meeting 50%_")
    filters = {"q": " Meeting 50%_ ", "since": "2026-01-02T20:00:00+08:00",
               "until": "2026-01-04T00:00:00+08:00"}
    first = c.get(SEARCH, params={**filters, "limit": 2})
    first.raise_for_status()
    assert message_ids(first.json()) == ["c-assistant", "b-user"]
    c.delete(f"/v2/sessions/{sid}/messages/b-user").raise_for_status()
    second = c.get(SEARCH, params={**filters, "before": first.json()["next_before"]}).json()
    assert message_ids(second) == ["a-user"]
    assert second["next_before"] is None


def test_search_classifies_visible_message_types_and_favorites(chat):
    c, db = chat
    for kind in ("video", "audio", "file", "image"):
        add_turn(db, kind, text="附件", media_type=kind, reply=None)
    add_turn(db, "t", text="参见 HTTPS://example.com/会议", favorite_roles=["assistant"])
    assert c.get(SEARCH).status_code == 200
    for kind, expected in {
        "video": ["video-user"], "audio": ["audio-user"], "image": ["image-user"],
        "file": ["file-user"], "link": ["t-user"], "text": ["t-assistant", "t-user"],
        "favorite": ["t-assistant"],
    }.items():
        assert message_ids(c.get(SEARCH, params={"category": kind}).json()) == expected


def test_context_surrounds_precise_hit_and_pages_chronologically_in_both_directions(chat):
    c, db = chat
    sid = c.post("/v2/sessions", json={"title": "工作"}).json()["session_id"]
    for i, name in enumerate("abcde"):
        add_turn(db, name, sid if i % 2 else None)
    center = c.get(CONTEXT, params={"message_id": "c-user", "limit": 3})
    center.raise_for_status()
    center = center.json()
    assert message_ids(center) == ["b-assistant", "c-user", "c-assistant"]
    older = c.get(CONTEXT, params={"before": center["next_before"], "limit": 3}).json()
    assert message_ids(older) == ["a-user", "a-assistant", "b-user"]
    assert older["next_before"] is None
    assert message_ids(c.get(CONTEXT, params={"after": older["next_after"], "limit": 3}).json()) == message_ids(center)
    c.delete("/v2/sessions/legacy/messages/c-assistant").raise_for_status()
    later = c.get(CONTEXT, params={"after": center["next_after"], "limit": 4}).json()
    assert message_ids(later) == ["d-user", "d-assistant", "e-user", "e-assistant"]
    assert later["next_after"] is None
    assert [m["position"] for m in later["messages"]] == list(range(4))
    assert message_ids(c.get(CONTEXT, params={"message_id": "e-assistant", "limit": 3}).json()) == [
        "d-assistant", "e-user", "e-assistant"]
    assert message_ids(c.get(CONTEXT, params={"message_id": "a-user", "limit": 1}).json()) == ["a-user"]


def test_search_and_context_exclude_deleted_roles_topics_other_scopes_and_orphans(chat):
    c, db = chat
    sid = c.post("/v2/sessions", json={"title": "旧话题"}).json()["session_id"]
    add_turn(db, "deleted-topic", sid)
    c.delete(f"/v2/sessions/{sid}").raise_for_status()
    add_turn(db, "hidden", hidden_roles=["user"])
    add_turn(db, "foreign", scope="another-owner")
    add_turn(db, "orphan", "missing")
    add_turn(db, "invalid", status="invalidated")
    add_turn(db, "erased", status="deleted")
    assert c.get(SEARCH).status_code == 200
    assert message_ids(c.get(SEARCH).json()) == ["hidden-assistant"]
    assert message_ids(c.get(CONTEXT, params={"message_id": "hidden-assistant"}).json()) == ["hidden-assistant"]
    for name in ("foreign", "hidden", "deleted-topic", "orphan", "invalid", "erased", "unknown"):
        assert c.get(CONTEXT, params={"message_id": name + "-user"}).status_code == 404
    d = c.post("/v2/devices", json={"name": "iPad"}, headers={"Idempotency-Key": "pair"}).json()
    for url in (SEARCH, CONTEXT + "?message_id=hidden-assistant"):
        assert c.get(url, headers={"Authorization": "Bearer " + d["token"]}).status_code == 403
        assert c.get(url, headers={"Authorization": ""}).status_code == 401


def test_search_and_context_reject_invalid_parameters(chat):
    c, _ = chat
    for params in ({"category": "other"}, {"since": "no"}, {"before": "W10="}, {"limit": 101}):
        assert c.get(SEARCH, params=params).status_code == 422
    for params in ({}, {"after": "bad"}, {"message_id": "a", "before": "bad"},
                   {"before": "bad", "after": "bad"}, {"message_id": "a", "limit": 0}):
        assert c.get(CONTEXT, params=params).status_code == 422


def test_history_pages_negotiate_gzip_without_changing_the_json(chat):
    c, db = chat
    for n in range(9):
        add_turn(db, f"weather-{n}", text=f"Open-Meteo 第 {n} 次预报：" + "未来几日有小雨，请带一把伞。" * 10,
                 reply=None)
    for path in (HISTORY, SEARCH + "?q=Open-Meteo", CONTEXT + "?message_id=weather-4-user"):
        plain = c.get(path, headers={"Accept-Encoding": "identity"})
        assert "content-encoding" not in plain.headers
        packed = c.get(path, headers={"Accept-Encoding": "br, gzip"})
        assert packed.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in packed.headers["vary"].lower()
        assert packed.content == plain.content
        assert int(packed.headers["content-length"]) < len(plain.content) // 2
        for encoding in ("", "br", "gzip;q=0, *;q=1"):
            refused = c.get(path, headers={"Accept-Encoding": encoding})
            assert "content-encoding" not in refused.headers
            assert refused.content == plain.content
