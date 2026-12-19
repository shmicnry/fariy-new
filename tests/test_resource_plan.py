"""Exercise the real worker paths with disposable shelves and a fixed clock."""
from datetime import timedelta

import pytest
from fastapi import HTTPException

from fairy import home_explore, home_library, home_spaces
from tests.test_home import setup, NOON, action


def test_idle_replans_without_launching_or_claiming_the_original_goal(owner_app, monkeypatch):
    app, client = owner_app
    home = app.state.home
    setup(client, activities=["video", "read", "game"], autonomous=True, desktop_enabled=True,
          interests={"video": 5, "read": 2, "game": 1})
    monkeypatch.setattr("fairy.home.desktop_idle", lambda: True)
    monkeypatch.setattr("fairy.home.MacBridge.status", lambda *_: {"home_actions": True})
    home.storage.save_source("read", "private-title.txt", "一段可供验证的阅读资料。".encode())
    result = home.run(current=NOON)
    assert result["activity"] == "read" and result["status"] == "completed"
    assert result["resource_plan"]["goal"] == "video"
    assert result["resource_plan"]["selected"] == "read"
    assert not home.status()["help"]
    # A user-selected target must not silently become an alternative.
    response = action(client, activity="video", source="a"*64).raise_for_status().json()
    assert response["activity"] == "video" and response["status"] == "blocked"
    assert "resource_plan" not in response


def learning(owner_app):
    app, client = owner_app
    setup(client, autonomous=True, auto_learn=True, activities=["read"])
    return app.state.home


def test_bad_first_file_replans_once_learns_then_revocation_removes_experience(owner_app):
    home = learning(owner_app)
    _, client = owner_app
    for name, data in [("01-starfile.pdf", b"bad"), ("02-starfile.txt", "可验证的星图资料。".encode())]:
        home.storage.save_source("read", name, data)
    result = home_explore.explore_next(home, current=NOON)
    assert result["status"] == "completed"
    plan = result["resource_plan"]
    assert [a["result"] for a in plan["attempts"]] == ["book_extract_failed", "source_indexed"]
    assert not home.status()["help"] and len(home.status()["recent"]) == 1
    home.storage.save_source("read", "03.txt", "下一份可用的观测资料。".encode())
    next_run = home_explore.explore_next(home, current=NOON + timedelta(hours=2))
    assert next_run["status"] == "completed" and len(next_run["resource_plan"]["attempts"]) == 1
    assert next_run["resource_plan"]["learned"]
    api = client.get("/v2/home/resources").raise_for_status()
    assert "no-store" in api.headers["cache-control"]
    assert "starfile" not in api.text and "星图" not in api.text and result["source"] not in api.text
    assert api.json()["recent"][0]["verified"]
    for receipt in (result, next_run):
        client.delete("/v2/home/knowledge/"+receipt["source_ids"][0]).raise_for_status()
    assert not client.get("/v2/home/resources").json()["experience"]


def test_attempt_budget_and_no_false_success(owner_app, monkeypatch):
    home = learning(owner_app)
    seen = []
    for i in range(6):
        home.storage.save_source("read", f"{i}.txt", b"synthetic")
    def broken(storage, item):
        seen.append(item["path"])
        raise HTTPException(422, "book_extract_failed")
    monkeypatch.setattr(home_library, "extract_source", broken)
    outcome = home_explore.explore_next(home, current=NOON)
    assert len(set(seen)) == len(seen) == 3
    assert outcome["status"] == "blocked" and len(home.status()["help"]) == 1
    assert not home.status()["knowledge"]
    assert home_explore.explore_next(home, current=NOON+timedelta(hours=2)) is None


@pytest.mark.parametrize("change", ["stop", "policy", "unknown", "expired"])
def test_changed_authority_or_uncertainty_stops_before_next_attempt(owner_app, monkeypatch, change):
    home = learning(owner_app)
    seen = []
    for i in range(2):
        home.storage.save_source("read", f"{i}.txt", b"synthetic")
    def interrupted(storage, item):
        seen.append(item)
        if change == "expired":
            from fairy import world
            later = world.clock() + timedelta(minutes=10)
            monkeypatch.setattr(world, "clock", lambda: later)
        if change == "stop":
            home.stop()
        if change == "policy":
            with home.db.tx() as s:
                home_spaces.configure(home.db,s,"life",home_spaces.Policy(
                    revision=0,goal="新策略",tools=["learn","import"]))
        raise HTTPException(409, "outcome_unknown" if change == "unknown" else "book_extract_failed")
    monkeypatch.setattr(home_library, "extract_source", interrupted)
    result = home_explore.explore_next(home, current=NOON)
    assert len(seen) == 1
    assert result["status"] == ("unknown" if change == "unknown" else "cancelled")
    assert not home.status()["knowledge"]


