"""Only an owner-confirmed, current course source may enter one home space."""
import base64
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fairy.knowledge import KnowledgeService
from fairy.store import Record
from tests.test_home import setup


ROOT = "/v2/home"
TEXT = "青鸟项目的预算为六万元。"
FUTURE = "2099-01-01T00:00:00+08:00"


@pytest.fixture
def course(owner_app):
    app, c = owner_app
    setup(c)
    svc = KnowledgeService(app.state.db)
    src = svc.material("预算", TEXT, "course")["material"]
    return svc, c, src, ROOT + "/courses/" + src["id"]


def preview(client, path, space="work"):
    response = client.get(path, params={"space": space}).raise_for_status()
    assert response.headers["Cache-Control"] == "private, no-store"
    assert TEXT not in response.text
    return response.json()


def confirm(client, path, space="work"):
    draft = preview(client, path, space)
    return client.post(path, json={**draft, "confirmed": True}).raise_for_status().json()


def lookup(client, space="work"):
    return client.post(ROOT + "/search", json={"space": space, "query": "青鸟项目"}).raise_for_status().json()["results"]


def test_requires_owner_space_and_explicit_confirmation(course):
    _, c, src, path = course
    draft = preview(c, path)
    assert draft["revision"] == src["revision"] and draft["source_version"] == 1
    assert not lookup(c)
    assert c.get(path).status_code == 422
    assert c.get(path, params={"space": "another"}).status_code == 422
    assert c.post(path, json=draft).status_code == 422
    body = {**draft, "confirmed": True}
    for changed in ({"confirmed": False}, {"confirmed": 1}, {"text": "伪造原文"}, {"space": None}):
        assert c.post(path, json={**body, **changed}).status_code == 422
    device = c.post("/v2/devices", headers={"Idempotency-Key": "device"}, json={"name": "test"}).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    assert c.get(path, params={"space": "work"}, headers=headers).status_code == 403
    assert c.post(path, json=body, headers=headers).status_code == 403
    assert not lookup(c)


def test_checks_live_import_policy_machine_and_source_revisions(course):
    svc, c, src, path = course
    body = {**preview(c, path), "confirmed": True}
    for key in ("revision", "source_version", "home_revision", "space_revision"):
        assert c.post(path, json={**body, key: body[key] + 1}).status_code == 409
    policy = {"goal": "整理", "tools": ["search"], "revision": 0}
    c.put(ROOT + "/spaces/work", json=policy).raise_for_status()
    assert c.get(path, params={"space": "work"}).status_code == 403
    assert c.post(path, json=body).status_code == 403
    c.put(ROOT + "/spaces/work", json={**policy, "revision": 1, "tools": ["import", "search"]}).raise_for_status()
    assert c.post(path, json=body).status_code == 409
    body.update(preview(c, path))
    svc.source_review(src["id"], src["revision"], "primary", "已核对", None)
    assert c.post(path, json=body).status_code == 409
    body.update(preview(c, path))
    c.post(ROOT + "/stop").raise_for_status()
    assert c.post(path, json=body).status_code == 409
    setup(c)
    assert c.post(path, json=body).status_code == 409
    assert not lookup(c)


def test_repeated_import_preserves_space_and_never_replays_a_withdrawal(course):
    svc, c, _, path = course
    body = {**preview(c, path), "confirmed": True}
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda _: c.post(path, json=body).raise_for_status().json(), range(2))
    assert a == b and a["space"] == "work" and a["version"] == 1
    assert len(svc.list("home_passage")) == 1
    assert lookup(c)[0]["id"] == a["id"]
    assert not lookup(c, "life") and not lookup(c, "research")
    c.delete(ROOT + "/knowledge/" + a["id"], params={"space": "work"}).raise_for_status()
    assert c.post(path, json=body).status_code == 409
    assert not lookup(c)
    assert preview(c, path)["restore_id"] == a["id"]
    restored = confirm(c, path)
    assert restored["id"] != a["id"] and restored["version"] == 2
    assert len(svc.list("home_passage")) == 1


