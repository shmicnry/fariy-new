"""Explicit, owner-confirmed imports from course materials to a single home space."""

import json
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from . import home_library, home_spaces
from .document_extract import MAX_TEXT
from .home import check_enabled
from .home_routes import private
from .service import Service, fail
from .store import Record


class CourseImport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    space: home_spaces.Space
    revision: int = Field(ge=1)
    source_version: int = Field(ge=1)
    home_revision: int = Field(ge=1)
    space_revision: int = Field(ge=0)
    restore_id: str | None = Field(default=None, min_length=1, max_length=64)
    confirmed: bool


def _key(rid):
    return "course:" + rid


def revoke_material(s, rid):
    """Withdraw any home copies while the caller holds the owner lock."""
    copies = s.scalars(select(Record).where(
        Record.scope == "owner", Record.kind == "home_knowledge", Record.status == "active",
        text("payload::jsonb->>'source_key' = :course_key").bindparams(course_key=_key(rid)),
    )).all()
    for copy in copies:
        home_library.revoke(s, copy)
        s.info["sync_home_views"] = True


def _validate_locations(data):
    """File extraction offsets must cover the original text, in order."""
    extraction = data.get("extraction", {})
    segments = extraction.get("segments", []) if isinstance(extraction, dict) else None
    if not isinstance(segments, list):
        fail(422, "invalid_course_locations")
    content, end = data["text"], 0
    for segment in segments:
        if not isinstance(segment, dict):
            fail(422, "invalid_course_locations")
        start, stop, label = segment.get("start"), segment.get("end"), segment.get("label")
        if (type(start) is not int or type(stop) is not int or not end <= start <= stop <= len(content)
                or not isinstance(label, str) or not label.strip() or content[end:start].strip()):
            fail(422, "invalid_course_locations")
        end = stop
    if segments and content[end:].strip():
        fail(422, "invalid_course_locations")


def _preview(s, service, rid, space):
    household = check_enabled(s)
    policy = home_spaces.policy(s, space)
    if "import" not in policy["tools"]:
        fail(403, "space_tool_disabled")
    source = service.get(s, rid, "material")
    if source.status != "active":
        fail(410, "course_material_withdrawn")
    data = json.loads(source.payload)
    if data.get("quality", {}).get("expires_at"):
        fail(409, "course_material_has_expiry")
    if not service.source_eligible(source):
        fail(409, "source_not_eligible")
    title, content = data.get("title"), data.get("text")
    if (not isinstance(title, str) or not title.strip() or not isinstance(content, str)
            or not content.strip() or len(content) > MAX_TEXT or "\0" in title + content):
        fail(422, "invalid_course_material")
    _validate_locations(data)
    previous = home_library.source_revision(s, space, _key(rid))
    return data, {
        "space": space, "revision": source.revision, "source_version": data.get("source_version", 1),
        "home_revision": household.revision, "space_revision": policy["revision"],
        "restore_id": previous.id if previous and previous.status == "revoked" else None,
    }


def course_routes(home, owner):
    router = APIRouter(prefix="/home", dependencies=[Depends(owner), Depends(private)])
    service = Service(home.db)

    @router.get("/courses/{material_id}")
    def preview(material_id: UUID, space: home_spaces.Space):
        with home.db.sessions() as s:
            _, proposal = _preview(s, service, str(material_id), space)
            return proposal

    @router.post("/courses/{material_id}")
    def collect(material_id: UUID, body: CourseImport):
        if not body.confirmed:
            fail(422, "explicit_confirmation_required")
        rid = str(material_id)
        with home.db.tx() as s:
            data, proposal = _preview(s, service, rid, body.space)
            if body.restore_id != proposal["restore_id"]:
                fail(409, "source_revoked")
            if body.model_dump(exclude={"confirmed"}) != proposal:
                fail(409, "revision_conflict")
            result = home_library.put(
                home.db, s, data["title"], data["text"], source_key=_key(rid),
                kind="course", segments=data.get("extraction", {}).get("segments"),
                restore=body.restore_id is not None, space=body.space,
            )
        home.storage.sync(home.db)
        return result

    return router
