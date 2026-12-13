"""V12 migration is opt-in for existing installations. Tests use throwaway roots."""

import json
import os
import plistlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from fairy import storage_layout as layout
from scripts import fairy_local as local


def put(path, content="value"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


@pytest.fixture
def source(tmp_path, monkeypatch):
    for name in ("CONFIG", "TOKEN", "LOGS", "RUNTIME", "SUPPORT", "SOCKET", "AGENTS"):
        monkeypatch.setattr(local, name, tmp_path / name)
    root = tmp_path / "old/fairy-data-v1"
    put(root / ".fairy-storage", "old")
    put(local.CONFIG, json.dumps({"data_dir": str(root), "marker": "old", "pg_bin": "/pg"}))
    for name in (
        "database/PG_VERSION",
        "state/worker.pid",
        "state/worker-status.json",
        "state/web-password.json",
        "state/credentials/local",
        "files/message/图.png",
        "models/ggml-small.bin",
        "identity/persona.yaml",
        "workspace/lipsync/demo.json",
        "integrations/searxng.port",
        "fairy/书房/诗集/山水.txt",
        "fairy/文档/工作空间/项目.txt",
        "fairy/音乐/研究空间/钢琴.wav",
        "fairy/知识/当前记录.json",
        "fairy/知识/手记.md",
        "fairy/使用说明.txt",
        "skills/自建/说明.md",
    ):
        put(root / name, name)
    from fairy.home_storage import GUIDE

    put(root / "fairy/使用说明.txt", GUIDE)
    put(
        root / "fairy/知识/当前记录.json",
        json.dumps({"生成者": "Fairy 自动更新", "记录": []}, ensure_ascii=False, indent=2),
    )
    return root


def copy(source, new):
    return local.copy_data(source, new, Path("/pg"), None, None, v12=True)


def test_migration_and_second_move_keep_data_in_one_layout(source, tmp_path, monkeypatch):
    start = local.CONFIG.read_bytes()
    monkeypatch.setattr(local, "run", Mock())
    new = tmp_path / "stage"
    marker = copy(source, new)
    assert marker and marker != "old"
    assert layout.is_v12(new)
    assert (source / ".fairy-storage").read_text() == "old" and local.CONFIG.read_bytes() == start
    expected = {
        "resources/library/life/诗集/山水.txt": "fairy/书房/诗集/山水.txt",
        "resources/documents/work/项目.txt": "fairy/文档/工作空间/项目.txt",
        "resources/music/research/钢琴.wav": "fairy/音乐/研究空间/钢琴.wav",
        "knowledge/手记.md": "fairy/知识/手记.md",
        "storage/state/credentials/local": "state/credentials/local",
        "storage/state/web-password.json": "state/web-password.json",
        "storage/files/message/图.png": "files/message/图.png",
    }
    for name in (
        "models/ggml-small.bin",
        "identity/persona.yaml",
        "workspace/lipsync/demo.json",
        "integrations/searxng.port",
        "skills/自建/说明.md",
    ):
        expected[name] = name
    moved = tmp_path / "second"
    copy(new, moved)
    for target in (new, moved):
        for path, content in expected.items():
            assert (target / path).read_text() == content
        for old in (
            "database",
            "files",
            "state",
            "fairy",
            "知识",
            "storage/state/worker.pid",
            "storage/state/worker-status.json",
            "knowledge/当前记录.json",
            "storage/database/PG_VERSION",
        ):
            assert not (target / old).exists()
    assert any(new / "storage/database" in call.args for call in local.run.call_args_list)


def test_flattened_legacy_and_venv_link(tmp_path, monkeypatch):
    root = tmp_path / "fairy"
    put(root / "书房/工作空间/a.txt")
    py = put(tmp_path / "python")
    link = root / "models/mlx-env/bin/python"
    link.parent.mkdir(parents=True)
    link.symlink_to(py)
    monkeypatch.setattr(local, "run", Mock())
    target = tmp_path / "new"
    copy(root, target)
    assert (target / "resources/library/work/a.txt").is_file()
    assert (target / "models/mlx-env/bin/python").resolve() == py


@pytest.mark.parametrize(
    "issue", ["symlink", "hardlink", "skill_collision", "case_collision", "unknown", "reserved", "dual"]
)
def test_plan_rejects_unsafe_inputs_before_service_stop(source, tmp_path, monkeypatch, issue):
    if issue == "symlink":
        (source / "fairy/书房/link").symlink_to(tmp_path)
    elif issue == "hardlink":
        os.link(source / "identity/persona.yaml", source / "fairy/书房/alias")
    elif issue == "skill_collision":
        put(source / "fairy/技能/自建/说明.md")
    elif issue == "case_collision":
        put(source / "fairy/技能/自建/说明.MD")
    elif issue == "reserved":
        put(source / "fairy/技能/current.json")
    elif issue == "unknown":
        put(source / "foreign.txt")
    else:
        put(source / "文档/单独.txt")
    stop = Mock()
    monkeypatch.setattr(local, "stop", stop)
    monkeypatch.setattr(local, "ensure_postgres", Mock(return_value=Path("/pg")))
    monkeypatch.setattr(local, "loaded", lambda _: False)
    parent = tmp_path / "new"
    parent.mkdir()
    with pytest.raises((RuntimeError, ValueError)):
        local.install(parent, v12=True)
    assert not any(parent.iterdir()) and not stop.called and not local.TOKEN.exists()


def test_approved_plan_is_read_only_and_new_target_is_separate(source, tmp_path):
    target = tmp_path / "new"
    target.mkdir()
    old = local.CONFIG.read_bytes()
    plan = local.plan_v12(source, target)
    assert plan["files"] > 0 and plan["bytes"] > 0 and plan["target"] == str(target / "Fairy")
    assert not any(target.iterdir()) and local.CONFIG.read_bytes() == old
    for unsafe in (source.parent, source, source / "identity"):
        with pytest.raises(RuntimeError):
            local.plan_v12(source, unsafe)
    (target / "Fairy").mkdir()
    with pytest.raises(RuntimeError):
        local.plan_v12(source, target)


def test_launch_paths_and_manifest_binding(tmp_path, source, monkeypatch):
    root = tmp_path / "Fairy"
    layout.create_v12(root)
    put(root / ".fairy-storage", "mark")
    cfg = {"marker": "mark", "data_dir": str(root), "layout": 12}
    assert local.bound_root(cfg) == root
    monkeypatch.setattr(local, "wait_for", Mock())
    monkeypatch.setattr(local.os, "execvpe", Mock())
    put(local.TOKEN)
    local.launch_service("postgres", root, Path("/pg"))
    assert str(root / "storage/database") in local.os.execvpe.call_args.args[1]
    local.launch_service("api", root, Path("/pg"))
    env = local.os.execvpe.call_args.args[2]
    assert env["FAIRY_DATA_ROOT"] == str(root)
    assert env["FAIRY_STATE_DIR"] == str(root / "storage/state")
    assert env["FAIRY_FILES_ROOT"] == str(root / "storage/files")
    assert env["FAIRY_WEB_PASSWORD_FILE"] == str(root / "storage/state/web-password.json")
    with pytest.raises(RuntimeError):
        local.bound_root({**cfg, "layout": 1})
    with pytest.raises(RuntimeError):
        local.bound_root({**cfg, "data_dir": str(source), "marker": "old"})


def test_server_defaults_use_v12_when_only_root_supplied(tmp_path, monkeypatch):
    from fairy.app import create_app
    from fastapi.testclient import TestClient
    from tests.db import postgres_url

    root = tmp_path / "Fairy"
    layout.create_v12(root)
    put(root / "storage/files/test.txt", "原件")
    for key in ("STATE_DIR", "FILES_ROOT", "BACKUP_DIR"):
        monkeypatch.delenv("FAIRY_" + key, raising=False)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    app = create_app(postgres_url(), token="owner")
    c = TestClient(app, headers={"Authorization": "Bearer owner"})
    assert c.get("/v2/files/content", params={"path": "test.txt"}).text == "原件"
    assert Path(app.state.worker_state_dir) == root / "storage/state"
    assert Path(app.state.backup_dir) == root / "backups"
    assert not (root / "files").exists()
    from fairy.model_settings import ModelSettings

    assert ModelSettings(app.state.db).vault.directory == root / "storage/state/credentials"


def test_mobile_login_survives_migration_and_reinstall(source, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from fairy.app import create_app
    from fairy.web_login import WebLogin
    from tests.db import postgres_url

    parent = tmp_path / "new"
    parent.mkdir()
    root = parent / "Fairy"
    put(local.TOKEN)
    WebLogin(source / "state/web-password.json").set_password("test-password", replace=True)
    local.AGENTS.mkdir()
    allowed = {
        "FAIRY_ALLOW_LAN": "1",
        "FAIRY_ALLOWED_HOSTS": "phone.example,100.64.0.9",
        "FAIRY_CALL_MODEL": "voice-fixture",
    }
    old = {"Label": local.label("api"), "EnvironmentVariables": {
        **allowed, "FAIRY_STATE_DIR": "/stale", "PYTHONPATH": "/stale", "FAIRY_TOKEN": "old",
    }}
    local.plist("api").write_bytes(plistlib.dumps(old))
    for key in allowed:
        monkeypatch.delenv(key, raising=False)

    def initialize(directory, pg, dump, expected):
        put(directory / ".fairy-storage", "synthetic")
        return "synthetic"

    for name, value in {
        "loaded": lambda _: False,
        "ensure_postgres": lambda: Path("/pg"),
        "previous_database": lambda: None,
        "initialize_database": initialize,
        "stage_runtime": lambda src, stage: stage.mkdir(),
        "prepare_runtime": lambda _: Path("/python"),
        "start": Mock(),
        "stop": Mock(),
        "wait_for": Mock(),
        "api": lambda _: {"directory": str(root), "same_machine": False},
    }.items():
        monkeypatch.setattr(local, name, value)
    for _ in range(2):
        local.install(parent, v12=True)
        for role in local.LABELS:
            env = plistlib.loads(local.plist(role).read_bytes()).get("EnvironmentVariables", {})
            assert env == (allowed if role == "api" else {})

    for key, value in plistlib.loads(local.plist("api").read_bytes())["EnvironmentVariables"].items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("FAIRY_WEB_PASSWORD_FILE", str(root / "storage/state/web-password.json"))
    origin = "https://phone.example:8443"
    with TestClient(create_app(postgres_url(), token="owner"), base_url=origin) as client:
        assert client.get("/v2/capabilities").status_code == 401
        response = client.post("/auth/login", json={"password": "test-password"}, headers={"Origin": origin})
        assert response.status_code == 200
        assert client.get("/auth/session").json()["authenticated"]
        assert client.get("/v2/capabilities").status_code == 200
        assert client.get("/healthz", headers={"Host": "100.64.0.9:8010"}).status_code == 200
        assert client.get("/healthz", headers={"Host": "other.example"}).status_code == 421
        assert client.get("/healthz", headers={"Origin": "https://other.example"}).status_code == 403


def test_fresh_agents_ignore_shell_and_invalid_saved_settings(source, monkeypatch):
    local.AGENTS.mkdir()
    monkeypatch.setenv("FAIRY_ALLOW_LAN", "1")
    monkeypatch.setenv("FAIRY_ALLOWED_HOSTS", "other.example")
    local.install_agents(Path("/python"))
    assert local.api_agent_environment(local.plist("api").read_bytes()) == {}
    for invalid in (
        {"Label": local.label("worker")},
        {"Label": local.label("api"), "EnvironmentVariables": []},
        {"Label": local.label("api"), "EnvironmentVariables": {"FAIRY_ALLOWED_HOSTS": ["bad"]}},
    ):
        with pytest.raises(ValueError):
            local.api_agent_environment(plistlib.dumps(invalid))


@pytest.mark.parametrize("fail_start", [False, True])
def test_install_failure_reverts_binding_runtime_and_agents(source, tmp_path, monkeypatch, fail_start):
    # Simulate launchctl and stop immediately after switching the binding.
    local.RUNTIME.mkdir()
    put(local.RUNTIME / "old-runtime")
    put(local.TOKEN)
    old = local.CONFIG.read_bytes()
    agents = {}
    local.AGENTS.mkdir()
    originals = {}
    for role in local.LABELS:
        originals[role] = plistlib.dumps({"Label": local.label(role)})
        local.plist(role).write_bytes(originals[role])
        agents[role] = True

    def stage(src, target):
        put(target / "updated-runtime")

    def install_agents(py, api_environment):
        assert local.bound_root(json.loads(local.CONFIG.read_text())) == tmp_path / "new/Fairy"
        put(local.plist("worker"), "updated")
        raise RuntimeError("simulated failure")

    def restart(role):
        if role == "postgres" and fail_start:
            raise RuntimeError("blocked launch")
        agents[role] = True

    def initialize(directory, pg, dump, expected):
        put(directory / ".fairy-storage", "synthetic")
        return "synthetic"

    for name, value in {
        "run": Mock(),
        "ensure_postgres": lambda: Path("/pg"),
        "prepare_runtime": lambda d: Path("/python"),
        "initialize_database": initialize,
        "loaded": lambda r: agents[r],
        "stop": lambda r: agents.update({r: False}),
        "start": restart,
        "api": lambda _: {"active_sessions": 0},
        "stage_runtime": stage,
        "install_agents": install_agents,
        "previous_database": lambda: None,
    }.items():
        monkeypatch.setattr(local, name, value)
    parent = tmp_path / "new"
    parent.mkdir()
    with pytest.raises(RuntimeError, match="postgres" if fail_start else "simulated failure"):
        local.install(parent, v12=True)
    assert local.CONFIG.read_bytes() == old
    assert (local.RUNTIME / "old-runtime").exists()
    assert agents == {r: r != "postgres" or not fail_start for r in local.LABELS}
    assert all(local.plist(r).read_bytes() == originals[r] for r in local.LABELS)
    assert (source / "state/web-password.json").read_text() == "state/web-password.json"
    assert not (parent / "Fairy").exists()
    (failed,) = parent.glob(".fairy-failed-*")
    assert (failed / "storage/state/web-password.json").is_file()


def test_v12_transfer_refuses_changed_source(source, tmp_path, monkeypatch):
    from fairy import storage_migration

    original = storage_migration._verified_copy

    def interrupted(root, rel, entry, out):
        original(root, rel, entry, out)
        if rel == Path("identity/persona.yaml"):
            put(root / "identity/change.txt")

    monkeypatch.setattr(storage_migration, "_verified_copy", interrupted)
    initialize = Mock()
    monkeypatch.setattr(local, "initialize_database", initialize)
    with pytest.raises(RuntimeError, match="变化"):
        copy(source, tmp_path / "incomplete")
    assert not initialize.called


def test_live_cluster_migration_and_reopen_across_space_boundaries(source, tmp_path, monkeypatch):
    """Real pg_dump -> fresh PG16 -> API. Never use the installed socket or launchd."""
    from tempfile import TemporaryDirectory
    from fastapi.testclient import TestClient
    from fairy.app import create_app
    from fairy.maintenance import native_url
    from tests.db import postgres_database
    from tests.test_home import setup
    from tests.test_home_portable import _postgres_bin
    from tests.test_home_spaces import put as note

    pg = _postgres_bin()
    db = postgres_database()
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(source))
    for key in ("FAIRY_FILES_ROOT", "FAIRY_STATE_DIR", "FAIRY_BACKUP_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FAIRY_STATE_DIR", str(source / "state"))
    headers = {"Authorization": "Bearer owner"}
    old = create_app(db, token="owner")
    with TestClient(old, headers=headers) as c:
        setup(c, autonomous=True, auto_learn=True, activities=["read"])
        for space in layout.SPACES:
            c.put("/v2/home/gaps/" + space, json={"revision": 0, "enabled": True}).raise_for_status()
        document = note(c, "work", "白杨项目的预算为八万元。")
        previous = c.get("/v2/home/spaces/work").raise_for_status().json()
        assert len(previous["sources"]) == 1
    old.state.db.engine.dispose()
    url = native_url(db)
    expected = local.count_records(pg, url)
    backup = tmp_path / "migration.dump"
    local.run(pg / "pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", backup, url)
    new = tmp_path / "new" / "Fairy"
    new.parent.mkdir()
    with TemporaryDirectory(dir="/tmp", prefix="v12pg-") as temp:
        socket = Path(temp)
        monkeypatch.setattr(local, "SOCKET", socket)
        monkeypatch.setattr(local, "LOGS", socket)
        marker = local.copy_data(source, new, pg, backup, expected, v12=True)
        assert local.bound_root({"data_dir": str(new), "marker": marker, "layout": 12}) == new
        cluster = new / "storage/database"
        assert not (cluster / "postmaster.pid").exists()
        monkeypatch.setenv("FAIRY_DATA_ROOT", str(new))
        monkeypatch.setenv("FAIRY_STATE_DIR", str(new / "storage/state"))
        local.run(
            pg / "pg_ctl",
            "-D",
            cluster,
            "-l",
            socket / "probe.log",
            "-o",
            f"-k {socket} -h '' -p {local.PORT}",
            "-w",
            "start",
        )
        try:
            assert local.count_records(pg, local.database_url()) == expected
            restored = create_app(local.database_url("postgresql+psycopg"), token="owner")
            with TestClient(restored, headers=headers) as c:
                c.post("/v2/home/sync").raise_for_status()
                for space in layout.SPACES:
                    state = c.get("/v2/home/spaces/" + space).raise_for_status().json()
                    assert state["chat_search"] is (space == "life")
                    assert c.get("/v2/home/gaps/" + space).json()["enabled"] is True
                    current = (new / "knowledge" / space / "current.json").read_text()
                    assert ("八万元" in current) is (space == "work")
                    if space == "work":
                        assert state["sources"] == previous["sources"]
                        assert state["knowledge"][0]["id"] == document["id"]
                assert (
                    c.get("/v2/files/content", params={"path": "message/图.png"}).text
                    == "files/message/图.png"
                )
                assert "知识缺口研读" in (new / "settings/current.json").read_text()
            restored.state.db.engine.dispose()
        finally:
            local.run(pg / "pg_ctl", "-D", cluster, "-w", "-m", "fast", "stop")
    assert local.count_records(pg, url) == expected
    assert (source / "fairy/文档/工作空间/项目.txt").is_file()


def test_directory_changed_during_database_restore_prevents_publication(source, tmp_path, monkeypatch):
    def restore(*args):
        put(source / "files/刚上传.txt")
        return "new"

    monkeypatch.setattr(local, "initialize_database", restore)
    with pytest.raises(RuntimeError, match="变化"):
        copy(source, tmp_path / "stage")


@pytest.mark.parametrize("name", ["fairy/使用说明.txt", "fairy/知识/当前记录.json"])
def test_custom_files_shadowing_generated_content_cannot_be_silently_skipped(source, name, tmp_path):
    put(source / name, "my only copy")
    with pytest.raises(ValueError):
        local.plan_v12(source, tmp_path)


def test_restart_does_not_report_dead_worker_as_running(owner_app, tmp_path, monkeypatch):
    from fairy import worker

    app, client = owner_app
    app.state.worker_state_dir = str(tmp_path)
    worker.write_status(tmp_path, {"status": "running", "pid": 12345, "cycle": 80})
    monkeypatch.setattr(worker.os, "kill", Mock(side_effect=ProcessLookupError))
    status = client.get("/v2/worker/status").raise_for_status().json()
    assert status["alive"] is False and status["status"] == "offline"


def test_install_requires_fresh_worker_heartbeat_from_its_pid_file(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    current = datetime.now(timezone.utc)
    status = {
        "pid": 13,
        "status": "running",
        "alive": True,
        "started_at": current.isoformat(),
        "heartbeat_at": current.isoformat(),
    }
    monkeypatch.setattr(local, "api", lambda _: status)
    assert not local.worker_ready(tmp_path, current.timestamp())
    put(tmp_path / "worker.pid", "14")
    assert not local.worker_ready(tmp_path, current.timestamp())
    put(tmp_path / "worker.pid", "13")
    assert not local.worker_ready(tmp_path, current.timestamp() + 5)
    assert local.worker_ready(tmp_path, current.timestamp())
    status["alive"] = False
    assert not local.worker_ready(tmp_path, current.timestamp())
