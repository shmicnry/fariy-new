"""Keep TCC-sensitive calls in the signed app's own Launch Services context."""

from contextlib import contextmanager
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import psutil

WECHAT_PROTOCOL = "native-v1"


def _is_bridge_peer(channel: socket.socket, path: Path) -> bool:
    # macOS sys/un.h: SOL_LOCAL / LOCAL_PEERPID. The app connects before
    # receiving any content, so even a failed launch cannot leak a draft.
    if sys.platform != "darwin":
        return False
    try:
        pid = channel.getsockopt(0, 2)
        peer = psutil.Process(pid)
        return pid > 0 and peer.uids().effective == os.geteuid() and Path(peer.exe()).samefile(path)
    except (OSError, psutil.Error, ValueError):
        return False


@contextmanager
def private_stream(executable: Path, command: str, *, timeout: int):
    """One verified peer and one in-memory exchange. No output files."""
    path = executable.resolve()
    if (command not in ("wechat-read", "wechat-send", "home-live", "camera-once")
            or path.parts[-4:] != ("Fairy Desktop.app", "Contents", "MacOS", "FairyMacBridge")
            or not path.is_file()):
        raise ValueError("invalid_private_bridge_request")
    deadline = time.monotonic() + timeout

    def remaining():
        duration = deadline - time.monotonic()
        if duration <= 0:
            raise TimeoutError("bridge_timeout")
        return duration

    # The signed macOS helper validates this exact prefix. Keep Unix socket paths short.
    with (
        tempfile.TemporaryDirectory(
            prefix="fairy-ipc-", dir="/private/tmp" if sys.platform == "darwin" else "/tmp"
        ) as directory,
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server,
    ):
        endpoint = os.path.join(directory, "channel")
        server.bind(endpoint)
        server.listen(1)
        launched = subprocess.run(
            ["/usr/bin/open", "-n", "-g", str(path.parents[2]), "--args", command, endpoint],
            timeout=remaining(),
            capture_output=True,
            env={"PATH": os.defpath},
            check=False,
        )
        if launched.returncode:
            raise OSError("bridge_launch_failed")
        server.settimeout(remaining())
        connection, _ = server.accept()
        with connection:
            if not _is_bridge_peer(connection, path):
                raise OSError("bridge_identity_mismatch")

            def write(data):
                connection.settimeout(remaining())
                connection.sendall(data + b"\n")

            with connection.makefile("rb") as reader:

                def receive(limit=32768):
                    connection.settimeout(remaining())
                    line = reader.readline(limit + 2)
                    if len(line) > limit + 1 or not line.endswith(b"\n"):
                        raise ValueError("invalid_private_bridge_reply")
                    frame = json.loads(line)
                    if not isinstance(frame, dict):
                        raise ValueError("invalid_private_bridge_reply")
                    return frame

                yield write, receive, remaining


def run_private_bridge(
    executable: Path,
    command: str,
    *,
    timeout: int,
    payload: str,
    authorize: Callable[[str], float] | None = None,
) -> subprocess.CompletedProcess:
    """Recheck authority at each stage. An empty read probe cannot touch AX."""
    path = executable.resolve()
    message = payload.encode("utf-8")
    if (
        command not in ("wechat-read", "wechat-send")
        or (authorize is None and (command != "wechat-read" or payload != "{}"))
        or path.parts[-4:] != ("Fairy Desktop.app", "Contents", "MacOS", "FairyMacBridge")
        or not path.is_file()
        or not message
        or len(message) > 8192
        or b"\n" in message
        or b"\r" in message
    ):
        raise ValueError("invalid_private_bridge_request")
    with private_stream(path, command, timeout=timeout) as (write, receive, remaining):
        # Older apps lack native confirmation. Do not send any content
        # until the actual peer has declared the new protocol.
        if receive() != {"phase": "ready", "protocol": WECHAT_PROTOCOL, "command": command}:
            raise ValueError("invalid_private_bridge_protocol")
        if authorize and authorize("payload") <= 0:
            return subprocess.CompletedProcess(
                [command], 1, "", "wechat_authorization_expired"
            )
        write(message)
        stages = ["check"] if command == "wechat-read" else ["check", "write", "press"]
        for stage in [*stages, None]:
            frame = receive()
            if isinstance(frame.get("error"), str):
                return subprocess.CompletedProcess([command], 1, "", frame["error"])
            if stage is None:
                if "phase" in frame:
                    raise ValueError("invalid_private_bridge_protocol")
                return subprocess.CompletedProcess([command], 0, json.dumps(frame), "")
            if frame != {"phase": stage} or authorize is None:
                raise ValueError("invalid_private_bridge_protocol")
            milliseconds = math.floor(min(authorize(stage), remaining(), 2) * 1000)
            if milliseconds <= 0:
                reason = (
                    "wechat_draft_remaining"
                    if stage == "press"
                    else "wechat_authorization_expired"
                )
                return subprocess.CompletedProcess([command], 1, "", reason)
            write(json.dumps({"permit": stage, "ms": milliseconds}).encode())


def _finished_before_wait(result, output):
    # macOS open -W can lose the race to a short-lived app. The private
    # stream belongs to this launch alone. Do not launch it again, even
    # when the response was incomplete. Callers still validate each schema.
    if result.returncode != 1 or (result.stderr or "").strip() != (
        "Unable to block on applications (initial call to kevent() failed: No such process)"
    ):
        return False
    try:
        reply = json.loads(output)
    except (ValueError, RecursionError):
        return False
    return isinstance(reply, dict) and bool(reply) and "error" not in reply


def run_bridge(
    executable: Path, *args: str, timeout: int, payload: str | None = None
) -> subprocess.CompletedProcess:
    command = [str(executable), *args]
    options = dict(
        capture_output=True, text=True, timeout=timeout, check=False, env={"PATH": os.defpath}
    )
    path = executable.resolve()
    if path.parts[-4:] not in (
        ("FairyMacBridge.app", "Contents", "MacOS", "FairyMacBridge"),
        ("Fairy Desktop.app", "Contents", "MacOS", "FairyMacBridge"),
    ):
        return subprocess.run(command, input=payload, **options)

    # Each action gets its own process and private streams. Never send user input
    # in argv, reuse a running instance, or retry on an ambiguous action outcome.
    app = path.parents[2]
    with tempfile.TemporaryDirectory(prefix="fairy-bridge-") as directory:
        streams = [Path(directory, name) for name in ("stdin", "stdout", "stderr")]
        for stream in streams:
            stream.touch(mode=0o600)
        src, out, err = streams
        if payload is not None:
            src.write_text(payload, encoding="utf-8")
        launch = ["/usr/bin/open", "-n", "-g", "-W"]
        for stream in streams:
            launch.extend(["--" + stream.name, str(stream)])
        launch.extend([str(app), "--args", *args])
        result = subprocess.run(launch, **options)
        # open reports the launch status, not the app's exit code. The bridge
        # writes one JSON reply on success or a single error code on failure.
        output = out.read_text(encoding="utf-8")
        error = err.read_text(encoding="utf-8")
        code = result.returncode or int(not output.strip())
        if code and _finished_before_wait(result, output):
            code = 0
        return subprocess.CompletedProcess(command, code, output, error)
