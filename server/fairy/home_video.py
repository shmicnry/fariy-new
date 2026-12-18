"""One autonomous video slot. Browser input comes only from public topics and validated IDs."""
import asyncio
import re
from datetime import datetime, timedelta

from fastapi import HTTPException

from . import desktop_control, douyin_vision, home, home_requests, home_spaces, initiative, resource_plan, web_search
from .chat_douyin import chrome_allowed
from .home_explore import _known, _post_keys, check_resources
from .knowledge import KnowledgeService
from .service import fail
from .store import view


def _access(db, s, prefs, current, *, replacing=None):
    if (not prefs.autonomous or not prefs.desktop_enabled or desktop_control.state(s)[0]
            or not {"video", "douyin"}.issubset(prefs.activities)
            or not all(prefs.interests.get(k, 3) > 0 for k in ("video", "douyin"))
            or not home_spaces.policy(s, "life")["chat_search"]
            or (not replacing and initiative._quiet_window(initiative._prefs(s), current))):
        return "unavailable"
    for row in s.scalars(home._rows("home_help", "active")):
        if row.id == replacing:
            continue
        data = view(row)
        if data["activity"] not in ("video", "douyin") or not home_requests._current(s, data):
            continue
        # The owner browser's focus is unrelated to a disposable headless profile.
        if (data["activity"] == "douyin" and data["code"] == "focus_mismatch" and
                not data.get("task_id") and home_requests._state(s, row, home_requests._now()) in ("pending", "expired")):
            continue
        return "unavailable"
    service = KnowledgeService(db)
    try:
        service._require_source_allowed(s, douyin_vision.SEARCHES[0])
    except HTTPException:
        return "source_host_not_allowed"
    if not chrome_allowed(service, s, prefs):
        return "application_outside_allowlist"
    return "ready"


def eligible(db, s, prefs, current, *, replacing=None):
    return _access(db, s, prefs, current, replacing=replacing) == "ready"


def permission_gap(db, s, prefs, current):
    reason = _access(db, s, prefs, current)
    return reason if reason in ("source_host_not_allowed", "application_outside_allowlist") else None


def public_ids(rows):
    ids = []
    for row in rows:
        match = re.fullmatch(r"https://www\.douyin\.com/video/([0-9]{1,32})/?", row["url"])
        if match and match[1] not in ids:
            ids.append(match[1])
    return ids[:3]


def account_receipt(db, s, data):
    """Only an owner-initiated check of the last blocked discovery can select a browser."""
    prefs = home.check_enabled(s)
    if not eligible(db, s, prefs, home_requests._now(), replacing=data["id"]):
        return None
    last = next((r for r in home._history(s, 32) if r.get("resource_plan", {}).get("public_video")), None)
    if (last and last["status"] == "blocked" and last["verification"] == data["code"]
            and last["resource_plan"]["context"] == resource_plan.context(s, prefs)):
        return last["id"]
    return None


def offer(db, s, prefs, current, sources):
    if any(v["kind"] == "video" for v in sources.values()) or not eligible(db, s, prefs, current):
        return None
    recent = [r for r in home._history(s, 32) if r.get("resource_plan", {}).get("public_video")]
    # Verification or login walls are not invitations to retry under a different identity.
    resume = False
    if recent and recent[0].get("verification") in ("public_login", "public_verification"):
        proof = s.scalar(home._rows("home_help", "resolved").where(
            initiative.DATA["browser_for"].astext == recent[0]["id"]).limit(1))
        if proof and home_requests._now() < datetime.fromisoformat(view(proof)["browser_until"]):
            if (desktop_control.state(s) != (False, view(proof)["browser_epoch"])
                    or recent[0]["resource_plan"]["context"] != resource_plan.context(s, prefs)
                    or "douyin" in home_requests.blockers(s)):
                return None
            resume = True
        elif current - datetime.fromisoformat(recent[0]["created_at"]) < timedelta(days=1):
            return None
    first = {"curious": 0, "playful": 1, "quiet": 2}[prefs.temperament]
    index = ((recent[0]["resource_plan"]["topic"] + 1) if recent else first) % len(douyin_vision.TOPICS)
    plan = resource_plan.observation(s, prefs, "video", "douyin", ["video"])
    plan.update(public_video=True, topic=index, scheduled=current.isoformat())
    if resume:
        plan["resume_browser"] = True
        plan["window"]["valid_to"] = min(plan["window"]["valid_to"], view(proof)["browser_until"])
    return plan


