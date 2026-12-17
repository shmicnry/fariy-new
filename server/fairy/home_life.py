"""Owner-only life goals. Receipts stay the single source of truth, including after withdrawal."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, get_args
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from . import home_spaces
from .home import (
    _automatic_history,
    _change,
    _feedback,
    _ratings,
    _rows,
    check_enabled,
    host_active,
    preferences,
)
from .home_policy import Action, LABELS, choices
from .home_storage import SENSITIVE
from .initiative import DATA, ZONE
from .service import fail
from .store import Record, view

Activity = Literal["game", "read", "music", "video", "douyin"]
ACTIVITIES = get_args(Activity)
KIND = "home_life_goal"


def _now():
    return datetime.now(UTC)


class Goal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    space: Literal["life"] = "life"
    activity: Activity
    target_days: int = Field(ge=2, le=30, strict=True)
    title: str = Field(default="", max_length=48)


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


# Use the activity start instant for both the Shanghai calendar day and consent
# windows. An action started before a goal cannot be credited by finishing later.
# Aggregate inside PostgreSQL. No text, file paths, post IDs or screenshots leave it.
_RECEIPTS = """
WITH recent AS (
  SELECT payload::jsonb AS p, status, created_at::timestamptz AS at_time
  FROM records WHERE scope='owner' AND kind='home_activity'
    AND status IN ('completed','blocked')
    AND created_at::timestamptz BETWEEN :start AND :until
), evidence AS (
  SELECT (at_time AT TIME ZONE 'Asia/Shanghai')::date AS day, at_time,
         p->>'activity' AS activity, status, p->>'autonomous'='true' AS autonomous
  FROM recent
  WHERE COALESCE(p->>'space','life')='life'
    AND p->>'activity' IN ('game','read','music','video','douyin')
    AND (status='blocked' OR CASE p->>'activity'
      WHEN 'game' THEN p->>'verification'='game_finished'
      WHEN 'douyin' THEN p->>'verification'='feed_verified'
          AND CASE WHEN jsonb_typeof(p->'post_ids')='array' THEN
            jsonb_array_length(p->'post_ids') BETWEEN 1 AND 5
            AND p->>'requested_count'=jsonb_array_length(p->'post_ids')::text
            AND jsonb_array_length(p->'post_ids')=(
              SELECT count(DISTINCT id) FROM jsonb_array_elements_text(p->'post_ids') AS ids(id)
              WHERE id ~ '^[0-9]{1,32}$'
            )
          ELSE false END
      ELSE
        jsonb_typeof(p->'media'->'start')='number'
        AND jsonb_typeof(p->'media'->'end')='number'
        AND p->'media'->'end' > p->'media'->'start'
        AND CASE WHEN p->>'activity'='read' THEN
            p->>'verification'='text_extracted' AND p->'media'->>'state'='reading'
            AND EXISTS (
              SELECT 1 FROM records k
              WHERE k.id=p->'source_ids'->>0 AND k.scope='owner'
                AND k.kind='home_knowledge' AND k.status='active'
                AND COALESCE(k.payload::jsonb->>'space','life')='life'
                AND k.payload::jsonb->>'sha256'=p->'media'->>'version'
            )
          ELSE p->>'verification'='playback_progress_verified'
             AND p->'media'->>'state'='progress'
        END
    END)
)
"""

_DAILY = text(
    _RECEIPTS
    + """
SELECT day, activity, count(*) FILTER (WHERE status='completed') AS verified,
       count(*) FILTER (WHERE status='blocked') AS blocked
FROM evidence GROUP BY day, activity ORDER BY day DESC, activity LIMIT 150
"""
)

_PROGRESS = text(
    _RECEIPTS
    + """
