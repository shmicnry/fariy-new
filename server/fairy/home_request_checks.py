"""Closed list of local read-only checks. No passwords, window text or user commands."""

from __future__ import annotations

import logging

from fastapi import HTTPException

from . import home, home_media
from .home_policy import Action

BRIDGE = {
    "mac_bridge_helper_unavailable": "home_actions",
    "mac_execute_not_enabled": "execute_action_available",
    "accessibility_permission_required": "accessibility_permission",
    "screen_recording_permission_required": "screen_recording_permission",
}
DISCOVERY = {"application_outside_allowlist", "source_host_not_allowed"}
AUTOMATIC = {*BRIDGE, *DISCOVERY, "home_source_unavailable", "no_new_source", "gui_unavailable", "resource_low"}
WINDOW = {"login_required", "application_not_running", "focus_mismatch", "application_not_found"}


def video_account(data):
    return (data.get("activity") == "video" and data.get("operation") == "discover"
            and data.get("code") in ("public_login", "public_verification") and not data.get("task_id"))


def supported(data, prefs):
    if video_account(data):
        return prefs.desktop_enabled and {"douyin", "video"}.issubset(prefs.activities)
    if data.get("code") in DISCOVERY:
        return data.get("operation") == "discover" and data.get("activity") == "video"
    if data.get("code") in ("home_source_unavailable", "no_new_source"):
        return data["activity"] in ("read", "music", "video")
    if not data.get("code"):
        return False
    if data["code"] in WINDOW:
        return (prefs.desktop_enabled and data["activity"] in ("douyin", "game")
                and data.get("application", "") is not None
                and data.get("operation") != "explore")
    return data["code"] in AUTOMATIC


def probe(service, data):
    """Check only the missing prerequisite. A positive result never certifies task success."""
    code = data["code"]
    try:
        account = video_account(data)
        if account:
            from . import home_video
            with service.db.sessions() as s:
                if not home_video.account_receipt(service.db, s, data):
                    return False
            data = dict(data, activity="douyin", application="Google Chrome")
        if code in DISCOVERY and data.get("operation") == "discover":
            from . import home_requests, home_video
            with service.db.sessions() as s:
                return home_video.eligible(service.db, s, home.check_enabled(s), home_requests._now(), replacing=data["id"])
        if code in BRIDGE:
            return home.MacBridge(service).status().get(BRIDGE[code]) is True
        if code in ("gui_unavailable", "resource_low"):
            facts = home.resources(service.storage.root)
            if code == "gui_unavailable":
                return facts["gui"] is True
            return min(facts["free_mib"], facts["memory_mib"]) >= 256
        if code in ("home_source_unavailable", "no_new_source"):
            if code == "no_new_source" or data.get("operation") == "explore":
                from . import home_explore

                sources = service._sources()
                with service.db.sessions() as s:
                    excluded, ratings = home_media._library_state(s, sources)
                    allowed = {k: v for k, v in sources.items() if k not in excluded and ratings.get(k) != -1}
                    result = home_explore._select(s, [data["activity"]], allowed)
                return bool(result and not result[2])
            action = Action(activity=data["activity"], source=data.get("source", ""))
            _, source = home_media._choose(service, action, [])
            if action.activity == "read" and data.get("operation") != "open":
                from .resource_plan import readable
                return readable(source)
            return True
        if code in WINDOW or account:
            if not home.resources(service.storage.root)["gui"]:
                return False
            # The bridge checks the foreground bundle, the login prompt and the
            # Douyin origin. Never launch, type, take a screenshot or store labels.
            bridge = home.MacBridge(service)
            desktop = home.HomeDesktop(
                service, before_dispatch=lambda: bridge.require_desktop(data.get("desktop_revision"))
            )
            proof = desktop.perform(
                data["activity"], "observe", application=data.get("application", "")
            )
            return (proof.get("verification") == "foreground_observed"
                    and proof.get("focus_verified") is True
                    and (not account or proof.get("application") == "Google Chrome")
                    and (data["activity"] != "douyin" or bool(proof.get("post_id"))))
    except (HTTPException, OSError, ValueError, RuntimeError):
        return False
    except Exception as error:  # noqa: BLE001 - a probe failure must not stall the worker
        logging.getLogger(__name__).warning("Home help check failed: %s", type(error).__name__)
    return False