def valid(db, s, prefs, plan, key=None):
    from .home_study import has_direction
    return (resource_plan.current(s, prefs, plan) and eligible(db, s, prefs, datetime_now(plan))
            and not has_direction(s) and (not key or not _known(s, _post_keys(key))))


def datetime_now(plan):
    elapsed = home_requests._now() - datetime.fromisoformat(plan["observed_at"])
    return datetime.fromisoformat(plan["scheduled"]) + elapsed


def perform(service, rid, prefs, plan):
    check_resources(service)
    url = None
    def check():
        service._live(rid, prefs.revision)
        with service.db.sessions() as s:
            if not valid(service.db, s, prefs, plan, url):
                fail(409, "home_stopped")

    def attempt(target, mode):
        check()
        status, value = douyin_vision.browse(target, mode, check)
        check()
        result = {"results":"video_candidates", "playing":"playback_progress_verified",
                  "login":"public_login", "verification":"public_verification", "payment":"payment_required",
                  "unconfigured":"browser_unavailable", "timeout":"video_timeout"}.get(status, "no_media_evidence")
        plan["attempts"].append(dict(method="站内搜索" if mode == "search" else "隔离播放", result=result))
        return status, value

    def foreground(application=""):
        from .home_policy import Action

        def guard(s):
            if not valid(service.db, s, prefs, plan) or "douyin" in home_requests.blockers(s):
                fail(409, "home_stopped")

        check()
        result = service._perform(Action(activity="douyin", action="browse", application=application),
                                  rid, prefs, [], True, guard)
        plan["attempts"].append(dict(method="浏览器", result=result["verification"]))
        return dict(result, resource_plan=plan)

    if plan.get("resume_browser"):
        return foreground("Google Chrome")
    index = plan["topic"]
    status, ids = attempt(douyin_vision.SEARCHES[index], "search")
    if status in ("no_visual", "unavailable", "timeout") and web_search.search_url():
        check()
        try:
            result = asyncio.run(web_search.search("site:www.douyin.com/video/ " + douyin_vision.TOPICS[index]))
            ids = public_ids(result["results"])
        except HTTPException:
            ids = []
        check()
        if ids:
            status = "results"
        plan["attempts"].append(dict(method="公开检索", result="video_candidates" if ids else "no_new_source"))
    if status == "results":
        with service.db.sessions() as s:
            recent = {v.get("public_key") for v in home._history(s, 32)}
        for post in dict.fromkeys(ids):
            if not re.fullmatch("[0-9]{1,32}", post):
                continue
            candidate = "https://www.douyin.com/video/" + post
            keys = _post_keys(candidate)
            with service.db.sessions() as s:
                if keys[0] in recent or _known(s, keys):
                    continue
            url = candidate
            status, image = attempt(url, "watch")
            if status == "playing" and image:
                summary = "在隔离浏览器搜索「" + douyin_vision.TOPICS[index] + "」，已核实一段公开视频的播放进度。"
                if prefs.auto_learn and "learn" in _tools(service):
                    observation = describe(service, image)
                    if observation:
                        summary += "抽样画面显示：" + observation
                check()
                return dict(verification="playback_progress_verified", summary=summary,
                            public_key=keys[0], resource_plan=plan)
            if len(plan["attempts"]) >= resource_plan.LIMIT or status not in ("cover","no_visual","unavailable"):
                break
    # Never launch another browser to get around a gate or to replay an uncertain user action.
    if (status in ("no_visual", "unavailable", "timeout") and url is None
            and len(plan["attempts"]) < resource_plan.LIMIT):
        with service.db.sessions() as s:
            blocked = "douyin" in home_requests.blockers(s)
        if not blocked and home.resources(service.storage.root)["gui"] and home.desktop_idle():
            return foreground()
    reason = plan["attempts"][-1]["result"]
    return dict(verification="no_media_evidence" if reason == "video_candidates" else reason, resource_plan=plan,
                summary="这次没能核实公开视频的播放进度，已停止。")


def _tools(service):
    with service.db.sessions() as s:
        return home_spaces.policy(s, "life")["tools"]


def describe(service, image):
    from .models import ModelRouter
    from .model_settings import ModelSettings

    settings = ModelSettings(service.db)
    if not settings.runtime().get("ollama_model"):
        return None
    router = ModelRouter(service, settings)
    return asyncio.run(douyin_vision.describe(router, image, False))
