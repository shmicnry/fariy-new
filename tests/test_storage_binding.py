import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def installer(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/fairy_local.py"
    spec = importlib.util.spec_from_file_location("isolated_storage", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "CONFIG", tmp_path / "storage.json")
    monkeypatch.setattr(module, "SUPPORT", tmp_path / "support")
    monkeypatch.setattr(module, "ensure_postgres", Mock(side_effect=AssertionError("preflight bypassed")))
    return module


def test_relocation_copies_file_center_and_additional_assets(tmp_path, installer):
    source = tmp_path / "source"
    for name in ["files/chat/audio.wav", "skills/custom/instructions.md", "models/ggml-small.bin",
                 "state/worker.pid", "files/worker.pid", ".fairy-storage"]:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"private data")
    target = tmp_path / "target"
    installer.run = Mock()
    installer.copy_data(source, target, Path("/pg"), None, None)
    assert (target / "files/chat/audio.wav").read_bytes() == b"private data"
    assert (target / "skills/custom/instructions.md").is_file()
    assert (target / "files/worker.pid").is_file()
    assert not (target / "state/worker.pid").exists()


def test_legacy_state_files_and_transfers_are_still_addressable(tmp_path, installer):
    source = installer.SUPPORT
    for name in ["state/files/sheet.xlsx", "state/transfers/hash", "state/web-password.json"]:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"contents")
    (source / "worker-runtime").mkdir()
    target = tmp_path / "target"
    installer.run = Mock()
    installer.copy_data(source, target, Path("/pg"), None, None)
    assert (target / "files/sheet.xlsx").read_bytes() == b"contents"
    assert (target / "transfers/hash").read_bytes() == b"contents"
    assert not (target / "worker-runtime").exists()


@pytest.mark.parametrize("source_online", [False, True])
def test_relocation_checks_source_and_refuses_unrelated_existing_target(tmp_path, installer, source_online):
    original = tmp_path / "old/fairy-data-v1"
    selection = tmp_path / "new"
    target = selection / "fairy-data-v1"
    target.mkdir(parents=True)
    (target / ".fairy-storage").write_text("other")
    if source_online:
        original.mkdir(parents=True)
        (original / ".fairy-storage").write_text("bound")
    binding = json.dumps({"data_dir": str(original), "marker": "bound"})
    installer.CONFIG.write_text(binding)
    with pytest.raises(RuntimeError, match="原数据盘|已有 Fairy"):
        installer.install(selection)
    assert installer.CONFIG.read_text() == binding


def test_copy_requires_matching_digest(tmp_path, installer, monkeypatch):
    source = tmp_path / "source"
    (source / "files").mkdir(parents=True)
    (source / "files/attachment").write_bytes(b"source")
    def corrupt(origin, destination, **kwargs):
        Path(destination).write_bytes(b"bad")
    monkeypatch.setattr(installer.shutil, "copy2", corrupt)
    monkeypatch.setattr(installer, "run", Mock())
    with pytest.raises(RuntimeError, match="校验"):
        installer.copy_data(source, tmp_path / "stage", Path("/pg"), None, None)


def test_volume_identity_and_available_space(tmp_path, installer, monkeypatch):
    mount = Path("/Volumes/FastStorage")
    root = mount / "Fairy/fairy-data-v1"
    monkeypatch.setattr(installer.os.path, "ismount", lambda _: False)
    with pytest.raises(RuntimeError, match="挂载"):
        installer.volume_id(root)
    monkeypatch.setattr(installer.os.path, "ismount", lambda path: path == mount)
    installer.run = Mock(return_value=Mock(stdout=installer.plistlib.dumps({"VolumeUUID": "original"})))
    assert installer.volume_id(root) == "original"
    source = tmp_path / "old"
    (source / "files").mkdir(parents=True)
    (source / "files/notes").write_bytes(b"data")
    monkeypatch.setattr(installer.shutil, "disk_usage", Mock(return_value=Mock(free=0)))
    with pytest.raises(RuntimeError, match="空间"):
        installer.check_capacity(source, tmp_path, None, None)


def test_managed_api_uses_bound_files_and_keeps_volume_open(tmp_path, monkeypatch, installer):
    root = tmp_path / "data"
    root.mkdir()
    (root / ".fairy-storage").write_text("bound")
    installer.CONFIG.write_text(json.dumps({"data_dir": str(root), "marker": "bound", "pg_bin": "/pg"}))
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(installer, "TOKEN", tmp_path / "token")
    installer.TOKEN.write_text("test")
    monkeypatch.setattr(installer, "wait_for", Mock())

    def inspect(cmd, args, env):
        assert Path(env["FAIRY_FILES_ROOT"]) == root / "files"
        fds = [int(name) for name in installer.os.listdir("/dev/fd") if name.isdigit()]
        for fd in fds:
            try:
                if installer.os.fstat(fd).st_ino == root.stat().st_ino and installer.os.get_inheritable(fd):
                    break
            except OSError:
                continue
        else:
            pytest.fail("service did not retain its verified data root")
    monkeypatch.setattr(installer.os, "execvpe", inspect)
    installer.run_service("api")