def test_resources_closed_by_default(owner_app):
    _, client = owner_app
    assert client.get("/v2/home/resources").json()["recent"] == []
    assert client.get("/v2/home/resources", headers={"Authorization":"Bearer other"}).status_code == 401


def test_real_disk_instrument_falls_back_then_learns_without_recording_values(owner_app, monkeypatch):
    from tests.test_v18_cognition import send
    from tests.test_v22_tools import mind
    from fairy import resource_plan

    app, client = owner_app
    calls = []
    def unavailable(*args):
        calls.append(1)
        raise OSError("unavailable")
    monkeypatch.setattr(resource_plan, "volume_free", unavailable)
    for _ in range(3):
        result = send(client, "查询本机可用磁盘空间")
        assert "MiB" in result["reply"]
        assert result["model_route"]["provider"] == "verified_tools"
    assert len(calls) == 2
    assert result["model_route"]["read_attempts"] == 1
    assert any(item["successes"] >= 2 for item in mind(client)["methods"])


def test_open_ended_explore_yields_to_permitted_idle_alternative(owner_app):
    app, client = owner_app
    setup(client, activities=["read","game"], autonomous=True, auto_learn=True, interests={"read":5,"game":1})
    receipt = app.state.home.tick(NOON)
    assert receipt["status"] == "completed" and receipt["activity"] == "game"
    assert not app.state.home.status()["help"]


def test_explicit_learning_cannot_change_activity(owner_app):
    app, client = owner_app
    setup(client, activities=["read","video"], autonomous=True, auto_learn=True)
    home = app.state.home
    home.storage.save_source("read","01.txt", b"unrelated notes")
    result = home_explore.explore_next(home,current=NOON,activity="video")
    assert result["status"] == "blocked" and result["activity"] == "video"
    assert not home.status()["knowledge"]


def test_widget_counters_skip_shelf_inventory_and_reveal_no_details(owner_app, monkeypatch):
    home = learning(owner_app)
    _, client = owner_app
    monkeypatch.setattr(home, "_sources", lambda: pytest.fail("counts must never enumerate owner files"))
    response = client.get("/v2/home/resources?counts_only=true").raise_for_status()
    assert response.json() == dict(active=True, pending=0, waiting=0, running=0)
    assert "no-store" in response.headers["cache-control"]


def test_unreadable_material_does_not_displace_available_idle_option(owner_app):
    app, client = owner_app
    setup(client, activities=["read","game"], autonomous=True, interests={"read":5,"game":1})
    home = app.state.home
    home.storage.save_source("read", "picture.epub", b"reader-only format")
    receipt = home.run(current=NOON)
    assert receipt["activity"] == "game" and receipt["resource_plan"]["missing"] == ["read"]
    assert not home.status()["help"]


def test_withdrawal_before_next_choice_aborts_without_learning(owner_app, monkeypatch):
    home = learning(owner_app)
    for i in range(2):
        home.storage.save_source("read", f"{i}.txt", b"sample")
    attempts = []
    def switch(storage, item):
        from fairy import embodiment
        from fairy.home import _change
        attempts.append(item)
        with home.db.tx() as s:
            _change(embodiment.authority(s), "retired")
        raise HTTPException(422, "book_extract_failed")
    monkeypatch.setattr(home_library, "extract_source", switch)
    # The retired host must not even write the cancellation or a new help card.
    with pytest.raises(HTTPException) as caught:
        home_explore.explore_next(home, current=NOON)
    assert caught.value.detail == "host_read_only" and len(attempts) == 1
    from fairy.home import _rows
    with home.db.sessions() as s:
        assert not s.scalar(_rows("home_knowledge"))
        assert not s.scalar(_rows("home_help"))


def test_idle_reading_replans_only_if_not_pinned(owner_app):
    app, client = owner_app
    home = app.state.home
    setup(client, activities=["read"], autonomous=True)
    home.storage.save_source("read", "01.pdf", b"broken")
    home.storage.save_source("read", "02.txt", b"the other book")
    bad = next(k for k,v in home._sources().items() if v["path"].endswith(".pdf"))
    receipt = home.run(current=NOON)
    assert receipt["status"] == "completed" and receipt["source"] != bad
    assert [x["result"] for x in receipt["resource_plan"]["attempts"]] == ["book_extract_failed", "text_extracted"]
    assert action(client, activity="read", source=bad).raise_for_status().json()["status"] == "blocked"


