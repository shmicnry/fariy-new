import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_phone_asks_for_current_reminders_in_its_timezone(tmp_path):
    app = create_app(postgres_url(tmp_path), token="server")
    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
    with TestClient(app, headers={"Authorization": "Bearer server", "X-Fairy-Timezone": "Asia/Tokyo"}) as client:
        def ask(text, key):
            response = client.post("/v2/turns/stream", json={"text": text}, headers={"Idempotency-Key": key})
            turn = json.loads(response.text.splitlines()[-1])["turn"]
            assert turn["status"] == "completed"
            return turn["reply"]

        assert "没有" in ask("我接下来有哪些提醒？", "empty")
        for title, day, hour in [("提交预算表", tomorrow, 18), ("带报告", tomorrow, 4),
                                 ("准备旅行", tomorrow + timedelta(days=3), 8)]:
            response = client.post("/v2/cards", json={"title": title, "text": title, "subtype": "reminder",
                "remind_at": f"{day.isoformat()}T{hour:02}:00:00+00:00"}, headers={"Idempotency-Key": title.encode().hex()})
            assert response.is_success, response.text
        answer = ask("我接下来有哪些提醒？", "all")
        assert answer.index("带报告") < answer.index("提交预算表") < answer.index("准备旅行")
        assert "13:00" in answer and "03:00" in answer
        assert "带报告" in ask("下一个提醒是什么？", "next")
        assert "提交预算表" not in ask("下一个提醒是什么？", "next")
