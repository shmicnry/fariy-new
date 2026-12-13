"""Synthetic-only checks for offline copies of the old project."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from scripts import fairy_archive as old


def put(base, path, data=b"sample"):
    item = base / path
    item.parent.mkdir(parents=True, exist_ok=True)
    item.write_bytes(data)
    return item


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "Fairy"
    put(source, "README.md")
    put(source, "systems/voice/speech.wav", b"same")
    put(source, "systems/avatar/portrait.png", b"diff")
    put(source, "systems/models/model.safetensors", b"old weights")
    put(source, "docs/中文.md")
    put(source, "scripts/start_portable.sh", b"exit 1")
    put(source, "fairy-data-v1/.fairy-storage")
    put(source, "fairy-data-v1/identity/voice/ref.wav", b"same")
    put(source, "fairy-data-v1/identity/avatar/portrait.png", b"DIFF")
    put(source, "fairy-data-v1/models/current/model.safetensors", b"old weights")
    put(source, "fairy-data-v1/database/mock", b"diff")
    put(source, "fairy-data-v1/models/mlx-env/runtime.wav", b"diff")
    (source / "journal").mkdir()
    return source


def test_default_cli_is_read_only_and_private(project, tmp_path):
    tool = Path(__file__).resolve().parents[1] / "scripts/fairy_archive.py"
    run = subprocess.run(
        [sys.executable, "-B", tool, project],
        capture_output=True,
        check=True,
        text=True,
        env={**os.environ, "HOME": str(tmp_path)},
    )
    assert "portrait" not in run.stdout and "speech" not in run.stdout
    assert json.loads(run.stdout)["matched"] == 2
    assert not (tmp_path / "Fairy-Archive").exists()


def test_archive_copies_only_eligible_files_and_does_not_move_anything(project, tmp_path):
    excluded = [
        "data/connect-code-test/owner.json",
        "scripts/env/.env",
        "scripts/credentials.txt",
        "runtime/state/web-password.json",
        "data/backup.sqlite3",
        "data/old.dump",
        "orchestrator/.git/config",
        ".git/config",
        "systems/.ssh/id_rsa",
        "other/test.md",
        "docs/cloud-token.json",
        "docs/nested/.fairy-storage",
        "docs/nested/other.md",
    ]
    for name in excluded:
        put(project, name)
    put(project, "docs/example.md", b'{"api_key":"synthetic-credential-do-not-copy"}')
    put(project, "data/settings.yaml", b"-----BEGIN PRIVATE KEY-----")
    receipt = old.archive(project)
    path = Path(receipt["archive"])
    assert path.parent == tmp_path / "Fairy-Archive"
    report = old.verify(path, receipt["sha256"])
    assert report["matched"] == 2 and report["unmatched"] == 1
    assert report["files"] == 6
    assert (path / "legacy/journal").is_dir()
    assert (path / "legacy/docs/中文.md").read_bytes() == b"sample"
    assert (project / "systems/voice/speech.wav").read_bytes() == b"same"
    assert not (path / "legacy/fairy-data-v1").exists()
    assert not any(
        (path / "legacy" / f).exists() for f in [*excluded, "docs/example.md", "data/settings.yaml"]
    )
    rows = json.loads((path / "manifest.json").read_bytes())["files"]
    assert rows["systems/avatar/portrait.png"]["in_v1"] is False
    assert rows["systems/voice/speech.wav"]["in_v1"] is True
    assert rows["docs/中文.md"]["sha256"] == hashlib.sha256(b"sample").hexdigest()
    for f in path.rglob("*"):
        assert stat.S_IMODE(f.stat().st_mode) == (0o700 if f.is_dir() else 0o600)


@pytest.mark.parametrize(
    "change", ["content", "manifest", "missing", "extra", "hidden", "link", "root-file"]
)
def test_verification_rejects_changes(project, change):
    receipt = old.archive(project)
    path = Path(receipt["archive"])
    item = path / "legacy/README.md"
    if change == "content":
        item.write_bytes(b"edited")
    if change == "manifest":
        (path / "manifest.json").write_bytes(b"{}")
    if change == "missing":
        item.unlink()
    if change == "extra":
        put(path, "legacy/other.md")
    if change == "hidden":
        put(path, "legacy/.env")
    if change == "link":
        item.unlink()
        item.symlink_to(project / "README.md")
    if change == "root-file":
        put(path, "unverified")
    with pytest.raises(ValueError):
        old.verify(path, receipt["sha256"])


@pytest.mark.parametrize("case", ["link", "hardlink", "fifo", "archive-link", "source-link", "bound"])
def test_unsafe_source_or_destination_never_publishes(project, tmp_path, case, monkeypatch):
    link = project / "docs/file.md"
    target = tmp_path / "Fairy-Archive"
    if case == "link":
        link.symlink_to(project / "fairy-data-v1/identity")
    if case == "hardlink":
        os.link(project / "README.md", link)
    if case == "fifo":
        # A real anonymous pipe provides FIFO metadata without creating a
        # named pipe which some mounted test filesystems cannot unlink.
        link.touch()
        read_fd, write_fd = os.pipe()
        try:
            pipe_info = os.fstat(read_fd)
        finally:
            os.close(read_fd)
            os.close(write_fd)
        original = os.stat

        def stat_entry(path, *args, **kwargs):
            if path == link.name and kwargs.get("dir_fd") is not None:
                return pipe_info
            return original(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat_entry)
    if case == "archive-link":
        target.symlink_to(project / "systems")
    if case == "source-link":
        project = tmp_path / "alias"
        project.symlink_to(tmp_path / "Fairy")
    if case == "bound":
        put(project, ".fairy-storage")
    with pytest.raises(ValueError):
        old.archive(project)
    assert not target.exists() or target.is_symlink() or not list(target.iterdir())


def test_mutating_input_aborts_without_publishing_an_incomplete_copy(project, tmp_path, monkeypatch):
    original = old.verify

    def mutate(*args):
        result = original(*args)
        (project / "README.md").write_bytes(b"changed")
        return result

    monkeypatch.setattr(old, "verify", mutate)
    with pytest.raises(ValueError, match="source_changed"):
        old.archive(project)
    assert not list((tmp_path / "Fairy-Archive").iterdir())


def test_existing_archive_survives_repeated_version(project, monkeypatch):
    monkeypatch.setattr(old, "_version", lambda: "same")
    receipt = old.archive(project)
    with pytest.raises(ValueError):
        old.archive(project)
    assert old.verify(Path(receipt["archive"]), receipt["sha256"])["files"] == 6


def test_reject_unbound_v12_root_and_skip_nested_staging_tree(project):
    staged = project / "docs" / "staged"
    put(staged, "storage/database/PG_VERSION")
    put(staged, "manifest.json", b'{"version":12}')
    put(staged, "systems/avatar/portrait.png")
    with pytest.raises(ValueError):
        old.archive(staged)
    path = Path(old.archive(project)["archive"])
    assert not (path / "legacy/docs/staged").exists()


def test_sensitive_files_with_media_extensions_not_copied(project):
    put(project, "docs/cache.bin", b"SQLite format 3\0" + b"\x00" * 100)
    put(project, "systems/voice/chart.png", b'{"api_token":"synthetic-private-string"}')
    put(project, "systems/voice/keys.bin", b"-----BEGIN PRIVATE KEY-----")
    put(project, "docs/example.md", b" " * (old.CHUNK - 10) + b"secret=example-secret")
    path = Path(old.archive(project)["archive"])
    for f in ("docs/cache.bin", "systems/voice/chart.png", "systems/voice/keys.bin", "docs/example.md"):
        assert not (path / "legacy" / f).exists()


def test_archiving_never_uses_a_v1_directory_link(project):
    other = project / "fairy-data-v1"
    other.rename(project / "elsewhere")
    other.symlink_to(project / "elsewhere")
    report = old.archive(project)
    assert report["unchecked"] == 3 and not report["matched"]


def test_empty_or_suspicious_archive_destination_is_not_a_binding(project, tmp_path):
    dest = tmp_path / "Fairy-Archive"
    dest.mkdir(mode=0o700)
    put(dest, ".fairy-storage")
    with pytest.raises(ValueError):
        old.archive(project)
    assert list(dest.iterdir()) == [dest / ".fairy-storage"]


def test_cli_archive_and_verification(project, tmp_path):
    tool = Path(__file__).resolve().parents[1] / "scripts/fairy_archive.py"

    def run(*args):
        return subprocess.run(
            [sys.executable, "-B", tool, *args],
            capture_output=True,
            text=True,
            env={**os.environ, "HOME": str(tmp_path)},
        )

    made = run(project, "--archive")
    assert made.returncode == 0
    receipt = json.loads(made.stdout)
    checked = run(receipt["archive"], "--verify", receipt["sha256"])
    assert checked.returncode == 0
    assert json.loads(checked.stdout)["matched"] == 2
    assert run(receipt["archive"], "--verify", "0" * 64).returncode != 0
