"""Test the private staging tree only. Never bind, load agents or launch Postgres."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import fairy_local as installer


@pytest.fixture
def staging(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "CONFIG", tmp_path / "storage.json")
    monkeypatch.setattr(installer, "SUPPORT", tmp_path / "support")
    monkeypatch.setattr(installer, "RUNTIME", tmp_path / "runtime")
    monkeypatch.setattr(installer, "run", Mock())
    monkeypatch.setattr(
        installer, "ensure_postgres", Mock(side_effect=AssertionError("preflight bypassed"))
    )
    return tmp_path / "stage"


def test_home_layout_keeps_legacy_default_and_reuses_existing_binding(tmp_path, staging):
    old, new = tmp_path / "fairy-data-v1", tmp_path / "fairy"
    assert installer.installation_target(tmp_path, installer.SUPPORT, False) == old
    assert installer.installation_target(tmp_path, old, True) == new
    assert installer.installation_target(tmp_path, new, False) == new
    assert installer.installation_target(tmp_path, old, False) == old
    new.mkdir()
    (new / ".fairy-storage").write_text("marker")
    assert installer.installation_target(new, new, True) == new
    assert installer.installation_target(tmp_path, installer.SUPPORT, False) == new
    old.mkdir()
    (old / ".fairy-storage").write_text("legacy")
    assert installer.installation_target(tmp_path, installer.SUPPORT, False) == old


def test_home_preflight_refuses_unrelated_or_nested_destination(tmp_path, staging):
    source = tmp_path / "fairy-data-v1"
    source.mkdir()
    (source / ".fairy-storage").write_text("marker")
    config = json.dumps({"data_dir": str(source), "marker": "marker"})
    installer.CONFIG.write_text(config)
    (tmp_path / "fairy").mkdir()
    with pytest.raises(RuntimeError, match="非 Fairy"):
        installer.install(tmp_path, home_root=True)
    with pytest.raises(RuntimeError, match="原数据目录内"):
        installer.install(source, home_root=True)
    assert installer.CONFIG.read_text() == config


@pytest.mark.parametrize("legacy", [False, True])
def test_copy_to_home_promotes_shelves_only_in_stage(tmp_path, staging, legacy):
    source = installer.SUPPORT if legacy else tmp_path / "fairy-data-v1"
    library = source / "state/fairy" if legacy else source / "fairy"
    (library / "书房").mkdir(parents=True)
    (library / "书房/诗集.txt").write_text("山水")
    (library / "使用说明.txt").write_text("说明")
    (source / "identity").mkdir()
    (source / "identity/persona.yaml").write_text("status: confirmed")
    (source / "database").mkdir()
    (source / "database/PG_VERSION").write_text("do not copy")
    installer.copy_data(source, staging, Path("/pg"), None, None, home_root=True)
    assert (staging / "书房/诗集.txt").read_text() == "山水"
    assert (staging / "使用说明.txt").read_text() == "说明"
    assert (staging / "identity/persona.yaml").read_text() == "status: confirmed"
    assert (library / "书房/诗集.txt").read_text() == "山水"
    assert not (staging / "fairy").exists()
    assert not (staging / "state/fairy").exists()
    assert not (staging / "database/PG_VERSION").exists()


@pytest.mark.parametrize("name", ["书房", "database", "state", ".fairy-storage", "fairy"])
def test_home_conflicts_cannot_overwrite_existing_files(tmp_path, staging, name):
    source = tmp_path / "fairy-data-v1"
    (source / "fairy").mkdir(parents=True)
    (source / "书房").write_text("原件")
    (source / "fairy" / name).write_text("冲突")
    with pytest.raises(RuntimeError, match="冲突"):
        installer.copy_data(source, staging, Path("/pg"), None, None, home_root=True)
    assert (source / "书房").read_text() == "原件"
    assert (source / "fairy" / name).read_text() == "冲突"
    installer.run.assert_not_called()


def test_home_script_follows_service_runtime_upgrade(tmp_path, staging):
    source = tmp_path / "source"
    for name in ["server", "apps/web", "scripts"]:
        (source / name).mkdir(parents=True)
    (source / "scripts/fairy_local.py").touch()
    (source / "scripts/fairy_home.py").write_text("# portable")
    installer.stage_runtime(source, staging)
    assert (staging / "scripts/fairy_home.py").read_text() == "# portable"


@pytest.mark.parametrize("known", [True, False])
def test_upgrade_preserves_only_the_selected_installed_desktop_app(tmp_path, staging, monkeypatch, known):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    relative = Path("apps/mac-bridge/FairyMacBridge/.build/release/FairyMacBridge")
    directory = "Applications/Fairy V7" if known else "Downloads/untrusted"
    binary = tmp_path / directory / "Fairy Desktop.app/Contents/MacOS/FairyMacBridge"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"signed-app")
    binary.chmod(0o700)
    current = installer.RUNTIME / relative
    current.parent.mkdir(parents=True)
    current.symlink_to(binary)
    src = tmp_path / "source"
    for name in ["server", "apps/web", "scripts", relative.parent]:
        (src / name).mkdir(parents=True)
    (src / "scripts/fairy_local.py").touch()
    (src / relative).write_bytes(b"packaged")
    installer.stage_runtime(src, staging)
    assert (staging / relative).is_symlink() is known
    assert (staging / relative).read_bytes() == (b"signed-app" if known else b"packaged")
