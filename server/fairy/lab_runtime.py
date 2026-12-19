"""APFS copy-on-write guest, bounded files, no host desktop or credentials.

The operator enrolls one offline image with the local utility. No API value
can choose a host path, executable, VM resource allocation or network device.
"""

import fcntl
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import psutil

from .lab_course import FORMATS, Stopped

FILES = ("hardware", "machine", "aux", "System.img")
GIB = 1 << 30
LOGIN_GRACE = 10


def available(*, active=False):
    try:
        return psutil.virtual_memory().available >= (4 if active else 12) * GIB and os.getloadavg()[
            0
        ] < max(1, (os.cpu_count() or 1) * 0.75)
    except (AttributeError, OSError, ValueError, psutil.Error):
        return False


def read_json(path):
    fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > 131072:
            raise ValueError("bad envelope")
        raw = f.read(131073)
        if len(raw) > 131072:
            raise ValueError("too large")
        return json.loads(raw)


def decode_catalog(data):
    from .software_skills import DENIED

    result = {}
    if not isinstance(data, list) or len(data) > 512:
        return {}
    for item in data:
        if not isinstance(item, dict):
            return {}
        key, version, kinds = (item.get(k) for k in ("id", "version", "types"))
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]+(?:[.][a-zA-Z0-9_-]+)+", key)
            or len(key) > 192
        ):
            return {}
        if key in result:
            return {}
        if (
            key.casefold() in DENIED
            or not isinstance(version, str)
            or not re.fullmatch(r"[\w. +-]{1,64}", version)
        ):
            continue
        if not isinstance(kinds, list) or len(kinds) > len(FORMATS):
            continue
        formats = [ext for ext in FORMATS if ext in kinds]
        if formats:
            result[key] = dict(version=version, types=formats)
    return result


def private(path):
    st = path.lstat()
    if (
        not path.is_absolute()
        or path.resolve() != path
        or st.st_uid != os.getuid()
        or not stat.S_ISDIR(st.st_mode)
        or st.st_mode & 0o077
    ):
        raise ValueError("private directory required")
    return path


def root_dir():
    value = os.environ.get("FAIRY_LAB_ROOT")
    if not value:
        raise ValueError("not configured")
    return private(Path(value))


def seal(root):
    mark = sha256()
    for name in (*FILES, "FairyLabHost", "catalog.json"):
        f = root / name
        st = f.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_uid != os.getuid()
            or st.st_mode & 0o022
        ):
            raise ValueError("unsafe image")
        mark.update(str((name, st.st_size, st.st_ino, st.st_mtime_ns)).encode())
        if name in ("FairyLabHost", "catalog.json"):
            if st.st_size > 16 * 1024 * 1024:
                raise ValueError("oversize")
            mark.update(f.read_bytes())
    return mark.hexdigest()


def inventory():
    try:
        root = root_dir()
        baseline = seal(root)
        if read_json(root / "enrolled.json") != {"seal": baseline}:
            return {}
        return {
            k: dict(v, baseline=baseline)
            for k, v in decode_catalog(read_json(root / "catalog.json")).items()
        }
    except (OSError, ValueError, RecursionError, RuntimeError):
        return {}


def receive(path, nonce):
    try:
        data = read_json(path)
    except (OSError, ValueError, RecursionError):
        raise Stopped("unknown") from None
    if not isinstance(data, dict) or data.get("nonce") != nonce:
        raise Stopped("unknown")
    return data


def prepare(folder, setup=False):
    for name in ("Lessons", "Results", "Kit"):
        (folder / name).mkdir(mode=0o700)
    token = secrets.token_hex(16)
    (folder / "Lessons/session").write_text(token)
    if setup:
        (folder / "Lessons/bootstrap").touch()
    return token


