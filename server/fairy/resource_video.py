"""Bounded local video-copy adapter. The uploaded original is never opened for writing."""
from dataclasses import dataclass
import fcntl
import hashlib
import mmap
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time

import psutil

from . import mobile_files
from .service import fail
from .store import uid

ENCODERS = ("libx264", "libopenh264", "mpeg4")
LIMIT = 256 * 1024 * 1024
SLOT = threading.BoundedSemaphore(1)
AVCONVERT = Path("/usr/bin/avconvert")
AVINFO = Path("/usr/bin/avmediainfo")


@dataclass(frozen=True)
class Tool:
    path: Path
    version: str

    @classmethod
    def from_path(cls, path):
        path = Path(path).resolve(strict=True)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
            raise ValueError("tool_unavailable")
        # Changing files, replacing the host, or updating the binary invalidates practice.
        return cls(path, mobile_files.file_version(info))


def native():
    if not all(os.access(path, os.X_OK) for path in (AVCONVERT, AVINFO)):
        return None
    return Tool.from_path(AVCONVERT)


def _process(tool, args, busy, guard, timeout=90, target=None):
    """Suspend only the child we spawned. Never address the owner's applications."""
    wait_until = time.monotonic() + timeout
    while busy():
        guard()
        if time.monotonic() >= wait_until:
            fail(409, "video_priority_timeout")
        time.sleep(.15)
    guard()
    if Tool.from_path(tool.path) != tool:
        fail(409, "tool_version_changed")
    command = [str(tool.path), "-nostdin", "-hide_banner", "-v", "error", "-max_alloc", "67108864",
               "-filter_threads", "1", *args]
    if tool.path in (AVCONVERT, AVINFO):
        command = [str(tool.path), *args]
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.DEVNULL,
                                env={"PATH": os.defpath}, close_fds=True)
        paused = False
        end = time.monotonic() + timeout
        watchdog = 0
        try:
            while proc.poll() is None:
                moment = time.monotonic()
                if moment >= end:
                    fail(409, "video_priority_timeout" if paused else "video_time_limit")
                if moment >= watchdog:
                    guard()
                    if target and target.exists() and target.stat().st_size > LIMIT:
                        fail(409, "video_space")
                    watchdog = moment + .35
                pause = busy() or psutil.virtual_memory().available < 192 * 1024 * 1024
                if pause != paused:
                    proc.send_signal(signal.SIGSTOP if pause else signal.SIGCONT)
                    paused = pause
                try:
                    proc.wait(timeout=.08)
                except subprocess.TimeoutExpired:
                    continue
            if proc.returncode:
                raise ValueError("codec_unavailable")
            guard()
            log.seek(0)
            return log.read(256 * 1024)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _input(path):
    # No auto-detected playlists or network protocols. MOV external data
    # references are explicitly disabled, even for an owner-selected file.
    if path.suffix.lower() not in (".mp4", ".m4v", ".mov"):
        fail(422, "unsupported_video")
    return ["-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
            "-threads", "2", "-i", str(path)]


def _decode(run, path):
    data = run(["-xerror", *_input(path), "-map", "0:V:0", "-map", "0:a:0",
                "-progress", "pipe:1", "-f", "null", "-"])
    frames = re.findall(rb"^frame=\s*(\d+)", data, re.M)
    timeline = re.findall(rb"^out_time_us=(\d+)", data, re.M)
    if not frames or not int(frames[-1]) or not timeline or b"progress=end" not in data:
        raise ValueError("unverified_video")
    duration = int(timeline[-1]) / 1_000_000
    if not 0 < duration <= 600:
        raise ValueError("duration_outside_budget")
    return int(frames[-1]), duration


def _native_source(source):
    # The native converter lacks FFmpeg's protocol controls. Accept only
    # ordinary self-contained ISO movies with local data references.
    with source.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if data[4:8] != b"ftyp" or data.find(b"rmra") != -1 or data.find(b"rdrf") != -1:
            raise ValueError("unsupported_container")
        position = data.find(b"dref")
        if position < 0:
            raise ValueError("no_data_reference")
        while position >= 0:
            if (position < 4 or data[position - 4:position] != (28).to_bytes(4, "big") or
                    data[position+4:position+24] != bytes(7) + b"\x01\x00\x00\x00\x0curl \x00\x00\x00\x01"):
                raise ValueError("external_reference_not_allowed")
            position = data.find(b"dref", position + 4)


def _native_convert(tool, source, target, limit, busy, guard, preferred):
    _native_source(source)
    inspector = Tool.from_path(AVINFO)

    def inspect(path):
        info = _process(inspector, [str(path), "--brief"], busy, guard, timeout=20)
        # Track-level, rather than container-only, verification detects silent
        # exports and truncation of either stream.
        seconds = []
        for kind in (b"Video", b"Sound"):
            match = re.search(rb"Track [0-9]+: " + kind + rb", Enabled, .* ([.0-9]+) seconds", info)
            if not match or not 0 < float(match[1]) <= 600:
                raise ValueError("missing_track")
            seconds.append(float(match[1]))
        return seconds

    def encode(src, dest, preset):
        dest.unlink(missing_ok=True)
        _process(tool, ["--source", str(src), "--preset", preset, "--output", str(dest)],
                 busy, guard, target=dest)

    original = inspect(source)
    choices = ("Preset960x540", "Preset640x480", "PresetLowQuality")
    for preset in sorted(choices, key=lambda x: x != preferred):
        try:
            encode(source, target, preset)
            if not target.exists() or not 0 < target.stat().st_size <= limit:
                continue
            actual = inspect(target)
            if any(abs(x - y) > .2 for x, y in zip(original, actual)):
                continue
            # Verify the entire exported copy can be decoded, not just its header.
            decoded = target.with_name("check.mp4")
            encode(target, decoded, "PresetLowQuality")
            if all(abs(x - y) <= .2 for x, y in zip(actual, inspect(decoded))):
                return preset
        except ValueError:
            continue
    raise ValueError("native_copy_unverified")


