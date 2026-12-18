"""Exercise the autonomous worker without opening a browser or touching an owner shelf."""
from datetime import timedelta

import pytest

from fairy import home, home_explore, home_requests, douyin_vision
from tests.test_home import setup, NOON, action
from tests.test_home_requests import issue, respond, inbox


def configure(pair, monkeypatch, chrome=True):
    app, client = pair
    setup(client, activities=["video", "douyin", "game"], autonomous=True, auto_learn=True,
          desktop_enabled=True, interests={"video": 5, "douyin": 2, "game": 1}, local_choice=False)
    client.put("/v2/config", json={"revision": 0, "mac_execute": True,
        "mac_allowed_apps": ["Google Chrome" if chrome else "Safari"]}).raise_for_status()
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(home.MacBridge, "status", lambda *_: {"home_actions": True})
    calls = []
    def browse(target, mode, check):
        check()
        calls.append((target, mode))
        if mode == "search":
            return "results", ["123", "234"]
        return "playing", "image"
    monkeypatch.setattr(douyin_vision, "browse", browse, raising=False)
    return app.state.home, client, calls


@pytest.mark.parametrize("learn", [True, False])
def test_both_idle_paths_seek_video_before_switching_to_game(owner_app, monkeypatch, learn):
    service, client, calls = configure(owner_app, monkeypatch)
    run = (lambda: home_explore.explore_next(service, current=NOON)) if learn else (lambda: service.run(current=NOON))
    result = run()
    assert [c[1] for c in calls] == ["search", "watch"]
    assert calls[1][0] == "https://www.douyin.com/video/123"
    assert result["status"] == "completed" and result["verification"] == "playback_progress_verified"
    assert result["resource_plan"]["goal"] == "video" and result["resource_plan"]["selected"] == "douyin"
    assert len(service.status()["recent"]) == 1 and not service.status()["help"]
    assert not service.status()["knowledge"]
    report = client.get("/v2/home/resources").json()["recent"][0]
    assert report["verified"] and "douyin.com" not in str(report)
    assert not home_explore.explore_next(service, current=NOON+timedelta(minutes=1))


def test_legacy_unscoped_auto_ticket_and_foreground_mismatch_do_not_freeze_isolated_browser(owner_app, monkeypatch):
    service, client, calls = configure(owner_app, monkeypatch)
    with service.db.tx() as s:
        service.db.add(s,"owner","home_activity", dict(activity="video",action="explore",
            autonomous=True,verification="home_source_unavailable", source=""), "blocked")
        row = service.db.add(s,"owner","home_help",dict(activity="video",code="home_source_unavailable",
             message="缺少素材"))
        old_id = row.id
    issue(owner_app[0],client,"focus_mismatch","douyin")
    home_requests.check_due(service)
    old = next(i for i in inbox(client)["items"] if i["id"] == old_id)
    assert old["status"] == "resolved" and "已恢复" not in old["outcome"]
    assert home_explore.explore_next(service, current=NOON+timedelta(days=400))["status"] == "completed"
    assert calls and [a["activity"] for a in service.status()["help"]] == ["douyin"]


@pytest.mark.parametrize("choice", ["reject", "snooze"])
def test_decisions_block_browser_even_on_a_focus_ticket(owner_app, monkeypatch, choice):
    service, client, calls = configure(owner_app, monkeypatch)
    item = issue(owner_app[0], client, "focus_mismatch", "douyin")
    respond(client,item,choice).raise_for_status()
    home_explore.explore_next(service, current=NOON)
    assert not calls


def test_no_permission_or_specified_file_never_authorizes_network(owner_app, monkeypatch):
    service, client, calls = configure(owner_app, monkeypatch, chrome=False)
    home_explore.explore_next(service, current=NOON)
    client.put("/v2/config", json={"revision": 1, "mac_execute": True,
        "mac_allowed_apps": ["Google Chrome"]}).raise_for_status()
    action(client, activity="video", source="a"*64).raise_for_status()
    home_requests.check_due(service)
    assert not calls and service.status()["help"][0]["code"] == "home_source_unavailable"


