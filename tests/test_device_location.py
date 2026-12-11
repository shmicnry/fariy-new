from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_location_turns_share_routes_and_keep_coordinates_out_of_weather(tmp_path):
    calls = []
    def upstream(request):
        calls.append(str(request.url))
        return httpx.Response(503)

    app = create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer t"
        def send(path, key, question, location):
            return client.post("/v2/" + path, headers={"Idempotency-Key": key},
                               json={"text": question, "device_location": location})
        fix = {"purpose": "position", "status": "precise", "latitude": 31.123456, "longitude": 121.654321,
               "accuracy_m": 8, "measured_at": datetime.now(timezone.utc).isoformat(), "address": "测试路附近"}
        response = send("turns", "fix", "我具体在哪？", fix)
        assert response.status_code == 200, response.text
        assert all(x in response.json()["reply"] for x in ("31.123456", "121.654321", "8 米", "测试路"))
        assert send("turns", "fix", "我具体在哪？", fix).json()["id"] == response.json()["id"]
        assert send("turns", "fix", "我具体在哪？", dict(fix, latitude=0)).status_code == 409
        assert not calls
        no_fix = send("turns", "no-fix", "你知道我现在在哪里吗？", None).json()
        assert "没收到你手机的定位" in no_fix["reply"] and not calls
        ordos = send("turns", "ordos", "你知道我现在在哪里吗？",
                     dict(fix, longitude=109.78, latitude=39.61, city="鄂尔多斯市", address="鄂尔多斯市")).json()
        assert "鄂尔多斯" in ordos["reply"] and "上海" not in ordos["reply"] and not calls
        blocked = send("turns/stream", "denied", "我在哪？", {"purpose": "position", "status": "denied"})
        assert blocked.status_code == 200 and "定位权限" in blocked.text
        approx = send("turns", "approx", "我在哪？", dict(fix, status="approximate")).json()
        assert "大致" in approx["reply"] and "测试路" not in approx["reply"]
        stale = send("turns", "stale", "我在哪？", dict(fix, measured_at="2000-01-01T00:00:00Z")).json()
        assert "重新" in stale["reply"] and "31.123456" not in stale["reply"]
        assert send("turns", "bad", "天气", dict(fix, purpose="weather")).status_code == 422
        place = {"purpose": "weather", "status": "city", "city": "上海", "measured_at": fix["measured_at"]}
        weather = send("turns", "weather", "我这里天气怎么样", place)
        assert weather.status_code == 200 and "上海" in weather.json()["reply"]
        assert calls and all("31.123456" not in url and "121.654321" not in url for url in calls)
