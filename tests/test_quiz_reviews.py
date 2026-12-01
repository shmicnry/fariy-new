"""Practice proposals from scored quizzes use the normal owner-approved goal ledger."""

import json

import httpx

from tests.test_documents_assessment import response, setup


def take(client, quiz, mode, key):
    result = client.post("/v2/learning/quizzes/" + quiz["id"] + "/runs",
                         json={"mode": mode}, headers={"Idempotency-Key": key})
    assert result.status_code == 200, result.text
    return result.json()


def propose(client):
    result = client.post("/v2/autonomy/refresh", json={})
    assert result.status_code == 200, result.text
    return [row for row in result.json() if row["type"] == "quiz_review"]


def accept(client, row):
    return client.post("/v2/autonomy/candidates/" + row["id"] + "/accept",
                       json={"revision": row["revision"]})


def configure(client, revision=0, **data):
    result = client.put("/v2/config", json={"revision": revision, "autonomy_enabled": True, **data})
    assert result.status_code == 200, result.text
    return result.json()


def test_quiz_review_requires_decision_and_budget_and_deduplicates(tmp_path, monkeypatch):
    calls = []
    def model(request):
        calls.append(request.url.path)
        return response(0)
    _, client, quiz = setup(tmp_path, monkeypatch, model)
    run = take(client, quiz, "closed_book", "wrong")
    (row,) = propose(client)
    assert row["missed_question_ids"] == ["q1"]
    assert row["quiz_id"] == quiz["id"] and row["attempt_id"] == run["id"]
    assert row["source_ids"] == [*quiz["source_ids"], quiz["id"], run["id"]]
    assert row["origin"] == "quiz_mistake" and "闭卷" in row["reason"]
    assert propose(client) == [] and client.get("/v2/autonomy/goals").json() == []
    assert accept(client, row).json()["detail"] == "autonomy_disabled"
    cfg = configure(client, autonomy_daily_minutes=1)
    assert accept(client, row).json()["detail"] == "autonomy_budget_exhausted"
    configure(client, cfg["revision"], autonomy_daily_minutes=10)
    result = accept(client, row)
    assert result.status_code == 200, result.text
    assert result.json()["goal"]["status"] == "planned"
    assert result.json()["goal"]["source_ids"] == row["source_ids"]
    assert result.json()["budget"]["remaining_minutes"] == 0
    assert accept(client, row).status_code == 409 and propose(client) == []
    assert len(calls) == 1


def test_latest_score_per_mode_supersedes_previous_need(tmp_path, monkeypatch):
    choices = iter([0, 1, 1])
    _, client, quiz = setup(tmp_path, monkeypatch, lambda _: response(next(choices)))
    configure(client)
    take(client, quiz, "closed_book", "first")
    (row,) = propose(client)
    take(client, quiz, "open_book", "different-mode")
    assert propose(client) == []
    still_current = client.get("/v2/autonomy/candidates").json()
    assert next(c for c in still_current if c["id"] == row["id"])["status"] == "proposed"
    take(client, quiz, "closed_book", "pass")
    assert accept(client, row).json()["detail"] == "quiz_review_stale"
    assert propose(client) == []
    current = client.get("/v2/autonomy/candidates").json()
    assert next(c for c in current if c["id"] == row["id"])["status"] == "superseded"
    assert client.get("/v2/autonomy/goals").json() == []


def test_review_rechecks_source_before_accept(tmp_path, monkeypatch):
    _, client, quiz = setup(tmp_path, monkeypatch, lambda _: response(0))
    configure(client)
    take(client, quiz, "closed_book", "wrong")
    (row,) = propose(client)
    source = client.get("/v2/learning/sources").json()[0]
    marked = client.patch("/v2/learning/sources/" + source["id"], json={
        "revision": source["revision"], "rating": "disputed", "reason": "证据待核对",
    })
    assert marked.status_code == 200, marked.text
    assert accept(client, row).json()["detail"] == "quiz_review_stale"
    assert propose(client) == []
    assert client.get("/v2/autonomy/goals").json() == []


def test_mixed_result_targets_only_missed_question_and_respects_dismissal(tmp_path, monkeypatch):
    def model(_):
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "answers": [{"question_id": "q1", "choice": 1}, {"question_id": "q2", "choice": 1}]
        })}})

    _, client, initial = setup(tmp_path, monkeypatch, model)
    payload = {
        "title": "两道练习", "source_id": initial["source_ids"][0], "evidence": initial["evidence"],
        "questions": [
            {"question": "第一题", "choices": ["A", "B"], "correct_index": 1},
            {"question": "第二题", "choices": ["A", "B"], "correct_index": 0},
        ],
    }
    created = client.post("/v2/learning/quizzes", json=payload, headers={"Idempotency-Key": "quiz-2"})
    assert created.status_code == 200, created.text
    take(client, created.json(), "open_book", "mixed")
    (candidate,) = propose(client)
    assert candidate["missed_question_ids"] == ["q2"] and "第 2 题" in candidate["question"]
    assert "1 / 2" in candidate["reason"]
    dismissed = client.post("/v2/autonomy/candidates/" + candidate["id"] + "/dismiss",
                            json={"revision": candidate["revision"]})
    assert dismissed.status_code == 200 and propose(client) == []
