"""Match play, replay and fencing on a disposable owner database."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fairy import home_match
from fastapi import HTTPException

from tests.test_home import setup

ROOT = "/v2/home/matches"


def post(client, key, path="", **values):
    return client.post(ROOT + path, headers={"Idempotency-Key": key}, json=values)


def move(client, match, key, **values):
    return post(client, key, "/" + match["id"] + "/turn", revision=match["revision"], **values)


@pytest.mark.parametrize(
    "columns,side",
    [
        ([1, 7, 2, 7, 3, 6, 4], 1),
        ([1, 2, 1, 2, 1, 3, 1], 1),
        ([1, 2, 2, 3, 4, 3, 3, 4, 5, 4, 4], 1),
        ([7, 6, 6, 5, 4, 5, 5, 4, 3, 4, 4], 1),
        ([3, 1, 2, 1, 3, 1, 2, 1], 2),
    ],
)
def test_observation_detects_first_win_and_rejects_late_move(columns, side):
    assert not home_match.observe(columns[:-1]).line
    line = home_match.observe(columns).line
    assert len(line) == 4
    assert all(home_match.observe(columns).board[6 - row][col - 1] == side for col, row in line)
    with pytest.raises(HTTPException):
        home_match.observe(columns + [7])


def test_full_board_draw_and_illegal_moves():
    columns = [1] * 5 + [3] * 6 + [1] + [2] * 5 + [4] * 6 + [2] + [5] * 5 + [7] * 6 + [5] + [6] * 6
    full = home_match.observe(columns)
    assert not full.line and full.done
    for invalid in ([1] * 7, [0], [8], [True], [1.0], columns + [1]):
        with pytest.raises(HTTPException):
            home_match.observe(invalid)


def test_fairy_observes_tactics_and_avoids_giving_away_support():
    def play(columns):
        return home_match.next_move(home_match.observe(columns), "duel")

    # Both sides can win. Fairy must take the win instead of blocking.
    win = play([1, 7, 1, 7, 1, 7, 2])
    assert win["actor"] == "fairy" and win["column"] == 7 and win["tactic"] == "win"
    assert win["winning"] == [7] and win["threats"] == [1]
    block = play([1, 6, 2, 7, 3])
    assert block["column"] == 4 and block["tactic"] == "block"
    # Putting a piece into column 4 would support the opponent's second-row four.
    guarded = play([1, 2, 1, 3, 2, 7, 3])
    assert guarded["column"] != 4


def test_watch_rival_can_resist_opening_fork_and_play_different_lines():
    openings = set()
    for seed in range(8):
        moves = []
        while len(moves) < 10 and not (pos := home_match.observe(moves)).done:
            step = home_match.next_move(pos, "watch", seed=seed)
            assert step == home_match.next_move(pos, "watch", seed=seed)
            moves.append(step["column"])
        openings.add(tuple(moves))
    assert len(openings) >= 3
    assert any(len(line) == 10 for line in openings)


def test_match_privacy_activity_host_and_stop(owner_app, monkeypatch):
    app, client = owner_app
    assert post(client, "new", mode="duel").status_code == 409
    setup(client, activities=["read"])
    assert post(client, "new", mode="duel").status_code == 403
    setup(client, activities=["game"])
    assert client.post(ROOT, json={"mode": "duel"}).status_code == 422
    device = client.post(
        "/v2/devices", json={"name": "客人"}, headers={"Idempotency-Key": "pair"}
    ).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    response = post(client, "new", mode="duel").raise_for_status()
    match = response.json()
    assert "no-store" in response.headers["cache-control"]
    assert client.get(ROOT, headers=headers).status_code == 403
    assert client.get(ROOT + "/" + match["id"], headers=headers).status_code == 403
    assert (
        client.post(
            ROOT + "/" + match["id"] + "/turn",
            json={"revision": 1, "column": 2},
            headers={**headers, "Idempotency-Key": "forged"},
        ).status_code
        == 403
    )
    assert match["id"] not in client.get("/v2/events", headers=headers).text
    with monkeypatch.context() as patch:
        patch.setattr("fairy.home.machine_id", lambda: "other-host")
        assert move(client, match, "new-step", column=2).status_code == 409
    client.post("/v2/home/stop").raise_for_status()
    assert move(client, match, "new-step", column=2).status_code == 409
    setup(client, activities=["game"])
    assert move(client, match, "new-step", column=2).status_code == 409
    old = client.get(ROOT + "/" + match["id"]).raise_for_status().json()
    assert old["status"] == "cancelled" and old["moves"] == []


def test_duel_turn_ownership_replay_and_concurrent_revision(owner_app):
    _, client = owner_app
    setup(client, activities=["game"])
    game = post(client, "start", mode="duel").raise_for_status().json()
    assert game["turn"] == "human" and game["status"] == "active"
    assert post(client, "start", mode="duel").json() == game
    assert post(client, "start", mode="watch").status_code == 409
    assert post(client, "another", mode="duel").status_code == 409
    assert move(client, game, "wrong").status_code == 409
    for column in (0, 8, "3", 1.2, False):
        assert move(client, game, "odd", column=column).status_code == 422
    assert move(client, game, "odd", column=3, actor="fairy").status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        race = list(pool.map(lambda k: move(client, game, k, column=4), ["a", "b"]))
    assert sorted(r.status_code for r in race) == [200, 409]
    winner = "a" if race[0].status_code == 200 else "b"
    second = move(client, game, winner, column=4).raise_for_status().json()
    assert second["turn"] == "fairy" and len(second["moves"]) == 1
    assert move(client, game, winner, column=2).status_code == 409
    assert move(client, second, "cheat", column=3).status_code == 409
    third = move(client, second, "ai").raise_for_status().json()
    assert third["turn"] == "human" and len(third["moves"]) == 2
    path = "/" + game["id"] + "/stop"
    assert post(client, "stop", path, revision=2).status_code == 409
    stopped = post(client, "stop", path, revision=third["revision"]).raise_for_status().json()
    assert stopped["status"] == "cancelled" and stopped["turn"] is None
    assert move(client, third, "late", column=6).status_code == 409
    assert post(client, "fresh", mode="watch").status_code == 200


def test_settings_fence_old_automatic_turns_and_events_are_minimal(owner_app):
    _, client = owner_app
    setup(client, activities=["game"])
    game = post(client, "watch", mode="watch").raise_for_status().json()
    game = move(client, game, "first").raise_for_status().json()
    setup(client, activities=["read"])
    assert move(client, game, "second").status_code == 403
    setup(client, activities=["game"])
    assert move(client, game, "second").status_code == 409
    assert client.get(ROOT + "/" + game["id"]).json()["moves"] == game["moves"]
    assert client.get("/v2/home/status").json()["recent"] == []
    events = [
        event for event in client.get("/v2/events").json() if event["type"].startswith("home.match")
    ]
    assert [event["type"] for event in events] == [
        "home.match_changed",
        "home.match_stopped",
    ]
    assert all(event["payload"] == {"id": game["id"]} for event in events)
    assert post(client, "fresh", mode="duel").status_code == 200


def test_watch_replay_review_and_single_durable_experience(owner_app):
    _, client = owner_app
    setup(client, activities=["game"])
    match = post(client, "start", mode="watch").raise_for_status().json()
    assert move(client, match, "manual", column=3).status_code == 409
    board = [[0] * 7 for _ in range(6)]
    for step in range(42):
        actor = match["turn"]
        assert actor in ("fairy", "rival")
        previous = match
        match = move(client, match, f"step{step}").raise_for_status().json()
        last = match["moves"][-1]
        assert last["actor"] == actor and last["reason"] and last["side"] == 1 + step % 2
        x = last["column"] - 1
        y = max(i for i in range(6) if not board[i][x])
        assert last["row"] == 6 - y
        board[y][x] = last["side"]
        assert match["board"] == board
        if match["status"] == "completed":
            break
    assert match["status"] == "completed" and match["turn"] is None
    assert len(match["moves"]) <= 42 and match["review"]["lesson"]
    assert 1 <= match["review"]["turning_point"] <= len(match["moves"])
    if match["winner"] == "draw":
        assert len(match["moves"]) == 42 and not match["line"]
    else:
        assert match["winner"] == actor and len(match["line"]) == 4
        assert all(board[6 - y][x - 1] == last["side"] for x, y in match["line"])
    assert move(client, previous, f"step{step}").json() == match
    assert move(client, match, "late").status_code == 409
    assert client.get(ROOT + "/" + match["id"]).json() == match
    (summary,) = client.get(ROOT).json()["matches"]
    assert summary["id"] == match["id"] and "moves" not in summary
    (activity,) = client.get("/v2/home/status").json()["recent"]
    assert activity["match_id"] == match["id"] and activity["activity"] == "game"
    assert activity["lesson"] == match["review"]["lesson"] and "game" not in activity
