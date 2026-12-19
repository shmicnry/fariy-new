"""The home API never accepts filesystem paths, executable code or raw input events."""

import http.client
import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import software_skills, desktop_control, home_consent, home_library, home_requests, home_spaces, link_fetch
from .home import HomeService, _change, check_enabled
from .home_policy import Action, HomePreferences
from .home_spaces import Space, require_tool
from .knowledge import KnowledgeService
from .service import fail


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Scoped(Strict):
    space: Space = "life"


class Note(Scoped):
    title: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=256000)


class Article(Scoped):
    title: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=1, max_length=2000)


class Query(Scoped):
    query: str = Field(min_length=1, max_length=500)


class Research(Query):
    mode: Literal["auto", "rag", "wiki", "sag2"] = "auto"
    shared: list[str] = Field(default_factory=list, max_length=8)


class Feedback(Strict):
    score: Literal[-2, -1, 0, 1, 2]


class DesktopRevision(Strict):
    revision: int = Field(ge=0, strict=True)


def private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


def _import_revisions(s, space, source_key=None, *, expected=None, url=None):
    """Check both grants and the original source, including absence or a tombstone."""
    household = check_enabled(s)
    policy = home_spaces.policy(s, space)
    if "import" not in policy["tools"]:
        fail(403, "space_tool_disabled")
    source = home_library.source_revision(s, space, source_key) if source_key else None
    if url is not None:
        source = home_library.article_revision(s, space, url)
    if expected is not None:
        if household.revision != expected[0]:
            fail(409, "home_stopped")
        if policy["revision"] != expected[1]:
            fail(409, "home_space_changed")
        if source != expected[2]:
            fail(
                409,
                "source_revoked" if source and source.status == "revoked" else "revision_conflict",
            )
    return household.revision, policy["revision"], source


class StudyControl(Strict):
    minutes: int | None = Field(default=None,ge=0,le=120,strict=True)
    revision: int = Field(ge=0, strict=True)
    enabled: bool = Field(strict=True)


class RoutineApps(home_requests.Revision):
    scope: Literal["installed_low_risk"]


