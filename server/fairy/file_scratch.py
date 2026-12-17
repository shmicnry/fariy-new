"""Private scratch for bounded video tasks. Unknown workspaces are never adopted."""
from contextlib import ExitStack, contextmanager, suppress
import fcntl
from itertools import islice
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from uuid import uuid4

from .mac_file_shares import walk
from .storage_layout import is_v12
from .storage_migration import TMP_MARKER, is_managed_tmp


FILES = {
    "video": {"input.mp4", "input.mov", "input.m4v", "verified.mp4", "check.mp4"},
    "trial": {"in0.mp4", "in1.mp4", "out.mp4"},
}


def _write(directory, name, data):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), "wb") as stream:
        stream.write(data)


@contextmanager
def _scratch(*, create):
    root = Path(os.getenv("FAIRY_DATA_ROOT") or "")
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("unbound_workspace")
    with walk(root.anchor, (*root.parts[1:], "workspace")) as parent:
        if not is_v12(root):
            raise ValueError("legacy_workspace")
        fresh = False
        if create:
            with suppress(FileExistsError):
                os.mkdir(".fairy-tmp", mode=0o700, dir_fd=parent)
                fresh = True
        with walk(parent, [".fairy-tmp"]) as directory:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("unsafe_scratch_directory")
            if fresh:
                _write(directory, ".managed", TMP_MARKER)
            if not is_managed_tmp(directory):
                raise ValueError("unmarked_scratch_directory")
            yield root / "workspace/.fairy-tmp", directory


def _stamp(name, job):
    info = os.fstat(job)
    return f"{name}:{info.st_dev}:{info.st_ino}\n".encode("ascii")


def _discard(parent, name, job, cutoff=None):
    """Only remove our original flat job. Keep anything changed for manual review."""
    info = os.fstat(job)
    if (info.st_uid != os.getuid() or info.st_mode & 0o077 or not is_managed_tmp(parent)
            or not os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False))):
        return False
    expected = FILES[name.split("-", 1)[0]] | {".lease"}
    with os.scandir(job) as entries:
        files = {e.name: e.stat(follow_symlinks=False) for e in islice(entries, len(expected) + 1)}
    if not files.keys() <= expected or ".lease" not in files:
        return False
    if any(not stat.S_ISREG(i.st_mode) or i.st_nlink != 1 or i.st_uid != os.getuid()
           or (cutoff is not None and i.st_mtime > cutoff) for i in files.values()):
        return False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(".lease", flags, dir_fd=job), "rb") as lease:
        if not os.path.samestat(files[".lease"], os.fstat(lease.fileno())) or lease.read(128) != _stamp(name, job):
            return False
    for child in sorted(files, reverse=True):  # Remove .lease last.
        current = os.stat(child, dir_fd=job, follow_symlinks=False)
        if (not os.path.samestat(files[child], current) or current.st_nlink != 1
                or current.st_ctime_ns != files[child].st_ctime_ns):
            return False
        os.unlink(child, dir_fd=job)
    if not os.path.samestat(os.fstat(job), os.stat(name, dir_fd=parent, follow_symlinks=False)):
        return False
    os.rmdir(name, dir_fd=parent)
    return True


@contextmanager
def workspace(kind):
    if kind not in FILES:
        raise ValueError("unknown_scratch_job")
    with ExitStack() as stack:
        try:
            root, parent = stack.enter_context(_scratch(create=True))
            name = f"{kind}-{uuid4().hex}"
            os.mkdir(name, mode=0o700, dir_fd=parent)
            job = stack.enter_context(walk(parent, [name]))
            fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _write(job, ".lease", _stamp(name, job))
        except (OSError, ValueError):
            with tempfile.TemporaryDirectory(prefix=f"fairy-{kind}-") as fallback:
                yield Path(fallback)
            return
        try:
            yield root / name
        finally:
            with suppress(OSError):
                _discard(parent, name, job)


def reap(*, now=None):
    """A stale timestamp alone is insufficient. A live task holds its directory lock."""
    cutoff = (time.time() if now is None else now) - 86400
    removed = 0
    with suppress(OSError, ValueError), _scratch(create=False) as (_, parent), os.scandir(parent) as jobs:
        for entry in islice(jobs, 64):
            if not re.fullmatch(r"(video|trial)-[0-9a-f]{32}", entry.name):
                continue
            with suppress(OSError), walk(parent, [entry.name]) as job:
                fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if _discard(parent, entry.name, job, cutoff):
                    removed += 1
                    if removed == 8:
                        break
    return removed
