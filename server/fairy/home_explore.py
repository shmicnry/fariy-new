"""One opt-in, bounded knowledge import from the home shelf or a supplied public post."""

from __future__ import annotations

import hashlib
import http.client
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text

from . import home as lifecycle
from . import home_library, initiative, link_fetch, resource_plan
from .document_extract import join_segments
from .home_policy import recent_activities, resources
from .home_spaces import policy, require_tool
from .knowledge import KnowledgeService
from .media_extract import MAX_MEDIA_BYTES
from .service import fail
from .store import now, view

_LOCAL = {"read", "music", "video"}
_BOOK_LIMIT = 8 * 1024 * 1024
PUBLIC_POST = re.compile(
    r"https://(?:www\.douyin\.com/(?:video|note)/[0-9]{1,32}|v\.douyin\.com/[A-Za-z0-9_-]{1,64})/?"
)
_LOGIN = re.compile(
    r"请先登录|登录后|登录以|扫码登录|登录验证|登录查看更多|sign in to|log in to", re.IGNORECASE
)
_DYNAMIC = re.compile(
    r"请.{0,10}(?:开启|启用|打开)\s*JavaScript|enable JavaScript|请完成验证|安全验证|验证码|"
    r"拖动滑块|操作频繁|内容暂不可见|作品已删除|页面不存在|访问受限|请在抖音.{0,6}打开|"
    r"打开抖音|(?:正在|即将|自动|点击)跳转|redirecting|open in (?:the )?app",
    re.IGNORECASE,
)


def _public_text(home, url, revision, rid, task):
    def authorize(canonical):
        home._live(rid, revision)
        with home.db.sessions() as s:
            _check_task(s, task, "douyin", url)
            require_tool(s, "life", "learn")
            require_tool(s, "life", "import")
            KnowledgeService(home.db)._require_source_allowed(s, canonical)
            if _known(s, _post_keys(canonical)):
                fail(409, "home_stopped")

    return read_public_post(url, authorize)


def read_public_post(url, check_redirect, *, distinguish_gate=False):
    """Allow one official short-link mapping, never forward the redirect verbatim."""
    if not PUBLIC_POST.fullmatch(url):
        fail(422, "public_https_url_required")
    canonical = url
    try:
        try:
            content = link_fetch.fetch_text(url)
        except link_fetch.RedirectDenied as redirect:
            if not url.startswith("https://v.douyin.com/"):
                raise
            destination = link_fetch.validate_url(redirect.location)
            path = re.fullmatch(r"/(?:share/)?(video|note)/([0-9]{1,32})/?", destination.path)
            if not path or destination.netloc not in {"www.douyin.com", "www.iesdouyin.com"}:
                raise
            canonical = f"https://www.douyin.com/{path[1]}/{path[2]}"
            check_redirect(canonical)
            content = link_fetch.fetch_text(canonical)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if str(exc) == "link_http_status_402":
            fail(422, "payment_required")
        code = (
            "login_required"
            if str(exc) in ("link_http_status_401", "link_http_status_403")
            else "public_article_unavailable"
        )
        fail(422, code)
    if _LOGIN.search(content):
        fail(422, "login_required")
    if distinguish_gate and re.search(r"请完成验证|安全验证|验证码|滑块|操作频繁|访问受限|captcha", content, re.I):
        fail(422, "verification_required")
    if _DYNAMIC.search(content):
        fail(422, "public_article_unavailable")
    # A title, navigation menu or short-link landing page alone is not post evidence.
    paragraphs = []
    for index, line in enumerate(content.splitlines(), 1):
        words = "".join(c for c in line if c.isalnum())
        if len(words) < 16 or len(set(words)) < 8:
            continue
        if re.search(
            r"抖音.{0,3}记录美好生活|ICP备|公网安备|下载抖音|用户协议|隐私政策", line, re.IGNORECASE
        ):
            continue
        paragraphs.append((f"公开页面第 {index} 段", line.strip()))
    if not paragraphs:
        fail(422, "public_article_unavailable")
    return {**join_segments(paragraphs), "canonical": canonical}


def _check_task(s, task, activity, url):
    if task is None:
        return
    from .home_tasks import ensure_running

    job = view(ensure_running(s, task))
    if (
        job["kind"] != "explore"
        or job["space"] != "life"
        or job.get("activity") not in (None, activity)
        or (job.get("url") or None) != url
        or (url and not job.get("approved"))
    ):
        fail(409, "task_interrupted")


def _denied(task, code):
    if task is not None:
        fail(409, code)


