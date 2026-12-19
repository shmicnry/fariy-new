"""Isolated owner chat with replayed search candidates and a real visible browser.
Only run against a disposable PostgreSQL test cluster with explicit --live.
"""
from datetime import date
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient

from fairy import chat_search, web_search, browser_session
from fairy.app import create_app
from fairy.models import ModelRouter
from tests.db import cleanup_schemas, postgres_url
from tests.test_chat_douyin import desktop, send
from scripts.verify_dynamic_lookup import CANDIDATES, Replay


async def hits(query, *args, **kwargs):
    assert query == "合肥 鄂尔多斯 机票 2026-12-21 价格", query
    return web_search.clean(dict(results=[{"url":url} for url in CANDIDATES[:2]]))


def run():
    assert os.environ["FAIRY_TEST_POSTGRES_URL"]
    os.environ["FAIRY_SEARXNG_PORT"] = "1"
    app = create_app(postgres_url(), token="fixture")
    with (TestClient(app, headers={"Authorization":"Bearer fixture"}) as client,
          patch.object(ModelRouter,"public_search_keywords",Replay.public_search_keywords),
          patch.object(web_search,"search",hits),
          patch.object(chat_search,"search_today",return_value=date(2026,12,19))):
        desktop(client)
        assert browser_session.authorization(app.state.service) is not None
        turn = send(client,"帮我搜一下合肥到鄂尔多斯机票多少钱，下周一的",stream=True)
        try:
            assert turn["status"]=="completed",turn.get("error")
            reply = turn["reply"]
            print(reply)
            receipt = turn["model_route"]["decision"]
            print(receipt)
            assert "desktop" in receipt["steps"]
            assert not any(old in reply for old in ("2026-12-05","2026-12-15"))
            assert "2026-12-21" in reply and "元" in reply and receipt["state"]=="verified"
        finally:
            browser_session.discard(app.state.service,turn["id"])


if __name__ == "__main__":
    if sys.argv[2:] != ["--live"]:
        raise SystemExit("Explicit --live required")
    web_search._RUNTIME = Path(sys.argv[1]).resolve()
    try:
        run()
    finally:
        cleanup_schemas()
