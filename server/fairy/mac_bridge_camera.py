"""Only hashed external device IDs leave discovery. A one-shot image stays in memory."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from collections.abc import Callable

from . import mac_bridge_live as live
from .bridge_process import run_bridge
from .document_extract import mac_bridge_helper
from .service import fail


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def inventory():
    try:
        probe = run_bridge(mac_bridge_helper(), "camera-inventory", timeout=4)
        if not probe.returncode and len(probe.stdout) <= 4096:
            result = json.loads(probe.stdout)
            if isinstance(result, dict) and result.get("protocol") == live.PROTOCOL:
                ids, permission = result.get("devices"), result.get("permission")
                if (permission in ("granted", "denied", "restricted", "unknown")
                        and isinstance(ids, list) and len(ids) <= 16
                        and all(map(_valid_id, ids)) and len(set(ids)) == len(ids)):
                    return dict(supported=True, permission=permission, cameras=[
                        dict(id=value, label=f"外接摄像头 {i}") for i, value in enumerate(ids, 1)
                    ])
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError):
        pass
    return dict(supported=False, permission="unknown", cameras=[])


def capture(camera_id: str, *, check: Callable[[], None]) -> bytes:
    check()
    if not _valid_id(camera_id):
        fail(409, "camera_offline")
    state = inventory()
    if not state["supported"]:
        fail(503, "camera_unavailable")
    if state["permission"] != "granted":
        fail(403, "camera_permission_required")
    if camera_id not in {item["id"] for item in state["cameras"]}:
        fail(409, "camera_offline")
    command = "camera-once"
    try:
        with live.private_stream(mac_bridge_helper(), command, timeout=30) as (write, receive, remaining):
            if receive() != dict(phase="ready", protocol=live.PROTOCOL, command=command):
                raise ValueError
            check()
            write(json.dumps({"id": camera_id}).encode())
            # Native one-shot permission is also checked in the helper. Declining
            # never re-routes the request to a different lens.
            for phase in ("capture", "release", None):
                reply = receive(32768 if phase else 401000)
                error = reply.get("error")
                if error in ("camera_permission_required", "camera_declined"):
                    fail(403, error)
                if error == "camera_offline":
                    fail(409, error)
                if phase:
                    if reply != dict(phase=phase):
                        raise ValueError
                    live.permit(write, remaining, phase, check)
                else:
                    check()
                    if set(reply) != {"id", "jpeg"} or reply["id"] != camera_id:
                        raise ValueError
                    jpeg = reply["jpeg"]
                    if not isinstance(jpeg, str) or len(jpeg) > 400000:
                        raise ValueError
                    raw = base64.b64decode(jpeg, validate=True)
                    if raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
                        return raw
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError):
        pass
    fail(503, "camera_unavailable")