def _eligible(s, current, activity, url, task, revision=None, *, directed_space=None, collect=True):
    from .home_tasks import busy
    from .home_study import has_direction

    space = directed_space or "life"
    if not directed_space and task is None and has_direction(s):
        return None

    _check_task(s, task, activity, url)
    if task is None and busy(s, current):
        return None
    if not lifecycle.host_active(s):
        return _denied(task, "home_disabled")
    prefs = lifecycle.check_enabled(s)
    if not prefs.auto_learn or not prefs.autonomous:
        return _denied(task, "exploration_disabled")
    if revision is not None and prefs.revision != revision:
        return _denied(task, "home_preferences_changed")
    required = {"import", "learn"} if collect else {"learn"}
    if not required.issubset(policy(s, space)["tools"]):
        return _denied(task, "space_tool_disabled")
    contact = {**initiative._prefs(s), "enabled": True}
    if not initiative._locale_allowed(contact, current, s) or initiative._occupied(s, current):
        return _denied(task, "home_busy")
    # Importing audio/video is an offline read. Desktop authorization is never used.
    history = lifecycle._automatic_history(s)
    today = current.astimezone(initiative.ZONE).date()
    times = [datetime.fromisoformat(item["created_at"]) for item in history]
    if sum(t.astimezone(initiative.ZONE).date() == today for t in times) >= prefs.daily_limit:
        return _denied(task, "home_daily_limit")
    if times and current - max(times) < timedelta(minutes=prefs.interval_minutes):
        return _denied(task, "home_interval")
    from .home_requests import blockers

    blocked = blockers(s)
    allowed = [
        kind
        for kind in prefs.activities
        if (kind == activity if activity else kind in _LOCAL)
        and kind not in blocked
        and prefs.interests.get(kind, 3) > 0
    ]
    if not allowed:
        return _denied(task, "home_activity_denied")
    recent = recent_activities(history, space)
    feedback = lifecycle._feedback(s) if space == "life" else {}
    allowed.sort(
        key=lambda k: prefs.interests.get(k, 3) + feedback.get(k, 0) - 2 * recent.count(k), reverse=True
    )
    return prefs, allowed


def _known(s, keys, *, space="life"):
    # Revoked versions retain the key. Discovery must never restore them.
    return set(
        s.scalars(
            text("""
        SELECT payload::jsonb->>'source_key' FROM records
        WHERE scope='owner' AND kind='home_knowledge'
          AND COALESCE(payload::jsonb->>'space','life')=:space
          AND payload::jsonb->>'source_key' = ANY(CAST(:keys AS text[]))
    """),
            {"keys": list(keys), "space": space},
        )
    )


def _post_keys(url):
    # A trailing slash must not restore a previously withdrawn manual or automatic import.
    canonical = url.rstrip("/")
    return [
        "web:" + hashlib.sha256(value.encode()).hexdigest() for value in (canonical, canonical + "/")
    ]


def _select(s, allowed, sources, *, space="life"):
    seen = _known(s, sources, space=space)
    unsupported = None
    for activity in allowed:
        for key, item in sources.items():
            if item["kind"] != activity or key in seen:
                continue
            error = None
            if activity == "read" and Path(item["path"]).suffix.lower() not in (
                ".txt",
                ".md",
                ".docx",
                ".pdf",
            ):
                error = "reader_only_format"
            elif item["size"] > (_BOOK_LIMIT if activity == "read" else MAX_MEDIA_BYTES):
                error = "home_source_too_large"
            if error:
                unsupported = unsupported or (activity, key, error)
                continue
            return activity, key, None
    if unsupported:
        return unsupported
    if any(item["kind"] in allowed for item in sources.values()):
        return None
    return allowed[0], "", "home_source_unavailable"


