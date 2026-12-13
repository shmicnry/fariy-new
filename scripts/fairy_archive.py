#!/usr/bin/env python3
"""Inspect a pre-V1 project and optionally create a separate, private, non-executable copy."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from uuid import uuid4

LEGACY = {"data", "docs", "orchestrator", "systems", "scripts", "runtime", "journal"}
TOP_FILES = {"README.md", "ARCHITECTURE.md", "ROADMAP.md", ".gitignore"}
MEDIA = {
    ".wav",
    ".m4a",
    ".mp3",
    ".ogg",
    ".flac",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".mp4",
    ".mov",
    ".gguf",
    ".safetensors",
    ".onnx",
    ".bin",
    ".pt",
    ".pth",
}
TEXT = {
    ".md",
    ".py",
    ".js",
    ".css",
    ".html",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".sh",
    ".txt",
    ".svg",
}
COMPARE = {"identity", "models", "files", "workspace", "fairy", "skills", "transfers"}
PRIVATE = re.compile(
    r"password|passwd|credential|token|secret|cookie|private[-_]?key|api[-_]?key|connect[-_]?code|"
    r"^(?:auth|secrets?|keys?|config|config\.local|users?|login|session|account)(?:[._-]|$)",
    re.I,
)
# Recognize key material and common assignments even in otherwise eligible source files.
SECRET = re.compile(
    rb"-----BEGIN [^\r\n]{0,64}PRIVATE KEY-----|://[^/\s:@]{1,120}:[^/\s@]{1,200}@|"
    rb"(?:password|passwd|api[-_]?key|token|secret|authorization|cookie)[\"']?\s*[:=]\s*[\"']?[\w+/.-]{3,}|"
    rb"(?:\bsk-|\bgh[pousr]_|\bbearer )[a-z\d_-]{14,}",
    re.I,
)
CHUNK = 1024 * 1024
FORMAT = "fairy-legacy-archive-v1"


def _check_dir(path):
    if not path.is_dir() or path.resolve() != path:
        raise ValueError("unsafe_directory")


def _storage(path):
    return os.path.lexists(path / ".fairy-storage") or os.path.lexists(path / "storage/database")


def _check_source(root):
    _check_dir(root)
    for p in [root, *root.parents]:
        if p.name.casefold() in {"fairy-data-v1", "fairy-archive"} or _storage(p):
            raise ValueError("active_or_archived_root")
    if (root / "manifest.json").exists() or not any((root / d).is_dir() for d in LEGACY):
        raise ValueError("expected_legacy_project")


def _fail(error):
    raise error


def _walk(root, *, compare=False, skipped=None):
    """Never follow user links. Only use paths yielded by the filesystem."""
    _check_dir(root)
    for folder, dirs, files, fd in os.fwalk(root, onerror=_fail):
        prefix = Path(folder).relative_to(root)
        if skipped is not None and not compare and ".fairy-storage" in [*dirs, *files]:
            dirs.clear()
            skipped["storage"] += 1
            continue
        keep = []
        for name in sorted([*dirs, *files]):
            rel = prefix / name
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            directory = stat.S_ISDIR(st.st_mode)
            if skipped is not None:
                if not prefix.parts:
                    allowed = COMPARE if compare else LEGACY
                    if name not in allowed and (compare or name not in TOP_FILES):
                        skipped["outside_scope"] += 1
                        continue
                    if directory != (name in allowed):
                        raise ValueError("unexpected_entry_type")
                if (
                    (name.startswith(".") and rel != Path(".gitignore"))
                    or name.casefold()
                    in {
                        "fairy-data-v1",
                        "database",
                        "storage",
                        "backups",
                        "mlx-env",
                        "node_modules",
                        "__pycache__",
                        "state",
                        "integrations",
                    }
                    or PRIVATE.search(name)
                ):
                    skipped["protected"] += 1
                    continue
                if directory and _storage(root / rel):
                    skipped["storage"] += 1
                    continue
            if directory:
                keep.append(name)
            elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError("unsafe_file_or_link")
            elif (
                skipped is not None
                and not compare
                and rel != Path(".gitignore")
                and rel.suffix.lower() not in MEDIA | TEXT
            ):
                skipped["unsupported"] += 1
                continue
            yield rel, fd, st
        dirs[:] = keep


def _fingerprint(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _open(fd, name, st):
    data = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    if _fingerprint(os.fstat(data)) != _fingerprint(st):
        os.close(data)
        raise ValueError("source_changed")
    return os.fdopen(data, "rb")


def _hash(fd, rel, st, *, screen=False):
    with _open(fd, rel.name, st) as stream:
        if not screen:
            return hashlib.file_digest(stream, "sha256").hexdigest()
        # Don't trust a filename extension to distinguish weights from secrets.
        # Screen the header before streaming multi-gigabyte binary assets.
        head = stream.peek(8192)
        if head.startswith((b"SQLite format 3\0", b"PGDMP")) or SECRET.search(head):
            return None
        if rel.suffix.lower() in MEDIA and b"\x00" in head:
            return hashlib.file_digest(stream, "sha256").hexdigest()
        h = hashlib.sha256()
        tail = b""
        while chunk := stream.read(CHUNK):
            h.update(chunk)
            if SECRET.search(tail + chunk) or b"\x00" in chunk:
                return None
            tail = chunk[-512:]
        return h.hexdigest()


def _inventory(root):
    _check_source(root)
    records, snapshot, assets, skipped = {}, {}, {}, Counter()
    for rel, fd, st in _walk(root, skipped=skipped):
        snapshot[rel] = _fingerprint(st)
        if stat.S_ISDIR(st.st_mode):
            records[str(rel)] = None
            continue
        media = rel.suffix.lower() in MEDIA
        digest = _hash(fd, rel, st, screen=True)
        if not digest:
            skipped["sensitive_or_binary"] += 1
            continue
        row = records[str(rel)] = {"sha256": digest, "size": st.st_size}
        if media:
            assets.setdefault(st.st_size, []).append(row)
    v1 = root / "fairy-data-v1"
    matched = set()
    compared = v1.is_dir() and not v1.is_symlink()
    if compared:
        for rel, fd, st in _walk(v1, compare=True, skipped=Counter()):
            if stat.S_ISREG(st.st_mode) and st.st_size in assets:
                matched.add(_hash(fd, rel, st))
    for group in assets.values():
        for row in group:
            row["in_v1"] = row["sha256"] in matched if compared else None
    return {"format": FORMAT, "files": records, "skipped": skipped}, snapshot


def _summary(record):
    rows = [r for r in record["files"].values() if r]
    media = [r["in_v1"] for r in rows if "in_v1" in r]
    return dict(
        files=len(rows),
        bytes=sum(r["size"] for r in rows),
        matched=media.count(True),
        unmatched=media.count(False),
        unchecked=media.count(None),
        skipped=record["skipped"],
    )


def verify(path, expected):
    """Require the original digest and never traverse a path supplied by a manifest."""
    _check_dir(path)
    if set(os.listdir(path)) != {"manifest.json", "legacy"}:
        raise ValueError("unexpected_package_entry")
    manifest = path / "manifest.json"
    st = manifest.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 32 * CHUNK:
        raise ValueError("unsafe_manifest")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("manifest_digest_mismatch")
    index = json.loads(raw)
    if index.get("format") != FORMAT:
        raise ValueError("wrong_archive_format")
    remaining = dict(index["files"])
    for rel, fd, st in _walk(path / "legacy"):
        if str(rel) not in remaining:
            raise ValueError("unlisted_item")
        row = remaining.pop(str(rel))
        if stat.S_ISDIR(st.st_mode):
            if row is not None:
                raise ValueError("entry_type_changed")
        elif not row or row["size"] != st.st_size or row["sha256"] != _hash(fd, rel, st):
            raise ValueError("file_integrity_failed")
    if remaining:
        raise ValueError("incomplete_archive")
    return _summary(index)


def _version():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex


def archive(root):
    index, snapshot = _inventory(root)
    dest = root.parent / "Fairy-Archive"
    dest.mkdir(mode=0o700, exist_ok=True)
    _check_dir(dest)
    if dest.stat().st_uid != os.getuid() or dest.stat().st_mode & 0o077 or _storage(dest):
        raise ValueError("expected_private_archive_directory")
    target = dest / _version()
    if os.path.lexists(target):
        raise ValueError("archive_exists")
    with tempfile.TemporaryDirectory(dir=dest, prefix=".building-") as work:
        stage = Path(work) / "package"
        stage.mkdir(mode=0o700)
        legacy = stage / "legacy"
        legacy.mkdir(mode=0o700)
        for rel, fd, st in _walk(root, skipped=Counter()):
            if snapshot.get(rel) != _fingerprint(st):
                raise ValueError("source_changed")
            if str(rel) not in index["files"]:
                continue
            output = legacy / rel
            if stat.S_ISDIR(st.st_mode):
                output.mkdir(mode=0o700)
            else:
                with _open(fd, rel.name, st) as src, output.open("xb") as dst:
                    os.fchmod(dst.fileno(), 0o600)
                    shutil.copyfileobj(src, dst, CHUNK)
        raw = json.dumps(index, ensure_ascii=False, sort_keys=True, indent=2).encode()
        with (stage / "manifest.json").open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(raw)
        digest = hashlib.sha256(raw).hexdigest()
        summary = verify(stage, digest)
        _check_source(root)
        if {rel: _fingerprint(st) for rel, _, st in _walk(root, skipped=Counter())} != snapshot:
            raise ValueError("source_changed")
        _check_dir(dest)
        if os.path.lexists(target):
            raise ValueError("archive_exists")
        stage.rename(target)
    return {"archive": str(target), "sha256": digest, **summary}


def main():
    parser = argparse.ArgumentParser(
        allow_abbrev=False, description="只读盘点历史工程。归档保留原件，排除 .git 和运行数据。"
    )
    parser.add_argument("path", type=Path, help="历史工程根目录，校验时指定归档版本目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--archive", action="store_true", help="复制到同级 Fairy-Archive，请单独保存校验摘要"
    )
    mode.add_argument("--verify", metavar="SHA256", help="使用独立保存的校验摘要检查归档")
    args = parser.parse_args()
    path = args.path.expanduser().absolute()
    if args.verify is not None:
        summary = verify(path, args.verify)
    elif args.archive:
        summary = archive(path)
    else:
        summary = _summary(_inventory(path)[0])
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        sys.exit(f"Fairy 归档失败（{reason}）")
