import asyncio
from uuid import uuid4

import pytest

from fairy import browser_session, web_search
from fairy.browser_read import Visit


@pytest.mark.parametrize("stop", ["timeout", "late", "revoked", "unavailable", "network"])
def test_later_source_cannot_discard_checked_rows_or_inherit_their_success(owner_app, monkeypatch, stop):
    app, _ = owner_app
    service = app.state.service
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","1")
    monkeypatch.setattr(browser_session, "authorization", lambda service: True)
    visit = Visit(service, service.start_turn("查一下展览清单",str(uuid4()),owner_chat=True), list_only=True)
    urls = {0: "https://one.example/catalog", 1: "https://two.example/list"}
    calls = []

    async def read(grant, valid, **request):
        calls.append(request["url"])
        if len(calls)==1:
            return dict(catalogue=dict(
                url=urls[0], title="展览", scope="展览", used=[], bound=[], recipe=["table"],
                rows=[dict(label="开馆",detail="09:00")], tableProof=[["开馆","09:00"]])), None
        if stop=="revoked":
            monkeypatch.delenv("FAIRY_SEARXNG_PORT")
            raise TimeoutError
        if stop=="unavailable":
            return None,None
        if stop=="network":
            raise OSError
        if stop=="late":
            await asyncio.sleep(1)
            pytest.fail("The follow-up exceeded the reserved budget")
        raise TimeoutError

    monkeypatch.setattr(browser_session, "open_page", read)
    if stop=="late":
        monkeypatch.setattr("fairy.browser_read._SECONDARY_SECONDS", 0.1, raising=False)
    results = asyncio.run(visit.read(urls,"展览"))
    assert calls == list(urls.values())
    if stop=="revoked":
        assert results == {} and not visit.presentation and not visit.trial.events
    else:
        assert list(results)==[0] and results[0][0]==urls[0]
        assert "09:00" in results[0][1] and not visit.catalogue[2]
        assert visit.presentation["destinations"]["source"] == urls[0]
        assert [m.key for m,ok,_ in visit.trial.events if ok]==["table"]


@pytest.mark.parametrize("first", ["missing", "timeout", "blocked", "redirect", "conflict"])
def test_unrelated_source_failure_does_not_write_to_method_memory(owner_app,monkeypatch,first):
    app, _ = owner_app
    service = app.state.service
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","1")
    monkeypatch.setattr(browser_session, "authorization", lambda service: True)
    visit = Visit(service, service.start_turn("查一下展览清单",str(uuid4()),owner_chat=True), list_only=True)
    urls = {0: "https://one.example/catalog", 1: "https://two.example/list"}
    calls = []
    async def read(grant, valid, **request):
        calls.append(request["url"])
        if len(calls)==1:
            if first=="timeout":
                raise TimeoutError
            if first=="missing":
                return None,None
            if first=="blocked":
                return dict(blocked=True),None
            if first=="redirect":
                return dict(redirected=True),None
            return dict(diagnosis=first),None
        return dict(catalogue=dict(
            url=urls[1], title="展览", scope="展览 共 1 条", used=[], bound=[], recipe=["article"],
            rows=[dict(label="开馆",detail="09:00")], total=1,complete=True)),None
    monkeypatch.setattr(browser_session, "open_page", read)
    results = asyncio.run(visit.read(urls,"展览"))
    assert calls == list(urls.values()) and list(results)==[1]
    assert [(m.key,ok) for m,ok,_ in visit.trial.events]==[("article",True)]
    assert visit.corrected and not visit.learned
