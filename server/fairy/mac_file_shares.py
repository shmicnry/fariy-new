"""Owner-selected Mac document folders, addressed by opaque share IDs."""
import hashlib
import json
import os
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
BOOKMARK = ".shared-mac-folder"
DEFAULT = {"path": "", "name": "Fairy 共享目录"}


def sources():
    home = Path.home().resolve()
    result = {"home": (home, "个人文件夹", False)}
    if sys.platform == "darwin":
        for volume in Path("/Volumes").iterdir():
            if volume.name.startswith(".") or volume.is_symlink() or not volume.is_mount():
                continue
            if (volume / "System/Library").exists() or (volume / "Backups.backupdb").exists():
                continue
            key = "vol-" + hashlib.sha256(volume.name.encode()).hexdigest()[:16]
            result[key] = (volume, volume.name, False)
    return result


def protected_paths(root):
    home = Path.home().resolve()
    result = [home / "Library", home / "Applications", root.resolve()]
    for var in ("FAIRY_DATA_ROOT", "FAIRY_STATE_DIR", "FAIRY_BACKUP_DIR", "FAIRY_WEB_PASSWORD_FILE"):
        if value := os.getenv(var):
            result.append(Path(value).resolve())
    if data_root := os.getenv("FAIRY_DATA_ROOT"):
        result.append(Path(data_root).resolve().parent / "runtime")
    return result


def inside(path, parent):
    return path == parent or parent in path.parents


@contextmanager
def walk(base, names, *, exact=False):
    """Open each component without following links, keeping the final directory pinned."""
    fd = os.dup(base) if isinstance(base, int) else os.open(base, DIR)
    try:
        for name in names:
            # Use the spelling returned by the picker even on case-insensitive volumes.
            if exact and name not in os.listdir(fd):
                raise FileNotFoundError(name)
            child = os.open(name, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


class MacFileShares:
    def __init__(self, root):
        self.root = root

    def folder(self, names, available, protected):
        source = available.get(names[0])
        if source is None:
            raise HTTPException(404, "file_not_found")
        base, label, selectable = source
        path = base.joinpath(*names[1:])
        if any(name.startswith(".") or name.casefold().endswith((".app", ".bundle", ".photoslibrary"))
               for name in names[1:]):
            raise HTTPException(403, "file_access_denied")
        if any(inside(path, directory) for directory in protected):
            raise HTTPException(403, "file_access_denied")
        selectable = (selectable or len(names) > 1) and not any(inside(p, path) for p in protected)
        return base, {"path": "/".join(names), "name": names[-1] if len(names) > 1 else label,
                      "can_select": selectable}

    def choices(self, names):
        available = sources()
        protected = protected_paths(self.root)
        if not names:
            return [self.folder([key], available, protected)[1] for key in available]
        base, _ = self.folder(names, available, protected)
        with walk(base, names[1:], exact=True) as fd:
            rows = []
            for name in sorted(os.listdir(fd), key=str.casefold):
                if name.startswith(".") or "\\" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
                    continue
                try:
                    if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                        rows.append(self.folder([*names, name], available, protected)[1])
                except (FileNotFoundError, PermissionError, HTTPException):
                    continue
            return rows

    def bookmark(self):
        try:
            with (self.root / BOOKMARK).open(encoding="utf8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return None

    def select(self, names):
        base, row = self.folder(names, sources(), protected_paths(self.root))
        if not row["can_select"]:
            raise HTTPException(422, "select_a_subfolder")
        with walk(base, names[1:], exact=True) as fd:
            info = os.fstat(fd)
            identity = [info.st_dev, info.st_ino]
        key = hashlib.sha256(json.dumps([names, identity]).encode()).hexdigest()[:24]
        mark = {"names": names, "identity": identity, "path": ".shares/" + key, "name": row["name"]}
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.root, prefix=".share-", delete=False) as f:
            temp = Path(f.name)
            try:
                json.dump(mark, f)
                f.flush()
                os.fsync(f.fileno())
                os.replace(temp, self.root / BOOKMARK)
            finally:
                temp.unlink(missing_ok=True)
        return {"path": mark["path"], "name": mark["name"]}

    def roots(self):
        result = [DEFAULT]
        if mark := self.bookmark():
            result.append({"path": mark["path"], "name": mark["name"]})
        return result

    @contextmanager
    def open_selected(self, key, subfolders):
        mark = self.bookmark()
        if not mark or mark["path"] != key:
            raise HTTPException(404, "file_not_found")
        names = mark["names"]
        base, row = self.folder(names, sources(), protected_paths(self.root))
        if not row["can_select"]:
            raise HTTPException(403, "file_access_denied")
        with walk(base, names[1:], exact=True) as fd:
            info = os.fstat(fd)
            if [info.st_dev, info.st_ino] != mark["identity"]:
                raise HTTPException(409, "mac_folder_changed")
            with walk(fd, subfolders) as child:
                yield child