def convert(tool, source, target, limit, busy, guard, preferred=""):
    if tool.path == AVCONVERT:
        return _native_convert(tool, source, target, limit, busy, guard, preferred)
    run = lambda args: _process(tool, args, busy, guard)
    frames, duration = _decode(run, source)
    rate = min(3_000_000, int(limit * 8 * .83 / duration) - 100_000)
    if rate < 50_000:
        fail(409, "video_limit_too_small")
    choices = sorted(ENCODERS, key=lambda key: key != preferred)
    for codec in choices:
        target.unlink(missing_ok=True)
        preset = ["-preset", "veryfast"] if codec == "libx264" else []
        try:
            run(["-xerror", *_input(source), "-map", "0:V:0", "-map", "0:a:0", "-map_metadata", "-1",
                 "-map_chapters", "-1", "-vf", "scale=w='min(1280,trunc(iw/2)*2)':h=-2",
                 "-c:v", codec, *preset, "-pix_fmt", "yuv420p", "-threads", "2", "-b:v", str(rate),
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-fs", str(limit), str(target)])
            if not target.exists() or not 0 < target.stat().st_size <= limit:
                continue
            count, actual = _decode(run, target)
            if count == frames and abs(duration - actual) <= .2:
                return codec
        except ValueError:
            continue
    raise ValueError("unverified_copy")


def trial(tool, busy, guard):
    """Independent generated audio/video samples. Never probe with personal files."""
    with tempfile.TemporaryDirectory(prefix="fairy-trial-") as workspace:
        path = Path(workspace)
        results = []
        for index, size in enumerate(("320x180", "180x320")):
            source = path / f"in{index}.mp4"
            _process(tool, ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate=15", "-f", "lavfi",
                            "-i", f"sine=frequency={440 + index * 110}", "-t", "1", "-c:v", "mpeg4",
                            "-c:a", "aac", str(source)], busy, guard)
            results.append(convert(tool, source, path / "out.mp4", 500_000, busy, guard))
        if results[0] != results[1]:
            raise ValueError("inconsistent_codec")
        return results[0]


def _read(fd, name, dest=None):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= LIMIT:
            fail(409, "video_not_readable")
        total = 0
        sha = hashlib.sha256()
        while block := stream.read(1024 * 256):
            total += len(block)
            if total > LIMIT:
                fail(409, "video_not_readable")
            sha.update(block)
            if dest:
                dest.write(block)
        if total != info.st_size:
            fail(409, "video_changed")
        return sha.hexdigest(), mobile_files.file_version(info)


def prepare(root, reference, source, dest, limit, tool, busy, guard, preferred, expected):
    names = mobile_files.parts(reference)
    if shutil.disk_usage(source.parent).free < 2 * LIMIT + limit:
        fail(409, "video_space")
    with mobile_files.directory(root, names[:-1]) as fd, source.open("xb") as out:
        fingerprint = _read(fd, names[-1], out)
    if expected and expected != fingerprint[0]:
        fail(409, "video_changed")
    encoder = convert(tool, source, dest, limit, busy, guard, preferred)
    with dest.open("rb") as output:
        digest = hashlib.file_digest(output, "sha256").hexdigest()
    return dict(source_sha256=fingerprint[0], version=fingerprint[1], output_sha256=digest,
                size=dest.stat().st_size, encoder=encoder)


def publish(root, reference, dest, rid, proof, commit):
    """Stage privately and publish with exclusive rename coordinated with cancellation."""
    names = mobile_files.parts(reference)
    final = "视频副本-" + rid[:12] + ".mp4"
    stage = ".fairy-" + uid()
    with mobile_files.directory(root, names[:-1]) as fd:
        descriptor = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
        try:
            with os.fdopen(descriptor, "wb") as output, dest.open("rb") as stream:
                shutil.copyfileobj(stream, output)
                output.flush()
                os.fsync(output.fileno())
            if _read(fd, stage)[0] != proof["output_sha256"]:
                fail(409, "video_changed")
            if _read(fd, names[-1]) != (proof["source_sha256"], proof["version"]):
                fail(409, "video_changed")
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                if mobile_files.file_version(mobile_files.info_at(fd, names[-1])) != proof["version"]:
                    fail(409, "video_changed")
                commit(final, lambda: mobile_files.publish_upload(fd, stage, final))
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            try:
                os.unlink(stage, dir_fd=fd)
            except FileNotFoundError:
                pass
    return final
