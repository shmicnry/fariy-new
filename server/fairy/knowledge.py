"""Owner-reviewed source quality, grounded world claims and course evaluation."""

import difflib
import hashlib
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from .learning import LearningService
from .service import fail
from .store import view, now


class KnowledgeService(LearningService):
    @staticmethod
    def source_host_allowed(url, allowed_hosts):
        if not allowed_hosts:
            return True
        host = (urlsplit(url).hostname or "").casefold()
        for pattern in allowed_hosts:
            pattern = pattern.casefold()
            if pattern.startswith("*."):
                base = pattern[2:]
                if host == base or host.endswith("." + base):
                    return True
            elif host == pattern:
                return True
        return False

    def _require_source_allowed(self, session, url):
        configs = [
            row for row in self.rows(session, "config") if row.status == "active"
        ]
        allowed = (
            json.loads(configs[0].payload).get("source_allowed_hosts", [])
            if configs
            else []
        )
        if not self.source_host_allowed(url, allowed):
            fail(403, "source_host_not_allowed")

    @staticmethod
    def diff_summary(old_text, new_text):
        old_lines = old_text.splitlines()[:5000]
        new_lines = new_text.splitlines()[:5000]
        added, removed = [], []
        for line in difflib.ndiff(old_lines, new_lines):
            if line.startswith("+ "):
                added.append(line[2:][:500])
            elif line.startswith("- "):
                removed.append(line[2:][:500])
        return {
            "added_lines": len(added),
            "removed_lines": len(removed),
            "sample_added": added[:3],
            "sample_removed": removed[:3],
            "truncated": len(old_text.splitlines()) > 5000
            or len(new_text.splitlines()) > 5000,
        }

    def _notify_revision(self, s):
        for epoch in self.rows(s, "memory_policy"):
            epoch.revision += 1

    def _revoke_course(self, s, course, reason):
        data = json.loads(course.payload)
        # Blocking an unread or partially read job must not unlock assessment.
        if data.get("stage") in ("queued", "reading"):
            return []
        data.update(
            mastered=False,
            stage="needs_practice",
            steps_verified=min(data.get("steps_verified", 0), 2),
            revocation={"reason": reason, "revoked_at": now()},
        )
        course.payload = json.dumps(data)
        course.revision += 1
        revoked_skills = []
        for skill in self.rows(s, "acquired_skill"):
            skill_data = json.loads(skill.payload)
            if skill.status == "active" and skill_data.get("course_id") == course.id:
                skill.status = "invalidated"
                skill.revision += 1
                skill.payload = json.dumps(
                    {"invalidated_by_course": course.id, "reason": reason}
                )
                revoked_skills.append(skill.id)
        self.db.emit(
            s,
            "owner",
            "learning.mastery_revoked",
            {
                "course_id": course.id,
                "reason": reason,
                "acquired_skill_ids": revoked_skills,
            },
        )
        return revoked_skills

    def _reconcile_course(self, s, course_id):
        course = self.get(s, course_id, "course")
        data = json.loads(course.payload)
        if course.status != "active":
            return course
        sources_valid = all(
            self.source_eligible(self.get(s, source_id))
            for source_id in data["source_ids"]
        )
        reviewed = [
            row
            for row in self.rows(s, "practice")
            if row.status == "active"
            and json.loads(row.payload).get("course_id") == course_id
            and json.loads(row.payload).get("evaluation") != "ungraded"
        ]
        reviewed.sort(key=lambda row: json.loads(row.payload).get("reviewed_at", ""))
        latest_passed = bool(
            reviewed and json.loads(reviewed[-1].payload).get("evaluation") == "passed"
        )
        if not sources_valid:
            self._revoke_course(s, course, "source_not_eligible")
        elif reviewed and not latest_passed and data.get("mastered"):
            self._revoke_course(s, course, "latest_practice_not_passed")
        return self.get(s, course_id, "course")

    def link(self, url, title, key, collector):
        body = {"op": "link.import", "url": url, "title": title}
        with self.db.tx() as s:
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            self._require_source_allowed(s, url)
            reservation = self.db.add(
                s, "owner", "link_import", {"url": url, "title": title}, "pending"
            )
            self.remember_result(s, key, body, view(reservation))
        try:
            content = collector(url)
        except Exception:
            with self.db.tx() as s:
                r = self.get(s, reservation.id)
                if r.status != "pending":
                    return view(r)
                r.status = "failed"
                r.revision += 1
                r.payload = json.dumps({"url": url, "error": "link_collection_failed"})
                self.db.emit(s, "owner", "learning.link_failed", {"id": r.id})
                return view(r)
        with self.db.tx() as s:
            imp = self.get(s, reservation.id, "link_import")
            if imp.status != "pending":
                return view(imp)
            r, course = self._queue_material(s, title, content)
            d = json.loads(r.payload)
            d.update(
                source_type="web_link",
                url=url,
                collected_at=now(),
                quality={"rating": "unreviewed", "reason": "尚未复核"},
            )
            r.payload = json.dumps(d)
            c = json.loads(course.payload)
            c["practice_required"] = True
            course.payload = json.dumps(c)
            course.revision += 1
            imp.status = "completed"
            imp.revision += 1
            imp.payload = json.dumps(
                {"url": url, "material_id": r.id, "course_id": course.id}
            )
            self.db.add(
                s,
                "owner",
                "source_refresh_schedule",
                {
                    "source_id": r.id,
                    "next_check_at": (
                        datetime.now(timezone.utc) + timedelta(hours=24)
                    ).isoformat(),
                    "consecutive_failures": 0,
                    "last_status": "scheduled",
                },
            )
            self.db.emit(s, "owner", "learning.link_imported", {"id": imp.id})
            return view(imp)

    def _move_refresh_schedule(self, session, old_source_id, new_source_id):
        configs = self.rows(session, "config")
        interval = (
            json.loads(configs[0].payload).get("source_refresh_interval_hours", 24)
            if configs
            else 24
        )
        current = datetime.now(timezone.utc)
        has_replacement = any(
            row.status == "active"
            and json.loads(row.payload).get("source_id") == new_source_id
            for row in self.rows(session, "source_refresh_schedule")
        )
        for schedule in self.rows(session, "source_refresh_schedule"):
            payload = json.loads(schedule.payload)
            if (
                schedule.status == "active"
                and payload.get("source_id") == old_source_id
            ):
                payload.update(
                    next_check_at=None,
                    replacement_source_id=new_source_id,
                    last_status="version_created",
                )
                schedule.status = "invalidated"
                schedule.revision += 1
                schedule.payload = json.dumps(payload)
        if not has_replacement:
            self.db.add(
                session,
                "owner",
                "source_refresh_schedule",
                {
                    "source_id": new_source_id,
                    "next_check_at": (
                        current + timedelta(hours=int(interval))
                    ).isoformat(),
                    "consecutive_failures": 0,
                    "last_status": "version_created",
                },
            )

    def refresh_source(self, id, revision, key, collector):
        body = {"op": "source.refresh", "source_id": id, "revision": revision}
        with self.db.tx() as s:
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            source = self.get(s, id, "material")
            data = json.loads(source.payload)
            if (
                source.status != "active"
                or source.revision != revision
                or data.get("source_type") != "web_link"
                or not data.get("url")
            ):
                fail(409, "web_source_not_refreshable")
            self._require_source_allowed(s, data["url"])
            refresh = self.db.add(
                s,
                "owner",
                "source_refresh",
                {
                    "source_id": id,
                    "url": data["url"],
                    "previous_revision": revision,
                    "previous_sha256": hashlib.sha256(
                        data["text"].encode("utf-8")
                    ).hexdigest(),
                },
                "pending",
            )
            self.remember_result(s, key, body, view(refresh))
        try:
            content = collector(data["url"])
            if not isinstance(content, str) or not content.strip() or len(content) > 256000:
                raise ValueError("invalid_collected_text")
        except Exception:
            content = None

        digest = hashlib.sha256(content.encode("utf-8")).hexdigest() if content is not None else None
        changed = content is not None and content != data["text"]
        diff = self.diff_summary(data["text"], content) if changed else None
        with self.db.tx() as s:
            current = self.get(s, refresh.id, "source_refresh")
            if current.status != "pending":
                return view(current)
            source = self.get(s, id, "material")
            payload = json.loads(current.payload)
            error = None
            if content is None:
                error = "source_refresh_fetch_failed"
            elif source.status != "active" or source.revision != revision:
                error = "source_refresh_apply_failed"
            elif changed:
                try:
                    with s.begin_nested():
                        replacement = self._replace_source(s, source, content, diff)
                except Exception:
                    error = "source_refresh_apply_failed"
                else:
                    payload.update(replacement, diff=diff)
            if error:
                payload["error"] = error
                current.status = "failed"
                event = "learning.source_refresh_failed"
            else:
                current.status = "completed"
                payload.update(
                    status="changed" if changed else "unchanged",
                    changed=changed, checked_at=now(), content_sha256=digest,
                )
                event = "learning.source_refreshed" if changed else "learning.source_refresh_unchanged"
            current.revision += 1
            current.payload = json.dumps(payload)
            event_data = {"id": current.id, "source_id": id}
            if "new_source_id" in payload:
                event_data["new_source_id"] = payload["new_source_id"]
            self.db.emit(s, "owner", event, event_data)
            return view(current)

    def _replace_source(self, s, source, content, diff):
        previous = json.loads(source.payload)
        self._invalidate(s, source.id, source.revision)
        new_source, course = self._queue_material(s, previous["title"], content)
        material_data = json.loads(new_source.payload)
        material_data.update(
            source_type="web_link",
            url=previous["url"],
            previous_source_id=source.id,
            source_version=int(previous.get("source_version", 1)) + 1,
            refreshed_at=now(),
            previous_diff=diff,
            quality={"rating": "unreviewed", "reason": "来源已更新，等待复核"},
        )
        new_source.payload = json.dumps(material_data)
        new_source.revision += 1
        course_data = json.loads(course.payload)
        course_data["practice_required"] = True
        course.payload = json.dumps(course_data)
        course.revision += 1
        self._move_refresh_schedule(s, source.id, new_source.id)
        return {"new_source_id": new_source.id, "new_course_id": course.id}

    def source_review(self, id, revision, rating, reason, expires_at):
        if not reason.strip():
            fail(422, "review_reason_required")
        if expires_at:
            try:
                dt = datetime.fromisoformat(expires_at)
                if dt.tzinfo is None:
                    raise ValueError()
            except ValueError:
                fail(422, "expiry_requires_timezone")
        with self.db.tx() as s:
            source = self.get(s, id, "material")
            if source.revision != revision or source.status != "active":
                fail(409, "revision_conflict")
            d = json.loads(source.payload)
            d["quality"] = {
                "rating": rating,
                "reason": reason,
                "reviewed_at": now(),
                "expires_at": expires_at,
                "method": "owner_review",
            }
            source.payload = json.dumps(d)
            source.revision += 1
            self._notify_revision(s)
            from .initiative import revoke_derived
            revoke_derived(self.db, s, [id])
            eligible = self.source_eligible(source)
            if not eligible or expires_at:
                from .home_courses import revoke_material

                revoke_material(s, id)
            for job in self.rows(s, "job"):
                if id in json.loads(job.payload).get(
                    "source_ids", []
                ) and job.status in ("queued", "blocked"):
                    job.status = "queued" if eligible else "blocked"
            if not eligible:
                for course in self.rows(s, "course"):
                    if id in json.loads(course.payload).get("source_ids", []):
                        self._revoke_course(s, course, "source_not_eligible")
            self.db.emit(s, "owner", "source.reviewed", {"id": id, "rating": rating})
            return view(source)

    def claim(self, subject, predicate, value, source_id, quote, key):
        with self.db.tx() as s:
            body = {
                "op": "world.claim",
                "subject": subject,
                "predicate": predicate,
                "value": value,
                "source_id": source_id,
                "quote": quote,
            }
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            source = self.get(s, source_id, "material")
            if not self.source_eligible(source):
                fail(409, "source_not_eligible")
            if quote not in json.loads(source.payload)["text"] or not quote.strip():
                fail(422, "exact_source_quote_required")
            r = self.db.add(
                s,
                "owner",
                "world_claim",
                {
                    "subject": subject,
                    "predicate": predicate,
                    "value": value,
                    "quote": quote,
                    "source_ids": [source_id],
                    "verification": "owner_asserted_with_quote",
                },
            )
            self.db.emit(s, "owner", "world.claim_created", {"id": r.id})
            result = view(r)
            self.remember_result(s, key, body, result)
            return result

    def world(self):
        with self.db.sessions() as s:
            claims = []
            for r in self.rows(s, "world_claim"):
                if r.status != "active":
                    continue
                d = view(r)
                source = self.get(s, d["source_ids"][0])
                d["source_eligible"] = self.source_eligible(source)
                d["source_quality"] = json.loads(source.payload).get(
                    "quality", {"rating": "unreviewed"}
                )
                claims.append(d)
            for c in claims:
                c["conflicts_with"] = [
                    x["id"]
                    for x in claims
                    if x["id"] != c["id"]
                    and x["subject"] == c["subject"]
                    and x["predicate"] == c["predicate"]
                    and x["value"] != c["value"]
                    and x["source_eligible"]
                ] if c["source_eligible"] else []
            return claims

    def grade(self, id, revision, score, feedback):
        if not feedback.strip():
            fail(422, "feedback_required")
        with self.db.tx() as s:
            r = self.get(s, id, "practice")
            d = json.loads(r.payload)
            if r.status != "active" or r.revision != revision:
                fail(409, "revision_conflict")
            for sid in d["source_ids"]:
                if not self.source_eligible(self.get(s, sid)):
                    fail(409, "source_not_eligible")
            d.update(
                evaluation="passed" if score >= 3 else "needs_practice",
                score=score,
                max_score=5,
                feedback=feedback,
                review_method="owner_rubric",
                reviewed_at=now(),
            )
            r.payload = json.dumps(d)
            r.revision += 1
            self._reconcile_course(s, d["course_id"])
            self.db.emit(
                s, "owner", "learning.practice_graded", {"id": id, "score": score}
            )
            return view(r)
