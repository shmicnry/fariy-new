"""Plan V12 relocation without starting the service or importing database drivers."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import unicodedata

from . import storage_layout as layout

TMP_MARKER = b"fairy-tmp-v1\n"
_OLD_SPACES = {"工作空间": "work", "研究空间": "research"}
_OLD_ROOTS = {
    "backups",
    "models",
    "skills",
    "identity",
    "files",
    "state",
    "workspace",
    "transfers",
    "integrations",
}


def _key(path):
    # Reject collisions even when the source disk is case sensitive.
    return unicodedata.normalize("NFD", path.as_posix()).casefold()


def _destination(rel: Path, modern, flat, support):
    """Return a path relative to the fresh private stage, never an operator-supplied target."""
    parts = rel.parts
    if modern:
        if parts[0] not in (*layout.TOP, "storage"):
            raise ValueError(f"未知的 V12 目录，已停止迁移：{rel}")
        if parts in (("storage", "state", "worker.pid"), ("storage", "state", "worker-status.json")):
            return None
        return rel
    if support and parts[0] == "state" and parts[1:2] in (("fairy",), ("files",), ("transfers",)):
        parts = parts[1:]
    if parts[0] in _OLD_ROOTS:
        if parts in (("state", "worker.pid"), ("state", "worker-status.json")):
            return None
        return Path("storage", *parts) if parts[0] in layout.INTERNAL else Path(*parts)
    if not flat:
        if parts[0] != "fairy":
            raise ValueError(f"未知的旧版目录，已停止迁移：{rel}")
        parts = parts[1:]
    if not parts or parts == ("使用说明.txt",):
        return None
    folder, *tail = parts
    if folder == "evolution":
        return Path("workspace", *parts)
    if folder in layout.MEDIA:
        space = "life"
        if tail and tail[0] in _OLD_SPACES:
            space = _OLD_SPACES[tail.pop(0)]
        return Path(*layout.media_parts(folder, space), *tail)
    if folder in layout.VIEWS:
        if tail == ["当前记录.json"]:
            return None  # Rebuild from the restored database, never copy stale projections.
        return Path(layout.VIEWS[folder], *tail)
    raise ValueError(f"无法确认分类，已停止迁移：{rel}")


@dataclass(frozen=True)
class Entry:
    path: Path
    mode: int
    size: int
    inode: int
    device: int
    mtime: int
    link: Path | None = None


def _entry(dest, src, info, root):
    link = None
    if stat.S_ISLNK(info.st_mode):
        # Only the existing interpreter links in the local MLX venv may leave the disk.
        if src.parent != root / "models/mlx-env/bin" or not src.name.startswith("python"):
            raise ValueError(f"不迁移符号链接：{src.relative_to(root)}")
        link = src.resolve(strict=True)
        if not link.is_file() or link.is_relative_to(root):
            raise ValueError("无法验证语音环境的 Python 路径")
    elif not stat.S_ISDIR(info.st_mode) and not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        raise ValueError(f"不迁移硬链接或特殊文件：{src.relative_to(root)}")
    return Entry(dest, info.st_mode, info.st_size, info.st_ino, info.st_dev, info.st_mtime_ns, link)


def _raise(error):
    raise error


def is_managed_tmp(directory: int) -> bool:
    """The name alone cannot distinguish scratch space from a preexisting folder."""
    try:
        info = os.stat(".managed", dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(TMP_MARKER):
            return False
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(".managed", flags, dir_fd=directory), "rb") as marker:
            return os.path.samestat(info, os.fstat(marker.fileno())) and marker.read(len(TMP_MARKER) + 1) == TMP_MARKER
    except FileNotFoundError:
        return False


def inventory(root: Path, *, support=False):
    """Record identities before copying. Never descend into live PostgreSQL."""
    if not root.exists() and support:
        return {}
    if root.is_symlink() or not root.is_dir():
        raise ValueError("旧根目录异常")
    modern = not support and layout.is_v12(root)
    flat = root.name == "fairy" and not support
    seen, entries = {}, {}
    generated = [Path(name, "current.json") for name in (*layout.VIEWS.values(), "memory")]
    generated.extend(Path("knowledge", name, "current.json") for name in layout.SPACES)
    reserved = {_key(p): p for p in generated}
    fixed = [Path("knowledge", name) for name in layout.SPACES]
    fixed.extend(Path(*layout.media_parts(f, sp)) for f in layout.MEDIA for sp in layout.SPACES)
    required = {_key(p): p for path in fixed for p in (path, *path.parents)}
    for parent, directories, names, fd in os.fwalk(root, onerror=_raise):
        prefix = Path(parent).relative_to(root)
        keep = []
        for name in sorted([*directories, *names]):
            rel = prefix / name
            if name == ".DS_Store" or rel == Path(".fairy-storage"):
                continue
            if support and rel.parts[0] not in _OLD_ROOTS:
                continue
            if modern and rel.parts in (("manifest.json",), ("README.md",)):
                continue
            if rel == Path("storage/database" if modern else "database"):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            directory = stat.S_ISDIR(info.st_mode)
            if len(rel.parts) == 1 and not directory and rel.name != "使用说明.txt":
                raise ValueError(f"未知的顶层文件，已停止迁移：{rel}")
            dest = _destination(rel, modern, flat, support)
            if dest is None:
                if rel.name == "fairy" and directory:
                    keep.append(name)
                    continue
                if not stat.S_ISREG(info.st_mode) or rel.name == "fairy":
                    raise ValueError(f"无法识别旧版文件：{rel}")
                # A name alone is not proof that a file was generated by Fairy.
                if name in ("使用说明.txt", "当前记录.json"):
                    prefix_bytes = (
                        "Fairy 的家 · 使用说明"
                        if name == "使用说明.txt"
                        else '{\n  "生成者": "Fairy 自动更新",'
                    ).encode()
                    with os.fdopen(
                        os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd),
                        "rb",
                        buffering=0,
                    ) as stream:
                        if stream.read(len(prefix_bytes)) != prefix_bytes:
                            raise ValueError(f"保留文件名被占用，请先核对：{rel}")
                continue
            if directory:
                if dest == Path("workspace/.fairy-tmp"):
                    scratch = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        if is_managed_tmp(scratch):
                            continue
                    finally:
                        os.close(scratch)
                keep.append(name)
            key = _key(dest)
            if directory and dest == Path("skills") and key in seen:
                # The legacy skill packages and their generated view shared a label.
                # Keep both trees, checking all of their children for collisions.
                continue
            if key in required and (not directory or dest != required[key]):
                raise ValueError(f"保留目录冲突：{rel}")
            if key in seen or (key in reserved and (not modern or dest != reserved[key] or directory)):
                raise ValueError(f"V12 目录或文件冲突：{rel}")
            seen[key] = rel
            entries[rel] = _entry(dest, root / rel, info, root)
        directories[:] = keep
    return entries


def _verified_copy(root, rel, entry, out):
    # Pin every directory and compare the opened file with the plan. Never read a swapped link.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in rel.parts[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        opened = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(opened, "rb") as source:
        if _entry(entry.path, root / rel, os.fstat(opened), root) != entry:
            raise RuntimeError("源文件在迁移中变化")
        digest = hashlib.sha256()
        with out.open("xb") as target:
            os.fchmod(target.fileno(), 0o700 if entry.mode & 0o100 else 0o600)
            while block := source.read(1024 * 1024):
                digest.update(block)
                target.write(block)
    with out.open("rb") as copied:
        if digest.digest() != hashlib.file_digest(copied, "sha256").digest():
            raise RuntimeError("迁移副本校验失败")
    os.utime(out, ns=(entry.mtime, entry.mtime))


def stage_files(source, target, *, support=False):
    plan = inventory(source, support=support)
    layout.create_v12(target)
    for rel, entry in plan.items():
        dest = target / entry.path
        if stat.S_ISDIR(entry.mode):
            dest.mkdir(mode=0o700, exist_ok=True)
        elif entry.link is not None:
            dest.symlink_to(entry.link)
        else:
            _verified_copy(source, rel, entry, dest)
    return plan