, eligible AS (
    SELECT DISTINCT activity, day, g.target
    FROM evidence
    JOIN jsonb_to_recordset(CAST(:goals AS jsonb)) AS g(activity text, windows jsonb, target int)
      USING (activity)
    WHERE status='completed' AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(g.windows) AS w
        WHERE at_time >= CAST(w->>0 AS timestamptz)
          AND (w->>1 IS NULL OR at_time < CAST(w->>1 AS timestamptz))
    )
), ordered AS (
    SELECT *, row_number() OVER (PARTITION BY activity ORDER BY day) AS position FROM eligible
)
SELECT activity, day FROM ordered WHERE position <= target ORDER BY day LIMIT 150
"""
)


def _goals(s, rows, current):
    goals = [view(row) for row in rows]
    if not goals:
        return []
    # Five possible activities and one open goal per activity. No title or source
    # material in the query parameters. Return at most 30 dates for each goal.
    windows = [
        {"activity": g["activity"], "windows": g["windows"], "target": g["target_days"]}
        for g in goals
    ]
    bindings = {
        "start": min(datetime.fromisoformat(g["windows"][0][0]) for g in goals),
        "until": current,
        "goals": json.dumps(windows),
    }
    days = {g["activity"]: [] for g in goals}
    for activity, day in s.execute(_PROGRESS, bindings):
        days[activity].append(day.isoformat())
    result = []
    fields = ("id", "revision", "status", "activity", "title", "target_days")
    for goal in goals:
        item = {key: goal[key] for key in fields}
        dates = days[goal["activity"]]
        if len(dates) >= goal["target_days"]:
            item["status"] = "completed"
        result.append(dict(item, progress_days=len(dates), days=dates))
    return result


def _open_goals():
    return _rows(KIND).where(
        Record.status.in_(("active", "paused")), DATA["space"].astext == "life"
    )


def _growth(days, today):
    # Repeating one action 20 times is still a single day of experience.
    weight = sum(28 - (today - day).days for day in days)
    return {"days": len(days), "score": round(100 * weight / sum(range(1, 29)), 1)}


def _state(s, current, feedback):
    today = current.astimezone(ZONE).date()
    start = datetime.combine(today - timedelta(days=29), time.min, ZONE)
    rows = s.execute(_DAILY, {"start": start, "until": current}).all()
    positive = setbacks = 0
    verified = {}
    evidence = {}
    # Each activity contributes at most once a day, independent of file length
    # or retries. Affect fades over 7 days. Habits build over 4 weeks.
    for row in rows:
        age = (today - row.day).days
        weight = max(0, 7 - age)
        if row.verified:
            verified.setdefault(row.day, set()).add(row.activity)
        if weight:
            day = evidence.setdefault(
                row.day,
                {
                    "day": row.day.isoformat(),
                    "points": weight * 2,
                    "verified": [],
                    "blocked": [],
                },
            )
            if row.verified:
                positive += 2 * weight
                day["verified"].append(row.activity)
            if row.blocked:
                setbacks += 2 * weight
                day["blocked"].append(row.activity)
    days = [day for day in verified if (today - day).days < 28]
    traits = {}
    for name in ACTIVITIES:
        activity_days = [d for d in days if name in verified[d]]
        traits[name] = dict(
            _growth(activity_days, today), feedback=feedback.get(name, 0)
        )
    personality = {
        "persistence": _growth(
            [
                d
                for d in days
                if verified[d].intersection(verified.get(d - timedelta(days=1), ()))
            ],
            today,
        ),
        "variety": _growth([d for d in days if len(verified[d]) > 1], today),
    }
    score = min(100, max(-100, positive - setbacks))
    mood = {
        "score": score,
        "positive": positive,
        "setbacks": setbacks,
        "evidence": list(evidence.values()),
        "label": "兴致高" if score >= 12 else "想歇歇" if score <= -12 else "平和",
    }
    goals = _goals(s, s.scalars(_open_goals().limit(len(ACTIVITIES))), current)
    return {
        "today": today.isoformat(),
        "mood": mood,
        "personality": personality,
        "traits": traits,
        "goals": goals,
    }, rows


def _rank(options, data, day, prefs):
    """Only break close calls already admitted by the owner's policy and cooldown."""
    due = {
        goal["activity"]
        for goal in data["goals"]
        if goal["status"] == "active" and day not in goal["days"]
    }
    ranked = []
    mood = data["mood"]["score"]
    personality = data["personality"]
    # A cooldown can temporarily tie even very different owner ratings.
    # Never infer a preference that bridges a strong explicit rating gap.
    ratings = {
        a.activity: prefs.interests.get(a.activity, 3)
        + data["traits"][a.activity]["feedback"]
        for _, a, _ in options
    }
    highest = max(ratings.values(), default=0)
    for score, action, reason in options:
        name = action.activity
        # A single bad day is not a habit. Retry after recovery, revocation or expiry.
        failed_days = 0
        for event in data["mood"]["evidence"]:
            if name in event["verified"]:
                break
            failed_days += name in event["blocked"]
        if failed_days >= 2 and name not in due:
            continue
        trait = data["traits"][name]
        bonuses = []
        if trait["feedback"] >= 0 and ratings[name] >= highest - 1:
            if name in due:
                bonuses.append(("生活目标", 2))
            if trait["score"] >= 10:
                bonuses.append(("近期习惯", 1))
                if personality["persistence"]["score"] >= 10:
                    bonuses.append(("跨天坚持", 1))
            elif not trait["days"] and personality["variety"]["score"] >= 10:
                bonuses.append(("多尝试不同活动", 1))
            if mood >= 12 and not trait["days"]:
                bonuses.append(("兴致高，尝试近期没做过的活动", 1))
            elif mood <= -12 and not action.requires_desktop():
                bonuses.append(("想歇歇，减少桌面操作", 1))
        for why, bonus in bonuses:
            score += bonus
            reason += f"{why} +{bonus}。"
        ranked.append((score, action, reason))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [item for item in ranked if item[0] >= ranked[0][0] - 1]


