"""Shared gates for local tools and delegated read-only work."""
from datetime import UTC, datetime, timedelta

from . import desktop_control, home_policy, initiative
from .service import fail
from .store import Record, view


def clock():
    return datetime.now(UTC)


def expires(seconds):
    return (clock() + timedelta(seconds=seconds)).isoformat()


def host():
    try:
        return home_policy.machine_id()
    except Exception:
        fail(409, "machine_identity_unavailable")


def require(s, data=None):
    from .embodiment import require_active

    epoch = require_active(s)
    current = host()
    if data and (data.get("host") != current or data.get("epoch") != epoch):
        fail(409, "resource_machine_changed")
    rev = desktop_control.require_available(s, data.get("desktop_revision") if data else None)
    return {"host": current, "epoch": epoch, "desktop_revision": rev}


def get(s, rid, kind):
    row = s.get(Record, rid)
    if not row or row.kind != kind or row.scope != "owner":
        fail(404, "resource_not_found")
    return row


def source_live(s, data):
    """Never dispatch for deleted chat messages, closed conversations, or withdrawn inputs."""
    turn = s.get(Record, data["turn_id"])
    if (not turn or turn.kind != "turn" or turn.scope != "owner"
            or turn.status not in ("completed", "pending")):
        return False
    user = view(turn)
    if user.get("owner_chat") is not True or user.get("hidden_roles") or user.get("retried_by"):
        return False
    sid = user.get("session_id") or "legacy"
    if {turn.id, sid, user["evidence_id"]} & initiative._suppressed(s):
        return False
    if sid != "legacy":
        topic = s.get(Record, sid)
        if not topic or topic.status != "active" or topic.kind != "chat_session":
            return False
    ev = s.get(Record, user["evidence_id"])
    return (ev and ev.status == "active" and not view(ev).get("attachment_file_removed")
            and view(ev).get("quality", {}).get("rating") not in ("disputed", "rejected"))