class Guest:
    def __init__(self, folder, proc, token, job, guard):
        self.folder, self.proc, self.token, self.job, self.guard = folder, proc, token, job, guard
        self.index = 0
        self.clock = None

    def ready_catalog(self):
        # Login items can publish before the desktop takes focus. Never reclaim
        # focus or replay an action if a later foreground check fails.
        results = self.folder / "Results"
        stage = results / "stage.json"
        catalog = results / "catalog.json"
        deadline = time.monotonic() + 95
        ready_at = None
        staged = False
        while time.monotonic() < deadline:
            self.guard()
            if self.proc.poll() is not None:
                break
            if stage.exists():
                staged = True
                status = read_json(stage)
                if status == {"stage": "permission"}:
                    raise Stopped("permission")
                if status == {"stage":"failed"} and (results / "install.json").exists():
                    raise Stopped("install")
                if status not in ({"stage": "scanning"}, {"stage": "ready"}):
                    break
            elif staged:
                break
            if catalog.exists() and (not staged or status == {"stage": "ready"}):
                if ready_at is None:
                    clock = results / "clock.json"
                    if clock.exists():
                        try:
                            import math
                            stamp = read_json(clock)
                            wall = float(stamp["time"])
                            if stamp["session"] != self.token or not math.isfinite(wall) or wall < 1:
                                raise ValueError
                            self.clock = (wall, time.monotonic())
                        except (KeyError, TypeError, OSError, ValueError, OverflowError):
                            raise Stopped("clock") from None
                    ready_at = time.monotonic() + LOGIN_GRACE
                elif time.monotonic() >= ready_at:
                    return catalog
            elif ready_at is not None:
                break
            time.sleep(0.35)
        raise Stopped("guest")

    def wait(self, name, limit):
        path = self.folder / "Results" / name
        end = time.monotonic() + limit
        refresh = time.monotonic() + 2
        while time.monotonic() < end:
            self.guard()
            if self.proc.poll() is not None:
                break
            if path.exists():
                return path
            if time.monotonic() >= refresh:
                # Invalidate a stale guest directory listing without touching
                # the command. The guest only accepts step-N.json.
                (self.folder / "Lessons" / f".refresh-{secrets.token_hex(8)}").touch(exist_ok=False)
                refresh = time.monotonic() + 3
            time.sleep(0.35)
        raise Stopped("unknown")

    def step(self, op):
        self.guard()
        if op == "observe":
            for _ in range(4):
                time.sleep(0.4)
                self.guard()
        name = f"step-{self.index}.json"
        nonce = secrets.token_hex(16)
        payload = dict(
            session=self.token,
            index=self.index,
            nonce=nonce,
            operation=op,
            expires=(self.clock[0] + (time.monotonic() - self.clock[1]) if self.clock else time.time()) + 21,
            **{k: self.job[k] for k in ("app", "sample", "format")},
        )
        folder = self.folder / "Lessons"
        # Prepare outside the share. Linking the closed file publishes one
        # complete request and cannot replace an earlier command.
        temp = self.folder / name
        try:
            with temp.open("x") as f:
                json.dump(payload, f)
            self.guard()
            os.link(temp, folder / name)
        except FileExistsError:
            raise Stopped("unknown") from None
        temp.unlink()
        self.index += 1
        return receive(self.wait(name, 22), nonce)


@contextmanager
def exclusive(root):
    with os.fdopen(os.open(root / "lease", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "rb+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stopped("busy") from None
        yield


def clone(root, folder, guard):
    if shutil.disk_usage(root).free < 24 * GIB:
        raise Stopped("busy")
    for name in FILES:
        guard()
        # clonefile(2) fails instead of falling back to a full copy.
        import ctypes

        fn = ctypes.CDLL(None, use_errno=True).clonefile
        if fn(os.fsencode(root / name), os.fsencode(folder / name), 0) != 0:
            raise Stopped("guest")


def shutdown(proc, folder):
    try:
        (folder / "STOP").touch()
        proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


@contextmanager
def session(job, guard):
    root = root_dir()
    with exclusive(root), tempfile.TemporaryDirectory(prefix="round-", dir=root) as tmp:
        folder = Path(tmp)
        from . import lab_supply, lab_environment
        entries = lab_supply.expand(inventory())
        if job["identity"][1].startswith("local-"):
            entries = lab_environment.include(entries, [lab_environment.origin(job)])
        entry = entries.get(job["app"], {})
        if entry.get("baseline") != job["identity"][2] or entry.get("version") != job["identity"][1]:
            raise Stopped("guest")
        host = root / "FairyLabHost"
        verify = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", str(host)],
            capture_output=True,
            timeout=8,
            check=False,
        )
        if verify.returncode:
            raise Stopped("guest")
        clone(root, folder, guard)
        token = prepare(folder)
        if entry.get("mirror"):
            proof = lab_environment.stage(folder, job, guard)
        if entry.get("package"):
            lab_supply.prepare(folder, job, guard)
        guard()
        proc = subprocess.Popen(
            [str(host), "work"],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
        )
        try:
            bridge = Guest(folder, proc, token, job, guard)
            live = decode_catalog(read_json(bridge.ready_catalog())).get(job["app"])
            if entry.get("mirror"):
                receipt = read_json(folder / "Results/install.json")
                if (not live or job["format"] not in live["types"] or
                        receipt != dict(bundle=job["app"], digest=proof, version=live["version"])):
                    raise Stopped("install")
            elif entry.get("package"):
                lab_supply.verify(job, read_json(folder / "Results/install.json"), live)
            elif not live or live["version"] != job["identity"][1] or job["format"] not in live["types"]:
                raise Stopped("guest")
            yield bridge
        finally:
            shutdown(proc, folder)
        if seal(root) != job["identity"][2]:
            raise Stopped("guest")
