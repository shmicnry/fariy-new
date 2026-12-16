#!/usr/bin/env python3
"""Build and verify a local FairyMacBridge 0.3.0 app without installing or launching it."""

import argparse
import os
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path

NAME = "Fairy V7"
APP = "Fairy Desktop.app"
EXECUTABLE = "FairyMacBridge"
LABELS = {"CFBundleName": NAME, "CFBundleDisplayName": NAME}
USAGE = {
    "zh-Hans": {
        "NSCameraUsageDescription": "按你的单次授权，用指定外接摄像头采集一帧供本机分析。",
        "NSAccessibilityUsageDescription": "按你的指令读取选定应用的界面并执行已授权的操作。",
        "NSScreenCaptureUsageDescription": "识别你授权的应用窗口中的文字和当前状态。",
    },
    "en": {
        "NSCameraUsageDescription": "Capture one frame from the external camera you select for local analysis.",
        "NSAccessibilityUsageDescription": "Read the selected app interface and perform actions you authorize.",
        "NSScreenCaptureUsageDescription": "Recognize text and status in app windows you authorize.",
    },
}


def package(binary: Path, destination: Path, identity: str = "-") -> Path:
    """Sign a private copy. Only claim the new output directory after verification."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("需要可执行的 FairyMacBridge Release 二进制文件")
    if not identity.strip() or (identity.startswith("-") and identity != "-"):
        raise ValueError("签名身份无效")
    with tempfile.TemporaryDirectory(prefix=".fairy-bridge-", dir=destination.parent) as temp:
        app = Path(temp).absolute() / APP
        contents = app / "Contents"
        executable = contents / "MacOS" / EXECUTABLE
        executable.parent.mkdir(parents=True)
        shutil.copyfile(binary, executable)
        # Native 64-bit Mach-O or a universal binary. Never run the supplied helper.
        with executable.open("rb") as source:
            if source.read(4).hex() not in ("cffaedfe", "cafebabe", "cafebabf"):
                raise ValueError("需要 macOS Mach-O 二进制文件")
        executable.chmod(0o700)
        info = {
            **LABELS,
            **USAGE["zh-Hans"],
            "CFBundleIdentifier": "io.fairy.life.desktop",
            "CFBundleExecutable": EXECUTABLE,
            "CFBundleShortVersionString": "0.3.0",
            "CFBundleVersion": "0.3.0",
            "CFBundlePackageType": "APPL",
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleDevelopmentRegion": "zh-Hans",
            "LSMinimumSystemVersion": "14.0",
            "LSUIElement": True,
            "NSHighResolutionCapable": True,
        }
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        for locale, usage in USAGE.items():
            path = contents / "Resources" / (locale + ".lproj") / "InfoPlist.strings"
            path.parent.mkdir(parents=True)
            path.write_bytes(plistlib.dumps({**LABELS, **usage}, fmt=plistlib.FMT_BINARY))
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--force",
                "--timestamp=none",
                "--sign",
                identity,
                app,
            ],
            check=True,
        )
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
        # mkdir is exclusive even if another process created an empty target during signing.
        destination.mkdir(mode=0o700)
        try:
            return app.rename(destination / APP)
        except OSError:
            destination.rmdir()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "binary", type=Path, help="swift build -c release 生成的 FairyMacBridge 文件"
    )
    parser.add_argument("destination", type=Path, help="尚不存在的新目录，其父目录必须已存在")
    parser.add_argument("--identity", default="-", help="可选的本机签名身份，默认使用临时签名")
    args = parser.parse_args()
    try:
        print(package(args.binary, args.destination, args.identity))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"打包失败，未安装应用。{error}\n")


if __name__ == "__main__":
    main()