def test_covers_and_verification_walls_do_not_become_views_or_request_uploads(owner_app, monkeypatch):
    service, client, calls = configure(owner_app, monkeypatch)
    def browse(target, mode, check):
        calls.append(mode)
        if mode == "search":
            return "results", ["123", "234", "345"]
        return ("cover", "image") if len(calls)==2 else ("verification", None)
    monkeypatch.setattr(douyin_vision, "browse", browse)
    result = home_explore.explore_next(service,current=NOON)
    assert calls == ["search","watch","watch"]
    assert result["status"] == "blocked" and result["verification"] == "public_verification"
    assert [i["code"] for i in service.status()["help"]] == ["public_verification"]
    assert not service.status()["knowledge"]
    assert not client.get("/v2/home/resources").json()["recent"][0]["verified"]


def test_revoking_browser_during_search_stops_before_navigation(owner_app, monkeypatch):
    service, client, calls = configure(owner_app, monkeypatch)
    def revoke(target, mode, check):
        calls.append(mode)
        client.put("/v2/config", json={"revision": 1, "mac_execute": False}).raise_for_status()
        return "results", ["123"]
    monkeypatch.setattr(douyin_vision, "browse", revoke)
    result = home_explore.explore_next(service, current=NOON)
    assert result["status"] == "cancelled" and calls == ["search"]
    assert not service.status()["help"]


def test_account_gate_requests_official_login_once_not_an_upload(owner_app, monkeypatch):
    service,client,calls = configure(owner_app,monkeypatch)
    monkeypatch.setattr(douyin_vision, "browse", lambda *args: ("login",None))
    result = home_explore.explore_next(service,current=NOON)
    assert result["verification"] == "public_login"
    item, = inbox(client)["items"]
    assert item["category"] == "account" and "登录" in item["message"]
    assert "上传" not in item["message"] and "密码" in item["detail"]
    assert respond(client,item,"reject").status_code == 200
    assert not home_explore.explore_next(service,current=NOON+timedelta(days=2))


def test_permission_gap_goes_to_app_instead_of_missing_file(owner_app,monkeypatch):
    service,client,calls = configure(owner_app,monkeypatch,chrome=False)
    setup(client,activities=["video","douyin"],desktop_enabled=True,autonomous=True,auto_learn=True)
    home_explore.explore_next(service,current=NOON)
    item, = inbox(client)["items"]
    assert not calls and item["code"] == "application_outside_allowlist"
    assert "Chrome" in item["message"]


@pytest.mark.parametrize("learn", [True, False])
def test_idle_reading_uses_life_library_before_requesting_material(owner_app, learn):
    from fairy import home_library
    app,client = owner_app
    service = app.state.home
    setup(client,activities=["read","game"],autonomous=True,auto_learn=learn,
          interests={"read":5,"game":1},local_choice=False)
    with service.db.tx() as s:
        source = home_library.put(service.db,s,"可读书籍","潮汐主要由月球与太阳的引力引起。"*14,
            kind="read",source_key="r"*64)
        home_library.put(service.db,s,"私人工作","工作机密",space="work",kind="read",source_key="s"*64)
    result=service.tick(NOON)
    assert result["source_ids"] == [source["id"]] and result["verification"] == "text_extracted"
    assert result["media"]["end"] > 0 and result["resource_plan"]["attempts"][-1]["method"] == "识海阅读"
    assert "工作机密" not in str(result) and not service.status()["help"]


def test_search_adapter_rejects_lookalikes_query_strings_notes_and_duplicates():
    from fairy.home_video import public_ids
    rows = [{"url":u} for u in ["https://www.douyin.com/video/42?token=p","https://www.douyin.com/note/1",
        "https://evil.org/video/1","https://www.douyin.com/video/43/","https://www.douyin.com/video/43"]]
    assert public_ids(rows) == ["43"]


