"""One foreground conversation per host. No logs, history, model calls or queued sends."""

import hashlib
import json
import re
import secrets
import subprocess
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil
from threading import Lock
from time import monotonic, time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import bridge_process
from .document_extract import mac_bridge_helper
from .home import check_enabled
from .home_desktop import HomeDesktop
from .home_routes import private
from .mac_bridge import MacBridge
from .service import fail
from .store import view
from .web_login import COOKIE

_BUNDLE = "com.tencent.xinWeChat"
_REJECTIONS = {
    "accessibility_permission_required",
    "focus_mismatch",
    "wechat_target_mismatch",
    "wechat_not_direct",
    "wechat_chat_unverified",
    "wechat_editor_not_empty",
    "wechat_send_unavailable",
    "unsafe_focus",
    "login_required",
    "wechat_native_declined",
    "wechat_draft_remaining",
    "wechat_authorization_expired",
}


def _plain(value):
    return bool(value.strip()) and not any(
        unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp") for char in value
    )


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Enable(_Body):
    enabled: bool

    @field_validator("enabled")
    @classmethod
    def explicit(cls, value):
        if not value:
            raise ValueError("explicit_enable_required")
        return True


class Read(_Body):
    target: str = Field(min_length=1, max_length=80)

    @field_validator("target")
    @classmethod
    def exact_target(cls, value):
        if not _plain(value) or value != value.strip():
            raise ValueError("invalid_target")
        return value


class Cancel(_Body):
    token: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{43}$")


