import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from fairy import file_scratch, storage_layout
from fairy.storage_migration import TMP_MARKER


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    root = tmp_path / "data"
    storage_layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    return root / "workspace/.fairy-tmp"


def test_only_leased_job_is_cleaned_even_on_failure(scratch):
    with pytest.raises(RuntimeError, match="cancel"):
        with file_scratch.workspace("video") as folder:
            assert folder.parent == scratch
            assert (scratch / ".managed").read_bytes() == TMP_MARKER
            (folder / "input.mp4").write_bytes(b"work")
            assert file_scratch.reap(now=time.time() + 172800) == 0
            raise RuntimeError("cancel")
    assert not folder.exists()


@pytest.mark.parametrize("conflict", ["unmarked", "linked", "hardlink", "invalid", "old"])
def test_legacy_or_unsafe_folder_uses_system_scratch(scratch, tmp_path, conflict):
    victim = tmp_path / "existing"
    victim.mkdir()
    secret = victim / "input.mp4"
    secret.write_bytes(b"preserve")
    marker = scratch / ".managed"
    if conflict == "linked":
        scratch.symlink_to(victim, target_is_directory=True)
    elif conflict == "old":
        scratch.parents[1].joinpath("manifest.json").unlink()
    else:
        scratch.mkdir(mode=0o700)
        if conflict == "invalid":
            marker.write_bytes(b"private")
        elif conflict == "hardlink":
            (victim / "marker").write_bytes(TMP_MARKER)
            os.link(victim / "marker", marker)
    with file_scratch.workspace("trial") as folder:
        assert not folder.is_relative_to(scratch)
        (folder / "out.mp4").write_bytes(b"work")
    assert not folder.exists() and secret.read_bytes() == b"preserve"
    assert marker.exists() == (conflict in ("invalid", "hardlink"))


@pytest.mark.parametrize("change", ["unexpected", "symlink", "hardlink", "swap", "lease"])
def test_scratch_does_not_clean_unknown_or_replaced_files(scratch, tmp_path, change):
    owned = tmp_path / "owned"
    owned.write_bytes(b"private")
    with file_scratch.workspace("video") as folder:
        path = folder / "input.mp4"
        if change == "swap":
            folder.rename(scratch / "previous")
            folder.mkdir()
            path.write_bytes(b"private")
        elif change == "unexpected":
            path = folder / "keep.me"
            path.write_bytes(b"private")
        elif change == "symlink":
            path.symlink_to(owned)
        elif change == "lease":
            path.write_bytes(b"private")
            (folder / ".lease").write_bytes(b"different task")
        else:
            os.link(owned, path)
    assert file_scratch.reap(now=time.time() + 172800) == 0
    assert path.read_bytes() == owned.read_bytes() == b"private"


def test_only_expired_and_unlocked_interrupted_job_is_reaped(scratch):
    subprocess.run([sys.executable, "-c", """
import os
from fairy import file_scratch
with file_scratch.workspace("trial") as folder:
    (folder / "in0.mp4").write_bytes(b"interrupted")
    os._exit(0)
"""], cwd=Path(file_scratch.__file__).resolve().parents[1], check=True)
    [stale] = [p for p in scratch.iterdir() if p.is_dir()]
    assert file_scratch.reap() == 0 and stale.exists()
    assert file_scratch.reap(now=time.time() + 172800) == 1 and not stale.exists()