def test_music_falls_back_only_before_open_and_only_to_an_installed_player(owner_app,monkeypatch):
    from fairy import home_media
    service,client,calls = configure(owner_app,monkeypatch)
    setup(client,activities=["music"],desktop_enabled=True,autonomous=True,auto_learn=False)
    client.put("/v2/config",json={"revision":1,"mac_execute":True,
                           "mac_allowed_apps":["QuickTime Player","Music"]}).raise_for_status()
    service.storage.save_source("music","曲目.wav",b"test")
    monkeypatch.setattr(home.MacBridge,"applications",lambda self:{
        "applications":[{"name":"Music","bundle_path":"/System/Applications/Music.app","allowed":True}]})
    monkeypatch.setattr(home.MacBridge,"status",lambda *_:dict(home_actions=True,execute_action_available=True,
                                                            accessibility_permission=True))
    monkeypatch.setattr(home_media,"resources",lambda *_:{"gui":True})
    def play(desktop,request,*args):
        assert request.application=="Music"
        return dict(verification="playback_progress_verified",summary="ok")
    monkeypatch.setattr(home_media,"_play",play)
    result=service.run(current=NOON)
    assert result["verification"] == "playback_progress_verified"
    assert result["resource_plan"]["attempts"][-1]["method"] == "Music"


def test_permissions_are_rechecked_before_retry_without_fabricating_a_view(owner_app, monkeypatch):
    service, client, calls = configure(owner_app, monkeypatch, chrome=False)
    setup(client,activities=["video","douyin"],desktop_enabled=True,autonomous=True,auto_learn=True)
    assert home_explore.explore_next(service,current=NOON)["status"] == "blocked"
    item, = inbox(client)["items"]
    assert "check" in {i["choice"] for i in item["actions"]}
    client.put("/v2/config",json={"revision":1,"mac_execute":True,
                             "mac_allowed_apps":["Google Chrome"]}).raise_for_status()
    assert respond(client,item,"check").json()["status"] == "resolved"
    assert calls == []
    assert home_explore.explore_next(service,current=NOON+timedelta(hours=2))["status"] == "completed"


def test_empty_search_uses_authorized_idle_desktop_and_only_claims_a_page(owner_app, monkeypatch):
    from fairy import web_search, home_feed
    service, client, calls = configure(owner_app,monkeypatch)
    monkeypatch.setattr(douyin_vision,"browse",lambda *args:("no_visual",None))
    monkeypatch.setattr(web_search,"search_url",lambda:None)
    monkeypatch.setattr(home,"resources",lambda *_:dict(gui=True,free_mib=512,memory_mib=512))
    monkeypatch.setattr(home.MacBridge,"status",lambda *_:dict(home_actions=True,execute_action_available=True,
                                                            accessibility_permission=True))
    def feed(desktop,request,check,**options):
        check()
        calls.append(request.activity)
        return {"verification":"feed_verified","summary":"已核对作品页，未确认播放。"}
    monkeypatch.setattr(home_feed,"browse",feed)
    receipt=home_explore.explore_next(service,current=NOON)
    assert calls==["douyin"] and receipt["verification"] == "feed_verified"
    assert "未确认播放" in receipt["summary"] and not service.status()["knowledge"]


def test_search_can_find_canonical_video_when_site_listing_is_empty(owner_app,monkeypatch):
    from fairy import web_search
    service,client,calls = configure(owner_app,monkeypatch)
    monkeypatch.setattr(web_search,"search_url",lambda: "local")
    async def search(q):
        assert q == "site:www.douyin.com/video/ 自然科普"
        return {"results":[{"url":"https://www.douyin.com/video/422"}]}
    monkeypatch.setattr(web_search,"search",search)
    def browser(target,mode,check):
        calls.append(target)
        return ("no_visual",None) if mode=="search" else ("playing","image")
    monkeypatch.setattr(douyin_vision,"browse",browser)
    receipt=service.run(current=NOON)
    assert calls[-1]=="https://www.douyin.com/video/422"
    assert len(receipt["resource_plan"]["attempts"])==3


