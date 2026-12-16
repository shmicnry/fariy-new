"""Per-use, bounded authorization checks inside the signed Mac helper."""
from __future__ import annotations

import json
import subprocess

from fastapi import HTTPException

from .bridge_process import private_stream
from .service import fail

PROTOCOL = "fairy-live-v1"


def permit(write, remaining, phase, check):
    check()
    ms = min(500 if phase == "dispatch" else 2000, int(remaining() * 1000))
    if ms <= 0:
        raise TimeoutError
    write(json.dumps(dict(permit=phase, ms=ms)).encode())


def home_action(executable, request, *, check, before_issue=None):
    """The helper may ask to re-read, never to expand or retry an action."""
    from .home_desktop import _ERRORS

    command = "home-live"
    mutating = request["action"] not in ("point", "observe", "scan")
    dispatched = False
    try:
        with private_stream(executable, command, timeout=30) as (write, receive, remaining):
            if receive() != dict(phase="ready", protocol=PROTOCOL, command=command):
                raise ValueError
            check()
            write(json.dumps(request).encode())
            for index in range(64):
                frame = receive()
                if "error" in frame:
                    code = frame["error"]
                    if dispatched:
                        fail(503, "outcome_unknown")
                    if isinstance(code, str) and code in _ERRORS:
                        fail(_ERRORS[code], code)
                    raise ValueError
                phase = frame.get("phase")
                if "phase" not in frame:
                    if not index or mutating != dispatched:
                        raise ValueError
                    check()
                    return json.dumps(frame)
                if frame != {"phase": phase}:
                    raise ValueError
                if phase == "dispatch" and mutating and index and not dispatched:
                    # Keep owner takeover after the final permit distinct from a
                    # rejection before the helper could have posted input.
                    if before_issue:
                        before_issue(request["action"])
                    permit(write, remaining, phase, check)
                    dispatched = True
                elif phase == "read":
                    permit(write, remaining, phase, check)
                else:
                    raise ValueError
    except HTTPException:
        if not dispatched:
            raise
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError):
        pass
    fail(503, "outcome_unknown" if dispatched else "mac_home_invalid_output")
