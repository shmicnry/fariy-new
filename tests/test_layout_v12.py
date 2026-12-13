"""The path contract is independent of the name of the selected volume."""

import json

import pytest

from fairy import storage_layout as layout


def test_layout_is_explicit_and_portable(tmp_path):
    old = tmp_path / "fairy-data-v1"
    old.mkdir()
    assert not layout.is_v12(old)
    assert layout.area(old, "database") == old / "database"
    root = tmp_path / "任意位置"
    layout.create_v12(root)
    assert layout.is_v12(root)
    for name in ("state", "database", "files"):
        assert layout.area(root, name) == root / "storage" / name
        assert layout.area(root, name).is_dir()
    assert layout.area(root, "identity") == root / "identity"
    assert (root / "README.md").is_file()
    assert (root / "memory").is_dir()
    assert layout.media_parts("文档", "research") == ("resources", "documents", "research")
    assert (root / "resources/library/work").is_dir()
    assert (root / "knowledge/life").is_dir()
    with pytest.raises(ValueError):
        layout.media_parts("书房", "../work")
    with pytest.raises(ValueError):
        layout.area(root, "../outside")
    with pytest.raises((FileExistsError, ValueError)):
        layout.create_v12(root)


@pytest.mark.parametrize(
    "case", ["missing", "changed", "untrusted", "storage_link", "files_link", "extra"]
)
def test_unsafe_or_partial_layout_never_falls_back_to_v1(tmp_path, case):
    root = tmp_path / "Fairy"
    layout.create_v12(root)
    manifest = root / "manifest.json"
    if case == "missing":
        manifest.unlink()
    elif case == "changed":
        info = json.loads(manifest.read_text())
        info["version"] = 13
        manifest.write_text(json.dumps(info))
    elif case == "untrusted":
        manifest.rename(tmp_path / "other")
        manifest.symlink_to(tmp_path / "other")
    elif case == "extra":
        (root / "database").mkdir()
    else:
        path = root / ("storage/files" if case == "files_link" else "storage")
        path.rename(tmp_path / "original")
        path.symlink_to(tmp_path / "original")
    with pytest.raises((ValueError, RuntimeError)):
        layout.is_v12(root)