def test_game_falls_back_to_local_engine_without_any_desktop_access(owner_app,monkeypatch):
    service, client, calls = configure(owner_app,monkeypatch)
    setup(client,activities=["game"],desktop_enabled=False,autonomous=True,auto_learn=True)
    receipt=service.tick(NOON)
    assert receipt["verification"]=="game_finished" and not calls
    assert receipt["resource_plan"]["attempts"] == [{"method":"内置游戏","result":"game_finished"}]


@pytest.mark.parametrize("fields", [{"operation": "explore"}, {"source": "c" * 64},
                                    {"decision": "rejected"}, {"snoozed_until": "2099-01-01T00:00:00+00:00"}])
def test_legacy_cleanup_preserves_scoped_or_owner_decided_requests(owner_app, monkeypatch, fields):
    service, client, calls = configure(owner_app, monkeypatch)
    with service.db.tx() as s:
        service.db.add(s, "owner", "home_activity", dict(activity="video", action="explore",
            autonomous=True, verification="home_source_unavailable", source=""), "blocked")
        row = service.db.add(s, "owner", "home_help", dict(activity="video", code="home_source_unavailable",
            message="缺少素材", **fields))
        rid = row.id
    home_requests._retire_idle_video_request(service)
    with service.db.sessions() as s:
        assert service.get(s, rid, "home_help").status == "active"
    assert not calls


@pytest.mark.parametrize("gate", ["login", "verification"])
def test_manual_account_check_can_resume_once_in_verified_browser_without_copying_login(owner_app, monkeypatch, gate):
    from fairy import home_feed
    service, client, calls = configure(owner_app, monkeypatch)
    def isolated(target, mode, check):
        calls.append(mode)
        return gate, None
    monkeypatch.setattr(douyin_vision, "browse", isolated)
    monkeypatch.setattr(home, "resources", lambda *_: dict(gui=True, free_mib=512, memory_mib=512))
    monkeypatch.setattr(home.MacBridge, "status", lambda *_: dict(home_actions=True, execute_action_available=True,
                                                                 accessibility_permission=True))
    assert home_explore.explore_next(service, current=NOON)["verification"] == "public_" + gate
    item, = inbox(client)["items"]
    assert "Chrome" in item["detail"] and "check" in {a["choice"] for a in item["actions"]}
    proof = dict(verification="foreground_observed", focus_verified=True, application="Google Chrome")
    def observe(self, activity, action, *, application):
        assert (activity, action, application) == ("douyin", "observe", "Google Chrome")
        calls.append("observe")
        return proof
    monkeypatch.setattr(home.HomeDesktop, "perform", observe)
    home_requests.check_due(service)
    assert calls == ["search"]
    item = respond(client, item, "check").raise_for_status().json()
    assert item["status"] == "pending"
    proof["post_id"] = "127"
    item = respond(client, item, "check").raise_for_status().json()
    assert item["status"] == "resolved" and calls == ["search", "observe", "observe"]
    with service.db.sessions() as s, monkeypatch.context() as scoped:
        from fairy import home_video
        expired = home_requests._now() + timedelta(hours=25)
        scoped.setattr(home_requests, "_now", lambda: expired)
        assert home_video.offer(service.db, s, home.check_enabled(s), NOON + timedelta(hours=2), {}) is None
    def feed(desktop, request, check, **options):
        check()
        assert request.application == "Google Chrome"
        calls.append("feed")
        return dict(verification="feed_verified", summary="已核对作品页。")
    monkeypatch.setattr(home_feed, "browse", feed)
    receipt = home_explore.explore_next(service, current=NOON + timedelta(hours=2))
    assert receipt["verification"] == "feed_verified"
    assert calls == ["search", "observe", "observe", "feed"]
    assert not service.status()["knowledge"]
    assert "127" not in item["outcome"]
    with service.db.sessions() as s:
        plan = home_video.offer(service.db, s, home.check_enabled(s), NOON + timedelta(hours=3), {})
        assert not plan.get("resume_browser")