class Preview(Read):
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")
    text: str = Field(min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def single_line(cls, value):
        if not _plain(value):
            raise ValueError("invalid_draft")
        return value


class Confirm(Preview):
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def explicit(cls, value):
        if not value:
            raise ValueError("confirmation_required")
        return True


def _fingerprint(*fields):
    return hashlib.sha256(json.dumps(fields).encode()).digest()


def _deadline(seconds):
    return monotonic() + seconds, time() + seconds


def _remaining(deadline):
    # Expire through sleep even when the monotonic clock pauses. A wall-clock
    # adjustment can shorten a grant but can never extend its monotonic bound.
    return min(deadline[0] - monotonic(), deadline[1] - time())


@dataclass(frozen=True)
class Ticket:
    token: str
    deadline: tuple[float, float]
    pid: int
    chat_id: str
    fingerprint: bytes
    preview: bool


def _foreground():
    status = MacBridge._helper_status()
    if (
        not isinstance(status, dict)
        or status.get("wechat_read") is not True
        or status.get("wechat_protocol") != bridge_process.WECHAT_PROTOCOL
    ):
        fail(409, "wechat_read_unavailable")
    tcc = status.get("tcc")
    if not isinstance(tcc, dict) or tcc.get("accessibility") is not True:
        fail(403, "accessibility_permission_required")
    apps = status.get("applications")
    if not isinstance(apps, list) or not all(isinstance(app, dict) for app in apps):
        fail(409, "focus_mismatch")
    active = [app for app in apps if app.get("active") is True]
    if len(active) != 1 or active[0].get("hidden") is not False:
        fail(409, "focus_mismatch")
    pid = active[0].get("pid")
    if active[0].get("bundle_id") != _BUNDLE or type(pid) is not int or pid <= 0:
        fail(409, "focus_mismatch")
    return pid, status.get("wechat_send") is True


def _invoke(command, authorize, **payload):
    """No fallback to the general bridge. A failed transport cannot prove non-delivery."""
    try:
        process = bridge_process.run_private_bridge(
            mac_bridge_helper(),
            command,
            timeout=32,
            authorize=authorize,
            payload=json.dumps(payload, ensure_ascii=False),
        )
        if process.returncode == 0 and not process.stderr.strip():
            result = json.loads(process.stdout)
            if isinstance(result, dict):
                return result
        elif process.returncode and process.stderr.strip() in _REJECTIONS:
            fail(409, process.stderr.strip())
    except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
        pass
    if command == "wechat-send":
        return {"verification": "outcome_unknown"}
    fail(409, "wechat_read_unavailable")


def wechat_routes(home, owner, web_login):
    router = APIRouter(prefix="/home/wechat", dependencies=[Depends(owner), Depends(private)])
    lock = Lock()
    # Only one owner session may control the same physical window at a time.
    lease = None
    expires = (0.0, 0.0)
    ticket = None
    reading = None
    operation = Lock()

    @contextmanager
    def exclusive():
        # A revoked operation still owns the one native prompt until it has closed.
        if not operation.acquire(blocking=False):
            fail(409, "wechat_busy")
        try:
            yield
        finally:
            operation.release()

    def revoke():
        nonlocal lease, ticket, reading
        lease = ticket = reading = None

    def scope(request):
        from .desktop_control import state
        with home.db.sessions() as session:
            prefs = check_enabled(session)
            paused, revision = state(session)
            if paused:
                return None, "desktop_paused"
            config = next(
                (view(r) for r in home.rows(session, "config") if r.status == "active"), {}
            )
        if not prefs.desktop_enabled or "desktop" not in prefs.activities:
            return None, "wechat_desktop_required"
        if config.get("mac_execute") is not True or not {"WeChat", "微信", _BUNDLE}.intersection(
            config.get("mac_allowed_apps", [])
        ):
            return None, "wechat_not_allowed"
        authorization = request.headers.get("authorization", "")
        credential = authorization or request.cookies.get(COOKIE)
        if (
            authorization.startswith("Bearer fs_")
            and not web_login.bearer_session(authorization)
            or not authorization
            and not web_login.authenticated(credential)
        ):
            fail(401, "unauthorized")
        return _fingerprint(credential, revision, prefs.revision, config["id"], config["revision"]), ""

    def require_enabled(request):
        current, reason = scope(request)
        if not current or lease != current or _remaining(expires) <= 0:
            fail(403, reason or "wechat_disabled")

    def current_ticket(request, token):
        require_enabled(request)
        if (
            not ticket
            or _remaining(ticket.deadline) <= 0
            or not secrets.compare_digest(ticket.token, token)
        ):
            fail(409, "wechat_preview_expired")
        return ticket

    def permit(request, *, marker=None, draft=None):
        def authorize(stage):
            nonlocal ticket
            with lock:
                try:
                    require_enabled(request)
                except HTTPException:
                    return 0
                if draft is None:
                    return _remaining(expires) if reading is marker else 0
                if ticket is not draft:
                    return 0
                if stage == "press":
                    ticket = None
                return min(_remaining(expires), _remaining(draft.deadline))

        return authorize

    @router.get("/status")
    def status(request: Request):
        with lock:
            current, reason = scope(request)
            enabled = bool(current and lease == current and _remaining(expires) > 0)
            return {
                "allowed": bool(current),
                "reason": reason,
                "enabled": enabled,
                "expires_in": max(0, ceil(_remaining(expires))) if enabled else 0,
            }

    @router.post("/enable")
    def enable(request: Request, body: Enable):
        nonlocal lease, expires
        with lock:
            current, reason = scope(request)
            if not current:
                fail(403, reason)
            revoke()
            lease, expires = current, _deadline(900)
            return {"enabled": True, "expires_in": 900}

    @router.post("/disable")
    def disable():
        with lock:
            revoke()
            return {"enabled": False}

    @contextmanager
    def begin_interaction(request):
        nonlocal ticket, reading
        with exclusive():
            with lock:
                require_enabled(request)
                ticket = None
                marker = reading = object()
            try:
                yield marker
            finally:
                with lock:
                    reading = None

    @router.post("/open")
    def open_app(request: Request):
        with begin_interaction(request) as marker:
            authorize = permit(request, marker=marker)

            def check():
                # A renewed lease must never authorize the previous open request.
                if authorize("open") <= 0:
                    fail(409, "wechat_authorization_expired")

            desktop = HomeDesktop(home, before_dispatch=check)
            result = desktop.perform("desktop", "open", application="WeChat")
            return {"verification": result["verification"]}

    @router.post("/read")
    def read(request: Request, body: Read):
        with begin_interaction(request) as marker:
            return read_current(request, body, marker)

    def read_current(request, body, marker):
        nonlocal ticket
        pid, can_send = _foreground()
        with lock:
            require_enabled(request)
            if reading is not marker:
                fail(409, "wechat_preview_expired")
        result = _invoke("wechat-read", permit(request, marker=marker), target=body.target)
        current_pid, available = _foreground()
        if (
            current_pid != pid
            or result.get("bundle_id") != _BUNDLE
            or type(result.get("pid")) is not int
            or result["pid"] != pid
        ):
            fail(409, "focus_mismatch")
        if result.get("direct") is not True:
            fail(409, "wechat_not_direct")
        if result.get("target") != body.target:
            fail(409, "wechat_target_mismatch")
        messages, chat_id = result.get("messages"), result.get("chat_id")
        if not isinstance(messages, list) or not all(
            isinstance(item, str) and not any(unicodedata.category(c) == "Cs" for c in item)
            for item in messages
        ):
            fail(409, "wechat_read_unavailable")
        verified = isinstance(chat_id, str) and re.fullmatch("[a-f0-9]{64}", chat_id)
        with lock:
            require_enabled(request)
            if reading is not marker:
                fail(409, "wechat_preview_expired")
            if can_send and available and verified:
                ticket = Ticket(
                    secrets.token_urlsafe(32),
                    _deadline(min(120, _remaining(expires))),
                    pid,
                    chat_id,
                    _fingerprint(body.target),
                    False,
                )
            return {
                "target": body.target,
                "messages": [msg[:500] for msg in messages[-6:]],
                "can_send": bool(ticket),
                "token": ticket.token if ticket else None,
                "expires_in": ceil(_remaining(ticket.deadline)) if ticket else 0,
            }

    @router.post("/preview")
    def preview(request: Request, body: Preview):
        nonlocal ticket
        with lock:
            read = current_ticket(request, body.token)
            if read.preview or read.fingerprint != _fingerprint(body.target):
                fail(409, "wechat_target_mismatch")
            ticket = Ticket(
                secrets.token_urlsafe(32),
                _deadline(min(45, _remaining(expires))),
                read.pid,
                read.chat_id,
                _fingerprint(body.target, body.text),
                True,
            )
            return {
                "target": body.target,
                "text": body.text,
                "token": ticket.token,
                "expires_in": ceil(_remaining(ticket.deadline)),
            }

    @router.post("/cancel")
    def cancel(request: Request, body: Cancel):
        nonlocal ticket, reading
        with lock:
            if body.token is None:
                require_enabled(request)
                if reading is None:
                    fail(409, "wechat_preview_expired")
                reading = None
            else:
                current_ticket(request, body.token)
                ticket = None
            return {"cancelled": True}

    @router.post("/confirm")
    def confirm(request: Request, body: Confirm):
        nonlocal ticket
        with exclusive():
            with lock:
                draft = current_ticket(request, body.token)
                if not draft.preview or draft.fingerprint != _fingerprint(body.target, body.text):
                    ticket = None
                    fail(409, "wechat_preview_mismatch")
            try:
                pid, available = _foreground()
                with lock:
                    current_ticket(request, body.token)
                    if pid != draft.pid:
                        fail(409, "focus_mismatch")
                    if not available:
                        fail(409, "wechat_send_unavailable")
                _invoke(
                    "wechat-send",
                    permit(request, draft=draft),
                    target=body.target,
                    pid=pid,
                    chat_id=draft.chat_id,
                    token=draft.token,
                    text=body.text,
                )
                # AXPress and a matching line cannot establish direction or delivery.
                return {"verification": "outcome_unknown"}
            finally:
                with lock:
                    if ticket is draft:
                        ticket = None

    return router
