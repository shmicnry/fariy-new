"""One-turn document capabilities. The chat never supplies paths or launch arguments."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from html import escape
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from .mac_file_shares import walk
from .service import fail


# Format conversion is local. No active content, filesystem URLs or external resources.
_NAME = re.compile(r"[\w][\w .()-]{0,88}\.(?:txt|md|csv|tsv|log|json)", re.I)
_LIMIT = 256 * 1024
_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def valid_name(name):
    return isinstance(name, str) and _NAME.fullmatch(name) and len(name.encode()) <= 255


def choose(apps, slots):
    """Choose a representation only after finding a feasible assignment of distinct recipients."""
    from .document_roles import assignments
    roles = [slot.partition(" ")[0] for slot in slots]
    limits = [[name] if (name := slot.partition(" ")[2].strip()) else None for slot in slots]
    for view in (".txt", ".html"):
        selectors = tuple((view if role == "查看器" else ".txt") + role for role in roles)
        matches = assignments(apps, selectors, eligible=limits)
        names = next(matches, None)
        if not names:
            continue
        if other := next(matches, None):
            i = next((i for i in range(len(names)) if names[i] != other[i]), None)
            if i is None:
                break
            return (), (), f"有多个可选的{roles[i]}，请在角色后指定应用名，如「{roles[i]} {names[i]}」或「{roles[i]} {other[i]}」。没有启动。"
        return selectors, names, None
    return (), (), "没有找到两款互不相同且能打开相应格式的应用。没有启动。"


def _stamp(info):
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size]


def _read_at(folder, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, 'rb') as f:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 < before.st_size <= limit:
            raise ValueError
        raw = f.read(limit + 1)
        stamp = _stamp(before)
        if (before.st_size != len(raw) or stamp != _stamp(os.fstat(fd))
                or stamp != _stamp(os.stat(name, dir_fd=folder, follow_symlinks=False))):
            raise ValueError
        return stamp, raw


def read(db, name, expected=None):
    root = getattr(db, "desktop_files", None)
    if not valid_name(name) or not root or not root.is_absolute():
        fail(409, "document_mismatch")
    try:
        # The only source is a direct child of the owner's existing Fairy file area.
        with walk(root.anchor, root.parts[1:]) as folder:
            if name not in os.listdir(folder):
                raise ValueError
            stamp, raw = _read_at(folder, name, _LIMIT)
        source = dict(name=name, stamp=stamp, digest=hashlib.sha256(raw).hexdigest())
        content = raw.decode("utf-8-sig")
        if _UNSAFE.search(content) or not content.strip() or (expected is not None and expected != source):
            raise ValueError
        return source, content
    except (ValueError, OSError):
        fail(409, "document_mismatch")


@dataclass(frozen=True)
class Copy:
    path: Path
    stamp: os.stat_result
    digest: bytes

    def check(self):
        try:
            folder = self.path.parent
            with walk(folder.anchor, folder.parts[1:]) as parent:
                stamp, raw = _read_at(parent, self.path.name, self.stamp.st_size)
                if stamp == _stamp(self.stamp) and hashlib.sha256(raw).digest() == self.digest:
                    return
        except (OSError, ValueError):
            pass
        fail(409, "document_mismatch")


@contextmanager
def stage(db, steps):
    source = steps[0].get("source")
    if not source:
        yield {}
        return
    _, content = read(db, source["name"], source)
    with tempfile.TemporaryDirectory(prefix="fairy-doc-") as folder:
        copies = {}
        for step in steps:
            if (source != step.get("source") or step["goal"] not in ("verify", "layout")
                    or step["role"] not in (".txt查看器", ".html查看器", ".txt编辑器")):
                fail(409, "document_mismatch")
            web = step["role"] == ".html查看器"
            path = Path(folder).resolve() / ("Fairy-" + secrets.token_hex(12) + (".html" if web else ".txt"))
            display = content
            if web:
                display = ('<!doctype html><meta charset="utf-8">'
                           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'">'
                           f'<title>{path.name}</title><main><pre>{escape(content)}</pre></main>')
            raw = display.encode("utf-8")
            with path.open("xb") as out:
                out.write(raw)
            path.chmod(0o400)
            copies[step["application"]] = Copy(path, path.stat(), hashlib.sha256(raw).digest())
        yield copies
