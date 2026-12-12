"""The home API never accepts filesystem paths, executable code or raw input events."""

import hashlib
import http.client
import json
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import home_library, home_spaces, link_fetch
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


def private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


def home_routes(home: HomeService, owner, key):
    db = home.db
    router = APIRouter(prefix="/home", dependencies=[Depends(owner), Depends(private)])

    @router.get("/status")
    def status():
        return home.status()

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
        from .home_research import research

        # Serialize with withdrawals and grant changes for this bounded, local-only read.
        with db.tx() as s:
            check_enabled(s)
            require_tool(s, body.space, "search")
            if body.shared and not set(body.shared) <= {
                r["id"] for r in home_spaces.grants(s, body.space)
            }:
                fail(403, "source_not_shared")
            return research(s, body.query, space=body.space, mode=body.mode, shared=body.shared)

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
                _change(issue, "resolved")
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
        def revisions(s):
            household = check_enabled(s)
            space_policy = home_spaces.policy(s, space)
            if "import" not in space_policy["tools"]:
                fail(403, "space_tool_disabled")
            return household.revision, space_policy["revision"]

        with db.sessions() as s:
            initial = revisions(s)
        maximum = (8 if kind == "read" else 128) * 1024 * 1024
        buf = bytearray()
        async for chunk in request.stream():
            if len(buf) + len(chunk) > maximum:
                fail(413, "home_source_too_large")
            buf.extend(chunk)

        def save():
            def recheck(s):
                household, policy = revisions(s)
                if household != initial[0]:
                    fail(409, "home_stopped")
                if policy != initial[1]:
                    fail(409, "home_space_changed")

            # Reject expired streams before touching disk, then fence the final link
            # against stop or policy updates that occurred during the slow write.
            with db.sessions() as s:
                recheck(s)
            try:
                with home.storage.stage_source(kind, filename, bytes(buf), space=space) as publish:
                    with db.tx() as s:
                        recheck(s)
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
        except ValueError:
            fail(422, "public_https_url_required")
        # Same host restrictions and bounded fetcher as the course importer. Do not create a course.
        policy = KnowledgeService(db)
        with db.sessions() as s:
            initial = check_enabled(s)
            require_tool(s, body.space, "import")
            policy._require_source_allowed(s, body.url)
        try:
            content = link_fetch.fetch_text(body.url)
        except (OSError, ValueError, http.client.HTTPException):
            fail(422, "public_article_unavailable")
        with db.tx() as s:
            if check_enabled(s).revision != initial.revision:
                fail(409, "home_stopped")
            policy._require_source_allowed(s, body.url)
            info = home_library.put(
                db,
                s,
                body.title,
                content,
                source_key="web:" + hashlib.sha256(body.url.encode()).hexdigest(),
                kind="article",
                url=body.url,
                space=body.space,
                restore=True,
            )
        home.storage.sync(db)
        return info

    @router.post("/knowledge/import/{source_id}")
    def ingest(source_id: str, space: Space = "life"):
        with db.sessions() as s:
            initial = check_enabled(s)
            require_tool(s, space, "import")
        source = home.source(source_id, space=space)
        try:
            result = home_library.extract_source(home.storage, source)
        except ValueError:
            fail(422, "home_source_unavailable")
        with db.tx() as s:
            if initial.revision != check_enabled(s).revision:
                fail(409, "home_stopped")
            info = home_library.put(
                db,
                s,
                source["title"],
                result["text"],
                source_key=source_id,
                space=space,
                segments=result.get("segments"),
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
            home_library.revoke(s, home_library.require_source(s, rid, space))
        home.storage.sync(db)
        return {"revoked": rid}

    @router.post("/search")
    def search(body: Query):
        return home.lookup(body.query, space=body.space)

    return router