def prioritize(s, options, current, feedback, prefs):
    if not options:
        return options
    state, _ = _state(s, current, feedback)
    return _rank(options, state, state["today"], prefs)


def _plan(s, current, data, feedback):
    from .home_study import has_direction

    tomorrow = current.astimezone(ZONE) + timedelta(days=1)
    day = tomorrow.date().isoformat()
    plan = {"day": day, "items": [], "automatic": False}
    if not host_active(s):
        return plan
    prefs, _ = preferences(s)
    plan["automatic"] = prefs.autonomous and prefs.daily_limit > 0
    from .home_requests import blockers

    blocked = blockers(s)
    if "import" not in home_spaces.policy(s, "life")["tools"] or has_direction(s):
        blocked.add("read")
    # This is a suggestion, not an appointment. No reservations, tools or actions.
    options = choices(prefs, _automatic_history(s), blocked, feedback, tomorrow) or []
    plan["items"] = [
        {"activity": action.activity, "reason": reason}
        for _, action, reason in _rank(options, data, day, prefs)[
            : min(3, prefs.daily_limit)
        ]
    ]
    return plan


def _cooldown(db, s, name, current):
    """Only retain the time limit and activity, never the goal or source material."""
    last = s.scalar(_rows("home_goal_decision", "active").where(
        DATA["activity"].astext == name
    ).limit(1))
    limits = dict(until=(current + timedelta(days=28)).isoformat(),
                  day=current.astimezone(ZONE).date().isoformat())
    if last:
        _change(last, "active", **limits)
    else:
        db.add(s, "owner", "home_goal_decision", {"activity": name, **limits})


def _suggestion(s, current, data):
    """Offer at most one candidate. Always recompute under the owner lock on action."""
    if not data["plan"]["automatic"]:
        return None
    opened = {goal["activity"] for goal in data["goals"]}
    for row in s.scalars(_rows("home_goal_decision", "active").limit(len(ACTIVITIES))):
        decision = view(row)
        if decision.get("day") == data["today"]:
            return None
        if current < datetime.fromisoformat(decision["until"]):
            opened.add(decision["activity"])
    history = data["mood"]["evidence"]
    for item in data["plan"]["items"]:
        name = item["activity"]
        if name in opened or data["traits"][name]["feedback"] <= 0:
            continue
        days = [e["day"] for e in history if name in e["verified"]]
        setbacks = sum(name in e["blocked"] for e in history)
        if len(days) < 2 or setbacks >= len(days):
            continue
        rating = s.scalar(_ratings().where(
            DATA["activity"].astext == name
        ).limit(1))
        if not rating or view(rating)["score"] <= 0:
            continue
        target = 3 if len(days) < 4 else 7
        # No content or receipt identifiers are exposed. The digest is for freshness,
        # never authentication. Existing owner-only routes handle access control.
        basis = [data["today"], name, days, setbacks, target, preferences(s)[0].revision,
                 rating.id, rating.revision]
        return {
            "token": hashlib.sha256(json.dumps(basis).encode()).hexdigest(),
            "activity": name, "days": len(days), "target_days": target,
        }
    return None


