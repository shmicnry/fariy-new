"""Owner-side creation of a private offline VM. Never run from a model or HTTP request."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from fairy import lab_runtime as lab


def validate(tool):
    subprocess.run(["/usr/bin/codesign", "--strict", "--verify", str(tool)], check=True)


def enrollable(catalog, allowed):
    entries = lab.decode_catalog(catalog)
    if not entries or not set(allowed).issubset(entries):
        raise ValueError("guest catalog unavailable or requested app missing")
    return [dict(id=key, **item) for key, item in entries.items() if not allowed or key in allowed]


def run(root, mode, args):
    host = root / "FairyLabHost"
    if mode == "install":
        if any(item.name != "lease" for item in root.iterdir()):
            raise ValueError("new empty lab folder required")
        if not lab.available() or shutil.disk_usage(root).free < 95 * lab.GIB:
            raise ValueError("insufficient free memory or disk space")
        if args.build is None or args.image is None:
            raise ValueError("specify --build and --image")
        validate(args.build / "FairyLabHost")
        validate(args.build / "Fairy Lab.app")
        shutil.copy2(args.build / "FairyLabHost", host)
        shutil.copytree(args.build / "Fairy Lab.app", root / "Fairy Lab.app")
        source = args.image.resolve(strict=True)
        if source.suffix != ".ipsw" or not source.is_file():
            raise ValueError("expected Apple IPSW")
        subprocess.run([host, mode, str(source)], cwd=root, check=True)
    elif mode == "setup":
        if (root / "enrolled.json").exists():
            raise ValueError("do not modify an enrolled baseline")
        validate(host)
        if not (root / "Lessons").exists():
            lab.prepare(root, setup=True)
            shutil.copytree(root / "Fairy Lab.app", root / "Kit/Fairy Lab.app")
        subprocess.run([host, mode], cwd=root, check=True)
    elif mode == "seal":
        validate(host)
        if (root / "enrolled.json").exists():
            raise ValueError("already enrolled")
        stage = root / "Results/stage.json"
        if stage.exists() and lab.read_json(stage) != {"stage": "ready"}:
            raise ValueError("guest setup incomplete")
        catalog = enrollable(lab.read_json(root / "Results/catalog.json"), args.allow)
        with (root / "catalog.json").open("x") as f:
            json.dump(catalog, f)
        with (root / "enrolled.json").open("x") as f:
            json.dump(dict(seal=lab.seal(root)), f)
    elif mode == "check":
        from tempfile import TemporaryDirectory

        validate(host)
        baseline = lab.seal(root)
        with TemporaryDirectory(dir=root) as copy:
            lab.clone(root, Path(copy), lambda: None)
            subprocess.run([host, "check"], cwd=copy, timeout=80, check=True)
        if lab.seal(root) != baseline:
            raise ValueError("image changed during check")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["install", "setup", "seal", "check"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument(
        "--allow", action="append", default=[], help="seal only this guest bundle ID (repeatable)"
    )
    args = parser.parse_args()
    if args.allow and args.mode != "seal":
        parser.error("--allow is only valid when sealing")
    if args.mode == "install":
        args.root.mkdir(mode=0o700)
    root = lab.private(args.root.absolute())
    with lab.exclusive(root):
        run(root, args.mode, args)


if __name__ == "__main__":
    main()
