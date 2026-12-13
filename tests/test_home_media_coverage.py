"""Evidence scope must survive storage, citation, withdrawal and legacy reads."""

import hashlib
import json

import pytest
from fairy import home_explore, home_library
from fairy.store import Record

from tests.test_home import NOON, setup
from tests.test_home_spaces import ROOT

TEXT = "白鹭观察站的地点是南楼。"


def stub_result(raw, partial, stamp="00:03"):
    return {
        "text": TEXT,
        "file_sha256": hashlib.sha256(raw).hexdigest(),
        "segments": [{"start": 0, "end": len(TEXT), "label": "片段 " + stamp}],
        "partial": partial,
    }


@pytest.mark.parametrize(
    "kind,suffix,partial,marker",
    [
        ("video", "mp4", True, "部分识别"),
        ("video", "mp4", False, "画面抽样"),
        ("music", "wav", True, "部分识别"),
        ("music", "wav", False, "语音转写"),
    ],
)
def test_import_coverage_reaches_evidence_without_polluting_original(
    owner_app, monkeypatch, kind, suffix, partial, marker
):
    app, client = owner_app
    setup(client)
    home = app.state.home
    home.storage.save_source(kind, "观察." + suffix, b"sample")
    key = next(iter(home._sources()))
    evidence = stub_result(b"sample", partial)
    monkeypatch.setattr(home_library, "extract_source", lambda *_: evidence)
    endpoint = ROOT + "/knowledge/import/" + key
    first = client.post(endpoint).raise_for_status().json()
    assert client.post(endpoint).raise_for_status().json()["id"] == first["id"]
    get = ROOT + "/knowledge/" + first["id"]
    detail = client.get(get).raise_for_status().json()
    assert detail["text"] == TEXT
    snapshot = (
        client.get(ROOT + "/spaces/life").raise_for_status().json()["knowledge"][0]
    )
    for obj in (first, detail, snapshot):
        assert marker in obj["coverage"]
        if kind == "video":
            assert "画面抽样" in obj["coverage"]
    query = {"query": "白鹭观察站"}
    hit = (
        client.post(ROOT + "/search", json=query)
        .raise_for_status()
        .json()["results"][0]
    )
    assert marker in hit["location"] and "00:03" in hit["location"]
    assert hit["quote"] == TEXT
    study = (
        client.post(ROOT + "/research", json={**query, "mode": "wiki"})
        .raise_for_status()
        .json()
    )
    assert marker in study["wiki"]["sections"][0]["location"]
    evidence.update(stub_result(b"sample", not partial, "00:07"))
    newer = client.post(endpoint).raise_for_status().json()
    assert newer["version"] == 2 and newer["id"] != first["id"]
    assert ("部分识别" in newer["coverage"]) != partial
    assert client.get(get).status_code == 410
    client.delete(ROOT + "/knowledge/" + newer["id"]).raise_for_status()
    with home.db.sessions() as s:
        for rid in (first["id"], newer["id"]):
            old = json.loads(s.get(Record, rid).payload)
            assert (
                "partial" not in old and "locations" not in old and TEXT not in str(old)
            )
    assert not client.post(ROOT + "/search", json=query).json()["results"]


def test_autonomous_coverage_and_legacy_media(owner_app, monkeypatch):
    app, client = owner_app
    home = app.state.home
    setup(client, activities=["music"], auto_learn=True, autonomous=True)
    home.storage.save_source("music", "鸣声.wav", b"bird")
    monkeypatch.setattr(
        home_library, "extract_source", lambda *_: stub_result(b"bird", True)
    )
    result = home_explore.explore_next(home, current=NOON)
    assert result["verification"] == "source_indexed"
    rid = result["source_ids"][0]
    with home.db.tx() as s:
        row = s.get(Record, rid)
        data = json.loads(row.payload)
        assert data.pop("partial") is True
        row.payload = json.dumps(data)
    legacy = client.get(ROOT + "/knowledge/" + rid).raise_for_status().json()
    assert "范围未知" in legacy["coverage"]
    assert "范围未知" in client.get(ROOT + "/status").json()["knowledge"][0]["coverage"]
