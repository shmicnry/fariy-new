"""General suggestions are inert review material even on a perfect static check."""
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fairy import growth_developer as dev


def database(**kwargs):
    config = dict(ollama_base_url="http://localhost:11434", ollama_model="qwen3:4b",
                  cloud_api_key="private-value", cloud_base_url="https://private.invalid")
    row = SimpleNamespace(payload=json.dumps({**config, **kwargs}))

    def scalar(query):
        assert "model_config" in query.compile().params.values()
        return row

    return SimpleNamespace(sessions=lambda: nullcontext(SimpleNamespace(scalar=scalar)))


@pytest.fixture(autouse=True)
def local(monkeypatch):
    original = httpx.AsyncClient
    calls = []
    reply = {
        "function": "def request_parts(phrase):\n    return _request_parts(phrase.replace('提示我', '提醒我'))",
        "test": "def test_missing_receipt():\n    assert request_parts('明天09:00提示我喝水') == ('喝水', '明天09:00')",
    }
    state = {"output": reply, "calls": calls, "show": {"details": {"format": "gguf"}}}

    def handle(req):
        calls.append(req)
        assert req.url.host == "127.0.0.1" and req.method == "POST"
        assert "private" not in req.content.decode()
        if req.url.path == "/api/show":
            return httpx.Response(200, json=state["show"])
        assert req.url.path == "/api/chat"
        if "response" in state:
            return state["response"]
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(state["output"])}})

    def client(**options):
        assert not options["follow_redirects"] and not options["trust_env"]
        assert 0 < options["timeout"] <= 30
        return original(**options, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(dev.httpx, "AsyncClient", client)
    return state


def test_static_only_and_only_the_target_fragment_leaves_the_store(local):
    source = Path(dev.__file__).with_name("chat_reminders.py")
    original = source.read_bytes()
    result = dev.build(database(), "missing_receipt")
    assert source.read_bytes() == original
    assert result["ok"] and result["total"] == result["passed"] > 0, result
    assert len(result["source_hash"]) == 64
    assert "未执行" in result["summary"] and "人工" in result["summary"]
    assert "合成边界样例" in result["summary"] and "尚未确认" in result["summary"]
    assert "b/server/fairy/chat_reminders.py" in result["diff"] and "b/tests/" in result["diff"]
    assert len(local["calls"]) == 2
    request = json.loads(local["calls"][-1].content)
    assert request["model"] == "qwen3:4b" and not request["stream"]
    assert "def request_parts" in str(request) and "def previous_turn" not in str(request)


@pytest.mark.parametrize("issue", ["missing_receipt", "model_failed", "unparsed_schedule"])
def test_offline_real_regression_draft_only(local, issue):
    result = dev.build(database(ollama_model=""), issue)
    assert not local["calls"] and not result["ok"]
    assert "b/tests/" in result["diff"] and "b/server/" not in result["diff"]
    assert "assert " in result["diff"] or "pytest.raises" in result["diff"]
    assert "未执行" in result["summary"] and result["passed"] < result["total"]
    assert "合成边界样例" in result["summary"] and "尚未确认" in result["summary"]


@pytest.mark.parametrize(("issue", "function", "test", "file"), [
    ("unparsed_schedule",
     "def _clause(chunk):\n    return chunk, False, False",
     "def test_title():\n    assert _clause('喝水') == ('喝水', False, False)",
     "chat_schedule.py"),
    ("model_failed",
     "def consistent(self):\n    return self",
     "def test_answer():\n    assert LocalAnswer(reply='好', outcome='answered', escalation_reason='none').reply == '好'",
     "models.py"),
])
def test_code_profile_and_single_target_static_only(local, issue, function, test, file):
    local["output"] = {"function": function, "test": test}
    db = database(task_routes={"code": {"local": "dev"}}, local_profiles=[
        {"id": "dev", "name": "本机编程", "model": "coder:7b"}
    ])
    report = dev.build(db, issue)
    assert report["ok"] and f"b/server/fairy/{file}" in report["diff"]
    assert all(json.loads(request.content)["model"] == "coder:7b" for request in local["calls"])


@pytest.mark.parametrize("issue", [None, [], "unknown", "../secrets", "owner inputs"])
def test_invalid_category_never_queries_data_or_model(local, issue):
    result = dev.build(None, issue)
    assert not local["calls"] and not result["ok"] and not result["diff"]


@pytest.mark.parametrize("base", ["http://127.0.0.1@evil.invalid", "http://user@127.0.0.1",
                                  "https://evil.invalid", "http://127.0.0.1/path"])
def test_network_boundary(local, base):
    assert not dev.build(database(ollama_base_url=base), "missing_receipt")["ok"]
    assert not local["calls"]


def test_localhost_cannot_forward_cloud_alias(local):
    assert not dev.build(database(ollama_model="model:cloud"), "missing_receipt")["ok"]
    assert not local["calls"]
    local["show"]["remote_host"] = "https://example.invalid"
    assert not dev.build(database(), "missing_receipt")["ok"]
    assert [req.url.path for req in local["calls"]] == ["/api/show"]


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://private.invalid"}),
    httpx.Response(500, text="private-error"),
    httpx.Response(200, text="private-error" * 10000),
])
def test_incomplete_answer_does_not_escape_or_leak(local, response):
    local["response"] = response
    report = dev.build(database(), "missing_receipt")
    assert not report["ok"] and "private" not in str(report)
    assert len(local["calls"]) == 2


def test_unspecified_model_completion_cannot_pass(local):
    local["response"] = httpx.Response(200, json={"message": {"content": json.dumps(local["output"])}})
    assert not dev.build(database(), "missing_receipt")["ok"]


@pytest.mark.parametrize(("field", "code"), [
    ("function", "def request_parts(phrase): pass\nopen('unsafe')"),
    ("function", "def request_parts(phrase):\n    import os\n    return None"),
    ("function", "def request_parts(phrase='bad'): return phrase"),
    ("function", "def request_parts(phrase): return phrase.__class__"),
    ("function", "def request_parts(phrase): break"),
    ("test", "def test_generated(): assert True"),
    ("test", "assert request_parts('bad')"),
])
def test_reject_out_of_scope_model_output(local, field, code):
    local["output"][field] = code
    report = dev.build(database(), "missing_receipt")
    assert not report["ok"] and "b/server/" not in report["diff"]


def test_never_executes_model_text_even_if_the_test_looks_useful(local, tmp_path):
    trap = tmp_path / "code-ran"
    local["output"]["test"] = f"def test_missing_receipt():\n    open({str(trap)!r}, 'w')\n    assert request_parts('x')"
    report = dev.build(database(), "missing_receipt")
    assert not report["ok"] and not trap.exists() and str(trap) not in str(report)
