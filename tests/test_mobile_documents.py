import io
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from fairy.app import create_app
from fairy.mobile_attachments import attachment_context
from tests.db import postgres_url
from tests.test_documents_assessment import docx_bytes, pdf_bytes


def meeting_document(suffix):
    background = "Background information is historical. " * 50
    action = "Mira must submit the release checklist by Friday."
    if suffix == ".pdf":
        writer = PdfWriter()
        for paragraph in (background, action):
            writer.append(PdfReader(io.BytesIO(pdf_bytes(paragraph))))
        output = io.BytesIO()
        writer.write(output)
        return output.getvalue()
    if suffix == ".docx":
        paragraphs = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in (background, action))
        return docx_bytes('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                          f'<w:body>{paragraphs}</w:body></w:document>')
    return (background + "\n" + action).encode()


@pytest.mark.parametrize(("suffix", "location"), [(".pdf", "第 2 页"), (".docx", "第 2 段"),
                                                 (".txt", "第 2 行"), (".md", "第 2 行")])
def test_phone_document_question_retrieves_late_source(tmp_path, suffix, location):
    name = "minutes" + suffix
    (tmp_path / name).write_bytes(meeting_document(suffix))
    evidence = attachment_context(tmp_path, name, "file", "When is the release checklist due?")
    assert "Mira must submit" in evidence["excerpt"]
    assert location in json.dumps(evidence, ensure_ascii=False)


def test_phone_document_summary_actions_and_followup_without_model(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    app = create_app(postgres_url(), token="owner")
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    sid = client.post("/v2/sessions", json={"title": "验收"}).json()["session_id"]
    content = "会议决定将试点调整到杭州。\n" + "过去已完成的调研资料。\n" * 130 + "由李华负责复核预算，周五前提交结果。"
    client.put("/v2/files/content", params={"path": "会议.txt"}, content=content.encode()).raise_for_status()

    def send(question, **data):
        response = client.post("/v2/turns/stream", headers={"Idempotency-Key": str(uuid4())},
                               json={"session_id": sid, "text": question, "routing": "cloud_assist", **data})
        response.raise_for_status()
        return json.loads(list(response.iter_lines())[-1])["turn"]

    first = send("总结这份文档", media_type="file", media_ref="会议.txt")
    assert first["status"] == "completed" and "杭州" in first["reply"]
    for question in ("请提取行动项", "那谁负责复核预算？", "何时截止？"):
        followup = send(question)
        assert followup["status"] == "completed" and "李华" in followup["reply"]
        assert "周五" in followup["reply"] and "第 132 行" in followup["reply"]
        assert "过去已完成" not in followup["reply"]
        assert followup["model_route"]["attachment_source_turn_id"] == first["id"]
        assert followup["model_route"]["cloud_used"] is False
    client.delete(f"/v2/sessions/{sid}/messages/{first['id']}-user").raise_for_status()
    after = send("谁负责？")
    assert "来源不可用" in after["reply"] and "李华" not in after["reply"]


def test_local_model_receives_requested_action_evidence_with_source(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    prompts = []

    def local(request):
        assert request.url.path == "/api/chat"
        prompt = json.loads(request.content)["messages"]
        prompts.append(prompt)
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply": "Mira, Friday.", "outcome": "answered", "escalation_reason": "none", "memories": []})}})

    app = create_app(postgres_url(), token="owner", transport=httpx.MockTransport(local))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    client.put("/v2/files/content", params={"path": "minutes.docx"}, content=meeting_document(".docx")).raise_for_status()
    for question, metadata in (("minutes.docx", {"media_type": "file", "media_ref": "minutes.docx"}),
                               ("提取行动项", {})):
        result = client.post("/v2/turns", json={"text": question, "routing": "cloud_assist", **metadata},
                             headers={"Idempotency-Key": str(uuid4())}).json()
        assert result["status"] == "completed"
    assert result["model_route"]["cloud_used"] is False
    assert "minutes.docx" in result["reply"]
    assert "第 2 段" in result["model_route"]["attachment_locations"]
    assert prompts[-1][-1]["content"] == "提取行动项"
    assert "Mira must submit" in prompts[-1][1]["content"] and "第 2 段" in prompts[-1][1]["content"]


@pytest.mark.parametrize("withdraw", ["hide_message", "revise_evidence", "delete_file"])
def test_first_attachment_reply_fences_withdrawal_before_stream_commit(tmp_path, monkeypatch, withdraw):
    from fairy.store import Record

    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")

    def local(request):
        assert json.loads(request.content)["stream"] is False
        [pending] = app.state.service.list("turn")
        if withdraw == "hide_message":
            client.delete(f"/v2/sessions/legacy/messages/{pending['id']}-user").raise_for_status()
        elif withdraw == "delete_file":
            client.delete("/v2/files/item", params={"path": "private.txt"}).raise_for_status()
        else:
            with app.state.db.tx() as s:
                s.get(Record, pending["evidence_id"]).revision += 1
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply": "withdrawn-private-answer", "outcome": "answered",
            "escalation_reason": "none", "memories": []})}})

    app = create_app(postgres_url(), token="owner", transport=httpx.MockTransport(local))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    client.put("/v2/files/content", params={"path": "private.txt"}, content=b"private internal notes").raise_for_status()
    frames = list(client.post("/v2/turns/stream", headers={"Idempotency-Key": str(uuid4())},
                              json={"text": "请解释文档中的决定", "media_type": "file",
                                    "media_ref": "private.txt"}).iter_lines())
    final = json.loads(frames[-1])["turn"]
    assert final["status"] == "failed" and final["error"] == "context_snapshot_invalidated"
    assert all("withdrawn-private-answer" not in line and '"preview"' not in line for line in frames)


