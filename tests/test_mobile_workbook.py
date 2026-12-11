import io
import json
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi.testclient import TestClient
from openpyxl import Workbook

from fairy.app import create_app
from fairy.mobile_attachments import attachment_context
from fairy.models import ModelRouter
from tests.db import postgres_url


def workbook_bytes():
    book = Workbook()
    sheet = book.active
    sheet.title = "月度销售"
    sheet.append(["月份", "销量"])
    sheet.append(["一月", 12])
    sheet.append(["二月", 25])
    sheet.append(["三月", 10])
    sheet.append(["合计", "=SUM(B2:B4)"])
    book.create_sheet("备注").append(["华南地区"])
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def test_xlsx_evidence_and_model_budget(tmp_path):
    (tmp_path / "1.xlsx").write_bytes(workbook_bytes())
    note = attachment_context(tmp_path, "1.xlsx", "file")
    excerpt = note.get("excerpt", "")
    for value in ("月度销售", "5 个非空行", "2 个非空列", "月份", "销量", "47", "25", "二月", "备注", "华南地区", "公式"):
        assert value in excerpt
    note["excerpt"] += "加长数据" * 2000
    messages, _ = ModelRouter.local_messages("最高的月份？", {"entries": [], "attachment": note},
                                            {"local_context_window": 7500, "local_max_output_tokens": 512})
    assert "1.xlsx" in messages[1]["content"] and "月度销售" in messages[1]["content"]


def test_xlsx_bounds_and_failed_parse(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet["A1"], sheet["B1"], sheet["A2000"] = "区域", "销量", "范围之外的秘密"
    output = io.BytesIO()
    book.save(output)
    (tmp_path / "sample.xlsx").write_bytes(output.getvalue())
    excerpt = attachment_context(tmp_path, "sample.xlsx", "file").get("excerpt", "")
    assert "500" in excerpt and "范围之外的秘密" not in excerpt
    with ZipFile(tmp_path / "big.xlsx", "w", ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b" " * 33_000_000)
    assert "限额" in attachment_context(tmp_path, "big.xlsx", "file").get("status", "")
    (tmp_path / "invalid.xlsx").write_bytes(b"unknown")
    assert "读取" in attachment_context(tmp_path, "invalid.xlsx", "file")["status"]


def test_stream_upload_followup_is_grounded_without_a_model(tmp_path, monkeypatch):
    root = tmp_path / "files"
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root))
    app = create_app(postgres_url(tmp_path), token="owner")
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    sid = client.post("/v2/sessions", json={"title": "销售汇报"}).json()["session_id"]
    other = client.post("/v2/sessions", json={"title": "其他"}).json()["session_id"]
    ref = str(uuid4()) + "-1.xlsx"
    client.put("/v2/files/content", params={"path": ref}, content=workbook_bytes()).raise_for_status()

    def send(topic, text, **data):
        response = client.post("/v2/turns/stream", headers={"Idempotency-Key": str(uuid4())},
                               json={"session_id": topic, "text": text, **data})
        response.raise_for_status()
        return json.loads(list(response.iter_lines())[-1])["turn"]

    first = send(sid, "1.xlsx", media_type="file", media_ref=ref)
    followup = send(sid, "帮我分析这个文档", routing="cloud_assist")
    for turn in (first, followup):
        assert turn["status"] == "completed" and "月度销售" in turn["reply"] and "47" in turn["reply"]
        assert turn["model_route"]["cloud_used"] is False and ref not in turn["reply"]
    assert "月度销售" not in (send(other, "帮我分析这个文档").get("reply") or "")
    assert "月度销售" not in (send(sid, "晚安").get("reply") or "")
    client.delete(f"/v2/sessions/{sid}/messages/{first['id']}-user").raise_for_status()
    assert "月度销售" not in (send(sid, "帮我分析这个文档").get("reply") or "")


def test_failed_upload_reply_still_supplies_specific_question_to_local_model(tmp_path, monkeypatch):
    import httpx

    root = tmp_path / "files"
    root.mkdir()
    (root / "1.xlsx").write_bytes(workbook_bytes())
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    calls = []

    def model(request):
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply": "二月的销量最高，B3 为 25。", "outcome": "answered",
            "escalation_reason": "none", "memories": []})}})

    app = create_app(postgres_url(tmp_path), token="owner", transport=httpx.MockTransport(model))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    service = app.state.service
    first = service.start_turn("1.xlsx", "old-upload", "local_only", media_type="file", media_ref="1.xlsx")
    service.finish_turn(first["id"], error="model_failed")
    result = client.post("/v2/turns", json={"text": "哪个月销量最高？", "routing": "cloud_assist"},
                         headers={"Idempotency-Key": "followup"}).json()
    assert len(calls) == 1
    assert "月度销售" in calls[0]["messages"][1]["content"] and "二月" in calls[0]["messages"][1]["content"]
    assert result["status"] == "completed" and result["reply"] == "二月的销量最高，B3 为 25。"
    assert result["model_route"]["cloud_used"] is False


