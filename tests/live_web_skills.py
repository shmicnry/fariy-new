"""Opt in with FAIRY_TEST_BROWSER and FAIRY_LIVE_PUBLIC=1. Disposable PostgreSQL only."""
from datetime import datetime, timedelta
import os
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from fairy import method_memory, timetable, web_search
from fairy.models import ModelRouter
from tests.test_chat_douyin import desktop, send


@pytest.mark.skipif(os.getenv("FAIRY_LIVE_PUBLIC") != "1", reason="live browser requires explicit opt-in")
def test_live_chat_from_blank_public_entry(owner_app, monkeypatch):
    app, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    monkeypatch.setattr(web_search, "_RUNTIME", Path(os.environ["FAIRY_TEST_BROWSER"]))

    async def keywords(*args, **kwargs):
        return "合肥 金寨 高铁票"

    async def results(*args, **kwargs):
        return web_search.clean({"results": [dict(url=timetable.START, title="合肥 金寨")]})

    async def no_supplier(*args, **kwargs):
        return None

    # Only source selection and public keyword extraction are supplied. No browser output is mocked.
    monkeypatch.setattr(web_search, "read_page", lambda url: "")
    monkeypatch.setattr(web_search, "search", results)
    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    with monkeypatch.context() as scoped:
        scoped.setattr(timetable, "lookup", no_supplier)
        for index, offset in enumerate((1, 2, 1)):
            day = today + timedelta(days=offset)
            text = f"帮我查一下合肥到金寨高铁票价格 {day:%Y年%m月%d日}"
            message = send(client, text)
            route = message["model_route"]
            print(day, route.get("result_count"), route.get("decision"))
            assert route["catalog_query"] and route["decision"]["state"] == "verified"
            card = message["dynamic_card"]
            assert card["destinations"]["source"] == timetable.START
            assert route["result_count"] == sum(len(b["rows"])-1 for b in card["blocks"] if b["kind"]=="table")
            assert card["blocks"][0]["text"].startswith(day.isoformat())
            assert route["decision"]["learned"] == bool(index)
    with app.state.service.db.sessions() as session:
        methods = method_memory.project(session, app.state.read_tools)
        assert any(m["goal"] == "网页技能" and m["successes"] == 3 for m in methods)
    enriched = send(client, text)
    print(enriched["reply"].splitlines()[0])
    assert "date=" + day.isoformat() in enriched["reply"]