def _allow(s, activity):
    prefs = check_enabled(s)
    if activity not in prefs.activities or (
        Action(activity=activity).requires_desktop() and not prefs.desktop_enabled
    ):
        fail(403, "home_activity_denied")
    if activity == "read":
        home_spaces.require_tool(s, "life", "import")


def life_routes(home, owner):
    def private(response: Response, space: Literal["life"] = "life"):
        response.headers["Cache-Control"] = "private, no-store"

    db = home.db
    router = APIRouter(
        prefix="/home/life", dependencies=[Depends(owner), Depends(private)]
    )

    @router.get("")
    def overview(day: date | None = None):
        current = _now()
        today = current.astimezone(ZONE).date()
        day = day or today
        if not 0 <= (today - day).days < 30:
            fail(422, "life_day_out_of_range")
        with db.sessions() as s:
            feedback = _feedback(s)
            data, rows = _state(s, current, feedback)
            items = [
                {"activity": r.activity, "verified": r.verified, "blocked": r.blocked}
                for r in rows
                if r.day == day
            ]
            data["review"] = {"day": day.isoformat(), "items": items}
            data["plan"] = _plan(s, current, data, feedback)
            data["suggestion"] = _suggestion(s, current, data)
            return data

    def add_goal(s, body, current):
        _allow(s, body.activity)
        if s.scalar(_open_goals().where(DATA["activity"].astext == body.activity).limit(1)):
            fail(409, "life_goal_exists")
        payload = body.model_dump()
        payload["title"] = body.title or LABELS[body.activity]
        payload["windows"] = [[current.isoformat(), None]]
        row = db.add(s, "owner", KIND, payload)
        row.created_at = current.isoformat()
        db.emit(s, "owner", "home.life_goal_changed", {"id": row.id})
        return _goals(s, [row], current)[0]

    @router.post("/suggestions/{op}")
    def decide(op: Literal["accept", "dismiss"], body: Decision):
        with db.tx() as s:
            check_enabled(s)
            current = _now()
            feedback = _feedback(s)
            data, _ = _state(s, current, feedback)
            data["plan"] = _plan(s, current, data, feedback)
            proposal = _suggestion(s, current, data)
            if not proposal or proposal["token"] != body.token:
                fail(409, "revision_conflict")
            name = proposal["activity"]
            _cooldown(db, s, name, current)
            if op == "dismiss":
                return {"dismissed": True}
            goal = Goal(activity=name, target_days=proposal["target_days"])
            # The receipt which led to this offer cannot also count towards the goal.
            return add_goal(s, goal, current + timedelta(microseconds=1))

    @router.post("/goals")
    def create(body: Goal):
        if not body.title.isprintable() or SENSITIVE.search(body.title):
            fail(422, "life_title_invalid")
        with db.tx() as s:
            return add_goal(s, body, _now())

    @router.post("/goals/{rid}/{op}")
    def change(rid: UUID, op: Literal["pause", "resume", "cancel"], body: Change):
        with db.tx() as s:
            row = home.get(s, str(rid), KIND)
            data = view(row)
            if data.get("space") != "life":
                fail(404, "record_not_found")
            if row.revision != body.revision:
                fail(409, "revision_conflict")
            if row.status not in ("active", "paused"):
                fail(409, "life_goal_closed")
            current = _now()
            if op == "cancel":
                _cooldown(db, s, data["activity"], current)
                _change(row, "cancelled", title="", windows=[])
            else:
                windows = data["windows"]
                if op == "pause" and row.status == "active":
                    windows[-1][1] = current.isoformat()
                    _change(row, "paused", windows=windows)
                elif op == "resume" and row.status == "paused":
                    _allow(s, data["activity"])
                    if len(windows) >= 128:
                        fail(409, "life_windows_full")
                    _change(
                        row, "active", windows=windows + [[current.isoformat(), None]]
                    )
                else:
                    fail(409, "life_goal_transition")
            db.emit(s, "owner", "home.life_goal_changed", {"id": row.id})
            if op == "cancel":
                return {"id": row.id, "status": row.status, "revision": row.revision}
            return _goals(s, [row], current)[0]

    return router