def test_workbook_overview_reports_business_findings(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "门店销售"
    sheet.append(["门店", "编号", "销量", "备注"])
    sheet.append(["杭州", 100001, 12, "春季"])
    sheet.append(["宁波", 100002, 25, None])
    sheet.append(["合计", 0, 37, None])
    book.save(tmp_path / "门店.xlsx")
    evidence = attachment_context(tmp_path, "门店.xlsx", "file")
    summary = evidence.get("overview", "")
    assert "门店" in summary and "销量" in summary and "37" in summary
    assert "宁波" in summary and "25" in summary and "杭州" in summary
    assert "74" not in summary and "200003" not in summary and "A=" not in summary
    assert "空" in summary


def test_document_reference_picks_latest_document_among_other_media(tmp_path):
    from fairy.mobile_attachments import turn_attachment

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    (tmp_path / "earlier.txt").write_text("较早的材料")
    (tmp_path / "newer.txt").write_text("最新的材料")
    (tmp_path / "picture.png").write_bytes(b"picture")
    for filename, media_type in [("earlier.txt", "file"), ("newer.txt", "file"), ("picture.png", "image")]:
        turn = service.start_turn(filename, filename, media_type=media_type, media_ref=filename)
        service.finish_turn(turn["id"], text="已收到")
    current = service.start_turn("帮我分析这个文档", "followup")
    def evidence(question):
        return turn_attachment(app.state.db, tmp_path, question, current, {}, True)
    assert evidence("帮我分析这个文档").get("excerpt") == "最新的材料"
    assert evidence("请总结 earlier.txt").get("excerpt") == "较早的材料"
    assert evidence("说说这张图").get("image")
    assert "当前会话" in evidence("帮我分析 absent.txt")["unavailable"]
    assert turn_attachment(app.state.db, tmp_path, "帮我分析这个文档", current, {}, False) is None


def test_elliptical_followups_reuse_named_source_until_topic_or_content_changes(tmp_path):
    from fairy.mobile_attachments import turn_attachment

    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    for name, value in [("early.txt", "甲地区销量 19"), ("later.txt", "乙地区销量 70")]:
        (tmp_path / name).write_text(value)
        r = service.start_turn(name, name, media_type="file", media_ref=name)
        service.finish_turn(r["id"], text="收到了")
    def ask(question):
        r = service.start_turn(question, str(uuid4()))
        content = turn_attachment(app.state.db, tmp_path, question, r, {}, True)
        service.finish_turn(r["id"], text="测试答复", metadata=(content or {}).get("_source_route"))
        return content

    assert ask("请分析 early.txt")["name"] == "early.txt"
    for question in ("那最高的是哪个月？", "为什么？"):
        assert ask(question)["excerpt"] == "甲地区销量 19"
    assert ask("明天去登山要准备什么") is None
    assert ask("为什么？") is None
    assert ask("请分析 early.txt")["name"] == "early.txt"
    (tmp_path / "early.txt").write_text("替换的材料")
    assert "变更" in ask("为什么？")["unavailable"]


def test_ordinary_prompt_omits_private_attachment_answer(tmp_path):
    app = create_app(postgres_url(tmp_path), token="owner")
    service = app.state.service
    source = service.start_turn("工作簿.xlsx", "upload", media_type="file", media_ref="工作簿.xlsx")
    service.finish_turn(source["id"], text="华南实际销量为 191",
                        metadata={"attachment_source_turn_id": source["id"]})
    ordinary, _ = service.model_context("明天去散步", recalled=[])
    assert "191" not in json.dumps(ordinary, ensure_ascii=False)
    related, _ = service.model_context("为什么？", recalled=[], attachment_source=source["id"])
    assert "191" in json.dumps(related, ensure_ascii=False)


def test_continuous_followups_through_turn_api_keep_original_workbook(tmp_path, monkeypatch, record_mobile_call):
    import httpx

    root = tmp_path / "files"
    root.mkdir()
    (root / "1.xlsx").write_bytes(workbook_bytes())
    (root / "其他.txt").write_text("其他话题材料")
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    prompts = []

    def respond(request):
        assert request.url.path == "/api/chat"
        prompt = json.loads(request.content)["messages"]
        prompts.append(prompt)
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply": "本地答复", "outcome": "answered", "escalation_reason": "none", "memories": []})}})

    app = create_app(postgres_url(tmp_path), token="owner", transport=httpx.MockTransport(respond))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})

    def send(question, **data):
        result = client.post("/v2/turns", json={"text": question, **data},
                             headers={"Idempotency-Key": str(uuid4())}).json()
        assert result["status"] == "completed"
        return result

    first = send("1.xlsx", media_type="file", media_ref="1.xlsx")
    send("其他.txt", media_type="file", media_ref="其他.txt")
    for question in ("请分析 1.xlsx", "那最高的是哪个月？", "为什么？"):
        result = send(question)
        assert result["model_route"]["attachment_source_turn_id"] == first["id"]
        context = prompts[-1][1]["content"]
        assert "月度销售" in context and "其他话题材料" not in context
        record_mobile_call(client, result.get("session_id") or "legacy")
    send("说说登山装备")
    send("为什么？")
    assert "月度销售" not in prompts[-1][1]["content"]