def test_no_playback_evidence_cannot_be_promoted_to_success(owner_app):
    app, client = owner_app
    from fairy import resource_plan
    from fairy.home import check_enabled
    home = app.state.home
    setup(client, activities=["video"], desktop_enabled=True)
    with home.db.tx() as s:
        plan = resource_plan.observation(s, check_enabled(s), "video", "video", [])
        home.db.add(s, "owner", "home_activity", dict(activity="video", action="start",
                    resource_plan=plan, verification="playback_unverified"), "completed")
    assert not client.get("/v2/home/resources").raise_for_status().json()["recent"][0]["verified"]


def test_explicit_share_recheck_closes_help_and_updates_counter_without_playback(owner_app):
    from tests.test_home_requests import issue, respond, inbox

    app, client = owner_app
    setup(client, activities=["video"])
    item = issue(app, client, "home_source_unavailable", "video")
    path = "/v2/home/resources?counts_only=true"
    assert client.get(path).json()["pending"] == 1
    response = client.post("/v2/home/shelf/video", params={"filename":"书 & 杯.mp4"},
                           headers={"Content-Type":"application/octet-stream"}, content=b"abc")
    assert response.raise_for_status().json()["size"] == 3
    assert client.get(path).json()["pending"] == 1
    assert respond(client, item, "check").raise_for_status().json()["status"] == "resolved"
    assert client.get(path).json()["pending"] == 0
    assert not inbox(client)["grants"] and not app.state.home.status()["recent"]


def test_unreadable_share_cannot_resolve_a_reading_request(owner_app):
    from tests.test_home_requests import issue, respond

    app, client = owner_app
    setup(client, activities=["read"])
    item = issue(app, client, "home_source_unavailable", "read")
    app.state.home.storage.save_source("read", "cover.epub", b"reader-only")
    assert respond(client, item, "check").raise_for_status().json()["status"] == "pending"


def test_new_material_uses_evidence_without_bypassing_dislike_or_learning_switch(owner_app):
    home = learning(owner_app)
    app, client = owner_app
    home.storage.save_source("read", "01.pdf", b"broken")
    home.storage.save_source("read", "02.md", b"a new observation")
    first = home_explore.explore_next(home, current=NOON)
    assert first["resource_plan"]["attempts"][-1]["method"] == "read.md"
    home.storage.save_source("read", "03.md", b"second observation")
    home.storage.save_source("read", "04.txt", b"another format")
    key = next(k for k, v in home._sources().items() if v["path"].endswith("03.md"))
    client.put(f"/v2/home/media/{key}/preference", json={"score":-1}).raise_for_status()
    choice = home_explore.explore_next(home, current=NOON+timedelta(hours=2))
    assert choice["source"] != key and choice["resource_plan"]["attempts"][0]["method"] == "read.txt"
    with home.db.tx() as s:
        app.state.db.add(s, "growth_private", "growth_settings", {}, "off")
    assert not client.get("/v2/home/resources").json()["experience"]
    home.storage.save_source("read", "05.txt", b"third observation")
    later = home_explore.explore_next(home, current=NOON+timedelta(hours=4))
    assert not later["resource_plan"]["learned"]
    assert later["resource_plan"]["attempts"][0]["method"] == "read.pdf"
    assert not client.get("/v2/home/resources").json()["experience"]


def test_empty_leisure_with_multiple_goals_waits_without_creating_a_chore(owner_app, monkeypatch):
    app, client = owner_app
    service = app.state.home
    setup(client, activities=["music","read"], autonomous=True, auto_learn=True, desktop_enabled=True,
          interests={"music":5, "read":2})
    monkeypatch.setattr("fairy.home.desktop_idle", lambda: True)
    monkeypatch.setattr("fairy.home.MacBridge.status", lambda *_: {"home_actions": True})
    assert home_explore.explore_next(service, current=NOON) is None
    assert service.run(current=NOON) is None
    assert not service.status()["help"]
    service.storage.save_source("read", "book.txt", b"A harmless text for the offline shelf.")
    assert home_explore.explore_next(service, current=NOON)["activity"] == "read"


def test_missing_idle_music_can_read_only_from_allowed_life_context(owner_app):
    app, client = owner_app
    service = app.state.home
    setup(client, activities=["music","read"], autonomous=True, auto_learn=True,
          interests={"music":5, "read":1}, local_choice=False)
    with service.db.tx() as s:
        source = home_library.put(service.db, s, "可读资料", "日月引力影响潮汐。" * 20,
                                  kind="read", source_key="d"*64)
        home_library.put(service.db, s, "工作区", "私有资料", space="work", kind="read", source_key="w"*64)
    result = home_explore.explore_next(service, current=NOON)
    assert result["activity"] == "read" and result["source_ids"] == [source["id"]]
    assert result["resource_plan"]["goal"] == "music" and result["resource_plan"]["selected"] == "read"
    assert "私有资料" not in str(result) and not service.status()["help"]
