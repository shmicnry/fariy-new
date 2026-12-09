import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from fairy.app import create_app
from fairy.model_settings import ModelConfig
from fairy.models import LocalAnswer
from fairy.store import Record
from tests.db import postgres_url


def local(reply="本地回答", outcome="answered", reason="none", memories=None):
    return httpx.Response(
        200,
        json={
            "done": True,
            "done_reason": "stop",
            "message": {
                "content": json.dumps(
                    {
                        "reply": reply,
                        "outcome": outcome,
                        "escalation_reason": reason,
                        "memories": memories or [],
                    },
                    ensure_ascii=False,
                )
            },
            "prompt_eval_count": 20,
            "eval_count": 10,
        },
    )


def cloud(reply="云端回答"):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": reply}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 10},
        },
    )


@pytest.fixture
def factory(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    count = [0]

    def make(handler=None):
        count[0] += 1
        app = create_app(
            postgres_url(tmp_path),
            token="test",
            transport=httpx.MockTransport(handler or (lambda req: local())),
        )
        c = TestClient(app)
        c.headers["Authorization"] = "Bearer test"
        return app, c

    return make


def post(c, path, data, key="request"):
    return c.post("/v2/" + path, json=data, headers={"Idempotency-Key": key})


def enable(c, **extra):
    current = c.get("/v2/models/config").json()
    payload = {k: v for k, v in current.items() if k in ModelConfig.model_fields}
    payload.update(
        cloud_enabled=True,
        cloud_base_url="https://provider.test/v1",
        cloud_model="cloud-fixture",
        cloud_api_key="unit-test-key-never-real",
    )
    payload.update(extra)
    r = c.put("/v2/models/config", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def material(c, text="我喜欢喝茶"):
    return post(
        c,
        "learning/materials",
        {"title": "测试来源", "text": text},
        "material-" + text.encode().hex(),
    ).json()["material"]


def saved_memory(c, text="我喜欢喝茶"):
    source = material(c, text)
    return post(
        c,
        "memories",
        {"text": text, "source_ids": [source["id"]]},
        "memory-" + text.encode().hex(),
    ).json()


def correction(c, memory, text="我现在喜欢喝咖啡", key="correction"):
    return c.patch(
        "/v2/memories/" + memory["id"],
        json={"revision": memory["revision"], "text": text, "reason": "用户明确更正"},
        headers={"Idempotency-Key": key},
    )


def test_local_native_and_no_unnecessary_cloud(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local()

    app, c = factory(handler)
    enable(c)
    r = post(c, "turns", {"text": "你好"}).json()
    assert r["reply"] == "本地回答" and not r["model_route"]["cloud_used"]
    assert [req.url.path for req in seen] == ["/api/chat"]
    request = json.loads(seen[0].content)
    assert request["stream"] is False and request["format"]["type"] == "object"
    assert c.get("/v2/models/invocations").json()[0]["status"] == "succeeded"


def test_answered_turn_with_unused_escalation_reason_keeps_local_reply(factory):
    requests = []

    def handler(request):
        requests.append(request)
        return local("请告诉我你在哪个城市。", "answered", "capability_limit")

    _, client = factory(handler)
    enable(client)
    turn = post(client, "turns", {"text": "帮我查询今天天气"}).json()
    assert turn["status"] == "completed"
    assert turn["reply"] == "请告诉我你在哪个城市。"
    assert turn["model_route"]["cloud_used"] is False
    assert len(requests) == 1


def test_local_needs_cloud_escalates_once_and_is_idempotent(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return (
            local("需要更强模型帮助", "needs_cloud", "capability_limit")
            if req.url.host == "127.0.0.1"
            else cloud()
        )

    app, c = factory(handler)
    enable(c)
    first = post(c, "turns", {"text": "复杂问题"}).json()
    assert first["reply"] == "云端回答" and first["model_route"]["cloud_used"]
    assert first["model_route"]["escalation_reason"] == "capability_limit"
    assert len(seen) == 2
    assert (
        post(c, "turns", {"text": "复杂问题"}).json()["id"] == first["id"]
        and len(seen) == 2
    )
    assert (
        post(c, "turns", {"text": "复杂问题", "routing": "local_only"}).status_code
        == 409
    )


def test_local_only_and_disabled_cloud_never_egress(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local("需要帮助", "needs_cloud", "knowledge_gap")

    app, c = factory(handler)
    r = post(c, "turns", {"text": "问题"}, "a").json()
    assert r["model_route"]["cloud_skip_reason"] == "cloud_disabled"
    enable(c)
    r = post(c, "turns", {"text": "问题", "routing": "local_only"}, "b").json()
    assert r["model_route"]["cloud_skip_reason"] == "local_only"
    assert all(req.url.host == "127.0.0.1" for req in seen)


def test_cloud_default_omits_history_and_memories(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return (
            local("需要帮助", "needs_cloud", "capability_limit")
            if req.url.host == "127.0.0.1"
            else cloud()
        )

    app, c = factory(handler)
    saved_memory(c, "私密爱好是喝茶")
    enable(c)
    t = app.state.service.start_turn("私密历史", "old")
    app.state.service.finish_turn(t["id"], text="私密回答")
    post(c, "turns", {"text": "请推导公式"})
    payload = seen[-1].content.decode()
    assert "私密" not in payload and "请推导公式" in payload
    assert seen[-1].headers["Authorization"] == "Bearer unit-test-key-never-real"


def test_opt_in_cloud_memories_are_explicit_and_bounded(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return (
            local("需要帮助", "needs_cloud", "knowledge_gap")
            if req.url.host == "127.0.0.1"
            else cloud()
        )

    app, c = factory(handler)
    saved_memory(c)
    enable(c, cloud_context="approved_memories")
    post(c, "turns", {"text": "我喜欢喝茶吗"})
    assert "我喜欢喝茶" in seen[-1].content.decode()


@pytest.mark.parametrize("outcome", ["clarification", "refused"])
def test_refusal_and_clarification_do_not_trigger_cloud(factory, outcome):
    seen = []

    def handler(req):
        seen.append(req)
        return local("请补充信息", outcome)

    app, c = factory(handler)
    enable(c)
    post(c, "turns", {"text": "问题", "routing": "cloud_assist"})
    assert len(seen) == 1


def test_manual_cloud_assist_after_local_answer(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local() if req.url.host == "127.0.0.1" else cloud()

    app, c = factory(handler)
    enable(c)
    r = post(c, "turns", {"text": "问题", "routing": "cloud_assist"}).json()
    assert len(seen) == 2 and r["model_route"]["escalation_reason"] == "user_requested"


@pytest.mark.parametrize("failure", ["unavailable", "timeout", "invalid"])
def test_local_failure_uses_configured_cloud(factory, failure):
    def handler(req):
        if req.url.host != "127.0.0.1":
            return cloud()
        if failure == "unavailable":
            raise httpx.ConnectError("offline", request=req)
        if failure == "timeout":
            raise httpx.ReadTimeout("wait", request=req)
        return httpx.Response(
            200, json={"done": True, "message": {"content": "not JSON"}}
        )

    app, c = factory(handler)
    enable(c)
    r = post(c, "turns", {"text": "问题"}).json()
    assert r["reply"] == "云端回答" and r["model_route"]["cloud_used"]
    calls = c.get("/v2/models/invocations").json()
    assert calls[0]["status"] == ("unknown" if failure == "timeout" else "failed")


def test_cloud_unknown_timeout_is_not_retried(factory):
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == "127.0.0.1":
            return local("能力不足", "needs_cloud", "capability_limit")
        raise httpx.ReadTimeout("never include provider details", request=req)

    app, c = factory(handler)
    enable(c)
    a = post(c, "turns", {"text": "问题"}).json()
    post(c, "turns", {"text": "问题"})
    assert len(seen) == 2 and a["model_route"]["cloud_skip_reason"] == "cloud_timeout"
    assert c.get("/v2/models/invocations").json()[-1]["status"] == "unknown"


def test_daily_cloud_request_limit_counts_attempts(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return (
            local("需要帮助", "needs_cloud", "capability_limit")
            if req.url.host == "127.0.0.1"
            else cloud()
        )

    app, c = factory(handler)
    enable(c, cloud_daily_request_limit=1)
    post(c, "turns", {"text": "一"}, "one")
    second = post(c, "turns", {"text": "二"}, "two").json()
    assert second["model_route"]["cloud_skip_reason"] == "cloud_daily_limit_reached"
    assert sum(req.url.host == "provider.test" for req in seen) == 1


def test_cloud_usage_is_priced_and_settled(factory):
    def handler(req):
        return (
            local("需要帮助", "needs_cloud", "capability_limit")
            if req.url.host == "127.0.0.1"
            else cloud()
        )

    app, c = factory(handler)
    enable(
        c,
        cloud_currency="USD",
        cloud_input_cents_per_million=100,
        cloud_output_cents_per_million=200,
    )
    result = post(c, "turns", {"text": "计价问题"}).json()
    assert result["model_route"]["cloud_used"] is True
    invocation = next(
        row
        for row in c.get("/v2/models/invocations").json()
        if row["phase"] == "cloud"
    )
    assert invocation["charge_status"] == "settled"
    assert invocation["cost_microcents"] == 5
    budget = c.get("/v2/models/budget").json()
    assert budget["used_microcents"] == 5
    assert budget["currency"] == "USD"


def test_cloud_cost_limit_blocks_before_egress(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local("需要帮助", "needs_cloud", "capability_limit")

    app, c = factory(handler)
    enable(
        c,
        cloud_output_cents_per_million=1_000_000,
        cloud_daily_cost_limit_cents=1,
    )
    result = post(c, "turns", {"text": "昂贵问题"}).json()
    assert result["model_route"]["cloud_skip_reason"] == "cloud_daily_cost_limit_reached"
    assert all(req.url.host == "127.0.0.1" for req in seen)


def test_model_config_cas_and_credentials_are_write_only(factory):
    app, c = factory()
    r = enable(c)
    assert "unit-test-key" not in json.dumps(r) and r["cloud_key_configured"]
    assert c.put("/v2/models/config", json={"revision": 1}).status_code == 409
    assert "unit-test-key" not in c.get("/v2/events").text
    assert "unit-test-key" not in c.get("/v2/models/invocations").text
    vault = list(app.state.model_settings.vault.directory.glob("*.json"))
    assert len(vault) == 1 and vault[0].stat().st_mode & 0o777 == 0o600
    with app.state.db.sessions() as s:
        assert "unit-test-key" not in app.state.model_settings.record(s).payload
    payload = {k: v for k, v in r.items() if k in ModelConfig.model_fields}
    payload["cloud_base_url"] = "https://other.test/v1"
    assert c.put("/v2/models/config", json=payload).status_code == 422


def test_validation_never_echoes_secret(factory):
    app, c = factory()
    r = c.put(
        "/v2/models/config",
        json={
            "revision": 1,
            "cloud_enabled": True,
            "cloud_api_key": "secret-must-not-echo",
        },
    )
    assert r.status_code == 422 and "secret-must-not-echo" not in r.text
    assert (
        c.put(
            "/v2/models/config",
            json={"revision": 1, "ollama_base_url": "https://external.test"},
        ).status_code
        == 422
    )
    assert (
        c.put(
            "/v2/models/config",
            json={"revision": 1, "cloud_base_url": "http://plain.test/v1"},
        ).status_code
        == 422
    )


def test_installed_models_detection(factory):
    def handler(req):
        return httpx.Response(
            200, json={"models": [{"name": "fixture", "capabilities": ["completion"]}]}
        )

    app, c = factory(handler)
    result = c.get("/v2/models/ollama").json()
    assert result["reachable"] and result["selected_installed"]


def test_auto_proposal_needs_review_and_has_exact_source(factory):
    app, c = factory(
        lambda req: local(
            "我知道了", memories=[{"quote": "我喜欢喝茶", "category": "preference"}]
        )
    )
    r = post(c, "turns", {"text": "我喜欢喝茶"}).json()
    assert c.get("/v2/memories").json() == []
    p = c.get("/v2/memory/proposals").json()[0]
    assert p["id"] in r["memory_proposal_ids"] and p["status"] == "pending"
    assert c.get("/v2/sources/" + p["source_ids"][0]).json()["text"] == "我喜欢喝茶"
    review = {"revision": p["revision"], "decision": "approve"}
    a = post(c, "memory/proposals/" + p["id"] + "/review", review, "approve").json()
    assert (
        post(c, "memory/proposals/" + p["id"] + "/review", review, "approve").json()[
            "memory_id"
        ]
        == a["memory_id"]
    )
    assert (
        post(c, "memory/proposals/" + p["id"] + "/review", review, "other").status_code
        == 409
    )
    assert len(c.get("/v2/memories").json()) == 1
    assert c.get("/v2/memories?q=喝茶").json()["results"]


def test_unquoted_model_candidate_is_discarded(factory):
    app, c = factory(lambda req: local(memories=[{"quote": "我喜欢喝咖啡"}]))
    post(c, "turns", {"text": "我喜欢喝茶"})
    assert c.get("/v2/memory/proposals").json() == []
    assert any(
        e["type"] == "memory.proposal_discarded" for e in c.get("/v2/events").json()
    )


def test_reject_and_memory_off_do_not_save(factory):
    app, c = factory(lambda req: local(memories=[{"quote": "我喜欢喝茶"}]))
    post(c, "turns", {"text": "我喜欢喝茶"})
    p = c.get("/v2/memory/proposals").json()[0]
    post(
        c,
        "memory/proposals/" + p["id"] + "/review",
        {"revision": p["revision"], "decision": "reject"},
        "reject",
    )
    assert not c.get("/v2/memories").json()
    cfg = c.get("/v2/models/config").json()
    data = {k: v for k, v in cfg.items() if k in ModelConfig.model_fields}
    data["memory_mode"] = "off"
    assert c.put("/v2/models/config", json=data).status_code == 200
    post(c, "turns", {"text": "我喜欢喝茶"}, "off")
    assert len(c.get("/v2/memory/proposals").json()) == 1


def test_revision_correction_history_and_latest_recall(factory):
    app, c = factory()
    old = saved_memory(c)
    new = correction(c, old).json()
    assert new["id"] == old["id"] and new["revision"] == old["revision"] + 1
    assert correction(c, old).json()["revision"] == new["revision"]
    assert correction(c, old, key="conflict").status_code == 409
    history = c.get("/v2/memories/" + old["id"] + "/history").json()
    assert [r["text"] for r in history] == ["我喜欢喝茶", "我现在喜欢喝咖啡"]
    assert history[0]["valid_to"] and history[1]["valid_to"] is None
    assert c.get("/v2/memories?q=喝茶").json()["results"] == []
    assert (
        c.get("/v2/memories?q=咖啡").json()["results"][0]["text"] == "我现在喜欢喝咖啡"
    )
    assert (
        c.get("/v2/sources/" + new["source_ids"][0]).json()["source_type"]
        == "owner_correction"
    )


def test_correction_blocks_old_dialogue_and_inflight_reply(factory):
    app, c = factory()
    svc = app.state.service
    t = svc.start_turn("我喜欢喝茶", "t")
    svc.finish_turn(t["id"], text="你喜欢茶")
    m = post(
        c, "memories", {"text": "我喜欢喝茶", "source_ids": [t["evidence_id"]]}, "m"
    ).json()
    context, snapshot = svc.model_context("喝茶")
    active = svc.start_turn("我喜欢什么", "another")
    correction(c, m)
    result = svc.finish_turn(active["id"], text="旧回答", snapshot=snapshot)
    assert result["reply"] is None and result["error"] == "context_snapshot_invalidated"
    context, _ = svc.model_context("咖啡")
    assert "你喜欢茶" not in json.dumps(context, ensure_ascii=False)


def test_forget_erases_versions_caches_and_suppresses_original(factory):
    app, c = factory()
    m = saved_memory(c)
    new = correction(c, m).json()
    assert (
        c.delete(
            "/v2/memories/" + m["id"] + "?revision=" + str(new["revision"])
        ).status_code
        == 200
    )
    assert c.get("/v2/memories").json() == []
    assert c.get("/v2/memories/" + m["id"] + "/history").json() == []
    replay = correction(c, m).json()
    assert "text" not in replay
    assert (
        post(
            c,
            "memory/proposals",
            {"text": new["text"], "source_id": new["source_ids"][0]},
            "again",
        ).status_code
        == 409
    )
    context, _ = app.state.service.model_context("喝茶 咖啡")
    assert context["entries"] == []


def test_delete_source_invalidates_pending_review(factory):
    app, c = factory()
    source = material(c)
    p = post(
        c, "memory/proposals", {"text": "我喜欢喝茶", "source_id": source["id"]}
    ).json()
    c.delete("/v2/records/" + source["id"] + "?revision=1")
    assert (
        post(
            c,
            "memory/proposals/" + p["id"] + "/review",
            {"revision": p["revision"], "decision": "approve"},
            "review",
        ).status_code
        == 409
    )
    assert not c.get("/v2/memories").json()


def test_concurrent_review_has_one_winner(factory):
    app, c = factory()
    source = material(c)
    p = post(
        c, "memory/proposals", {"text": "我喜欢喝茶", "source_id": source["id"]}
    ).json()
    with ThreadPoolExecutor(2) as pool:

        def review(i):
            return post(
                c,
                "memory/proposals/" + p["id"] + "/review",
                {"revision": p["revision"], "decision": "approve"},
                "device-" + str(i),
            ).status_code

        results = list(pool.map(review, range(2)))
    assert sorted(results) == [200, 409] and len(c.get("/v2/memories").json()) == 1


def test_no_cloud_dispatch_after_cancel_or_source_change(factory):
    seen = []
    holder = {}

    def handler(req):
        seen.append(req)
        holder["app"].state.service.cancel(
            holder["app"].state.service.list("turn")[0]["id"]
        )
        return local("需要帮助", "needs_cloud", "capability_limit")

    app, c = factory(handler)
    holder["app"] = app
    enable(c)
    r = post(c, "turns", {"text": "问题"}).json()
    assert r["status"] == "interrupted" and len(seen) == 1


def test_prompt_size_is_checked_without_silent_truncation(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local()

    app, c = factory(handler)
    r = post(c, "turns", {"text": "长" * 16000}).json()
    assert r["error"] == "local_input_too_large" and not seen


def test_restart_retains_model_config_memory_versions_and_review(factory, tmp_path):
    app, c = factory()
    m = saved_memory(c)
    new = correction(c, m).json()
    enable(c)
    url = app.state.db.engine.url.render_as_string(hide_password=False)
    restarted = create_app(url, token="test")
    other = TestClient(restarted)
    other.headers["Authorization"] = "Bearer test"
    assert other.get("/v2/models/config").json()["cloud_key_configured"]
    assert other.get("/v2/memories").json()[0]["text"] == new["text"]
    assert len(other.get("/v2/memories/" + m["id"] + "/history").json()) == 2


def test_key_clear_removes_retired_private_file(factory):
    app, c = factory()
    cfg = enable(c)
    directory = app.state.model_settings.vault.directory
    assert len(list(directory.glob("*.json"))) == 1
    payload = {k: v for k, v in cfg.items() if k in ModelConfig.model_fields}
    payload.update(cloud_enabled=False, clear_cloud_key=True)
    r = c.put("/v2/models/config", json=payload)
    assert r.status_code == 200 and not r.json()["cloud_key_configured"]
    assert not list(directory.glob("*.json"))


def test_no_cloud_egress_after_memory_correction(factory):
    holder = {}
    seen = []

    def handler(req):
        seen.append(req)
        correction(holder["c"], holder["memory"])
        return local("需要帮助", "needs_cloud", "capability_limit")

    app, c = factory(handler)
    holder["c"] = c
    holder["memory"] = saved_memory(c)
    enable(c)
    r = post(c, "turns", {"text": "我喜欢喝茶吗"}).json()
    assert len(seen) == 1 and r["error"] == "context_snapshot_invalidated"


def test_recovery_marks_expired_dispatch_unknown_without_retry(factory):
    from datetime import datetime, timezone, timedelta

    app, c = factory()
    svc = app.state.service
    turn = svc.start_turn("崩溃前请求", "crashed")
    _, snapshot = svc.model_context("崩溃前请求")
    conf = app.state.model_settings.runtime()
    id = app.state.router.reserve(turn["id"], "local", conf, snapshot, "primary")
    with app.state.db.tx() as s:
        row = s.get(Record, id)
        d = json.loads(row.payload)
        d["deadline_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        row.payload = json.dumps(d)
    restarted = create_app(
        app.state.db.engine.url.render_as_string(hide_password=False), token="test"
    )
    assert restarted.state.service.list("model_invocation")[0]["status"] == "unknown"
    replay = svc.start_turn("崩溃前请求", "crashed")
    current = next(t for t in svc.list("turn") if t["id"] == turn["id"])
    assert (
        current["status"] == "failed"
        and current["error"] == "inference_outcome_unknown"
    )
    assert len(svc.list("model_invocation")) == 1


@pytest.mark.parametrize("phase", ["before_reserve", "after_settle", "active", "fresh"])
def test_recover_pending_chat_across_dispatch_boundaries(factory, phase):
    from datetime import datetime, timezone, timedelta

    app, _ = factory()
    svc = app.state.service
    router = app.state.router
    turn = svc.start_turn("恢复检查", "orphan-recovery")
    if phase in ("after_settle", "active"):
        invocation = router.reserve(turn["id"], "local", app.state.model_settings.runtime(), {}, "primary")
        if phase == "after_settle":
            router.settle(invocation, "completed")
    if phase != "fresh":
        with app.state.db.tx() as s:
            s.get(Record, turn["id"]).created_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

    router.recover_stale()
    current = next(row for row in svc.list("turn") if row["id"] == turn["id"])
    if phase in ("active", "fresh"):
        assert current["status"] == "pending"
    else:
        assert current["status"] == "failed" and current["error"] == "inference_outcome_unknown"
        assert svc.start_turn("新消息", "after-recovery")["status"] == "pending"


def test_worker_cycle_recovers_expired_dispatch_without_api_restart(factory, tmp_path):
    from datetime import datetime, timezone, timedelta

    from fairy.autonomy import AutonomyService
    from fairy.store import now
    from fairy.worker import run_cycle

    app, c = factory()
    svc = app.state.service
    turn = svc.start_turn("后台崩溃请求", "worker-crash")
    _, snapshot = svc.model_context("后台崩溃请求")
    conf = app.state.model_settings.runtime()
    id = app.state.router.reserve(turn["id"], "local", conf, snapshot, "primary")
    with app.state.db.tx() as s:
        row = s.get(Record, id)
        d = json.loads(row.payload)
        d["deadline_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        row.payload = json.dumps(d)
    state = tmp_path / "worker-state"
    state.mkdir()
    assert (
        run_cycle(app.state.db, AutonomyService(app.state.db), str(state), now(), 1)
        is True
    )
    assert svc.list("model_invocation")[0]["status"] == "unknown"
    current = next(t for t in svc.list("turn") if t["id"] == turn["id"])
    assert current["status"] == "failed"
    assert len(svc.list("model_invocation")) == 1


def test_model_memory_write_claim_is_grounded_in_actual_receipt(factory):
    app, c = factory(
        lambda req: local(
            "好的，我记住了：我喜欢喝茶。还有其他问题吗？",
            memories=[{"quote": "我喜欢喝茶"}],
        )
    )
    result = post(c, "turns", {"text": "我喜欢喝茶"}).json()
    assert "我记住了" not in result["reply"] and "待审阅" in result["reply"]
    assert result["memory_receipt"] == {
        "status": "pending_review",
        "long_term_memory_written": False,
    }
    assert not c.get("/v2/memories").json()


def test_delete_historical_source_keeps_independent_current_correction(factory):
    app, c = factory()
    old = saved_memory(c)
    new = correction(c, old).json()
    assert (
        c.delete("/v2/records/" + old["source_ids"][0] + "?revision=1").status_code
        == 200
    )
    assert c.get("/v2/memories").json()[0]["text"] == new["text"]
    assert c.get("/v2/memories", params={"q": "咖啡"}).json()["results"]


def test_personal_recall_uses_only_confirmed_facts_not_poisoned_dialogue(factory):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return local("你喜欢喝茉莉花茶。")

    app, c = factory(handler)
    memory = saved_memory(c, "我现在喜欢喝温水。")
    old = app.state.service.start_turn("随便聊聊", "poison")
    app.state.service.finish_turn(old["id"], text="你喜欢喝茉莉花茶。")
    result = post(c, "turns", {"text": "我喜欢喝什么？"}).json()
    assert "温水" in result["reply"] and "茉莉花茶" not in result["reply"]
    assert result["model_route"]["used_memory_ids"] == [memory["id"]]
    assert result["model_route"]["question_subject"] == "owner"
    context = json.loads(seen[0]["messages"][1]["content"].split("：", 1)[1])
    assert all(e["kind"] == "quoted_memory" for e in context)
    assert context[0]["subject"] == "owner" and context[0]["speaker"] == "owner"
    assert context[0]["statement"] == "用户现在喜欢喝温水。"
    assert context[0]["quote"] == "我现在喜欢喝温水。"
    assert "我喜欢喝" not in result["reply"]


def test_forgotten_personal_question_is_owner_unknown_even_if_model_invents(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local(
            "用户询问我喜欢喝什么，我喜欢喝茉莉花茶。", "needs_cloud", "knowledge_gap"
        )

    app, c = factory(handler)
    m = saved_memory(c, "我现在喜欢喝温水。")
    enable(c)
    c.delete("/v2/memories/" + m["id"] + "?revision=1")
    result = post(
        c, "turns", {"text": "我喜欢喝什么？如果没有我的记录，请直接说明不知道。"}
    ).json()
    assert result["model_route"]["question_subject"] == "owner"
    assert result["model_route"]["answer_basis"] == "no_confirmed_memory"
    assert result["model_route"]["used_memory_ids"] == []
    assert "不知道你喜欢喝什么" in result["reply"]
    assert all(
        term not in result["reply"]
        for term in ("温水", "茉莉花茶", "用户询问我", "我喜欢喝")
    )
    assert len(seen) == 1


def test_assistant_question_does_not_use_owner_preferences(factory):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return local("我喜欢喝温水。")

    app, c = factory(handler)
    saved_memory(c, "我现在喜欢喝温水。")
    result = post(c, "turns", {"text": "你喜欢喝什么？"}).json()
    assert result["model_route"]["question_subject"] == "assistant"
    assert result["model_route"]["answer_basis"] == "assistant_identity"
    assert "温水" not in result["reply"] and "还没有特别偏爱的饮品" in result["reply"]
    assert "温水" not in seen[0]["messages"][1]["content"]


def test_reviewed_subject_and_subject_correction_are_preserved(factory):
    app, c = factory()
    source = material(c, "我喜欢喝温水。")
    p = post(
        c, "memory/proposals", {"text": "我喜欢喝温水。", "source_id": source["id"]}
    ).json()
    r = post(
        c,
        "memory/proposals/" + p["id"] + "/review",
        {"revision": p["revision"], "decision": "approve", "subject": "other"},
        "review-other",
    ).json()
    m = c.get("/v2/memories").json()[0]
    assert m["subject"] == "other"
    result = post(c, "turns", {"text": "我喜欢喝什么？"}, "question").json()
    assert result["model_route"]["answer_basis"] == "no_confirmed_memory"
    fixed = c.patch(
        "/v2/memories/" + m["id"],
        json={
            "revision": m["revision"],
            "text": m["text"],
            "reason": "明确指的是用户本人",
            "subject": "owner",
        },
        headers={"Idempotency-Key": "subject-correct"},
    ).json()
    assert fixed["subject"] == "owner"
    assert [
        v["subject"] for v in c.get("/v2/memories/" + m["id"] + "/history").json()
    ] == ["other", "owner"]


def test_explicit_memory_statement_ack_has_correct_subject(factory):
    app, c = factory(
        lambda req: local(
            "我喜欢喝茉莉花茶。", memories=[{"quote": "我喜欢喝茉莉花茶。"}]
        )
    )
    result = post(c, "turns", {"text": "请记住，我喜欢喝茉莉花茶。"}).json()
    assert "关于你的待审阅" in result["reply"]
    assert "我喜欢" not in result["reply"] and "我记住了" not in result["reply"]
    assert result["memory_receipt"]["long_term_memory_written"] is False


def test_task_classification_covers_four_lanes():
    from fairy.model_settings import classify_task

    assert classify_task("帮我写一段 python 脚本") == "code"
    assert classify_task("证明这个方程有解") == "reasoning"
    assert classify_task("帮我润色这段文案") == "writing"
    assert classify_task("今天天气怎么样") == "chat"
    assert classify_task("```js\nconsole.log(1)\n```") == "code"


def config_payload(c, **extra):
    cfg = c.get("/v2/models/config").json()
    payload = {k: v for k, v in cfg.items() if k in ModelConfig.model_fields}
    payload.update(extra)
    return payload


def test_model_profiles_crud_and_key_isolation(factory):
    app, c = factory()
    r = c.put(
        "/v2/models/config",
        json=config_payload(
            c,
            local_profiles=[
                {"id": "coder", "name": "代码模型", "model": "qwen2.5-coder:7b"}
            ],
            cloud_profiles=[
                {
                    "id": "gpt",
                    "name": "云端主力",
                    "base_url": "https://api.provider.test/v1",
                    "model": "cloud-pro",
                    "api_key": "profile-key-never-real",
                    "input_cents_per_million": 100,
                    "output_cents_per_million": 200,
                }
            ],
            task_routes={
                "chat": {"local": "default", "cloud": "default"},
                "reasoning": {"local": "default", "cloud": "gpt"},
                "code": {"local": "coder", "cloud": "default"},
                "writing": {"local": "default", "cloud": "default"},
            },
        ),
    )
    assert r.status_code == 200, r.text
    cfg = r.json()
    assert "profile-key-never-real" not in json.dumps(cfg)
    assert "profile-key-never-real" not in c.get("/v2/events").text
    profile = cfg["cloud_profiles"][0]
    assert profile["key_configured"] and not profile["ready"]
    assert "credential_ref" not in profile and "api_key" not in profile
    vault = list(app.state.model_settings.vault.directory.glob("*.json"))
    assert len(vault) == 1 and vault[0].stat().st_mode & 0o777 == 0o600
    with app.state.db.sessions() as s:
        assert (
            "profile-key-never-real"
            not in app.state.model_settings.record(s).payload
        )
    again = c.put("/v2/models/config", json=config_payload(c))
    assert again.status_code == 200, again.text
    assert again.json()["cloud_profiles"][0]["key_configured"]
    assert len(list(app.state.model_settings.vault.directory.glob("*.json"))) == 1
    payload = config_payload(c)
    payload["cloud_profiles"][0]["enabled"] = True
    enabled = c.put("/v2/models/config", json=payload)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["cloud_profiles"][0]["ready"]
    payload = config_payload(c, cloud_profiles=[])
    payload["task_routes"]["reasoning"]["cloud"] = "default"
    removed = c.put("/v2/models/config", json=payload)
    assert removed.status_code == 200, removed.text
    assert not list(app.state.model_settings.vault.directory.glob("*.json"))


def test_task_route_selects_local_profile(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local("代码回答")

    app, c = factory(handler)
    r = c.put(
        "/v2/models/config",
        json=config_payload(
            c,
            local_profiles=[
                {"id": "coder", "name": "代码模型", "model": "coder-fixture"}
            ],
            task_routes={
                "chat": {"local": "default", "cloud": "default"},
                "reasoning": {"local": "default", "cloud": "default"},
                "code": {"local": "coder", "cloud": "default"},
                "writing": {"local": "default", "cloud": "default"},
            },
        ),
    )
    assert r.status_code == 200, r.text
    code_turn = post(c, "turns", {"text": "帮我写一个 python 函数"}).json()
    route = code_turn["model_route"]
    assert route["task"] == "code" and route["local_profile"] == "代码模型"
    assert route["model"] == "coder-fixture"
    assert json.loads(seen[-1].content)["model"] == "coder-fixture"
    chat_turn = post(c, "turns", {"text": "你好"}, "chat-turn").json()
    assert chat_turn["model_route"]["task"] == "chat"
    assert chat_turn["model_route"]["local_profile"] == "默认"
    assert json.loads(seen[-1].content)["model"] == "fixture"


def classifier(reply):
    return httpx.Response(
        200, json={"done": True, "message": {"content": json.dumps(reply)}}
    )


def is_classifier_request(req):
    try:
        body = json.loads(req.content)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("options", {}).get("num_predict") == 1024


def routing_config(c, **extra):
    return config_payload(
        c,
        local_profiles=[
            {"id": "coder", "name": "代码模型", "model": "coder-fixture"}
        ],
        task_routes={
            "chat": {"local": "default", "cloud": "default"},
            "reasoning": {"local": "default", "cloud": "default"},
            "code": {"local": "coder", "cloud": "default"},
            "writing": {"local": "default", "cloud": "default"},
        },
        **extra,
    )


def test_smart_routing_model_fallback_selects_profile(factory):
    seen = []

    def handler(req):
        seen.append(req)
        if is_classifier_request(req):
            return classifier("code")
        return local("代码回答")

    app, c = factory(handler)
    r = c.put("/v2/models/config", json=routing_config(c))
    assert r.status_code == 200, r.text
    result = post(c, "turns", {"text": "帮我看看这段东西哪里不对"}).json()
    route = result["model_route"]
    assert route["task"] == "code" and route["task_classifier"] == "model"
    assert route["local_profile"] == "代码模型"
    assert json.loads(seen[-1].content)["model"] == "coder-fixture"
    guesses = [req for req in seen if is_classifier_request(req)]
    assert len(guesses) == 1
    assert json.loads(guesses[0].content)["model"] == "fixture"


def test_smart_routing_bare_word_content_still_routes(factory):
    def handler(req):
        if is_classifier_request(req):
            return httpx.Response(
                200, json={"done": True, "message": {"content": "code"}}
            )
        return local("代码回答")

    app, c = factory(handler)
    assert c.put("/v2/models/config", json=routing_config(c)).status_code == 200
    result = post(c, "turns", {"text": "帮我看看这段东西哪里不对"}).json()
    route = result["model_route"]
    assert route["task"] == "code" and route["task_classifier"] == "model"
    assert route["local_profile"] == "代码模型"


def test_smart_routing_garbage_guess_stays_chat(factory):
    seen = []

    def handler(req):
        seen.append(req)
        if is_classifier_request(req):
            return classifier("我觉得这更像是在闲聊，不需要特别处理。")
        return local()

    app, c = factory(handler)
    assert c.put("/v2/models/config", json=routing_config(c)).status_code == 200
    result = post(c, "turns", {"text": "帮我看看这段东西哪里不对"}).json()
    route = result["model_route"]
    assert route["task"] == "chat" and route["task_classifier"] == "keywords"
    assert json.loads(seen[-1].content)["model"] == "fixture"


def test_smart_routing_skipped_with_default_routes(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return local()

    app, c = factory(handler)
    result = post(c, "turns", {"text": "你好呀"}).json()
    route = result["model_route"]
    assert route["task"] == "chat" and route["task_classifier"] == "keywords"
    assert not any(is_classifier_request(req) for req in seen)


def test_smart_routing_toggle_off(factory):
    seen = []

    def handler(req):
        seen.append(req)
        if is_classifier_request(req):
            return classifier("code")
        return local()

    app, c = factory(handler)
    payload = routing_config(c)
    payload["smart_task_routing"] = False
    assert c.put("/v2/models/config", json=payload).status_code == 200
    result = post(c, "turns", {"text": "帮我看看这段东西哪里不对"}).json()
    route = result["model_route"]
    assert route["task"] == "chat" and route["task_classifier"] == "keywords"
    assert not any(is_classifier_request(req) for req in seen)


def test_smart_routing_classifier_failure_stays_chat(factory):
    def handler(req):
        if is_classifier_request(req):
            return httpx.Response(500)
        return local()

    app, c = factory(handler)
    assert c.put("/v2/models/config", json=routing_config(c)).status_code == 200
    result = post(c, "turns", {"text": "帮我看看这段东西哪里不对"}).json()
    route = result["model_route"]
    assert route["task"] == "chat" and route["task_classifier"] == "keywords"
    assert result["reply"] == "本地回答"


def test_task_route_cloud_profile_fallback_is_priced(factory):
    seen = []

    def handler(req):
        seen.append(req)
        return (
            local("需要帮助", "needs_cloud", "capability_limit")
            if req.url.host == "127.0.0.1"
            else cloud()
        )

    app, c = factory(handler)
    r = c.put(
        "/v2/models/config",
        json=config_payload(
            c,
            cloud_profiles=[
                {
                    "id": "reason",
                    "name": "推理云",
                    "base_url": "https://api.provider.test/v1",
                    "model": "cloud-reason",
                    "enabled": True,
                    "api_key": "reason-key-never-real",
                    "input_cents_per_million": 100,
                    "output_cents_per_million": 200,
                }
            ],
            task_routes={
                "chat": {"local": "default", "cloud": "default"},
                "reasoning": {"local": "default", "cloud": "reason"},
                "code": {"local": "default", "cloud": "default"},
                "writing": {"local": "default", "cloud": "default"},
            },
        ),
    )
    assert r.status_code == 200, r.text
    result = post(c, "turns", {"text": "推导这个数学结论"}).json()
    route = result["model_route"]
    assert route["task"] == "reasoning" and route["cloud_used"]
    assert route["cloud_profile"] == "推理云"
    cloud_req = next(req for req in seen if req.url.host == "api.provider.test")
    assert cloud_req.headers["Authorization"] == "Bearer reason-key-never-real"
    assert json.loads(cloud_req.content)["model"] == "cloud-reason"
    invocation = next(
        row
        for row in c.get("/v2/models/invocations").json()
        if row["phase"] == "cloud"
    )
    assert invocation["charge_status"] == "settled"
    assert invocation["cost_microcents"] == 5
    chat_turn = post(c, "turns", {"text": "你好"}, "chat-only").json()
    assert chat_turn["model_route"]["cloud_used"] is False
    assert chat_turn["model_route"]["cloud_skip_reason"] == "cloud_disabled"


def test_legacy_model_config_payload_normalizes(factory):
    app, c = factory()
    with app.state.db.tx() as s:
        row = app.state.model_settings.record(s)
        data = json.loads(row.payload)
        for key in ("local_profiles", "cloud_profiles", "task_routes"):
            data.pop(key, None)
        row.payload = json.dumps(data)
    cfg = c.get("/v2/models/config").json()
    assert cfg["local_profiles"] == [] and cfg["cloud_profiles"] == []
    assert cfg["task_routes"]["code"] == {"local": "default", "cloud": "default"}
    result = post(c, "turns", {"text": "你好"}).json()
    assert result["model_route"]["task"] == "chat"
    assert result["model_route"]["local_profile"] == "默认"


def test_profile_validation_rejects_bad_refs_and_ids(factory):
    app, c = factory()
    routes = c.get("/v2/models/config").json()["task_routes"]
    routes["code"]["local"] = "ghost"
    r = c.put("/v2/models/config", json=config_payload(c, task_routes=routes))
    assert r.status_code == 422
    dup = [
        {"id": "same", "name": "甲", "model": "m1"},
        {"id": "same", "name": "乙", "model": "m2"},
    ]
    r = c.put("/v2/models/config", json=config_payload(c, local_profiles=dup))
    assert r.status_code == 422
    reserved = [{"id": "default", "name": "保留", "model": "m"}]
    r = c.put("/v2/models/config", json=config_payload(c, local_profiles=reserved))
    assert r.status_code == 422
    r = c.put(
        "/v2/models/config",
        json=config_payload(
            c,
            cloud_profiles=[
                {
                    "id": "nokey",
                    "name": "未配密钥",
                    "base_url": "https://api.provider.test/v1",
                    "model": "cloud-pro",
                    "enabled": True,
                }
            ],
        ),
    )
    assert r.status_code == 422 and "cloud_profile_key_required" in r.text


def test_turn_receipt_input_processing_and_action_are_independent(factory):
    app, client = factory()
    svc = app.state.service
    turn = svc.start_turn("私人测试输入", "turn")
    path = f"/v2/turns/{turn['id']}/receipt"
    assert TestClient(app).get(path).status_code == 401
    pending = client.get(path)
    assert pending.status_code == 200 and pending.headers["cache-control"] == "no-store"
    data = pending.json()
    assert data["input"]["status"] == "received"
    assert data["processing"] == {"status": "pending", "understanding_verified": False}
    assert data["memory"]["status"] == "not_written"
    assert data["execution"]["status"] == "no_receipt"
    assert "私人测试输入" not in pending.text

    svc.cancel(turn["id"])
    assert client.get(path).json()["processing"]["status"] == "interrupted"
    failed = svc.start_turn("测试异常", "turn-fail")
    svc.finish_turn(failed["id"], error="model_failed")
    assert client.get(f"/v2/turns/{failed['id']}/receipt").json()["processing"]["status"] == "failed"

    completed = svc.start_turn("测试普通回合", "turn-complete")
    svc.finish_turn(completed["id"], text="已执行动作")
    observed = client.get(f"/v2/turns/{completed['id']}/receipt").json()
    assert observed["processing"] == {"status": "processed", "understanding_verified": False}
    assert observed["execution"]["status"] == "no_receipt"


@pytest.mark.parametrize("retire", ["correct", "forget"])
def test_turn_receipt_uses_current_review_state_without_exposing_text(factory, retire):
    app, client = factory()
    svc = app.state.service
    turn = svc.start_turn("测试偏好绿茶，也喜欢浅色", "turn")
    path = f"/v2/turns/{turn['id']}/receipt"
    result = svc.finish_turn(turn["id"], text="私人答复", proposals=[
        {"quote": "偏好绿茶", "category": "fact"}, {"quote": "喜欢浅色", "category": "fact"}
    ])
    proposals = result["memory_proposal_ids"]
    assert client.get(path).json()["memory"]["counts"]["pending_review"] == 2
    for index, decision in enumerate(["approve", "reject"]):
        response = post(client, f"memory/proposals/{proposals[index]}/review",
                        {"revision": 1, "decision": decision}, "review-" + decision)
        assert response.status_code == 200, response.text
    receipt = client.get(path)
    assert receipt.json()["memory"] == {
        "status": "mixed",
        "counts": {"pending_review": 0, "confirmed": 1, "rejected": 1, "unavailable": 0},
    }
    assert "偏好绿茶" not in receipt.text and "私人答复" not in receipt.text
    memory = client.get("/v2/memories").json()[0]
    if retire == "correct":
        assert correction(client, memory).status_code == 200
    else:
        assert client.delete(f"/v2/memories/{memory['id']}?revision={memory['revision']}").status_code == 200
    assert client.get(path).status_code == 404
    assert client.get(f"/v2/turns/{memory['id']}/receipt").status_code == 404


def test_chat_mood_matches_pet_state_and_stays_local(factory):
    prompts = {}

    def handler(req):
        prompts[req.url.path] = json.loads(req.content)["messages"]
        return local() if req.url.path == "/api/chat" else cloud()

    _, client = factory(handler)
    enable(client, cloud_context="approved_memories")
    approval = post(client, "approvals", {"title": "私人待办标题", "text": "私人待办内容"}, "approval")
    approval.raise_for_status()
    mood = client.get("/v2/pet/state").json()
    assert mood["mood"] == "waiting"

    turn = post(client, "turns", {"text": "陪我聊两句", "routing": "cloud_assist"}).json()
    assert turn["model_route"]["cloud_used"]
    local_prompt = json.dumps(prompts["/api/chat"], ensure_ascii=False)
    cloud_prompt = json.dumps(prompts["/v1/chat/completions"], ensure_ascii=False)
    records = json.loads(prompts["/api/chat"][1]["content"].split("：", 1)[1])
    expression = next(record for record in records if record["kind"] == "assistant_expression")
    assert expression["mood"] == mood["label"]
    assert "assistant_expression" not in cloud_prompt
    assert "私人待办" not in local_prompt + cloud_prompt


@pytest.mark.parametrize("media_type", ["text", "audio"])
def test_persona_uses_only_local_character_fields(factory, tmp_path, monkeypatch, media_type):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    folder = tmp_path / "identity"
    folder.mkdir()
    (folder / "persona.yaml").write_text(
        "status: confirmed\nidentity:\n  name: Fairy\n  relationship: 排练搭档\n  home: /private/operator/drive\n"
        "seeds:\n  - id: honesty\n    text: 先校对台词\n  - id: curiosity\n    text: 留意剧本的变化\n"
        "style:\n  tone: 用戏剧社的俚语\n  sentence: 一次说一个场景\n"
        "  humor: 冷幽默\n  avoid: 拖长尾音\n"
        "private_notes:\n  tone: 私人备注\npermissions:\n  grant: 私人授权\n"
        "toggles:\n  roleplay: false\n  embodiment_metaphor: false\n  auto_recall: true\n"
    )
    prompts = {}

    def handler(request):
        prompts[request.url.path] = json.loads(request.content)["messages"]
        return local() if request.url.path == "/api/chat" else cloud()

    _, client = factory(handler)
    enable(client, cloud_context="approved_memories")
    turn = post(client, "turns", {"text": "我今天过得有点累", "media_type": media_type, "routing": "cloud_assist"}).json()
    assert turn["model_route"]["cloud_used"]
    local_prompt = json.dumps(prompts["/api/chat"], ensure_ascii=False)
    cloud_prompt = json.dumps(prompts["/v1/chat/completions"], ensure_ascii=False)
    for term in ("用戏剧社的俚语", "先校对台词", "留意剧本的变化", "排练搭档"):
        assert term in local_prompt
        assert term not in cloud_prompt
    assert all(term not in local_prompt + cloud_prompt for term in ("私人备注", "私人授权", "auto_recall", "/private/operator/drive"))


def test_assistant_drink_only_uses_an_explicit_reviewed_role_preference(factory):
    _, client = factory()
    saved_memory(client, "我喜欢喝温水。")
    source = material(client, "Fairy喜欢喝柚子茶。")
    proposal = post(client, "memory/proposals",
                    {"text": source["text"], "source_id": source["id"]}, "role-proposal").json()
    reviewed = post(client, f"memory/proposals/{proposal['id']}/review",
                    {"revision": proposal["revision"], "decision": "approve", "subject": "assistant"},
                    "role-review").json()
    turn = post(client, "turns", {"text": "你喜欢喝什么？"}).json()
    assert turn["reply"] == "我偏爱柚子茶。"
    assert turn["model_route"]["used_memory_ids"] == [reviewed["memory_id"]]
    owner = post(client, "turns", {"text": "我喜欢喝什么？"}, "owner-question").json()
    assert "温水" in owner["reply"] and "柚子茶" not in owner["reply"]