def _reserve(home, active, sources, current, activity, url, task):
    with home.db.tx() as s:
        eligible = _eligible(s, current, activity, url, task, active.revision)
        if not eligible or lifecycle._stale(s, home.db, current):
            return _denied(task, "home_busy")
        _, allowed = eligible
        choices, plan = [], None
        if activity == "douyin":
            key, error = "", "public_https_url_required"
            if isinstance(url, str) and PUBLIC_POST.fullmatch(url):
                keys = _post_keys(url)
                key = keys[0]
                if _known(s, keys):
                    return _denied(task, "no_new_source")
                error = None
        else:
            from .home_media import _library_state

            excluded, ratings = _library_state(s, sources)
            pool = {k: v for k,v in sources.items() if k not in excluded and ratings.get(k) != -1}
            if sources and not pool:
                return _denied(task, "no_new_source")
            scores = resource_plan.experience(s, resource_plan.context(s, active), current)
            pool = dict(sorted(pool.items(), key=lambda pair: (
                ratings.get(pair[0], 0), scores.get(resource_plan.method(pair[1]), 0)), reverse=True))
            while len(choices) < resource_plan.LIMIT:
                chosen = _select(s, allowed, pool)
                if not chosen or chosen[2]:
                    if not choices and chosen:
                        choices.append(chosen)
                    break
                choices.append(chosen)
                del pool[chosen[1]]
            if not choices:
                return _denied(task, "no_new_source")
            if task is None and not activity and choices[0][2] == "home_source_unavailable":
                from . import desktop_control, home_video
                kind = choices[0][0]
                alternative = resource_plan.alternative(home.db, s, active, kind, current, sources)
                if not alternative:
                    alternative = resource_plan.other_reading(s, active, kind, allowed)
                    if alternative:
                        kind = "read"
                if alternative:
                    plan = alternative["resource_plan"]
                    desktop = {}
                    if plan.get("public_video"):
                        desktop.update(desktop_revision=desktop_control.require_available(s), desktop_started_at=now())
                    row = home.db.add(s, "owner", "home_activity", dict(
                        activity=kind, action="explore", autonomous=True, decided_by="resources",
                        reason="用已授权的其他工具继续当前活动。", resource_plan=plan, **desktop), "running")
                    row.created_at = current.isoformat()
                    return row.id, kind, "", None, [], plan, alternative
                if kind == "video" and (gap := home_video.permission_gap(home.db, s, active, current)):
                    choices[0] = (kind, "", gap)
            if (choices[0][2] == "home_source_unavailable" and not activity and task is None
                    and resource_plan.flexible(active)):
                return None  # Let the ordinary idle planner spend the single activity slot.
            activity, key, error = choices[0]
            missing = set(allowed) - {x["kind"] for x in sources.values()}
            plan = resource_plan.observation(s, active, allowed[0], activity, missing,
                any(resource_plan.method(sources[k]) in scores for _, k, _ in choices if k))
        row = home.db.add(
            s,
            "owner",
            "home_activity",
            {
                "activity": activity,
                "action": "explore",
                "autonomous": True,
                "reason": "按允许的兴趣范围寻找尚未收录的资料。",
                "source": key,
                **({"resource_plan": plan} if plan else {}),
            },
            "running",
        )
        row.created_at = current.isoformat()
        return row.id, activity, key, error, choices, plan, None


def _fence(s, plan, task, kind, key):
    from .home_media import _library_state
    from .home_requests import blockers
    from .home_study import has_direction

    _check_task(s, task, kind, None)
    prefs = lifecycle.check_enabled(s)
    if (not resource_plan.current(s, prefs, plan) or kind in blockers(s)
            or (task is None and has_direction(s)) or _known(s, [key])):
        fail(409, "home_stopped")
    excluded, ratings = _library_state(s, [key])
    if key in excluded or ratings.get(key) == -1:
        fail(409, "home_stopped")


def _commit(home, rid, revision, key, kind, title, result, url, task, plan=None):
    from .home_tasks import complete_step, enqueue_learning
    from .home_study import has_direction

    with home.db.tx() as s:
        row = home.get(s, rid, "home_activity")
        if row.status != "running":
            return view(row)
        if not lifecycle.host_active(s) or lifecycle.check_enabled(s).revision != revision:
            fail(409, "home_stopped")
        _check_task(s, task, kind, url)
        if plan:
            _fence(s, plan, task, kind, key)
        if task is None and has_direction(s):
            fail(409, "home_stopped")
        require_tool(s, "life", "learn")
        require_tool(s, "life", "import")
        if url:
            policy_check = KnowledgeService(home.db)
            policy_check._require_source_allowed(s, url)
            url = result["canonical"]
            policy_check._require_source_allowed(s, url)
            key = _post_keys(url)[0]
        if _known(s, _post_keys(url) if url else [key]):
            fail(409, "home_stopped")
        info = home_library.put(
            home.db,
            s,
            title,
            result["text"],
            source_key=key,
            segments=result["segments"],
            partial=result.get("partial"),
            kind="article" if url else kind,
            url=url,
        )
        enqueue_learning(home.db, s, info["id"], "life")
        label = {"read": "原文", "music": "录音转写", "video": "视频文字", "douyin": "公开网页文字"}[
            kind
        ]
        summary = f"收录了《{title}》的{label}，共 {len(result['segments'])} 个可引用片段。"
        if kind == "video":
            summary += "仅根据取样画面和可识别的语音整理。"
        elif result.get("partial"):
            summary += "仅收录了可识别的部分。"
        lifecycle._change(
            row,
            "completed",
            verification="source_indexed",
            **({"activity": kind, "source": key, "resource_plan": plan} if plan else {}),
            source_ids=[info["id"]],
            summary=summary,
            finished_at=now(),
        )
        home.db.emit(s, "owner", "home.activity_finished", {"id": rid, "status": row.status})
        if task is not None:
            complete_step(home.db, s, task, result_id=row.id, checkpoint=1)
        return view(row)


