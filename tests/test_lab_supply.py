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


def test_discover_new_signed_document_packages_without_code(tmp_path,monkeypatch):
    from fairy import lab_environment as env,mac_bridge
    from uuid import uuid4
    import plistlib
    import json
    app=tmp_path/"Random.app"
    (app/"Contents").mkdir(parents=True)
    key="org.example."+uuid4().hex
    (app/"Contents/Info.plist").write_bytes(plistlib.dumps(dict(CFBundleIdentifier=key,CFBundlePackageType="APPL",
        CFBundleDocumentTypes=[dict(CFBundleTypeRole="Editor",CFBundleTypeExtensions=["txt","md","exe"])])))
    a=dict(bundle_id=key,bundle_path=str(app))
    monkeypatch.setattr(env,"ROOT",tmp_path)
    monkeypatch.setattr(mac_bridge,"installed_apps",lambda:[a])
    assert not env.candidate(a)
    monkeypatch.setenv("FAIRY_LAB_MIRROR","signed-documents")
    entries=env.include({"other":{"baseline":"b"}},[a])
    assert entries[key]["types"]==["txt","md"] and entries[key]["mirror"]
    job=dict(app=key,format="md",identity=[mac_bridge.bundle_identity(a),entries[key]["version"],"b"])
    checks=[]
    monkeypatch.setattr(env,"validate",checks.append)
    (tmp_path/"Kit").mkdir()
    (tmp_path/"Lessons").mkdir()
    digest=env.stage(tmp_path,job,lambda:None)
    assert json.loads((tmp_path/"Lessons/mirror.json").read_bytes())==dict(bundle=key,digest=digest)
    assert checks==[app,tmp_path/"Kit/Document.app"]
    (app/"Contents/bad").symlink_to(tmp_path)
    with pytest.raises(supply.Stopped):
        env.copy_bundle(app,tmp_path/"bad-copy",lambda:None)
    monkeypatch.delenv("FAIRY_LAB_MIRROR")
    with pytest.raises(supply.Stopped):
        env.origin(job)


def test_mirror_rebuilds_only_contained_framework_links(tmp_path):
    from fairy.lab_environment import copy_bundle
    bundle = tmp_path / "Fixture.app"
    framework = bundle / "Contents/Frameworks/Example.framework"
    version = framework / "Versions/B"
    version.mkdir(parents=True)
    (version / "Example").write_bytes(b"local")
    (framework / "Versions/Current").symlink_to("B")
    (framework / "Example").symlink_to("Versions/Current/Example")
    copy_bundle(bundle, tmp_path/"copy", lambda: None)
    output = tmp_path/"copy"/framework.relative_to(bundle)/"Example"
    assert output.is_symlink() and output.read_bytes() == b"local"
    assert output.resolve().is_relative_to(tmp_path/"copy")
    for i, target in enumerate(["../outside", "/tmp/not-in-app", "Versions/Current/absent", "Example"]):
        (framework / "Example").unlink()
        (framework / "Example").symlink_to(target)
        with pytest.raises(supply.Stopped, match="source"):
            copy_bundle(bundle, tmp_path/str(i), lambda: None)


def test_signed_bundle_relative_links_and_separate_size_budget(tmp_path, monkeypatch):
    from fairy import lab_environment as env
    src = tmp_path / "Example.app"
    folder = src / "Contents/MacOS"
    folder.mkdir(parents=True)
    files = src / "Contents/Resources"
    files.mkdir()
    (files / "test").write_bytes(b"abc")
    link = folder / "read"
    link.symlink_to("../Resources/test")
    assert env.LIMIT == 1024**3 and supply.MAXIMUM == 300 * 1024**2
    env.copy_bundle(src, tmp_path / "out", lambda: None)
    assert (tmp_path / "out/Contents/MacOS/read").read_bytes() == b"abc"
    for i, value in enumerate(["../../outside", "../Resources/../Resources/test", "../MacOS", "../Resources/missing"]):
        link.unlink()
        link.symlink_to(value)
        with pytest.raises(supply.Stopped, match="source"):
            env.copy_bundle(src, tmp_path / f"invalid-{i}", lambda: None)
    link.unlink()
    monkeypatch.setattr(env, "LIMIT", 2)
    with pytest.raises(supply.Stopped, match="source"):
        env.copy_bundle(src, tmp_path / "large", lambda: None)