def home_routes(home: HomeService, owner, key):
    db = home.db
    router = APIRouter(prefix="/home", dependencies=[Depends(owner), Depends(private)])

    @router.get("/status")
    def status():
        return home.status()

    @router.get("/resources")
    def resources(counts_only: bool = False):
        from .resource_plan import report

        return report(home, counts_only)

    @router.get("/software")
    def software():
        return software_skills.report(home)

    @router.put("/software/study")
    def change_study(body: StudyControl):
        from . import skill_growth
        with db.tx() as s:
            return skill_growth.configure(db, s, body.revision, body.enabled, minutes=body.minutes)

    @router.post("/software/lab/{rid}/{operation}")
    def update_exercise(rid: str, operation: Literal["forget", "correct", "retry", "dismiss"], body: home_requests.Revision):
        from . import lab_study
        with db.tx() as s:
            return lab_study.manage(db, s, rid, operation, body.revision)

    @router.put("/software/routine")
    def allow_routine(body: RoutineApps):
        with db.tx() as s:
            return home_consent.enable_routine(db, s, body.revision)

    @router.post("/software/practice")
    def train(body: software_skills.SoftwarePractice, k=Depends(key)):
        return software_skills.submit(home, body, k)

    @router.post("/software/{rid}/{operation}")
    def manage_skill(rid: str, operation: Literal["forget", "correct"], body: home_requests.Revision):
        return software_skills.manage(home, rid, operation, body.revision)

    @router.get("/desktop")
    def desktop():
        with db.sessions() as s:
            return desktop_control.snapshot(s)

    @router.post("/desktop/pause")
    def pause_desktop(body: DesktopRevision):
        with db.tx() as s:
            return desktop_control.change(db, s, True, body.revision)

    @router.post("/desktop/resume")
    def resume_desktop(body: DesktopRevision):
        with db.tx() as s:
            return desktop_control.change(db, s, False, body.revision)

    @router.get("/requests")
    def requests():
        return home_requests.inbox(home)

    @router.post("/requests/{rid}/respond")
    def respond(rid: str, body: home_requests.HelpDecision):
        return home_requests.respond(home, rid, body)

    @router.post("/grants/{rid}/revoke")
    def revoke(rid: str, body: home_requests.Revision):
        with db.tx() as s:
            check_enabled(s)
            home_consent.revoke(db, s, rid, body.revision)
            db.emit(s, "owner", "home.grant_revoked", {"id": rid})
        return {"ok": True}

    @router.get("/spaces/{space}")
    def compartment(space: Space):
        with db.sessions() as s:
            check_enabled(s)
            return {
                **home_spaces.policy(s, space),
                "knowledge": home_library.catalog(s, space),
                "shared": home_spaces.grants(s, space),
                "grants": home_spaces.grants(s, space, outgoing=True),
                "sources": [
                    {"id": k, "kind": v["kind"], "title": v["title"], "size": v["size"]}
                    for k, v in home._sources(space).items()
                ],
            }

    @router.put("/spaces/{space}")
    def configure_space(space: Space, body: home_spaces.Policy):
        with db.tx() as s:
            check_enabled(s)
            return home_spaces.configure(db, s, space, body)

    @router.put("/spaces/{space}/grants/{rid}")
    def share(space: Space, rid: str, body: home_spaces.Grant):
        with db.tx() as s:
            check_enabled(s)
            return home_spaces.grant(db, s, home_library.require_source(s, rid, space), space, body)

    @router.post("/research")
    def investigate(body: Research):
        from .home_gaps import observe
        from .home_research import research

        # Serialize with withdrawals and grant changes for this bounded, local-only read.
        with db.tx() as s:
            check_enabled(s)
            require_tool(s, body.space, "search")
            if body.shared and not set(body.shared) <= {
                r["id"] for r in home_spaces.grants(s, body.space)
            }:
                fail(403, "source_not_shared")
            result = research(s, body.query, space=body.space, mode=body.mode, shared=body.shared)
            observe(home, s, body.query, result, shared=body.shared)
            return result

    @router.put("/preferences")
    def configure(body: HomePreferences):
        return home.configure_home(body)

    action_key = Depends(key)

    @router.post("/actions")
    def start(body: Action, k=action_key):
        return home.run(body, key=k)

    @router.post("/stop")
    def stop():
        return home.stop()

    @router.post("/actions/{rid}/feedback")
    def feedback(rid: str, body: Feedback):
        return home.feedback(rid, body.score)

    @router.post("/help/{rid}/resolve")
    def resolve(rid: str):
        with db.tx() as s:
            check_enabled(s)
            issue = home.get(s, rid, "home_help")
            if issue.status == "active":
                if not home_requests.pending(s, issue) or json.loads(issue.payload).get("task_id"):
                    fail(409, "request_requires_decision")
                _change(issue, "resolved", outcome="已手动关闭，未复检或重试。")
                db.emit(s, "owner", "home.request_changed", {"id": rid, "choice": "handled"})
            return {"id": rid, "status": issue.status}

    @router.post("/sync")
    def sync():
        with db.sessions() as s:
            check_enabled(s)
        return {"counts": home.storage.sync(db)}

    @router.post(
        "/shelf/{kind}",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
                },
            }
        },
    )
    async def upload(
        kind: Literal["read", "music", "video"],
        filename: str,
        request: Request,
        space: Space = "life",
    ):
        with db.sessions() as s:
            initial = _import_revisions(s, space)
        maximum = (8 if kind == "read" else 128) * 1024 * 1024
        buf = bytearray()
        async for chunk in request.stream():
            if len(buf) + len(chunk) > maximum:
                fail(413, "home_source_too_large")
            buf.extend(chunk)

        def save():
            # Reject expired streams before touching disk, then fence the final link
            # against stop or policy updates that occurred during the slow write.
            with db.sessions() as s:
                _import_revisions(s, space, expected=initial)
            try:
                with home.storage.stage_source(kind, filename, bytes(buf), space=space) as publish:
                    with db.tx() as s:
                        _import_revisions(s, space, expected=initial)
                        item = publish()
            except ValueError as exc:
                fail(
                    {"home_source_exists": 409, "home_source_too_large": 413}.get(str(exc), 422),
                    str(exc),
                )
            return {k: item[k] for k in ("kind", "title", "size")}

        return await run_in_threadpool(save)

    @router.post("/knowledge")
    def note(body: Note):
        with db.tx() as s:
            check_enabled(s)
            result = home_library.put(db, s, body.title, body.text, restore=True, space=body.space)
        home.storage.sync(db)
        return result

    @router.post("/knowledge/link")
    def article(body: Article):
        try:
            if link_fetch.validate_url(body.url).query:
                fail(422, "remove_private_query_parameters")
            source_key = home_library.web_key(link_fetch.request_url(body.url))
        except ValueError:
            fail(422, "public_https_url_required")
        # Same host restrictions and bounded fetcher as the course importer. Do not create a course.
        policy = KnowledgeService(db)
        with db.tx() as s:
            initial = _import_revisions(s, body.space, url=body.url)
            policy._require_source_allowed(s, body.url)
        try:
            content = link_fetch.fetch_text(body.url)
        except (OSError, ValueError, http.client.HTTPException):
            fail(422, "public_article_unavailable")
        with db.tx() as s:
            _import_revisions(s, body.space, url=body.url, expected=initial)
            policy._require_source_allowed(s, body.url)
            info = home_library.put(
                db,
                s,
                body.title,
                content,
                source_key=source_key,
                previous_article=initial[2],
                kind="article",
                url=body.url,
                space=body.space,
                restore=True,
            )
        home.storage.sync(db)
        return info

    @router.post("/knowledge/import/{source_id}")
    def ingest(source_id: str, space: Space = "life"):
        from .home_explore import extract_local

        if not re.fullmatch(r"[0-9a-f]{64}", source_id):
            fail(404, "home_source_unavailable")
        with db.tx() as s:
            initial = _import_revisions(s, space, source_id)

        def check_live():
            with db.sessions() as s:
                _import_revisions(s, space, source_id, expected=initial)

        source = home.source(source_id, space=space)
        try:
            # Never hold the owner lock during OCR, transcription or the bounded file re-read.
            result = extract_local(home, source, check_live)
        except ValueError as exc:
            if str(exc) == "home_source_too_large":
                fail(422, "home_source_too_large")
            fail(409, "home_source_unavailable")
        with db.tx() as s:
            _import_revisions(s, space, source_id, expected=initial)
            info = home_library.put(
                db,
                s,
                source["title"],
                result["text"],
                source_key=source_id,
                space=space,
                segments=result.get("segments"),
                partial=result.get("partial"),
                kind=source["kind"],
                restore=True,
            )
        home.storage.sync(db)
        return info

    @router.get("/knowledge/{rid}")
    def read(rid: str, space: Space = "life"):
        with db.sessions() as s:
            check_enabled(s)
            source = home_library.require_source(s, rid, space)
            payload = json.loads(source.payload)
            return {**home_library.summary(source), "text": payload["text"], "url": payload.get("url")}

    @router.delete("/knowledge/{rid}")
    def withdraw(rid: str, space: Space = "life"):
        with db.tx() as s:
            check_enabled(s)
            home_library.withdraw(s, rid, space)
        home.storage.sync(db)
        return {"revoked": rid}

    @router.post("/search")
    def search(body: Query):
        return home.lookup(body.query, space=body.space)

    return router
