from hashlib import sha256

import pytest
from fairy import lab_supply as supply


def release(repo="owner/paper", file="New-Arm64.dmg", data=b"fixture"):
    return {
        "assets": [
            {
                "name": file,
                "size": len(data),
                "digest": "sha256:" + sha256(data).hexdigest(),
                "browser_download_url": f"https://github.com/{repo}/releases/download/v1/{file}",
            }
        ]
    }


def test_choice_does_not_trust_an_asset_host_or_execute_installers():
    candidate = release()
    candidate["assets"] += release(file="Intel-x86_64.dmg")["assets"]
    assert supply.choose("owner/paper", candidate)["name"] == "New-Arm64.dmg"
    for bad in (
        release(repo="other/paper"),
        release(file="Install.pkg"),
        release(file="Intel-x86_64.dmg"),
        release(file="bad/evil.dmg"),
        release(file="x.dmg?auth"),
    ):
        with pytest.raises(ValueError):
            supply.choose("owner/paper", bad)


def test_round_uses_only_locally_authorised_bundles(tmp_path, monkeypatch):
    import json

    app = "org.test.paper"
    spec = dict(
        repo="owner/paper", types=["txt"], **supply.choose("owner/paper", release())
    )
    file = tmp_path / "sources.json"
    file.write_text(json.dumps({app: spec}))
    file.chmod(0o600)
    assert not supply.sources()
    monkeypatch.setenv("FAIRY_LAB_SOURCES", str(file))
    assert supply.sources()[app]["types"] == ["txt"]
    assert supply.expand({}) == {}
    catalog = {
        "org.test.present": {"version": "1", "types": ["pdf"], "baseline": "a" * 64}
    }
    entry = supply.expand(catalog)[app]
    assert entry["baseline"] == "a" * 64
    folder = tmp_path / "work"
    folder.mkdir()
    for k in ("Lessons", "Kit"):
        (folder / k).mkdir()
    guard = []

    def fetch(spec, out, check):
        check()
        out.write(b"fixture")

    monkeypatch.setattr(supply, "download", fetch)
    job = {
        "app": app,
        "identity": [None, entry["version"], entry["baseline"]],
        "format": "txt",
    }
    supply.prepare(folder, job, lambda: guard.append(True))
    assert guard and (folder / "Kit/package.dmg").read_bytes() == b"fixture"
    assert json.loads((folder / "Lessons/install.json").read_bytes())["bundle"] == app
    file.write_text("{}")
    with pytest.raises(supply.Stopped):
        supply.prepare(folder, job, lambda: None)
    for forbidden in (
        "com.apple.Terminal",
        "io.fairy.practice.guest",
        "com.apple.systempreferences",
    ):
        file.write_text(json.dumps({forbidden: spec}))
        assert not supply.sources()


def test_digest_failure_leaves_no_install_order(tmp_path, monkeypatch):
    for k in ("Lessons", "Kit"):
        (tmp_path / k).mkdir()
    spec = dict(
        repo="owner/paper", types=["txt"], **supply.choose("owner/paper", release())
    )
    monkeypatch.setattr(supply, "sources", lambda: {"org.test.paper": spec})
    monkeypatch.setattr(
        supply, "download", lambda spec, out, check: out.write(b"changed")
    )
    job = {
        "app": "org.test.paper",
        "identity": [None, supply.version(spec), "x"],
        "format": "txt",
    }
    with pytest.raises(supply.Stopped):
        supply.prepare(tmp_path, job, lambda: None)
    assert not (tmp_path / "Lessons/install.json").exists()


def test_receipt_bound_to_manifest_and_discovered_version(monkeypatch):
    spec = {"digest": "sha256:" + "c" * 64, "types": ["txt"]}
    monkeypatch.setattr(supply, "sources", lambda: {"org.sample": spec})
    job = {
        "app": "org.sample",
        "format": "txt",
        "identity": [None, supply.version(spec), "test"],
    }
    proof = {"bundle": "org.sample", "digest": "c" * 64, "version": "87"}
    live = {"types": ["txt"], "version": "87"}
    supply.verify(job, proof, live)
    for edit in (
        {"digest": "d" * 64},
        {"version": "88"},
        {"bundle": "org.other"},
        {"failed": True},
    ):
        with pytest.raises(supply.Stopped):
            supply.verify(job, proof | edit, live)
