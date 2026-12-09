import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fairy import maintenance
from fairy.app import create_app
from tests.db import postgres_database, postgres_url


def test_cancel_during_retrieval_releases_turn(tmp_path, monkeypatch):
    app = create_app(postgres_url(tmp_path), token="test")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer test"

    async def cancel(*args):
        raise asyncio.CancelledError()

    with monkeypatch.context() as patch:
        patch.setattr(app.state.semantic, "rerank", cancel)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(app.state.duplex.run_turn("first", "first"))
    assert client.get("/v2/turns").json()[0]["error"] == "request_cancelled"
    assert client.post("/v2/turns", json={"text": "next"}, headers={"Idempotency-Key": "next"}).status_code == 200


def test_backup_compares_same_snapshot(tmp_path, monkeypatch):
    url = postgres_database()
    app = create_app(url, token="test")
    dump = maintenance.backup_database

    def writing_during_export(*args, **kwargs):
        app.state.service.create("example", {"text": "concurrent"}, "concurrent")
        return dump(*args, **kwargs)

    monkeypatch.setattr(maintenance, "backup_database", writing_during_export)
    report = maintenance.run_backup(url, tmp_path)
    assert report["healthy"]
    assert maintenance.database_counts(url)["records"] == report["expected_counts"]["records"] + 1


def test_restore_failure_preserves_target(tmp_path):
    import psycopg

    source = postgres_database()
    target = postgres_database()
    for url in (source, target):
        with psycopg.connect(maintenance.native_url(url)) as conn:
            conn.execute("CREATE TABLE sentinel (value text)")
            conn.execute("INSERT INTO sentinel VALUES ('original')")
    with psycopg.connect(maintenance.native_url(source)) as conn:
        conn.execute("ALTER TABLE sentinel ADD CHECK (current_database() = " +
                     psycopg.sql.Literal(conn.info.dbname).as_string(conn) + ")")
    dump = maintenance.backup_database(source, tmp_path / "fail.dump")
    with pytest.raises(ValueError, match="postgres_restore_failed"):
        maintenance.restore_database(dump["file"], target, dump["sha256"])
    with psycopg.connect(maintenance.native_url(target)) as conn:
        assert conn.execute("SELECT value FROM sentinel").fetchall() == [("original",)]


def test_concurrent_embedding_misses_share_cached_vector(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_EMBEDDING_MODEL", "fixture")
    import httpx

    app = create_app(postgres_url(tmp_path), token="fixture")
    semantic = app.state.semantic

    async def scenario():
        both = asyncio.Event()
        requests = 0

        async def embed(request):
            nonlocal requests
            requests += 1
            batch = requests
            if requests == 2:
                both.set()
            await asyncio.wait_for(both.wait(), timeout=3)
            return httpx.Response(200, json={"embeddings": [[batch, 1]]})

        semantic.transport = httpx.MockTransport(embed)
        first, second = await asyncio.gather(semantic.embeddings(["同一资料"]), semantic.embeddings(["同一资料"]))
        assert first == second == await semantic.embeddings(["同一资料"])
        assert requests == 2
    asyncio.run(scenario())


def test_failed_upgrade_restores_entire_runtime(tmp_path, monkeypatch):
    import importlib.util
    import json

    script = Path(__file__).resolve().parents[1] / "scripts/fairy_local.py"
    spec = importlib.util.spec_from_file_location("isolated_installer", script)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    config = tmp_path / "storage.json"
    selection = tmp_path / "storage"
    data = selection / "fairy-data-v1"
    (data / "state").mkdir(parents=True)
    (data / ".fairy-storage").write_text("test")
    old = json.dumps({"data_dir": str(data), "marker": "test"}).encode()
    config.write_bytes(old)
    (data / "state/web-password.json").touch()
    token = tmp_path / "token"
    token.touch()
    for name, val in dict(RUNTIME=runtime, CONFIG=config, TOKEN=token, AGENTS=tmp_path).items():
        monkeypatch.setattr(installer, name, val)
    for name in ("loaded", "stop", "install_agents", "ensure_postgres"):
        monkeypatch.setattr(installer, name, lambda *args: False)
    for name in ("server/obsolete.py", "apps/web/obsolete.js", "scripts/fairy_local.py",
                 "apps/mac-bridge/FairyMacBridge/.build/release/FairyMacBridge", ".venv/marker"):
        file = runtime / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("old release")
    def prepare(_):
        assert not (runtime / "server/obsolete.py").exists()
        (runtime / ".venv/marker").write_text("changed dependencies")
        return "python"
    monkeypatch.setattr(installer, "prepare_runtime", prepare)
    def fail(_):
        raise RuntimeError("health probe failed")
    monkeypatch.setattr(installer, "start", fail)
    # A different disk mounted at the bound path must never silently replace the binding.
    other_disk = json.dumps({"data_dir": str(data), "marker": "another-disk"}).encode()
    config.write_bytes(other_disk)
    with pytest.raises(RuntimeError, match="数据目录标识已变化"):
        installer.install(selection)
    assert config.read_bytes() == other_disk
    config.write_bytes(old)
    before = {p.relative_to(runtime):p.read_bytes() for p in runtime.rglob("*") if p.is_file()}
    with pytest.raises(RuntimeError, match="health probe failed"):
        installer.install(selection)
    assert config.read_bytes() == old
    assert before == {p.relative_to(runtime):p.read_bytes() for p in runtime.rglob("*") if p.is_file()}


def test_socket_backup_uri_and_invalid_status(tmp_path):
    assert maintenance.native_url("postgresql+psycopg:///fairy?host=/tmp/PG+Data") == (
        "postgresql:///fairy?host=%2Ftmp%2FPG%20Data"
    )
    maintenance.status_path(tmp_path).write_text("[]")
    assert maintenance.health_status(tmp_path)["status"] == "invalid"
