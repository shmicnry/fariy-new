from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from . import initiative, initiative_push


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_mode: Literal["limited", "adaptive"] | None = None
    quiet_mode: Literal["fixed", "adaptive", "off"] | None = None
    enabled: bool | None = None
    reflection_enabled: bool | None = None
    share_experiences: bool | None = None
    quiet_start: str | None = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_end: str | None = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    daily_limit: int | None = Field(None, ge=0, le=3)
    weekly_limit: int | None = Field(None, ge=0, le=21)


class Installation(BaseModel):
    device_id: UUID
    scheduled: dict[UUID, AwareDatetime] | None = Field(None, max_length=512)
    token: str = Field(pattern=r"^(?:[a-fA-F0-9]{2}){16,100}$")
    environment: Literal["production", "sandbox"]


def contact_routes(db, owner):
    router = APIRouter(prefix="/initiative", dependencies=[Depends(owner)])

    @router.get("/messages")
    def messages(limit: int = Query(20, ge=1, le=100)):
        fields = ("turn_id", "session_id", "source_turn_id", "source_id", "trigger", "reason", "created_at")
        return [
            {"id": item["turn_id"], **{key: item[key] for key in fields},
             **({"help_id": item["source_id"]} if item["trigger"] == "home_help" else {})}
            for item in initiative.feed(db, limit)
        ]

    @router.get("/preferences")
    def preferences():
        return initiative.preferences(db)

    @router.patch("/preferences")
    def update(body: Preferences):
        return initiative.set_preferences(db, **body.model_dump(exclude_none=True))

    @router.post("/snooze")
    def snooze():
        initiative.snooze_today(db)
        return {"snoozed": True}

    @router.put("/devices")
    def register(body: Installation):
        initiative_push.register(db, str(body.device_id), body.environment, body.token.lower(),
                                 body.model_dump(mode="json")["scheduled"])
        return {"registered": True}

    @router.delete("/devices/{device_id}")
    def unregister(device_id: UUID):
        initiative_push.unregister(db, str(device_id))
        return {"registered": False}

    return router
