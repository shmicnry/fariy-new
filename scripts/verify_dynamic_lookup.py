"""Public QA only. Replay the reported search candidates, never the destination DOM.

Pass a temporary Playwright runtime path and --live. Only use an isolated test DB.
"""
import asyncio
from datetime import date
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

from fairy import chat_search, web_search
from fairy.app import create_app
from fairy.browser_read import Visit
from tests.db import cleanup_schemas, postgres_url


CANDIDATES = [
    "https://flights.ctrip.com/online/list/oneway-hfe-dsn?_=1&depdate=2026-12-05",
    "https://www.ly.com/flights/itinerary/oneway/HFE-DSN?date=2026-12-15&from=HFE&refId=2000118609&to=DSN",
    "https://tw.trip.com/flights/airport-hfe-city-dsn/"
]


class Replay:
    transport = None

    async def public_search_keywords(self, topic):
        assert all(key in topic for key in ("合肥", "鄂尔多斯", "机票"))
        return "合肥 鄂尔多斯 机票"


async def verify(alternate_only):
    assert os.environ["FAIRY_TEST_POSTGRES_URL"]
    service = create_app(postgres_url(), token="fixture").state.service
    text = "帮我搜一下合肥到鄂尔多斯机票多少钱，下周一的"
    turn = service.start_turn(text, str(uuid4()), owner_chat=True)
    visit = Visit(service, turn)

    async def hits(query, *args, **kwargs):
        assert query == "合肥 鄂尔多斯 机票 2026-12-21 价格"
        candidates = CANDIDATES[2:] if alternate_only else CANDIDATES
        return web_search.clean(dict(results=[{"url": url} for url in candidates]))

    observe = web_search.rendered_page

    async def capture(**request):
        reply = await observe(**request)
        report = reply or {"unavailable": True}
        print(CANDIDATES.index(request["url"]), {k:v for k,v in report.items() if k!="attempts"},
              [(a["key"], a.get("stable"),len(a["rows"]),a.get("title","")[:65]) for a in report.get("attempts",[])])
        return reply

    with patch.object(web_search,"rendered_page",capture), patch.object(web_search,"search",hits), \
            patch.object(chat_search,"search_today",return_value=date(2026,12,19)):
        answer, meta = await chat_search.chat_reply(text, None, turn["id"], service.db, Replay(),
                                                    None, timezone_name="Asia/Shanghai", visit=visit)
        assert not any(old in answer for old in ("2026-12-05", "2026-12-15"))
        print(answer)
        print(json.dumps(meta["decision"], ensure_ascii=False))
        assert visit.rendered
        assert "2026-12-21" in answer


if __name__ == "__main__":
    if sys.argv[2:] not in (["--live"], ["--live","--alternate-only"]):
        raise SystemExit("Explicit --live required")
    web_search._RUNTIME = Path(sys.argv[1]).resolve()
    os.environ["FAIRY_SEARXNG_PORT"] = "1"
    try:
        asyncio.run(verify('--alternate-only' in sys.argv))
    finally:
        cleanup_schemas()
