"""Deterministic autonomy queue and budget ledger; no external browsing or generation."""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB

from .service import Service, fail
from . import world
from .store import Record, view


def _reserved_seconds(data):
    return 60 * max(0, int(data.get("reserved_minutes", data.get("estimated_minutes", 0))))


class AutonomyService(Service):
    @staticmethod
    def _timezone():
        configured = os.getenv("FAIRY_DAY_TIMEZONE", "").strip()
        if configured:
            try:
                return ZoneInfo(configured)
            except (KeyError, ValueError):
                pass
        return datetime.now().astimezone().tzinfo or timezone.utc

    @classmethod
    def _today(cls):
        return datetime.now(cls._timezone()).date()

    @staticmethod
    def _timestamp(value):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _is_today(cls, value):
        if not value:
            return False
        try:
            return cls._timestamp(value).astimezone(
                cls._timezone()
            ).date() == cls._today()
        except (TypeError, ValueError):
            return False

    @classmethod
    def _elapsed_seconds(cls, record, data, reference=None):
        seconds = max(0, int(data.get("spent_seconds", 0)))
        if record.status == "active" and data.get("active_since"):
            current = reference or datetime.now(timezone.utc)
            try:
                elapsed = current - cls._timestamp(data["active_since"])
                seconds += max(0, int(elapsed.total_seconds()))
            except (TypeError, ValueError):
                pass
        reserved = _reserved_seconds(data)
        return min(seconds, reserved) if reserved else seconds

    @classmethod
    def _summary_view(cls, record):
        data = view(record)
        elapsed = cls._elapsed_seconds(record, data)
        data.update(spent_seconds=elapsed, actual_minutes=math.ceil(elapsed / 60))
        return data

    def _settle(self, record):
        data = json.loads(record.payload)
        data["spent_seconds"] = self._elapsed_seconds(record, data)
        data["active_since"] = None
        record.revision += 1
        return data

    def _config(self, session):
        rows = [row for row in self.rows(session, "config") if row.status == "active"]
        if not rows:
            return {}
        return json.loads(rows[0].payload)

    def _goal_rows(self, session):
        return [
            row
            for row in self.rows(session, "goal")
            if row.status not in ("deleted", "invalidated")
        ]

    def _usage(self, session):
        accepted = [
            row
            for row in self.rows(session, "autonomy_candidate")
            if json.loads(row.payload).get("status") == "accepted"
            and self._is_today(json.loads(row.payload).get("accepted_at"))
        ]
        used_seconds = 0
        reserved_seconds = 0
        for goal in self._goal_rows(session):
            data = json.loads(goal.payload)
            spent = self._elapsed_seconds(goal, data)
            is_open = goal.status in ("planned", "active", "paused")
            finished_today = self._is_today(
                data.get("completed_at") or data.get("cancelled_at")
            )
            if not is_open and not finished_today:
                continue
            used_seconds += spent
            if is_open:
                reserved = _reserved_seconds(data)
                held = max(0, reserved - spent)
                used_seconds += held
                reserved_seconds += held
        return used_seconds, reserved_seconds, len(accepted)

    def validate_config(self, data):
        if not data.get("autonomy_enabled", False):
            return
        with self.db.sessions() as session:
            used_seconds, _, _ = self._usage(session)
        if used_seconds > int(data.get("autonomy_daily_minutes", 30)) * 60:
            fail(409, "autonomy_budget_below_committed_usage")

    def budget(self, session=None):
        if session is None:
            with self.db.sessions() as owned:
                return self.budget(owned)
        config = self._config(session)
        day = self._today()
        if not config.get("autonomy_enabled", False):
            return {
                "enabled": False,
                "daily_minutes": config.get("autonomy_daily_minutes", 30),
                "used_minutes": 0,
                "used_seconds": 0,
                "reserved_seconds": 0,
                "remaining_minutes": 0,
                "remaining_seconds": 0,
                "daily_items": config.get("autonomy_daily_items", 10),
                "used_items": 0,
                "remaining_items": 0,
                "timezone": str(self._timezone()),
                "day": day.isoformat(),
            }
        used_seconds, reserved_seconds, accepted_count = self._usage(session)
        daily_minutes = config.get("autonomy_daily_minutes", 30)
        daily_items = config.get("autonomy_daily_items", 10)
        daily_seconds = daily_minutes * 60
        return {
            "enabled": True,
            "daily_minutes": daily_minutes,
            "used_minutes": math.ceil(used_seconds / 60),
            "used_seconds": used_seconds,
            "reserved_seconds": reserved_seconds,
            "remaining_minutes": max(
                0, math.ceil((daily_seconds - used_seconds) / 60)
            ),
            "remaining_seconds": max(0, daily_seconds - used_seconds),
            "daily_items": daily_items,
            "used_items": accepted_count,
            "remaining_items": max(0, daily_items - accepted_count),
            "timezone": str(self._timezone()),
            "day": day.isoformat(),
        }

    def goals(self):
        with self.db.sessions() as session:
            return [self._summary_view(goal) for goal in reversed(self._goal_rows(session))]

    def enforce_budget(self):
        now = datetime.now(timezone.utc)
        stopped = []
        with self.db.tx() as session:
            for goal in self._goal_rows(session):
                if goal.status != "active":
                    continue
                data = json.loads(goal.payload)
                reserved = _reserved_seconds(data)
                if self._elapsed_seconds(goal, data, now) < reserved:
                    continue
                data["spent_seconds"] = reserved
                data.update(
                    active_since=None,
                    pause_reason="budget_exhausted",
                    paused_at=now.isoformat(),
                )
                goal.status = "paused"
                goal.revision += 1
                goal.payload = json.dumps(data)
                stopped.append(goal.id)
                self.db.emit(
                    session,
                    "owner",
                    "autonomy.goal_paused",
                    {
                        "id": goal.id,
                        "reason": "budget_exhausted",
                    },
                )
        return stopped

    def _goal(self, session, id, revision):
        goal = self.get(session, id, "goal")
        if goal.status in ("deleted", "invalidated") or goal.revision != revision:
            fail(409, "goal_revision_conflict")
        return goal

    def _check_conflict(self, session, candidate):
        if candidate.get("type") == "world_conflict" and not any(
                candidate["dedupe_key"] == key for key, _, _ in world.conflicts(session, self)):
            fail(409, "world_conflict_stale")

    def start(self, id, revision):
        with self.db.tx() as session:
            goal = self._goal(session, id, revision)
            if goal.status not in ("planned", "paused"):
                fail(409, "goal_not_startable")
            data = json.loads(goal.payload)
            if candidate_id := data.get("candidate_id"):
                self._check_conflict(session, view(self.get(session, candidate_id, "autonomy_candidate")))
            reserved = _reserved_seconds(data)
            if reserved and self._elapsed_seconds(goal, data) >= reserved:
                fail(409, "goal_budget_exhausted")
            data.update(
                active_since=datetime.now(timezone.utc).isoformat(),
                started_at=data.get("started_at")
                or datetime.now(timezone.utc).isoformat(),
                pause_reason=None,
            )
            goal.status = "active"
            goal.revision += 1
            goal.payload = json.dumps(data)
            self.db.emit(
                session,
                "owner",
                "autonomy.goal_started",
                {"id": goal.id},
            )
            return self._summary_view(goal)

    def pause(self, id, revision):
        with self.db.tx() as session:
            goal = self._goal(session, id, revision)
            if goal.status != "active":
                fail(409, "goal_not_active")
            data = self._settle(goal)
            data.update(
                paused_at=datetime.now(timezone.utc).isoformat(),
                pause_reason="owner_paused",
            )
            goal.status = "paused"
            goal.payload = json.dumps(data)
            self.db.emit(
                session,
                "owner",
                "autonomy.goal_paused",
                {"id": goal.id, "reason": "owner_paused"},
            )
            return self._summary_view(goal)

    def complete(self, id, revision, summary):
        if not summary.strip():
            fail(422, "goal_summary_required")
        with self.db.tx() as session:
            goal = self._goal(session, id, revision)
            if goal.status not in ("active", "paused"):
                fail(409, "goal_not_completable")
            data = self._settle(goal)
            data.update(
                summary=summary,
                completed_at=datetime.now(timezone.utc).isoformat(),
                verification="owner_reported",
            )
            goal.status = "completed"
            goal.payload = json.dumps(data)
            self.db.emit(
                session,
                "owner",
                "autonomy.goal_completed",
                {"id": goal.id},
            )
            return self._summary_view(goal)

    def cancel(self, id, revision):
        with self.db.tx() as session:
            goal = self._goal(session, id, revision)
            if goal.status not in ("planned", "active", "paused"):
                fail(409, "goal_not_cancellable")
            if goal.status == "active":
                data = self._settle(goal)
            else:
                data = json.loads(goal.payload)
                goal.revision += 1
            data.update(
                cancelled_at=datetime.now(timezone.utc).isoformat(),
                cancellation_reason="owner_cancelled",
            )
            goal.status = "cancelled"
            goal.payload = json.dumps(data)
            self.db.emit(
                session,
                "owner",
                "autonomy.goal_cancelled",
                {"id": goal.id},
            )
            return self._summary_view(goal)

    @staticmethod
    def _latest_quiz_runs(session, quiz_id=None, mode=None):
        # An older, slower run cannot displace a newer completed run.
        payload = cast(Record.payload, JSONB)
        quiz = payload["quiz_id"].astext
        book = payload["mode"].astext
        position = func.row_number().over(
            partition_by=[quiz, book], order_by=[Record.created_at.desc(), Record.id.desc()]
        ).label("position")
        query = select(Record.id, position).where(
            Record.scope == "owner", Record.kind == "assessment_attempt",
            Record.status == "completed",
        )
        if quiz_id is not None:
            query = query.where(quiz == quiz_id, book == mode)
        ranked = query.subquery()
        return session.scalars(select(Record).join(ranked, Record.id == ranked.c.id)
                               .where(ranked.c.position == 1).order_by(Record.created_at, Record.id))

    def _quiz_review(self, session, run):
        data = json.loads(run.payload)
        missed = [item["question_id"] for item in data.get("outcomes", [])
                  if item.get("correct") is False]
        if not missed or data.get("scoring") != "deterministic_exact_choice":
            return None
        quiz = session.get(Record, data["quiz_id"])
        if not quiz or quiz.kind != "quiz" or quiz.scope != "owner" or quiz.status != "active":
            return None
        definition = json.loads(quiz.payload)
        refs = definition.get("source_ids", [])
        if not refs or set(data["source_ids"]) != {*refs, quiz.id}:
            return None
        for ref in refs:
            source = session.get(Record, ref)
            if not source or source.scope != "owner" or source.kind != "material" or not self.source_eligible(source):
                return None
        positions = [str(index) for index, question in enumerate(definition["questions"], 1)
                     if question["question_id"] in missed]
        if len(positions) != len(missed):
            return None
        label = "开卷" if data["mode"] == "open_book" else "闭卷"
        return {
            "type": "quiz_review", "origin": "quiz_mistake", "status": "proposed",
            "dedupe_key": "quiz_review:" + run.id,
            "title": "复习错题：" + definition["title"],
            "reason": f"最近一次{label}作答答对 {data['correct_count']} / {data['total']} 道。",
            "question": "请对照引用材料，核对第 " + "、".join(positions) + " 题的错误选项。",
            "success_condition": f"结合原文说明错因，再按{label}模式重做这份测验，核对逐题结果。",
            "estimated_minutes": 10, "mode": data["mode"],
            "missed_question_ids": missed, "quiz_id": quiz.id, "attempt_id": run.id,
            "source_ids": [*refs, quiz.id, run.id],
        }

    def _proposals(self, session):
        for run in self._latest_quiz_runs(session):
            if proposal := self._quiz_review(session, run):
                yield proposal
        for course in self.rows(session, "course"):
            data = json.loads(course.payload)
            if course.status == "active" and data.get("stage") == "needs_practice":
                yield {
                    "type": "learning", "origin": "learning_gap", "dedupe_key": "course:" + course.id,
                    "title": "继续练习：" + data["title"],
                    "reason": "最近练习未通过或来源需要重新验证",
                    "question": data.get("assessment", {}).get("evidence", "请补充新的练习与原文依据"),
                    "estimated_minutes": 15, "source_ids": data["source_ids"] + [course.id],
                }
        for key, ids, data in world.conflicts(session, self):
            yield {
                "type": "world_conflict", "origin": "world_conflict", "dedupe_key": key,
                "title": "核对冲突：" + "/".join(filter(None, world.scope(data))),
                "reason": "存在来源不同的相反主张",
                "question": "请复核各来源，并把未解决的分歧保留为不确定性",
                "estimated_minutes": 20, "source_ids": ids,
            }
        config = self._config(session)
        allowed_hosts = config.get("source_allowed_hosts", [])
        if config.get("autonomy_topic_enabled") and allowed_hosts:
            for topic in config.get("autonomy_topics", []):
                yield {
                    "type": "topic", "origin": "owner_topic", "dedupe_key": "topic:" + topic,
                    "title": "自主选题：" + topic,
                    "reason": "所有者登记的主题，仅允许在允许的来源域名内学习",
                    "question": "在允许域名内导入至少一个来源，并完成有原文依据的练习或主张",
                    "estimated_minutes": 20, "source_ids": [], "allowed_hosts": allowed_hosts,
                    "success_condition": "在允许域名内导入来源并完成有原文依据的练习或主张，记录验证结果",
                }

    def refresh(self):
        created = []
        with self.db.tx() as session:
            candidates = [(row, json.loads(row.payload))
                          for row in self.rows(session, "autonomy_candidate") if row.status == "active"]
            existing = {data.get("dedupe_key") for _, data in candidates if data.get("status") != "superseded"}
            available = set()
            for proposal in self._proposals(session):
                key = proposal["dedupe_key"]
                available.add(key)
                if key in existing:
                    continue
                existing.add(key)
                proposal["status"] = "proposed"
                row = self.db.add(session, "owner", "autonomy_candidate", proposal)
                created.append(view(row))
                self.db.emit(session, "owner", "autonomy.candidate_created", {"id": row.id, "type": proposal["type"]})
            for row, data in candidates:
                if (data.get("type") in ("quiz_review", "world_conflict") and data.get("status") == "proposed"
                        and data["dedupe_key"] not in available):
                    data["status"] = "superseded"
                    row.revision += 1
                    row.payload = json.dumps(data)
                    self.db.emit(session, "owner", "autonomy.candidate_superseded", {"id": row.id})
        return created

    def _proposed(self, session, candidate_id, revision):
        row = self.get(session, candidate_id, "autonomy_candidate")
        data = json.loads(row.payload)
        if row.status != "active" or row.revision != revision:
            fail(409, "candidate_already_changed")
        if data["status"] != "proposed":
            fail(409, "candidate_not_proposed")
        return row, data

    def accept(self, candidate_id, revision):
        with self.db.tx() as session:
            row, data = self._proposed(session, candidate_id, revision)
            config = self._config(session)
            if not config.get("autonomy_enabled", False):
                fail(409, "autonomy_disabled")
            self._check_conflict(session, data)
            if data["type"] == "quiz_review":
                run = self._latest_quiz_runs(session, data["quiz_id"], data["mode"]).first()
                if not run or run.id != data["attempt_id"] or not self._quiz_review(session, run):
                    fail(409, "quiz_review_stale")
            budget = self.budget(session)
            if (
                data["estimated_minutes"] > budget["remaining_minutes"]
                or budget["remaining_items"] <= 0
            ):
                fail(409, "autonomy_budget_exhausted")
            data["status"] = "accepted"
            data["accepted_at"] = datetime.now(timezone.utc).isoformat()
            row.payload = json.dumps(data)
            row.revision += 1
            goal = self.db.add(
                session,
                "owner",
                "goal",
                {
                    "candidate_id": candidate_id,
                    "title": data["title"],
                    "reason": data["reason"],
                    "success_condition": data.get(
                        "success_condition", "完成有来源的学习或冲突核对，并记录验证结果"
                    ),
                    "allowed_hosts": data.get("allowed_hosts", []),
                    "estimated_minutes": data["estimated_minutes"],
                    "reserved_minutes": data["estimated_minutes"],
                    "spent_seconds": 0,
                    "active_since": None,
                    "source_ids": data["source_ids"],
                },
                "planned",
            )
            self.db.emit(
                session,
                "owner",
                "autonomy.candidate_accepted",
                {"id": candidate_id, "goal_id": goal.id},
            )
            return {
                "candidate": view(row),
                "goal": view(goal),
                "budget": self.budget(session),
            }

    def dismiss(self, candidate_id, revision):
        with self.db.tx() as session:
            row, data = self._proposed(session, candidate_id, revision)
            data["status"] = "dismissed"
            row.payload = json.dumps(data)
            row.revision += 1
            self.db.emit(
                session,
                "owner",
                "autonomy.candidate_dismissed",
                {"id": candidate_id},
            )
            return view(row)
