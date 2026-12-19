"""Owner-only ephemeral observations. No chat turns, model prompts, events or inbox rows."""
from datetime import timedelta
from typing import Literal

from fastapi import Depends, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import initiative, live_priority, world
from .contact_availability import busy_until

Trend = Literal["shorterSleep", "higherResting", "lowerVariability", "moreExertion", "lessMovement"]


class HealthSignals(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    trends: list[Trend] = Field(max_length=5)
    coverage: Literal["partial", "sufficient", "stale"]
    preference: Literal["quiet", "gentle", "brief"]

    @field_validator("trends")
    @classmethod
    def unique(cls, trends):
        if len(set(trends)) != len(trends):
            raise ValueError("duplicate signal")
        return trends


class HealthPlan(BaseModel):
    decision: Literal["hold", "verify", "reflect"]
    reason: Literal["insufficient", "stable", "preference", "busy", "paused", "single", "combined", "mixed"]
    focus: Trend | None = None


def availability(db):
    if live_priority.busy(db):
        return "busy"
    _, pause = initiative.contact_status(db)
    if pause:
        return "paused"
    with db.sessions() as session:
        return "busy" if busy_until(session, world.clock()) else None


def plan(db, signals):
    if signals.preference == "quiet":
        return HealthPlan(decision="hold", reason="preference")
    if signals.coverage != "sufficient":
        return HealthPlan(decision="hold", reason="insufficient")
    if not signals.trends:
        return HealthPlan(decision="hold", reason="stable")
    if pause := availability(db):
        return HealthPlan(decision="hold", reason=pause)

    # One phone is one source. Its signals cannot independently corroborate
    # each other. Conflicting activity interpretations call for a question.
    now = world.clock()
    reports = []
    for trend in signals.trends:
        axis = "activity" if trend in ("moreExertion", "lessMovement") else trend
        reports.append(dict(id=trend, subject="owner", predicate=axis, value=trend,
                            basis="observation", source_ids=["local"], source_eligible=True,
                            created_at=now.isoformat(), valid_to=(now + timedelta(minutes=5)).isoformat()))
    assessed = world.assess_observations(reports, {"local": (None, "phone", None)}, now)
    if any(row["assessment"] == "disputed" for row in assessed):
        return HealthPlan(decision="verify", reason="mixed")
    focus = signals.trends[0]
    combined = len(assessed) > 1 and signals.preference != "brief"
    return HealthPlan(decision="reflect", reason="combined" if combined else "single", focus=focus)


def register(api, db, owner):
    @api.post("/cognition/health/plan", dependencies=[Depends(owner)], response_model=HealthPlan)
    def health_plan(payload: HealthSignals, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return plan(db, payload)