@pytest.mark.parametrize("change", ["rejected", "disputed", "expiring", "delete"])
def test_withdrawal_retires_all_copies_indexes_and_grants_but_not_independent_notes(course, change):
    svc, c, src, path = course
    work, life = confirm(c, path), confirm(c, path, "life")
    note = c.post(ROOT + "/knowledge", json={"space": "life", "title": "预算", "text": TEXT}).json()
    c.put(ROOT + "/spaces/work/grants/" + work["id"], json={"target": "research", "allow": True}).raise_for_status()
    assert c.get(ROOT + "/spaces/research").json()["shared"]
    if change == "delete":
        c.delete("/v2/records/" + src["id"], params={"revision": src["revision"]}).raise_for_status()
    else:
        svc.source_review(src["id"], src["revision"], "primary" if change == "expiring" else change,
                          "复核", FUTURE if change == "expiring" else None)
    assert not lookup(c)
    assert [hit["id"] for hit in lookup(c, "life")] == [note["id"]]
    assert not c.get(ROOT + "/spaces/research").json()["shared"]
    for item in (life, work):
        assert c.get(ROOT + "/knowledge/" + item["id"], params={"space": item["space"]}).status_code == 410
    assert c.get(path, params={"space": "work"}).status_code in (409, 410)
    assert all(seg["source"] == note["id"] for seg in svc.list("home_passage"))


def test_changed_web_course_requires_separate_review_and_import(course):
    svc, c, _, _ = course
    link = svc.link("https://example.com", "网页", "link", lambda _: TEXT)
    path = ROOT + "/courses/" + link["material_id"]
    confirm(c, path)
    result = svc.refresh_source(link["material_id"], 1, "refresh", lambda _: TEXT + "新版本。")
    assert result["changed"] and not lookup(c)
    new_path = ROOT + "/courses/" + result["new_source_id"]
    assert c.get(new_path, params={"space": "work"}).status_code == 409
    current = next(r for r in svc.list("material") if r["id"] == result["new_source_id"])
    svc.source_review(current["id"], current["revision"], "primary", "核对", None)
    assert not lookup(c)
    assert preview(c, new_path)["source_version"] == 2
    confirm(c, new_path)
    assert "新版本" in lookup(c)[0]["quote"]


def test_review_withdraws_disk_view_and_recovery_needs_new_confirmation(course, tmp_path):
    svc, c, src, path = course
    old = confirm(c, path)
    projection = tmp_path / "state" / "fairy" / "知识" / "当前记录.json"
    assert TEXT in projection.read_text()
    revoked = svc.source_review(src["id"], src["revision"], "disputed", "重新核对", None)
    assert TEXT not in projection.read_text()
    svc.source_review(src["id"], revoked["revision"], "primary", "已核对", None)
    assert not lookup(c)
    draft = preview(c, path)
    assert draft["restore_id"] == old["id"]
    assert c.post(path, json={**draft, "restore_id": None, "confirmed": True}).status_code == 409
    replacement = confirm(c, path)
    c.delete(ROOT + "/knowledge/" + replacement["id"], params={"space": "work"}).raise_for_status()
    assert c.post(path, json={**draft, "confirmed": True}).status_code == 409
    assert not lookup(c)


@pytest.mark.parametrize("segments", [
    [{"start": 0, "end": 0, "label": "空页"}],
    [{"start": -1, "end": 20, "label": "无效位置"}],
    [{"start": 0, "end": 1}],
])
def test_malformed_course_positions_do_not_create_unsearchable_entries(course, segments):
    svc, c, src, path = course
    draft = preview(c, path)
    with svc.db.tx() as s:
        record = s.get(Record, src["id"])
        record.payload = json.dumps({**json.loads(record.payload), "extraction": {"segments": segments}})
    assert c.post(path, json={**draft, "confirmed": True}).status_code == 422
    assert not svc.list("home_knowledge")


def test_only_nonempty_nonexpiring_materials_and_preserved_file_locations(course):
    svc, c, src, path = course
    svc.source_review(src["id"], src["revision"], "primary", "限时", FUTURE)
    assert c.get(path, params={"space": "work"}).json()["detail"] == "course_material_has_expiry"
    with svc.db.tx() as s:
        blank = svc.db.add(s, "owner", "material", {"title": "空", "text": "  "})
    assert c.get(ROOT + "/courses/" + blank.id, params={"space": "work"}).status_code == 422
    course_id = svc.list("course")[0]["id"]
    assert c.get(ROOT + "/courses/" + course_id, params={"space": "work"}).status_code == 404
    payload = {"filename": "文件.txt", "content_base64": base64.b64encode(TEXT.encode()).decode()}
    file = c.post("/v2/learning/files", json=payload, headers={"Idempotency-Key": "upload"}).json()["material"]
    entry = confirm(c, ROOT + "/courses/" + file["id"])
    with svc.db.sessions() as s:
        record = json.loads(s.get(Record, entry["id"]).payload)
        assert record["locations"] == file["extraction"]["segments"]
        assert record["source_key"] == "course:" + file["id"]
    assert lookup(c)[0]["location"].startswith(file["extraction"]["segments"][0]["label"])
