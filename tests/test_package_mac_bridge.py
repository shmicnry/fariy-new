"""Build only throwaway bundles. No test launches an app or prompts for a permission."""

import plistlib
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import package_mac_bridge as pack


@pytest.fixture
def release(tmp_path):
    source = tmp_path / "release fixture"
    source.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
    source.chmod(0o700)
    return source


def test_bundle_layout_localized_names_and_signature_selection(release, tmp_path, monkeypatch):
    destination = tmp_path / "新副本"
    calls = []

    def run(args, *, check):
        assert check and not destination.exists()
        assert Path(args[-1]).name == "Fairy Desktop.app"
        calls.append(args)

    monkeypatch.setattr(pack.subprocess, "run", run)
    app = pack.package(release, destination, identity="Apple Development: Example Person")
    assert app == destination / "Fairy Desktop.app"
    contents = app / "Contents"
    binary = contents / "MacOS/FairyMacBridge"
    assert binary.read_bytes() == release.read_bytes()
    assert not binary.samefile(release) and binary.stat().st_mode & stat.S_IXUSR
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "Fairy V7"
    assert info["CFBundleIdentifier"] == "io.fairy.life.desktop"
    assert info["CFBundleShortVersionString"] == "0.3.0"
    assert info["CFBundleExecutable"] == binary.name and info["CFBundlePackageType"] == "APPL"
    assert info["LSMinimumSystemVersion"] == "14.0"
    assert info["LSUIElement"] is True and info["NSHighResolutionCapable"] is True
    for locale in ("en", "zh-Hans"):
        labels = plistlib.loads(
            (contents / "Resources" / (locale + ".lproj") / "InfoPlist.strings").read_bytes()
        )
        assert labels["CFBundleDisplayName"] == labels["CFBundleName"] == "Fairy V7"
        for key in (
            "NSScreenCaptureUsageDescription",
            "NSCameraUsageDescription",
            "NSAccessibilityUsageDescription",
        ):
            assert labels[key] and info[key]
    sign, verify = calls
    assert sign[sign.index("--sign") + 1] == "Apple Development: Example Person"
    assert "--verify" in verify and "--strict" in verify


def test_no_clobber_even_on_race_or_failed_verification(release, tmp_path, monkeypatch):
    destination = tmp_path / "new"

    def abort(args, *, check):
        if "--verify" in args:
            raise subprocess.CalledProcessError(1, args)
        assert args[args.index("--sign") + 1] == "-"

    monkeypatch.setattr(pack.subprocess, "run", abort)
    with pytest.raises(subprocess.CalledProcessError):
        pack.package(release, destination)
    assert set(tmp_path.iterdir()) == {release}

    def compete(args, *, check):
        if "--verify" in args:
            destination.mkdir()

    monkeypatch.setattr(pack.subprocess, "run", compete)
    with pytest.raises(FileExistsError):
        pack.package(release, destination)
    assert destination.is_dir() and not list(destination.iterdir())
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "absent")
    for existing in (destination, link, release):
        with pytest.raises(FileExistsError):
            pack.package(release, existing)
    assert link.is_symlink() and release.read_bytes().startswith(b"\xcf\xfa\xed\xfe")


def test_reject_script_before_signing(release, tmp_path, monkeypatch):
    release.write_bytes(b"#!/bin/sh\nexit 0\n")
    monkeypatch.setattr(
        pack.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("unexpected signing"),
    )
    with pytest.raises(ValueError, match="Mach-O"):
        pack.package(release, tmp_path / "script")
    assert set(tmp_path.iterdir()) == {release}


@pytest.mark.skipif(sys.platform != "darwin", reason="requires the macOS code signature tools")
def test_cli_signs_a_synthetic_macho_without_launching_it(tmp_path):
    source = tmp_path / "temporary-binary"
    subprocess.run(
        ["/usr/bin/clang", "-x", "c", "-", "-o", source],
        input=b"int main(void) {return 0;}\n",
        check=True,
    )
    before = source.read_bytes()
    target = tmp_path / "signed"
    subprocess.run([sys.executable, pack.__file__, source, target], check=True)
    app = target / "Fairy Desktop.app"
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
    for path in [
        app / "Contents/Info.plist",
        *(app / "Contents/Resources").glob("*/InfoPlist.strings"),
    ]:
        subprocess.run(["/usr/bin/plutil", "-lint", path], check=True)
    assert source.read_bytes() == before
