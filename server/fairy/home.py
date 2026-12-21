"""Home lifecycle: reserve durably, act outside the owner lock, then verify or stop."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from enum import Enum

from fastapi import HTTPException
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased

from . import desktop_control, home_game, home_intent, home_library, home_spaces, initiative, storage_layout
from .home_desktop import HomeDesktop, desktop_idle, public_observation
from .home_policy import (
    HomePreferences,
    choices,
    help_text,
    machine_id,
    resources,
)
from .home_storage import FairyHome
from .mac_bridge import MacBridge
from .semantic import cosine
from .service import Service, fail
from .store import Record, now, view


class PlaybackStage(Enum):
    INITIAL_OBSERVE = "initial_observe"
    PRE_PLAY_OBSERVE = "pre_play_observe"
    PLAY_FILE = "play_file"
    POST_PLAY_OBSERVE = "post_play_observe"


class PlaybackFocusError(HTTPException):
    def __init__(self, error: HTTPException, stage: PlaybackStage):
        super().__init__(error.status_code, error.detail)
        self.stage = stage


def _rows(kind, status=None):
    query = select(Record).where(Record.scope == "owner", Record.kind == kind)
    if status:
        query = query.where(Record.status == status)
    return query.order_by(Record.created_at.desc(), Record.id.desc())


def preferences(s):
    row = s.scalar(_rows("home_preferences", "active").limit(1))
    if not row:
        return HomePreferences(), None
    data = json.loads(row.payload)
    host = data.pop("host")
    return HomePreferences(**data, revision=row.revision), host


def host_active(s):
    prefs, host = preferences(s)
    return prefs.enabled and host == machine_id()


def check_enabled(s):
    settings, host = preferences(s)
    if not settings.enabled:
        fail(409, "home_disabled")
    if host != machine_id():
        fail(409, "home_machine_changed")
    return settings


def _change(row, status, **values):
    row.status = status
    row.revision += 1
    row.payload = json.dumps({**json.loads(row.payload), **values}, ensure_ascii=False)


def _resolve(s, activity=None, *, operation="", application=""):
    for row in s.scalars(_rows("home_help", "active")):
        data = view(row)
        if not activity or (data["activity"] == activity and not data.get("task_id")
                            and data.get("operation", operation) == operation
                            and data.get("application", application) == application):
            _change(row, "resolved", outcome="活动已恢复。" if activity else "居家活动已停止。")


def ask(db, s, activity, code, **context):
    from . import home_requests

    return view(home_requests.ask(db, s, activity, code, **context))["message"]


def _activity(row):
    # The desktop status endpoint owns live progress. Keep it out of history,
    # model inputs and old action response contracts.
    return {key: value for key, value in view(row).items() if not key.startswith("desktop_")}


def _history(s, limit=96, *, audit=False):
    # The owner activity log keeps withdrawal notices. Neither chat nor the
    # local chooser should treat a withdrawn reading as a recent experience.
    query = _rows("home_activity").where(
        func.coalesce(initiative.DATA["space"].astext, "life") == "life"
    )
    if not audit:
        query = query.where(Record.status != "revoked")
    return [_activity(row) for row in s.scalars(query.limit(limit))]


def _automatic_history(s, *, practice=False):
    # Filter before limiting: an exercise must never hide or spend a regular activity.
    query = (
        _rows("home_activity")
        .where(initiative.DATA["autonomous"].astext == "true",
               initiative.DATA["desktop_lesson"].astext.is_not(None) if practice
               else initiative.DATA["desktop_lesson"].astext.is_(None))
        .with_only_columns(
            Record.created_at, Record.status,
            func.coalesce(initiative.DATA["space"].astext, "life").label("space"),
            initiative.DATA["activity"].astext.label("activity"),
        )
        .limit(48)
    )
    return [dict(row, autonomous=True) for row in s.execute(query).mappings()]


def _day(s, settings):
    current = datetime.now(initiative.ZONE)
    used = sum(
        datetime.fromisoformat(r["created_at"]).astimezone(initiative.ZONE).date() == current.date()
        for r in _automatic_history(s)
    )
    contact = {**initiative._prefs(s), "enabled": True}
    return {
        "used": used,
        "remaining": max(0, settings.daily_limit - used),
        "quiet": not initiative._locale_allowed(contact, current, s),
    }


def _ratings():
    # Old stores may have accepted a rating on a work/research study receipt.
    # Recheck the original action instead of trusting a cached numeric score.
    source = aliased(Record)
    data = cast(source.payload, JSONB)
    return (
        _rows("home_interest", "active")
        .join(source, source.id == initiative.DATA["source_ids"][0].astext)
        .where(
            source.scope == "owner",
            source.kind == "home_activity",
            source.status == "completed",
            func.coalesce(data["space"].astext, "life") == "life",
            func.coalesce(initiative.DATA["space"].astext, "life") == "life",
            data["activity"].astext == initiative.DATA["activity"].astext,
        )
    )


def _feedback(s):
    return {item["activity"]: item["score"] for item in map(view, s.scalars(_ratings()))}


def _stale(s, db, current):
    """An unacknowledged side effect is never put back on the queue."""
    for row in s.scalars(_rows("home_activity", "running")):
        if current - datetime.fromisoformat(row.created_at) < timedelta(minutes=10):
            return True
        activity = view(row)["activity"]
        message = ask(db, s, activity, "outcome_unknown")
        _change(
            row,
            "unknown",
            summary=message,
            verification="outcome_unknown",
            finished_at=current.isoformat(),
        )
    return False


class HomeService(Service):
    def __init__(self, db, state_dir=None, *, semantic=None):
        super().__init__(db)
        self.semantic = semantic
        self.storage = FairyHome(state_dir)
        # The API and background worker open independent stores.
        if db is not None and not hasattr(db, "desktop_files"):
            db.desktop_files = storage_layout.files_dir(state_dir)

    def lookup(self, query, limit=5, *, space="life"):
        """Run in an API thread. Recheck authorization and source versions after local inference."""
        with self.db.sessions() as s:
            config = check_enabled(s)
            hits = home_library.search(s, query, 12, space=space)
        return self.rank_sources(query, hits, config.revision, limit, space=space)

    def rank_sources(self, query, hits, revision, limit, *, space="life"):
        """Reorder only the caller's eligible evidence, then check live revisions."""
        mode = "lexical"
        if self.semantic and len(hits) > 1:

            async def embed():
                texts = [query] + [item["title"] + "\n" + item["quote"] for item in hits]
                return await asyncio.wait_for(
                    self.semantic.embeddings(texts, persist=False), timeout=2.5
                )

            try:
                vectors = asyncio.run(embed())
            except TimeoutError:
                vectors = None
            if vectors:
                mode = "local_rerank"
                ranking = sorted(
                    enumerate(hits),
                    key=lambda pair: cosine(vectors[0], vectors[pair[0] + 1]) + 0.2 / (1 + pair[0]),
                    reverse=True,
                )
                hits = [item for _, item in ranking]
        with self.db.sessions() as s:
            if revision != check_enabled(s).revision:
                fail(409, "home_stopped")
            home_spaces.require_tool(s, space, "search")
            eligible = dict(
                s.execute(
                    select(Record.id, Record.revision).where(
                        Record.scope == "owner",
                        Record.kind == "home_knowledge",
                        Record.status == "active",
                        Record.id.in_([item["id"] for item in hits]),
                    )
                ).all()
            )
            valid = [item for item in hits if eligible.get(item["id"]) == item["revision"]]
        return {"results": valid[:limit], "mode": mode}

    def _sources(self, space="life"):
        found = {}
        for item in self.storage.discover_sources(limit=200, space=space):
            key = self.storage.source_key(item["path"])
            found[key] = item
        return found

    def source(self, key, kind=None, *, space="life"):
        found = self._sources(space)
        source = found.get(key) if key else next((r for r in found.values() if r["kind"] == kind), None)
        if not source or kind and source["kind"] != kind:
            fail(404, "home_source_unavailable")
        return source

    def status(self):
        from .home_requests import pending

        with self.db.sessions() as s:
            settings, host = preferences(s)
            same = not host or host == machine_id()
            data = {
                "preferences": settings.model_dump(),
                "desktop": desktop_control.snapshot(s),
                "same_machine": same,
                "day": _day(s, settings),
                "recent": _history(s, 15, audit=True),
                "help": [
                    {k: v for k, v in view(r).items() if k in (
                        "id", "revision", "created_at", "activity", "code", "message", "status"
                    )} for r in s.scalars(_rows("home_help", "active")) if pending(s, r)
                ],
                "feedback": _feedback(s),
                "knowledge": home_library.catalog(s),
            }
        data["environment"] = resources(self.storage.root)
        data["directory"] = str(self.storage.root)
        data["sources"] = []
        if settings.enabled and same:
            data["sources"] = [
                {"id": k, "kind": v["kind"], "title": v["title"], "size": v["size"]}
                for k, v in self._sources().items()
            ]
        return data

    def configure_home(self, requested):
        from .home_match import stop_matches

        with self.db.tx() as s:
            prior, host = preferences(s)
            if requested.revision != prior.revision:
                fail(409, "revision_conflict")
            stop_matches(self.db, s)
            if not requested.enabled:
                from .home_consent import fence
                from .home_tasks import stop_tasks

                fence(self.db, s)
                stop_tasks(self.db, s)
            if requested.enabled:
                try:
                    self.storage.ensure()
                except (ValueError, OSError):
                    fail(409, "home_storage_unavailable")
                host = machine_id()
            row = s.scalar(_rows("home_preferences", "active").limit(1))
            data = dict(requested.model_dump(exclude={"revision"}), host=host)
            if row:
                _change(row, "active", **data)
            else:
                row = self.db.add(s, "owner", "home_preferences", data)
            for issue in s.scalars(_rows("home_help", "active")):
                if not requested.enabled or view(issue)["activity"] not in requested.activities:
                    _change(issue, "resolved")
            if not requested.enabled or "douyin" not in requested.activities:
                for issue in s.scalars(_rows("home_request", "active")):
                    if view(issue).get("operation") == "public":
                        _change(issue, "resolved", outcome="公开页读取已停用。")
            self.db.emit(s, "owner", "home.preferences_changed", {"revision": row.revision})
            return dict(requested.model_dump(), revision=row.revision)

    def stop(self):
        from .home_match import stop_matches

        with self.db.tx() as s:
            stop_matches(self.db, s)
            row = s.scalar(_rows("home_preferences", "active").limit(1))
            if row:
                _change(row, "active", enabled=False, autonomous=False, desktop_enabled=False)
            from .home_consent import fence
            from .home_tasks import stop_tasks

            fence(self.db, s)
            stop_tasks(self.db, s)
            _resolve(s)
            for issue in s.scalars(_rows("home_request", "active")):
                _change(issue, "resolved", outcome="居家活动已停止。")
            self.db.emit(s, "owner", "home.stopped", {})
        return {"enabled": False}

    def feedback(self, rid, score):
        with self.db.tx() as s:
            check_enabled(s)
            row = self.get(s, rid, "home_activity")
            if view(row).get("space", "life") != "life":
                fail(404, "record_not_found")
            if row.status != "completed":
                fail(409, "home_activity_incomplete")
            activity = view(row)["activity"]
            for old in s.scalars(_ratings()):
                if view(old)["activity"] == activity:
                    _change(old, "withdrawn")
            if score:
                self.db.add(
                    s,
                    "owner",
                    "home_interest",
                    {
                        "activity": activity,
                        "score": score,
                        "source_ids": [rid],
                        "reason": "主人确认的居家活动反馈",
                    },
                )
            return {"activity": activity, "score": score}

    def _live(self, rid, revision, guard=None):
        with self.db.sessions() as s:
            if host_guard := getattr(self.db, "guard_host", None):
                host_guard(s)
            cfg, host = preferences(s)
            row = self.get(s, rid, "home_activity")
            if (
                not cfg.enabled
                or cfg.revision != revision
                or host != machine_id()
                or row.status != "running"
            ):
                fail(409, "home_stopped")
            if plan := view(row).get("resource_plan"):
                from . import resource_plan
                if not resource_plan.current(s, cfg, plan):
                    fail(409, "home_stopped")
            if (epoch := view(row).get("desktop_revision")) is not None:
                desktop_control.require_available(s, epoch)
                if view(row).get("desktop_stop"):
                    fail(409, "desktop_interrupted")
            if guard:
                guard(s)
            return epoch

    def _perform(self, request, rid, prefs, history, autonomous, guard=None, desktop_steps=None):
        kind = request.activity
        env = resources(self.storage.root)
        if env["free_mib"] < 256 or env["memory_mib"] < 256:
            fail(409, "resource_low")
        if kind in ("music", "video", "read") and request.action in ("start", "open"):
            from .home_media import perform_media

            return perform_media(self, request, rid, prefs, history, autonomous, guard)
        if kind == "game" and request.action == "start":
            best = max((r.get("game", {}).get("score", 0) for r in history), default=0)
            previous = next((r["game"].get("strategy") for r in history if "game" in r), None)
            game = home_game.play(rid, best, preferred=previous)
            thought = (
                "哼，下回我要冲得更高。"
                if prefs.temperament == "playful"
                else "下一局可以试试先消掉边角。"
            )
            return {
                "game": game,
                "verification": "game_finished",
                "lesson": game["lesson"]["summary"],
                "summary": f"我玩了一局消星棋，走了 {game['moves']} 步，得分 {game['score']}。"
                + thought,
            }

        if not env["gui"]:
            fail(409, "gui_unavailable")
        step = "open" if request.action == "start" else request.action
        background = autonomous or guard is not None

        def check():
            self._live(rid, prefs.revision, guard)
            if background and not desktop_idle():
                fail(409, "desktop_interrupted")

        def report(stage, completed=0, total=0):
            desktop_control.progress(self.db, rid, stage, completed, total)

        feed = kind == "douyin" and (autonomous or step == "browse")
        status = MacBridge(self).status() if background or feed else {}
        desktop = HomeDesktop(self, before_dispatch=lambda: self._live(rid, prefs.revision, guard),
                              require_idle=background and status.get("desktop_guard") is True,
                              live=status.get("desktop_live") is True,
                              bind_window=feed and status.get("desktop_guard") is True)
        if background:
            if not status["home_actions"]:
                fail(409, "mac_bridge_helper_unavailable")
            if not status["execute_action_available"]:
                fail(409, "mac_execute_not_enabled")
            if status["accessibility_permission"] is not True:
                fail(409, "accessibility_permission_required")
        if desktop_steps:
            from .desktop_plan import execute

            return execute(self, rid, desktop_steps, status, check,
                           lambda: self._live(rid, prefs.revision, guard))
        if feed:
            from .home_feed import browse

            if request.post_id and not status.get("feed_evidence"):
                fail(409, "mac_bridge_helper_unavailable")
            return browse(desktop, request, check, autonomous=autonomous, progress=report)
        report({"open": "opening", "observe": "observing", "scan": "observing"}.get(step, "acting"))
        check()
        result = desktop.perform(
            kind, step, application=request.application, control=request.control
        )
        # No content from an arbitrary window goes to a model, notification or log.
        proof = result["verification"]
        message = {
            "foreground_verified": "已切到前台，未核实播放或阅读进度。",
            "foreground_observed": "已核对前台窗口。",
            "window_ocr_observed": "已识别目标窗口。",
            "button_pressed": "已按下指定按钮。",
            "input_posted_effect_unverified": "已发出操作，画面变化尚未核实。",
        }[proof]
        return dict(
            verification=proof,
            application=result["application"],
            observation=public_observation(result.get("observation", "")),
            summary=f"{result['application']} {message}",
        )

    def _alternative(self, rid, prefs, alternative):
        from . import home_video
        plan = alternative["resource_plan"]
        if plan.get("public_video"):
            return home_video.perform(self, rid, prefs, plan)
        return alternative

    def _finish(self, rid, revision, details, code, *, playback_stage=None, source="",
                application="", task_owned=False, practice_guard=None):
        from .home_study import has_direction

        with self.db.tx() as s:
            row = self.get(s, rid, "home_activity")
            if row.status != "running":
                return _activity(row)
            prefs, host = preferences(s)
            activity = view(row)["activity"]
            method = details.pop("_method", None)
            methods = details.pop("_paired_methods", []) if not method else [method]
            if practice_guard:
                from . import software_skills
                try:
                    practice_guard(s)
                    if any(not software_skills.valid(s, prefs, m) for m in methods):
                        code = "home_stopped"
                except HTTPException:
                    code = "home_stopped"
            public = details.get("resource_plan", {}).get("public_video")
            if public:
                from . import home_video
                if not prefs.enabled or not home_video.valid(self.db, s, prefs, details["resource_plan"]):
                    code = "home_stopped"
            if details.get("source_ids") and details.get("verification") == "text_extracted":
                from . import resource_plan, home_requests
                from .home_media import _library_state
                source = s.get(Record, details["source_ids"][0])
                _, ratings = _library_state(s, [details["source"]])
                if (not source or source.status != "active" or ratings.get(details["source"]) == -1
                        or has_direction(s) or "read" in home_requests.blockers(s)
                        or not resource_plan.current(s, prefs, details["resource_plan"])):
                    code = "home_stopped"
            reading = details.pop("_book", None)
            if reading:
                if plan := details.get("resource_plan"):
                    from . import resource_plan
                    from .home_media import _library_state
                    _, ratings = _library_state(s, [details["source"]])
                    if (not prefs.enabled or not resource_plan.current(s, prefs, plan)
                            or ratings.get(details["source"]) == -1):
                        code = "home_stopped"
                # A manual import can win even if the file bytes changed back.
                book, result, initial, policy_revision = reading
                if (
                    home_spaces.policy(s, "life")["revision"] != policy_revision
                    or home_library.source_revision(s, "life", details["source"]) != initial
                    or (view(row).get("autonomous") and has_direction(s))
                ):
                    code = "home_stopped"
            uncertain = code in (
                "outcome_unknown", "mac_home_timeout", "mac_home_invalid_output", "mac_home_action_failed",
            )
            epoch = view(row).get("desktop_revision")
            if view(row).get("desktop_stop") and not uncertain:
                code = "desktop_interrupted"
            handed_off = (epoch is not None and desktop_control.state(s) != (False, epoch)
                          or code in ("desktop_paused", "desktop_interrupted"))
            if (
                not prefs.enabled
                or prefs.revision != revision
                or host != machine_id()
                or code == "home_stopped"
                or handed_off and not uncertain
            ):
                _change(
                    row,
                    "cancelled",
                    summary=("已让出 Mac，停止后续操作。已发出的动作可能已生效。" if handed_off else
                             "活动已停止，不再继续。已发出的动作可能已生效。"),
                    verification="desktop_interrupted" if code == "desktop_interrupted" else "interrupted",
                    finished_at=now(),
                )
            elif public and not code:
                status = "completed" if details["verification"] in ("playback_progress_verified", "feed_verified") else "blocked"
                if details["verification"] in ("public_login", "public_verification", "payment_required",
                                              "browser_unavailable"):
                    ask(self.db, s, activity, details["verification"], operation="discover")
                _change(row, status, **details, finished_at=now())
            elif code:
                if practice_guard and method and method.get("source"):
                    software_skills.demote(self.db, s, s.get(Record, method["source"][0]), "failed")
                # The queue creates its own card with the final task revision.
                # Never attach a new task to a previous, possibly refused request.
                if task_owned and not uncertain:
                    message = help_text(activity, code)
                else:
                    message = ask(
                        self.db, s, activity, "outcome_unknown" if uncertain else code,
                        source=source if code == "home_source_unavailable" else "",
                        operation=("discover" if activity == "video" and view(row).get("autonomous")
                                   and code in ("application_outside_allowlist", "source_host_not_allowed") and not source
                                   and view(row).get("action") == "explore" else view(row).get("action", "")),
                        application=application,
                    )
                diagnostic = {}
                if (
                    code == "unsafe_focus"
                    and activity in ("music", "video")
                    and isinstance(playback_stage, PlaybackStage)
                ):
                    diagnostic["playback_stage"] = playback_stage.value
                _change(
                    row,
                    "unknown" if uncertain else "blocked",
                    summary=message,
                    verification=code,
                    finished_at=now(),
                    **diagnostic,
                )
            else:
                if reading:
                    info = home_library.put(
                        self.db,
                        s,
                        book["title"],
                        result["text"],
                        source_key=details["source"],
                        segments=result.get("segments"),
                        kind="read",
                    )
                    details["source_ids"] = [info["id"]]
                if practice_guard:
                    for learned in methods:
                        software_skills.remember(self.db, s, learned, row.id)
                else:
                    _resolve(s, activity, operation=view(row).get("action", ""), application=application)
                _change(row, "completed", **details, finished_at=now())
            self.db.emit(s, "owner", "home.activity_finished", {"id": rid, "status": row.status})
            return _activity(row)

    def _options(self, s, prefs, current, busy, exclude=()):
        from .home_study import has_direction

        contact = {**initiative._prefs(s), "enabled": True}
        if (
            not prefs.autonomous
            or not initiative._locale_allowed(contact, current, s)
            or initiative._occupied(s, current)
        ):
            return []
        from .home_requests import blockers

        blocked = blockers(s).union(exclude)
        if "import" not in home_spaces.policy(s, "life")["tools"] or has_direction(s):
            blocked.add("read")
        if busy or desktop_control.state(s)[0] or initiative._quiet_window(contact, current):
            blocked.update(("douyin", "music", "video"))
        from .home_life import prioritize

        feedback = _feedback(s)
        options = choices(prefs, _automatic_history(s), blocked, feedback, current)
        return prioritize(s, options, current, feedback, prefs) or []

    def run(self, request=None, *, key=None, current=None, guard=None, desktop_steps=None, practice=None):
        live_clock = current is None
        current = current or datetime.now(UTC)
        auto = request is None
        decision = {}
        alternative = None
        if practice:
            if auto or not guard or desktop_steps or request.activity != "desktop" or request.action != "observe":
                fail(409, "desktop_plan_approval_required")
            decision["practice_goal"] = practice["goal"]
            if pair := practice.get("pair"):
                from .desktop_workflow import labels as workflow_labels
                decision["desktop_labels"] = workflow_labels(pair)
        if desktop_steps:
            from .desktop_plan import labels

            if auto or guard is None or not request.requires_desktop():
                fail(409, "desktop_plan_approval_required")
            decision["desktop_labels"] = labels(desktop_steps)
        if auto:
            with self.db.sessions() as session:
                cfg = check_enabled(session)
                desktop_paused, desktop_revision = desktop_control.state(session)
            # Never wait for a desktop subprocess while holding the database writer lock.
            check_idle = (
                cfg.autonomous
                and not desktop_paused
                and cfg.desktop_enabled
                and bool(set(cfg.activities) & {"douyin", "music", "video"})
            )
            busy = (
                check_idle
                and resources(self.storage.root)["gui"]
                and MacBridge(self).status()["home_actions"]
                and not desktop_idle()
            )
            with self.db.sessions() as session:
                options = self._options(session, cfg, current, busy)
                recent = _history(session, 3)
            from . import resource_plan

            preference = home_intent.prefer(self.db, cfg, options, recent)
            inventory = (self._sources() if any(a.activity in resource_plan.SHELF for _, a, _ in options)
                         else {})
            if live_clock:
                current = datetime.now(UTC)
        with self.db.tx() as s:
            if auto:
                from .home_tasks import busy as task_busy

                if not host_active(s) or task_busy(s, current):
                    return None
            prefs = check_enabled(s)
            lesson = (practice or {}).get("lesson")
            if guard is not None:
                task = guard(s)
                if practice and (not isinstance(task, Record) or view(task).get("practice") != practice
                                 or view(task)["application"] != request.application):
                    fail(409, "desktop_plan_approval_required")
                if request.action == "observe" and isinstance(task, Record) and task.kind == "home_task":
                    decision["desktop_topic"] = view(task).get("desktop_topic")
            if key:
                # Preserve replay keys issued by V6 for unchanged action bodies.
                payload = request.model_dump(exclude={"post_id", "count"})
                if request.action == "browse":
                    payload.update(post_id=request.post_id, count=request.count)
                body = {"op": "home.action", "request": payload}
                if desktop_steps:
                    body["desktop_steps"] = desktop_steps
                replay = self.replay(s, key, body)
                if replay:
                    return _activity(self.get(s, replay["id"], "home_activity"))
            if _stale(s, self.db, current):
                if auto:
                    return None
                fail(409, "home_busy")
            history = _history(s)
            if auto:
                # Selections are revalidated under the writer lock after the model returns.
                changed = desktop_control.state(s)[1] != desktop_revision
                eligible = self._options(s, prefs, current, busy or changed)
                if cfg.revision != prefs.revision or not eligible:
                    return None
                _, request, reason = eligible[0]
                decision = {"decided_by": "interests"}
                from . import outlook

                direction = outlook.preference(s, prefs, eligible, current)
                if direction:
                    request, reason = direction
                    decision = {"decided_by": "outlook"}
                elif preference and options == eligible and recent == history[:3]:
                    for _, candidate, explanation in eligible:
                        if candidate.activity == preference["activity"]:
                            request, reason = candidate, explanation
                            decision = {"decided_by": "local_model", "wish": preference["wish"]}
                            break
                if request.activity in resource_plan.SHELF:
                    if not any(a.activity == request.activity for _, a, _ in options):
                        return None
                    missing = request.activity not in resource_plan.available(s, inventory)
                    if missing:
                        alternative = resource_plan.alternative(self.db, s, prefs, request.activity, current, inventory)
                    fallback = None if alternative else resource_plan.select_idle(
                        s, prefs, request, inventory,
                        lambda missing: self._options(s, prefs, current, busy or changed, missing))
                    if missing and not alternative and not fallback:
                        reading = next(((r, why) for _, r, why in eligible if r.activity == "read"), None)
                        if reading:
                            alternative = resource_plan.other_reading(s, prefs, request.activity, {"read"})
                            if alternative:
                                request, reason = reading
                        if not alternative and resource_plan.flexible(prefs):
                            return None
                    if alternative:
                        decision = {"decided_by": "resources", "resource_plan": alternative["resource_plan"]}
                    elif fallback:
                        request, reason, plan = fallback
                        decision = {"decided_by": "resources", "resource_plan": plan}
                    else:
                        decision["resource_plan"] = resource_plan.observation(
                            s, prefs, request.activity, request.activity, [])
                if request.activity in ("game", "douyin") and "resource_plan" not in decision:
                    decision["resource_plan"] = resource_plan.observation(
                        s, prefs, request.activity, request.activity, [])
            else:
                if lesson:
                    from .skill_growth import PHASES
                    reason = PHASES[lesson["phase"]]
                    decision.update(desktop_lesson=lesson["phase"], resource_plan=lesson["plan"])
                else:
                    reason = "主人本次指定"
            if (
                request.activity not in prefs.activities
                or request.requires_desktop()
                and not prefs.desktop_enabled
            ):
                fail(403, "home_activity_denied")
            if request.activity == "read" and not request.requires_desktop():
                home_spaces.require_tool(s, "life", "import")
            if request.requires_desktop():
                decision["desktop_revision"] = desktop_control.require_available(s)
                decision["desktop_started_at"] = now()
            row = self.db.add(
                s,
                "owner",
                "home_activity",
                dict(
                    activity=request.activity,
                    action=request.action,
                    autonomous=auto or bool(lesson),
                    reason=reason,
                    **decision,
                ),
                "running",
            )
            row.created_at = lesson["plan"]["observed_at"] if lesson else current.isoformat()
            rid = row.id
            if key:
                self.remember_result(s, key, body, {"id": rid})
        playback_stage = None
        try:
            self._live(rid, prefs.revision)
            options = {"desktop_steps": desktop_steps} if desktop_steps else {}
            if practice:
                from . import software_skills
                details = software_skills.perform(self, rid, prefs, guard, request.application, practice)
                return self._finish(rid, prefs.revision, details, details.pop("_blocked", None),
                                    application=request.application, task_owned=True, practice_guard=guard)
            if alternative:
                details = self._alternative(rid, prefs, alternative)
            else:
                details = self._perform(request, rid, prefs, history, auto, guard, **options)
                if auto and request.activity in ("game", "douyin"):
                    plan = decision["resource_plan"]
                    plan["attempts"].append(dict(method="内置游戏" if request.activity == "game" else "浏览器",
                                                 result=details.get("verification", "unverified")))
                    details["resource_plan"] = plan
            return self._finish(rid, prefs.revision, details, None, application=request.application)
        except HTTPException as error:
            code = error.detail
            if code == "focus_mismatch" and (auto or guard is not None) and not desktop_idle():
                code = "desktop_interrupted"
            if isinstance(error, PlaybackFocusError) and error.status_code == 409:
                playback_stage = error.stage
        except ValueError as error:
            code = (
                str(error)
                if str(error) in ("home_source_unavailable", "home_source_too_large")
                else "home_source_unavailable"
            )
        except Exception as error:  # noqa: BLE001 - Never replay an unverified desktop side effect.
            logging.getLogger(__name__).warning("Home action interrupted: %s", type(error).__name__)
            code = "outcome_unknown"
        return self._finish(
            rid, prefs.revision, {}, code, playback_stage=playback_stage, source=request.source,
            application=request.application, task_owned=guard is not None,
        )

    def tick(self, current=None):
        with self.db.sessions() as s:
            prefs, host = preferences(s)
            if not prefs.enabled or host != machine_id():
                return None
        from .home_tasks import busy
        from .home_tasks import tick as process_task
        from .home_wiki import refresh_due

        try:
            if prefs.autonomous:
                from .home_requests import check_due

                check_due(self)
            result = process_task(self, current=current)
            if result is None:
                with self.db.sessions() as s:
                    if busy(s, current):
                        return None
                result = refresh_due(self, current)
            if result is None and prefs.auto_learn and prefs.autonomous:
                from .home_explore import explore_next
                from .home_learning import review_due
                from .home_study import has_direction, study_tick

                result = review_due(self, current) or study_tick(self, current)
                if result is None:
                    with self.db.sessions() as s:
                        directed = has_direction(s, "life")
                    if not directed:
                        from . import skill_growth
                        result = skill_growth.tick(self, current)
                    if not directed and result is None:
                        from . import outlook

                        result = outlook.read_due(self.db, current) or explore_next(self, current=current)
            if result is None:
                result = self.run(current=current)
        except HTTPException as exc:
            if exc.detail not in ("home_disabled", "home_machine_changed"):
                raise
            return None
        with self.db.sessions() as s:
            if not host_active(s):
                return result
        try:
            self.storage.sync(self.db)
        except OSError as error:
            logging.getLogger(__name__).warning("Home view sync failed: %s", type(error).__name__)
        return result