def test_document_analysis_overview_and_action_list_with_unlabelled_tasks(tmp_path):
    name = "议程.txt"
    (tmp_path / name).write_text("试点选址已经确定为西安。\n行动项\n- 林可核对清单\n- 周安回访客户\n背景材料\n- 上周实地走访")
    overview = attachment_context(tmp_path, name, "file", "帮我分析这个文档")
    assert "西安" in overview["overview"]
    actions = attachment_context(tmp_path, name, "file", "有哪些行动项？")
    assert "林可核对清单" in actions["overview"] and "周安回访客户" in actions["overview"]
    assert "上周实地走访" not in actions["overview"]


def test_reupload_at_same_path_does_not_reactivate_original_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    app = create_app(postgres_url(), token="owner")
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    params = {"path": "minutes.txt"}
    document = "Rina must sign the report."

    def ask(text, **data):
        response = client.post("/v2/turns", headers={"Idempotency-Key": str(uuid4())}, json={"text": text, **data})
        response.raise_for_status()
        return response.json()

    client.put("/v2/files/content", params=params, content=document.encode()).raise_for_status()
    original = ask("总结这份文档", media_type="file", media_ref=params["path"])
    assert document in original["reply"]
    client.delete("/v2/files/item", params=params).raise_for_status()
    client.put("/v2/files/content", params=params, content=document.encode()).raise_for_status()
    withdrawn = ask("请总结 minutes.txt")
    assert "来源不可用" in withdrawn["reply"] and document not in withdrawn["reply"]
    new = ask("总结这份文档", media_type="file", media_ref=params["path"])
    reply = ask("提取行动项")
    assert document in reply["reply"]
    assert reply["model_route"]["attachment_source_turn_id"] == new["id"] != original["id"]


def test_completed_model_reply_missing_deadline_uses_cited_passage(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    def local(request):
        answer = {"reply": "根据《会议.txt》第 2 行，截止时间为", "outcome": "answered", "escalation_reason": "none"}
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(answer)}})

    with TestClient(create_app(postgres_url(), token="owner", transport=httpx.MockTransport(local)),
                    headers={"Authorization": "Bearer owner"}) as client:
        client.put("/v2/files/content", params={"path": "会议.txt"},
                   content="演示会议纪要。\n由林青负责复核预算，周五前提交结果。".encode()).raise_for_status()
        response = client.post("/v2/turns/stream", headers={"Idempotency-Key": str(uuid4())},
                               json={"text": "何时截止？", "media_type": "file", "media_ref": "会议.txt"})
        turn = json.loads(response.text.splitlines()[-1])["turn"]
        assert turn["status"] == "completed"
        assert "周五" in turn["reply"] and "第 2 行" in turn["reply"]
