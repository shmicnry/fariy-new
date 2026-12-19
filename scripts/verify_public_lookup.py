"""Exercise HTTP chat through a real disposable Chrome with only synthetic loopback services.

Run with PYTHONPATH=server:. and FAIRY_TEST_POSTGRES_URL pointing to a disposable cluster.
Pass the directory containing node_modules/playwright-core as the sole argument.
"""
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from fairy import chat_search, web_search
from fairy.app import create_app
from tests.db import cleanup_schemas, postgres_url


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, data):
        encoded = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self):
        assert self.path == "/api/chat"
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert "keywords" in payload["format"]["properties"]
        assert "私人主题" not in str(payload)
        self.answer({"done": True, "message": {"content": json.dumps(
            {"public": True, "keywords": ["甲城", "乙城", "车票"]})}})

    def do_GET(self):
        url = urlsplit(self.path)
        assert url.path == "/search"
        assert "Cookie" not in self.headers and "Authorization" not in self.headers
        self.server.queries.append(parse_qs(url.query)["q"][0])
        self.answer({"results": [{"url": "https://example.org/offline", "content": "上年价格 1元"}]})


def run(runtime):
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server, TemporaryDirectory() as root:
        server.queries = []
        Thread(target=server.serve_forever, daemon=True).start()
        settings = dict(FAIRY_SEARXNG_PORT=str(server.server_port), FAIRY_OLLAMA_MODEL="fixture",
                        FAIRY_OLLAMA_BASE_URL=f"http://127.0.0.1:{server.server_port}",
                        FAIRY_STATE_DIR=root, FAIRY_EMBEDDING_MODEL="")
        try:
            with (patch.dict(os.environ, settings), patch.object(web_search, "_RUNTIME", runtime),
                  patch.object(web_search, "read_page", return_value="2026-12-21 甲城至乙城 车票 86元"),
                  patch.object(chat_search, "search_today", return_value=date(2026, 12, 19)),
                  TestClient(create_app(postgres_url(), token="fixture"),
                             headers={"Authorization": "Bearer fixture"}) as client):
                sid = client.post("/v2/sessions", json={"title": "私人主题"}).json()["session_id"]

                def send(text, key):
                    res = client.post("/v2/turns/stream", headers={"Idempotency-Key": key},
                                      json={"text": text, "session_id": sid, "routing": "local_only"})
                    res.raise_for_status()
                    turn = json.loads(res.text.splitlines()[-1])["turn"]
                    assert turn["status"] == "completed", turn.get("error")
                    return turn

                words = "帮我搜一下甲城到乙城车票多少钱，下周一的"
                first = send(words, "first")
                assert first["model_route"]["browser_used"] and "86元" in first["reply"]
                assert "example.org" in first["reply"] and "1元" not in first["reply"]
                assert first["id"] == send(words, "first")["id"]
                card = send("整理下，用卡片形式发我", "card")
                assert card.get("dynamic_card") and first["id"] in card["source_ids"]
                assert card["reply"] == first["reply"]
                second = send("那下周二呢", "second")
                assert card["id"] in second["source_ids"]
                assert second["model_route"]["decision"]["continued"]
                assert second["model_route"]["decision"]["state"] == "partial"
                assert second["model_route"]["browser_used"] and "未核实" in second["reply"]
                assert "86元" not in second["reply"]
                send("帮我搜索我的账号", "private")
                assert server.queries == ["甲城 乙城 车票 2026-12-21 价格", "甲城 乙城 车票 2026-12-22 价格"]
                print("PASS: chat, Chrome, source-preserving card, date change, price check, source, replay, privacy")
        finally:
            server.shutdown()
            cleanup_schemas()


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