def check_resources(home):
    env = resources(home.storage.root)
    if min(env["free_mib"], env["memory_mib"]) < 256:
        fail(409, "resource_low")


def extract_local(home, source, check_live):
    result = home_library.extract_source(home.storage, source)
    check_live()
    limit = _BOOK_LIMIT if source["kind"] == "read" else MAX_MEDIA_BYTES
    # Reopen through the confined storage API after slow OCR/ASR. A replaced file
    # must not be indexed under the path of the previous owner's selection.
    data = home.storage.read_source(source["path"], max_bytes=limit)
    if hashlib.sha256(data).hexdigest() != result["file_sha256"]:
        fail(409, "home_source_unavailable")
    return result


def explore_next(home, *, current=None, activity=None, url=None, task=None):
    """Reserve at most one import, then recheck consent before committing any text."""
    activity = activity or (task or {}).get("activity") or None
    url = url or (task or {}).get("url") or None
    if url is not None:
        if activity not in (None, "douyin"):
            return _denied(task, "home_activity_denied")
        activity = "douyin"
    if activity is not None and activity not in _LOCAL | {"douyin"}:
        return _denied(task, "home_activity_denied")
    current = current or datetime.now(UTC)
    with home.db.sessions() as s:
        eligible = _eligible(s, current, activity, url, task)
    if not eligible:
        return None
    prefs, _ = eligible
    sources = {} if activity == "douyin" else home._sources()
    reservation = _reserve(home, prefs, sources, current, activity, url, task)
    if not reservation:
        return None
    rid, kind, key, code, choices, plan, alternative = reservation
    try:
        home._live(rid, prefs.revision)
        with home.db.sessions() as s:
            _check_task(s, task, kind, url)
            require_tool(s, "life", "learn")
            require_tool(s, "life", "import")
        if alternative:
            details = home._alternative(rid, prefs, alternative)
            return home._finish(rid, prefs.revision, details, None)
        if code:
            fail(422, code)
        check_resources(home)
        if url:
            with home.db.sessions() as s:
                KnowledgeService(home.db)._require_source_allowed(s, url)
            result = _public_text(home, url, prefs.revision, rid, task)
            title = "抖音公开内容 " + result["canonical"].rstrip("/").rsplit("/", 1)[-1]
            return _commit(home, rid, prefs.revision, key, kind, title, result, url, task)

        for index, (kind, key, _) in enumerate(choices):
            source = sources[key]
            home._live(rid, prefs.revision)
            with home.db.sessions() as s:
                _fence(s, plan, task, kind, key)
            if index:
                check_resources(home)
            plan["selected"] = kind
            method = resource_plan.method(source)
            try:
                result = extract_local(home, source, lambda: home._live(rid, prefs.revision))
            except HTTPException as exc:
                if exc.detail not in resource_plan.RETRY:
                    raise
                plan["attempts"].append({"method": method, "result": exc.detail})
                with home.db.tx() as s:
                    row = home.get(s, rid, "home_activity")
                    if row.status != "running" or not lifecycle.host_active(s):
                        fail(409, "home_stopped")
                    _fence(s, plan, task, kind, key)
                    lifecycle._change(row, "running", resource_plan=plan, activity=kind, source=key)
                if index + 1 == len(choices):
                    raise
                continue
            plan["attempts"].append({"method": method, "result": "source_indexed"})
            return _commit(home, rid, prefs.revision, key, kind, source["title"][:160], result, None, task, plan)
    except HTTPException as exc:
        code = exc.detail
    except (ValueError, OSError) as exc:
        code = (
            "home_source_too_large"
            if str(exc) == "home_source_too_large"
            else "home_source_unavailable"
        )
    # A pause or policy change invalidates failure-side effects as well as successful imports.
    try:
        with home.db.sessions() as s:
            _check_task(s, task, kind, url)
            require_tool(s, "life", "learn")
            require_tool(s, "life", "import")
    except HTTPException:
        code = "home_stopped"
    return home._finish(rid, prefs.revision, {}, code, task_owned=bool(task and (task.get("activity") or url)))
