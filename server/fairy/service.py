from __future__ import annotations
import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from sqlalchemy import select, text as sql_text
from fastapi import HTTPException
from .store import Record, Request, view, now, uid
from .cognition import relevance, rrf, tokens
from .card_schedule import aware_time, next_yearly


_CONTACT_REPLY = re.compile(
    r"(?:嗯+|哦+|好(?:的|啊|呀|啦|吧|了)?|行|可以|想听|说说(?:看)?|讲讲|然后呢|后来呢|"
    r"继续(?:说|聊)?|怎么了|怎么回事|什么事|为什么|还不错|挺好(?:的)?|还行|没问题|"
    r"我?(?:还没(?:有|想好|开始)?|练完了|做完了|搞定了|完成了|试过了))"
)
_SHARE_REPLY = re.compile(
    r"(?:[好很挺真太]?(?:厉害|棒|不错|有意思|好玩|好听|好看)(?:呀|啊|了|吗)?|"
    r"怎么(?:玩|做到|学|选)的|再试试|再来一次|再来一局|前者|后者)"
)


def _answers_contact(words, item):
    from . import initiative

    if _CONTACT_REPLY.fullmatch(words) or initiative.CALL_SHORT_ANSWER.fullmatch(words):
        return True
    if item["trigger"] == "open_loop":
        step = re.match(r"(?:我(?:最)?想)?(先[查学读看练试]).+", words)
        if step and step[1] in item["message"]:
            return True
    if item["trigger"] == "life_share":
        if _SHARE_REPLY.fullmatch(words):
            return True
        if "喜欢" in item["message"] and re.fullmatch(r"我?(?:最近|比较|更)?(?:喜欢|爱听|爱看)[^，。！？]{1,30}", words):
            return True
    return len(tokens(words) & tokens(item["message"])) >= 2


def fail(status, detail):
    raise HTTPException(status, detail)


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _uses_language_profile(route):
    return route.get("provider") == "language" or route.get("language_hint") is True


class Service:
    def __init__(self, store):
        self.db = store

    def rows(self, s, kind, scope="owner"):
        return s.scalars(
            select(Record)
            .where(Record.scope == scope, Record.kind == kind)
            .order_by(Record.created_at, Record.id)
        ).all()

    def get(self, s, id, kind=None):
        r = s.get(Record, id)
        if not r or r.scope != "owner" or (kind and r.kind != kind):
            fail(404, "record_not_found")
        return r

    def active_topic(self, s, sid):
        row = s.get(Record, sid)
        if sid == "legacy" and row is None:
            return
        if not row or row.kind != "chat_session" or row.scope != "owner":
            fail(404, "record_not_found")
        if row.status != "active":
            fail(410, "session_deleted")

    def default_topic(self, s):
        legacy = s.get(Record, "legacy")
        if not legacy or legacy.status != "deleted":
            return None
        # Older clients cannot select a new topic. Allocate one lazily after deletion
        # and keep all subsequent unscoped messages together.
        data = json.loads(legacy.payload)
        sid = data.get("default_session_id")
        topic = s.get(Record, sid) if sid else None
        if not topic or topic.status != "active":
            topic = self.db.add(s, "owner", "chat_session", {"title": "历史对话"})
            data["default_session_id"] = topic.id
            legacy.payload = json.dumps(data, ensure_ascii=False)
            legacy.revision += 1
        return topic.id

    def replay(self, s, key, body, compatible_body=None):
        r = s.scalar(
            select(Request).where(Request.scope == "owner", Request.key == key)
        )
        if r:
            if r.digest != digest(body) and (compatible_body is None or r.digest != digest(compatible_body)):
                fail(409, "idempotency_key_reused_with_different_body")
            return self.resolve_cached(s, json.loads(r.result))

    def resolve_cached(self, s, result):
        if isinstance(result, list):
            return [self.resolve_cached(s, x) for x in result]
        if isinstance(result, dict):
            if result.get("id"):
                record = s.get(Record, result["id"])
                if record and record.status in ("deleted", "invalidated"):
                    return {
                        "id": record.id,
                        "status": record.status,
                        "revision": record.revision,
                    }
                if record and record.kind in (
                    "card",
                    "approval",
                    "memory",
                    "memory_proposal",
                    "link_import",
                    "source_refresh",
                ):
                    return view(record)
                if record and record.kind in (
                    "quiz",
                    "world_claim",
                    "assessment_attempt",
                ):
                    current = view(record)
                    data = json.loads(record.payload)
                    refs = [
                        s.get(Record, source_id)
                        for source_id in data.get("source_ids", [])
                    ]
                    current["source_eligible"] = all(
                        self.source_eligible(ref) for ref in refs
                    )
                    return current
            return {k: self.resolve_cached(s, v) for k, v in result.items()}
        return result

    def remember_result(self, s, key, body, result):
        s.add(
            Request(
                id=uid(),
                scope="owner",
                key=key,
                digest=digest(body),
                result=json.dumps(result),
            )
        )

    def list(self, kind):
        with self.db.sessions() as s:
            return [
                view(r)
                for r in self.rows(s, kind)
                if r.status not in ("deleted", "invalidated")
            ]

    def create(self, kind, payload, key):
        with self.db.tx() as s:
            body = {"kind": kind, **payload}
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            r = self.db.add(s, "owner", kind, payload)
            self.db.emit(s, "owner", kind + ".created", {"id": r.id})
            result = view(r)
            self.remember_result(s, key, body, result)
            return result

    def source_eligible(self, r):
        if not r or r.status not in ("active", "completed"):
            return False
        data = json.loads(r.payload)
        quality = data.get("quality", {})
        # A changed web page needs its own review. The owner's initial import
        # remains usable, but approval cannot transfer to an unseen revision.
        if (r.kind == "material" and data.get("source_type") == "web_link" and data.get("previous_source_id")
                and quality.get("rating") not in ("primary", "corroborated")):
            return False
        if quality.get("rating") in ("disputed", "rejected"):
            return False
        expiry = quality.get("expires_at")
        if not expiry:
            return True
        try:
            return datetime.fromisoformat(expiry) > datetime.now(timezone.utc)
        except (TypeError, ValueError):
            # Malformed retention metadata must fail closed instead of breaking every read path.
            return False

    def turn_source_visible(self, session, record):
        if record.kind == "history_claim":
            from .history_claims import current_history_claim

            origin_id = json.loads(record.payload).get("turn_id")
            return bool(origin_id and current_history_claim(session, session.get(Record, origin_id), record.id))
        if record.kind != "turn":
            return True
        data = json.loads(record.payload)
        if data.get("hidden_roles") or data.get("retried_by"):
            return False
        sid = data.get("session_id") or "legacy"
        topic = session.get(Record, sid)
        return (topic is None and sid == "legacy") or (
            topic is not None and topic.scope == "owner" and topic.kind == "chat_session" and topic.status == "active"
        )

    def snapshot_source_valid(self, record, revision, session=None):
        if not record or record.revision != revision:
            return False
        if record.kind == "turn" and record.status in ("failed", "interrupted"):
            # A model failure does not retract the owner's successfully uploaded file.
            data = json.loads(record.payload)
            return bool(record.scope == "owner" and data.get("media_type") in ("file", "image", "video")
                        and data.get("media_ref") and "user" not in data.get("hidden_roles", [])
                        and not data.get("retried_by"))
        if session is not None and record.kind == "turn" and record.status == "completed":
            data = json.loads(record.payload)
            if (data.get("model_route") or {}).get("provider") == "initiative":
                return self._live_contact(session, record, data) is not None
        return self.source_eligible(record) and (session is None or self.turn_source_visible(session, record))

    def _live_contact(self, s, row, data):
        """Only a published, assistant-only message can bypass the normal hidden-role exclusion."""
        from . import initiative

        route = data.get("model_route") or {}
        if (route.get("provider") != "initiative" or data.get("hidden_roles") != ["user"]
                or data.get("text") != "" or data.get("retried_by") or initiative._private(data)
                or not self.source_eligible(row)):
            return None
        sent = initiative._instant(row.created_at)
        if not sent or not timedelta(0) <= initiative._clock() - sent <= timedelta(days=7):
            return None
        prefs = initiative._prefs(s)
        if not prefs["enabled"] or (route.get("trigger") == "open_loop" and not prefs["reflection_enabled"]):
            return None
        refs = data.get("source_ids") or []
        if (row.id in initiative._suppressed(s) or route.get("source_turn_id") not in refs
                or route.get("source_id") not in refs or not data.get("session_id") or not data.get("reply")):
            return None
        sources = s.scalars(select(Record).where(Record.id.in_(refs))).all()
        if len(sources) != len(set(refs)) or any(initiative._private(json.loads(ref.payload)) for ref in sources):
            return None
        item = initiative._visible_contact(s, row)
        if not item:
            return None
        original = json.loads(s.get(Record, item["source_turn_id"]).payload)
        if (original.get("session_id") or "legacy") != item["session_id"]:
            return None
        return item, sources

    def attach_initiative_reply(self, turn, context, snapshot):
        """Add one local reply cue. A later or hidden turn must not revive an older invitation."""
        from . import initiative

        if (not context.pop("_latest_contact", False) or turn.get("owner_chat") is not True or turn.get("call_only")
                or turn.get("routing") not in ("auto", "local_only")
                or context.get("query_subject") or context.get("source_check") or context.get("attachment")):
            return False
        words = (turn.get("text") or "").strip().rstrip("。！？!?")
        if not words or len(words) > 200 or initiative.LOCAL_PRIVATE.search(words) or initiative.SENSITIVE.search(words):
            return False
        with self.db.sessions() as s:
            s.execute(sql_text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            previous = s.scalar(select(Record).where(
                Record.scope == "owner", Record.kind == "turn", Record.id != turn["id"],
                sql_text("payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'reminder_due'"),
                sql_text("coalesce(payload::jsonb->>'session_id', 'legacy') = :topic")
                .bindparams(topic=turn.get("session_id") or "legacy"),
            ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
            if not previous or previous.status != "completed":
                return False
            payload = json.loads(previous.payload)
            if (payload.get("model_route") or {}).get("weather_receipt"):
                return False  # A saved subscription city is not an open-ended model cue.
            live = self._live_contact(s, previous, payload)
            if not live:
                return False
            item, sources = live
            if not _answers_contact(words, item):
                return False
            refs = [previous, *sources]
            if any(snapshot.get(ref.id, ref.revision) != ref.revision for ref in refs):
                return False
            snapshot.update({ref.id: ref.revision for ref in refs})
            context["entries"].append({"kind": "initiative_message", "assistant": item["message"]})
            return True

    def _memory_candidates(self, s, query):
        items = []
        for r in self.rows(s, "memory"):
            if r.status != "active":
                continue
            data = json.loads(r.payload)
            refs = [s.get(Record, id) for id in data["source_ids"]]
            if not refs or any(
                not x or x.scope != "owner" or not self.source_eligible(x)
                for x in refs
            ):
                continue
            items.append((r, relevance(query, data["text"])))
        return items

    def recall_candidates(self, query, limit=200, *, lookup=False):
        """Eligible active memories with lexical scores, newest capped, for semantic rerank."""
        with self.db.sessions() as s:
            items = self._memory_candidates(s, query)
        recent = items[-limit:]
        if lookup and len(items) > limit:
            # Reserve half the embedding budget for old, cue-matched originals.
            matches = sorted((pair for pair in items if pair[1] >= .25),
                             key=lambda pair: (-pair[1], pair[0].id))[:limit//2]
            chosen = {row.id for row, _ in matches}
            recent = matches + [pair for pair in reversed(recent) if pair[0].id not in chosen]
        return [dict(view(r), lexical_relevance=score) for r, score in recent[:limit]]

    def recall(self, query, principal="confirmed"):
        if principal != "confirmed":
            return {"results": [], "reason": "private_recall_denied", "degraded": False}
        with self.db.sessions() as s:
            items = [
                (r, score)
                for r, score in self._memory_candidates(s, query)
                if score >= 0.25
            ]
            items.sort(key=lambda x: (-x[1], x[0].id))
            ranked = rrf([r.id for r, _ in items[:60]])
            byid = {r.id: (r, score) for r, score in items}
            return {
                "results": [
                    dict(view(byid[id][0]), relevance=byid[id][1]) for id in ranked[:12]
                ],
                "reason": "matched" if ranked else "no_match_not_proof_of_absence",
                "degraded": True,
                "retrieval_mode": "local_character_vector_hybrid",
            }

    def model_context(self, query, recalled=None, session_id=None, attachment_source=None, *, include_calls=False):
        """Whole entries, bounded by characters; snapshot fences writes after source changes."""
        if recalled is None:
            recalled = self.recall(query)["results"]
        with self.db.sessions() as s:
            entries, snapshot, used, omitted = [], {}, 0, 0
            memories, dialogue = [], []
            for memory in recalled:
                current = self.get(s, memory["id"])
                if current.revision != memory["revision"] or current.scope != "owner":
                    continue
                memories.append(
                    (
                        current,
                        {
                            "kind": "quoted_memory",
                            **{
                                k: memory[k]
                                for k in ("recall_mode", "as_of")
                                if k in memory
                            },
                            "id": memory["id"],
                            "text": memory["text"],
                            "source_ids": memory["source_ids"],
                        },
                    )
                )
            checking = {item["id"] for item in recalled if item.get("recall_mode") == "source_lookup"}
            recent = s.scalars(select(Record).where(
                Record.scope == "owner", Record.kind == "turn", Record.status == "completed",
                sql_text("payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'reminder_due'"),
                sql_text("coalesce(payload::jsonb->>'session_id', 'legacy') = :topic")
                .bindparams(topic=session_id or "legacy"),
            ).order_by(Record.created_at.desc(), Record.id.desc()).limit(6)).all()
            latest_contact = False
            for turn in recent:
                d = json.loads(turn.payload)
                if d.get("call_only") and not include_calls:
                    continue
                route = d.get("model_route") or {}
                if _uses_language_profile(route):
                    # The owner may already have changed or forgotten this term.
                    continue
                if route.get("provider") == "initiative":
                    if turn is recent[0]:
                        latest_contact = True  # A hint only. Revalidate before reading the message.
                    continue
                if (d.get("reminder") or route.get("provider") in (
                        "iphone_location", "local_facts", "home", "douyin", "cards", "reminders", "card_layout", "card_style",
                        "capabilities") or route.get("contact_status") or route.get("action_check")
                        or route.get("location_result") or route.get("v18_task")):
                    continue  # Private receipts and quotations never enter future model prompts.
                origin = route.get("attachment_source_turn_id")
                if not origin and d.get("media_type") in ("image", "file", "video"):
                    origin = turn.id
                if origin and origin != attachment_source:
                    continue
                # A previous answer derived from this memory cannot corroborate its original.
                if checking.intersection(d.get("source_ids", [])):
                    continue
                if d.get("hidden_roles") or d.get("practice"):
                    continue
                if not session_id and datetime.fromisoformat(turn.created_at) < datetime.now(timezone.utc) - timedelta(days=7):
                    continue
                dialogue.append(
                    (
                        turn,
                        {
                            "kind": "recent_dialogue",
                            "turn_id": turn.id,
                            "created_at": turn.created_at,
                            "source_ids": d.get("source_ids", []),
                            "user": d["text"],
                            "assistant": d.get("reply", ""),
                        },
                    )
                )
            verified = [pair for pair in memories if pair[1].get("recall_mode") == "source_lookup"]
            background = [pair for pair in memories if pair[1].get("recall_mode") != "source_lookup"]
            kept_dialogue = []
            dialogue_cutoff = False
            for row, entry in verified + dialogue + background:
                data = json.loads(row.payload)
                ids = [row.id] + data.get("source_ids", [])
                refs = [s.get(Record, id) for id in ids]
                if any(not self.source_eligible(x) or x.scope != "owner" or not self.turn_source_visible(s, x) for x in refs):
                    continue
                if any(ref.kind == "world_claim" for ref in refs):
                    # Reload the live claims, never yesterday's answer as supporting evidence.
                    continue
                if not include_calls and any(
                    ref.kind == "turn" and json.loads(ref.payload).get("call_only") for ref in refs[1:]
                ):
                    continue
                if entry.get("recall_mode") == "source_lookup" and not any(
                    ref.kind in ("evidence", "material") and entry["text"]
                    and entry["text"] in json.loads(ref.payload).get("text", "") for ref in refs[1:]
                ):
                    continue
                # Dialogue provenance stays server-side for deletion checks. Its growing
                # list of source IDs does not consume the model's conversation budget.
                is_dialogue = entry["kind"] == "recent_dialogue"
                size = (len(entry["user"]) + len(entry["assistant"]) if is_dialogue
                        else len(json.dumps(entry, ensure_ascii=False)))
                if used + size > 12000 or (is_dialogue and dialogue_cutoff):
                    # Older turns can contradict a newer correction we could not fit.
                    if is_dialogue:
                        dialogue_cutoff = True
                    omitted += 1
                    continue
                used += size
                if is_dialogue:
                    kept_dialogue.append(entry)
                else:
                    entries.append(entry)
                snapshot.update({x.id: x.revision for x in refs})
            return {
                "entries": entries + kept_dialogue[::-1],
                "omitted": omitted,
                "budget_unit": "characters",
                **({"_latest_contact": True} if latest_contact else {}),
            }, snapshot

    def invalidate(self, id, revision):
        with self.db.tx() as s:
            return self._invalidate(s, id, revision)

    @staticmethod
    def _withdraw_imports(s, record):
        if record.kind == "material":
            from .home_courses import revoke_material

            revoke_material(s, record.id)
        elif record.kind == "turn":
            from .home_clips import revoke_turn

            revoke_turn(s, record.id)

    def _invalidate(self, s, id, revision):
        r = self.get(s, id)
        if r.revision != revision:
            fail(409, "revision_conflict")
        self._withdraw_imports(s, r)
        r.status = "deleted"
        r.revision += 1
        # Explicit erasure of content; downstream proposals cannot read a retained hidden copy.
        r.payload = json.dumps({"deleted_at": now()})
        invalid = {id}
        while True:
            added = set()
            for child in s.scalars(select(Record).where(Record.scope == "owner")).all():
                data = json.loads(child.payload)
                if child.status not in ("deleted", "invalidated") and (
                    set(data.get("source_ids", [])) & invalid
                ):
                    self._withdraw_imports(s, child)
                    child.status = "invalidated"
                    child.revision += 1
                    child.payload = json.dumps({"invalidated_by": id})
                    added.add(child.id)
            if not added:
                break
            invalid |= added
        for cached in s.scalars(select(Request).where(Request.scope == "owner")).all():
            cached.result = json.dumps(
                self.resolve_cached(s, json.loads(cached.result))
            )
        self.db.emit(s, "owner", "sources.invalidated", {"ids": sorted(invalid)})
        return {
            "deleted": id,
            "affected": sorted(invalid),
            "provider_and_backup_erasure": False,
        }

    def start_turn(self, text, key, routing="auto", session_id=None, media_type="text",
                   media_ref=None, asr_text=None, retry_of=None, device_location=None, owner_chat=None,
                   perception_channel=None, call_only=False, streamed=False, private_language=False,
                   reminder_scope=None):
        with self.db.tx() as s:
            metadata = {"call_only": True} if call_only else {}
            if call_only and owner_chat and reminder_scope:
                metadata["reminder_scope"] = reminder_scope
            if session_id:
                self.active_topic(s, session_id)
                metadata["session_id"] = session_id
            if media_type != "text":
                metadata.update(media_type=media_type, media_ref=media_ref)
            if asr_text is not None:
                metadata["asr_text"] = asr_text
            body = {"text": text, "routing": routing, **metadata}
            if device_location is not None:
                body["device_location"] = device_location  # Included in the request digest only.
            if retry_of is not None:
                body["retry_of"] = retry_of
            # Previous iPhone versions omitted session_id when retrying legacy turns.
            compatible = {k: v for k, v in body.items() if k != "session_id"} if session_id == "legacy" else None
            cached = self.replay(s, key, body, compatible_body=compatible)
            if cached is not None:
                if cached.get("kind") == "turn":
                    if owner_chat is False and cached.get("owner_chat") is not False:
                        fail(403, "master_token_required")
                    self.active_topic(s, cached.get("session_id") or "legacy")
                return dict(cached, _replayed=True)
            if private_language:
                # Keep the original request only in the idempotency digest.
                text = "管理语言习惯"
                metadata.pop("asr_text", None)
            if not session_id:
                session_id = self.default_topic(s)
                if session_id:
                    metadata["session_id"] = session_id
            if s.scalar(select(Record.id).where(Record.scope == "owner", Record.kind == "turn",
                                                Record.status == "pending").limit(1)):
                fail(409, "scope_has_pending_turn")
            original = None
            if retry_of is not None:
                original = self.get(s, retry_of, "turn")
                prior = json.loads(original.payload)
                allowed = (
                    original.status in ("failed", "interrupted")
                    and routing == prior.get("routing") == "local_only"
                    and session_id and session_id == prior.get("session_id")
                    and text == prior.get("text") and media_type == prior.get("media_type", "text")
                    and media_ref == prior.get("media_ref") and asr_text == prior.get("asr_text")
                    and not prior.get("retried_by") and "user" not in prior.get("hidden_roles", [])
                )
                if not allowed:
                    fail(409, "turn_retry_conflict")
                ev = self.get(s, prior["evidence_id"], "evidence")
                if not self.source_eligible(ev):
                    fail(409, "source_invalidated")
                metadata["retry_of"] = retry_of
                metadata["favorite_roles"] = prior.get("favorite_roles", [])
            else:
                ev = self.db.add(
                    s, "owner", "evidence",
                    {"text": text, "speaker": "owner", "source_type": "user_statement"},
                )
            if owner_chat is not None:
                metadata["owner_chat"] = owner_chat
            if owner_chat:
                from .turn_cognition import initial_decision
                from . import desktop_chat, desktop_control

                metadata["cognition"] = initial_decision(ev.id, perception_channel or media_type, text)
                if media_type == "audio" and media_ref and not call_only:
                    from .file_plan import audio_receipt
                    proof = prior.get("audio_upload") if original else audio_receipt(s, media_ref)
                    if proof:
                        metadata["audio_upload"] = proof
                if (perception_channel is None and not call_only
                        and (media_type == "audio" or media_type == "text" and not media_ref)
                        and desktop_chat.parse(text)):
                    metadata["desktop_command_revision"] = desktop_control.state(s)[1]
                # Keep the replay digest independent of the delivery transport.
                if key and not call_only:
                    metadata["client_request_hash"] = hashlib.sha256(key.encode("utf-8")).hexdigest()
                    if streamed:
                        metadata["streamed"] = True
            r = self.db.add(
                s,
                "owner",
                "turn",
                {
                    "text": text,
                    "evidence_id": ev.id,
                    "source_ids": [ev.id],
                    "generation": 1,
                    "routing": routing,
                    **metadata,
                },
                "pending",
            )
            if original is not None:
                prior.update(retried_by=r.id, hidden_roles=["user", "assistant"])
                original.payload = json.dumps(prior, ensure_ascii=False)
                original.revision += 1
                self.db.emit(s, "owner", "turn.retried", {"turn_id": r.id, "previous_turn_id": original.id})
            self.db.emit(
                s, "owner", "input.received", {"turn_id": r.id, "evidence_id": ev.id}
            )
            result = view(r)
            self.remember_result(s, key, body, result)
            return result

    def finish_turn(
        self,
        id,
        text=None,
        error=None,
        snapshot=None,
        metadata=None,
        proposals=None,
        focus=None,
        practice=None,
        reminder=None,
        reminder_draft_id=None,
        cognition=None,
        study_topic=None,
        approval_request=None,
        card_feedback=None,
        todo_batch=None,
        growth_issue=None,
        growth_alias=None,
        failed_rule=None,
        briefing=False,
        check_goals=False,
        method_trial=None,
        brief_read=None,
        card_style=None,
        desktop_command=False,
        agent_work=None,
        agent_change=None,
        presentation=None,
        capabilities=None,
    ):
        from . import dynamic_cards, growth, growth_chat
        from .expression import Gap

        with self.db.tx() as s:
            r = self.get(s, id, "turn")
            if r.status != "pending":
                return view(r)
            data = json.loads(r.payload)
            if card_feedback:
                from .card_feedback import respond

                text = respond(self, s, r, data, card_feedback)
                if text is None:
                    return None
                metadata = {"provider": "cards", "cloud_used": False}
                focus = "回应到期卡片"
            if practice:
                from .practice import decide

                decision, text, snapshot = decide(s, practice, self)
                snapshot[data["evidence_id"]] = self.get(s, data["evidence_id"], "evidence").revision
                focus = decision["focus"]
            claims = set()
            for source_id, revision in (snapshot or {}).items():
                source = s.get(Record, source_id)
                if not self.snapshot_source_valid(source, revision, s):
                    error = "context_snapshot_invalidated"
                    text = None
                elif source.kind == "world_claim":
                    claims.add(source_id)
            if claims and not error:
                from . import world

                if review := world.recheck(s, self, claims, snapshot, data["text"]):
                    metadata = {**(metadata or {}), "world_review": review}
                    if (reminder or approval_request or todo_batch or briefing or desktop_command or
                            reminder_draft_id or study_topic or card_style or growth_alias or check_goals):
                        error, text = "context_snapshot_invalidated", None
                    else:
                        proposals, presentation = [], None
                        text = Gap("unverified", "这项结论", reason={
                            "expired": "此前的记录已不适用于现在",
                            "disputed": "相关记录存在分歧",
                            "changed": "出现了新的观察结果",
                            "ambiguous": "还需确认具体指的是哪一个对象",
                        }[review])
            search = None
            if (metadata or {}).get("provider") == "home":
                from .home_chat import SearchSources

                search = snapshot if isinstance(snapshot, SearchSources) else None
                if search is not None and search.is_plan and not search.plan_id:
                    metadata["research_plan"] = True
                if search is not None and not search.authorized(s):
                    error = "context_snapshot_invalidated"
                    text = None
            data["source_ids"] = list(
                dict.fromkeys(data.get("source_ids", []) + list(snapshot or {}))
            )
            if (metadata or {}).get("attachment_source_turn_id") == id and "user" in data.get("hidden_roles", []):
                error = "context_snapshot_invalidated"
                text = None
            if method_trial is not None:
                from . import embodiment

                if (r.revision != method_trial.revision or not self.turn_source_visible(s, r)
                        or not data.get("owner_chat") or embodiment.require_active(s) != method_trial.epoch):
                    error, text = "context_snapshot_invalidated", None
            if (approval_request or reminder or todo_batch) and data.get("hidden_roles"):
                error = "context_snapshot_invalidated"
                text = None
            if reminder_draft_id and not error:
                from .chat_reminders import consume_draft
                if not consume_draft(s, reminder_draft_id):
                    text = "这条待确认提醒已失效。请重新告诉我提醒内容和时间。"
                    reminder = None
                    todo_batch = None
                elif reminder or todo_batch:
                    data["source_ids"].append(reminder_draft_id)
            if reminder and reminder.get("edit") and not error:
                from .chat_reminders import apply_edit
                reminder, text = apply_edit(self, s, reminder, text)
            eligible = (data.get("owner_chat") and not data.get("call_only") and not data.get("hidden_roles")
                        and data.get("media_type", "text") in ("text", "audio"))
            rule = None
            if (agent_work or agent_change) and not error:
                from .workbench import create_batch, receipt, revise
                if not eligible or data.get("media_ref") or not self.turn_source_visible(s, r):
                    fail(403, "owner_chat_required")
                if agent_change:
                    text, metadata = revise(self, s, agent_change)
                else:
                    rows = create_batch(self, s, agent_work, source=[r.id, r.revision + 1], basis=snapshot)
                    metadata = receipt(rows)
                    text = (f"已安排 {agent_work.when:%m月%d日 %H:%M} 核实" +
                            "、".join(item["goal"] for item in rows) + ("。核实成功后发回本对话。" if agent_work.deliver else "。可在任务中心查看进度和结果。"))
            if desktop_command and not error:
                from . import desktop_chat

                if (not eligible or "desktop_command_revision" not in data
                        or data.get("media_ref") and data.get("media_type") != "audio"):
                    fail(403, "owner_chat_required")
                text, metadata = desktop_chat.handle(self.db, s, r, data)
                data.pop("desktop_command_revision", None)
            if card_style and not error:
                if not eligible or data.get("media_type", "text") != "text" or data.get("media_ref"):
                    fail(403, "owner_chat_required")
                text = dynamic_cards.adjust_recent(self.db, s, data, card_style)
                metadata = {"provider": "card_style", "cloud_used": False}
            if check_goals and not error:
                from . import continuity

                if not data.get("owner_chat") or data.get("hidden_roles"):
                    fail(403, "owner_chat_required")
                text, metadata = continuity.check(self, s, r, data)
            if (briefing or brief_read) and not error:
                from . import briefings

                if not eligible or data.get("media_type", "text") != "text" or data.get("media_ref"):
                    fail(403, "owner_chat_required")
                words = data["text"].strip().rstrip("。！!")
                if brief_read is not None:
                    from .brief_intent import TOPICS
                    if brief_read not in TOPICS or brief_read not in words:
                        fail(422, "invalid_briefing_topic")
                    words = brief_read + "简报"
                prompt = text if brief_read and metadata.get("brief_draft") else None
                text = briefings.handle(self.db, s, r, words, metadata, references=data["source_ids"])
                if prompt:
                    # Keep the confirmation visible in the same card as today's headlines.
                    heading, separator, articles = text.partition("\n\n")
                    text = heading + "\n" + prompt + separator + articles
                if metadata.get("brief_unparsed"):
                    growth_issue = "unparsed_briefing"
            if growth_alias and not error:
                if not eligible:
                    fail(403, "owner_chat_required")
                text, reminder, rule = growth_chat.authorize(self.db, s, growth_alias, text, reminder)
            if isinstance(text, Gap):
                metadata = {**(metadata or {}), "gap": text.record()}
                text = text.say(spoken=bool(data.get("call_only") or data.get("media_type") == "audio"))
            if (data.get("call_only") and data.get("owner_chat") and not error
                    and (metadata or {}).get("provider") in ("ollama", "cloud")):
                text, _ = growth_chat.guard(data["text"], text, metadata=metadata, capabilities=capabilities)
                if metadata.get("action_check"):
                    proposals = []
            if eligible:
                if failed_rule:
                    growth.rollback_failed(self.db, s, *failed_rule)
                if error == "model_failed":
                    growth_issue = "model_failed"
                elif not error and not (reminder or todo_batch) and (metadata or {}).get("provider") in ("ollama", "cloud"):
                    text, growth_issue = growth_chat.guard(data["text"], text, metadata=metadata,
                                                          capabilities=capabilities)
                    if growth_issue:
                        proposals = []
                if growth_issue and (not error or error == "model_failed"):
                    growth.record(self.db, s, growth_issue)
            r.status = "failed" if error else "completed"
            if not error and data.get("owner_chat") and study_topic is not None:
                from .initiative import queue_requested_study

                text = queue_requested_study(self.db, s, r, data, study_topic)
            data.update(reply=text, error=error, finished_at=now())
            if metadata:
                if "_file_proof" in metadata:
                    from .file_plan import voice_receipt
                    voice_receipt(self.db, s, r, metadata)
                if metadata.get("decision") and not error:
                    from . import embodiment
                    metadata = {**metadata, "decision_epoch": embodiment.require_active(s)}
                data["model_route"] = metadata
                if _uses_language_profile(metadata):
                    # Prevent idle reflection and proactive contact from
                    # reintroducing a corrected word as an independent fact.
                    data["private"] = True
            if not error:
                if approval_request:
                    if not data.get("owner_chat") or data.get("call_only") or reminder:
                        fail(403, "owner_chat_required")
                    proposal = self._add_note_request(s, {"title": approval_request["title"],
                                                         "text": approval_request["text"], "action": "save_note"})
                    reminder = {"state": "proposed", "subtype": "approval",
                                "approval_id": proposal.id, "title": approval_request["title"]}
                if todo_batch:
                    from .todo_groups import create

                    if not data.get("owner_chat") or data.get("call_only") or reminder:
                        fail(403, "owner_chat_required")
                    reminder = create(self, s, todo_batch)
                if reminder:
                    data["reminder"] = dict(reminder)
                    if reminder["state"] == "created" and not todo_batch:
                        payload = self.card_payload(
                            reminder["title"][:160], reminder.get("body") or reminder["title"],
                            reminder.get("subtype", "reminder"), reminder["remind_at"],
                            repeat_yearly=reminder.get("repeat_yearly", False), zone_name=reminder.get("timezone"),
                        )
                        if reminder.get("wake_up"):
                            payload["wake_up"] = True
                        card = self._add_card(s, payload)
                        data["reminder"]["card_id"] = card.id
                        data["reminder"]["card_revision"] = card.revision
                    if reminder["state"] == "created":
                        expected = todo_batch or [(reminder["title"], reminder["remind_at"])]
                        growth_chat.verify_cards(s, data["reminder"], expected, rule)
                if data.get("owner_chat") and data.get("cognition"):
                    from .turn_cognition import finish_decision

                    data["cognition"] = cognition or data["cognition"]
                    focus = finish_decision(data["cognition"], focus, metadata, reminder, snapshot)
                if focus:
                    data["focus"] = focus
                if practice:
                    data["practice"] = decision
                data["memory_proposal_ids"] = self._commit_memory_proposals(
                    s, r, proposals or []
                )
                grounded = self.ground_memory_reply(
                    text, data["memory_proposal_ids"], data.get("text", "")
                )
                if (grounded != text and (metadata or {}).get("provider") == "card_layout"
                        and text == dynamic_cards.literal(data["text"])):
                    # Attribute pasted status claims to the owner rather than producing a false receipt.
                    grounded = "你提供的原文\n\n" + text
                text = grounded
                data["reply"] = text
                if eligible and not (reminder or todo_batch or practice or study_topic or growth_issue):
                    dynamic_cards.attach(s, data, presentation)
                trace = (data.get("model_route") or {}).get("decision")
                if trace and trace["kind"] == "format" and not data.get("dynamic_card"):
                    trace["state"] = "partial"
                data["memory_receipt"] = {
                    "status": (
                        "pending_review"
                        if data["memory_proposal_ids"]
                        else "not_written"
                    ),
                    "long_term_memory_written": False,
                }
                self.db.emit(
                    s,
                    "owner",
                    "memory.receipt",
                    {"turn_id": id, **data["memory_receipt"]},
                )
            r.payload = json.dumps(data)
            r.revision += 1
            if not error:
                if search is not None and data.get("owner_chat"):
                    search.observe(self, s, r.id)
                if data.get("owner_chat") and study_topic is None:
                    from .initiative import observe_completed_turn

                    from . import continuity
                    if method_trial:
                        from .method_memory import record

                        for trial in getattr(method_trial, "batch", ()) or (method_trial,):
                            record(self.db, s, r, trial)
                    continuity.track(self.db, s, r, data)
                    observe_completed_turn(self.db, s, r, data)
                self.db.add(
                    s,
                    "owner",
                    "round",
                    {"turn_id": id, "source_ids": [id], "index": 1, "reply": text},
                )
                # Understanding and durable transcript are independent from long-term facts and actions.
                self.db.emit(s, "owner", "input.processed", {"turn_id": id})
                self.db.emit(
                    s,
                    "owner",
                    "transcript.committed",
                    {"turn_id": id, "long_term_memory_written": False},
                )
            self.db.emit(
                s,
                "owner",
                "turn." + r.status,
                {"turn_id": id, "action_executed": bool(
                    (data.get("reminder") or {}).get("card_id") or data.get("card_response")
                    or todo_batch or (data.get("reminder") or {}).get("state") == "updated")},
            )
            return view(r)

    def _commit_memory_proposals(self, s, turn, candidates):
        return []

    def ground_memory_reply(self, text, proposal_ids, user_text=""):
        return text

    def cancel(self, id):
        with self.db.tx() as s:
            r = self.get(s, id, "turn")
            data = json.loads(r.payload)
            if r.status != "pending":
                # A late cancellation must not recover the contents of a deleted topic.
                self.active_topic(s, data.get("session_id") or "legacy")
            if r.status == "pending":
                r.status = "interrupted"
                data["generation"] += 1
                r.payload = json.dumps(data)
                r.revision += 1
                self.db.emit(
                    s,
                    "owner",
                    "turn.interrupted",
                    {"turn_id": id, "generation": data["generation"]},
                )
            return view(r)

    @staticmethod
    def card_payload(title, text, subtype, remind_at, *, repeat_yearly=False, zone_name=None):
        if subtype not in ("note", "todo", "reminder", "anniversary"):
            fail(422, "custom_card_cannot_authorize_actions")
        if not title.strip() or not text.strip():
            fail(422, "empty_card")
        if subtype in ("anniversary", "reminder") and not remind_at:
            fail(422, "card_time_required")
        if remind_at is not None and not aware_time(remind_at):
            fail(422, "reminder_requires_timezone")
        if repeat_yearly and subtype != "anniversary":
            fail(422, "repeat_only_for_anniversary")
        options = {}
        if subtype == "anniversary":
            from .chat_reminders import local_zone

            zone = local_zone(zone_name)
            if not zone:
                fail(422, "unknown_card_timezone")
            options.update(repeat_yearly=repeat_yearly, timezone=zone.key)
            if repeat_yearly:
                stamp = aware_time(remind_at)
                if not next_yearly(stamp, zone.key, stamp):
                    fail(422, "invalid_yearly_schedule")
                options["annual_anchor"] = remind_at
        return {
            **options,
            "title": title,
            "text": text,
            "type": "custom",
            "subtype": subtype,
            "remind_at": remind_at,
            "choices": [],
            "action_authority": False,
        }

    def _add_card(self, session, payload):
        # A past date on an older to-do is not a new request to notify.
        if payload["subtype"] == "todo" and payload["remind_at"]:
            payload["todo_reminder"] = datetime.fromisoformat(payload["remind_at"]) > datetime.now(timezone.utc)
        card = self.db.add(session, "owner", "card", payload)
        self.db.emit(session, "owner", "card.created", {"id": card.id})
        return card

    def custom_card(self, title, text, subtype, remind_at, key, template_id=None, template_revision=None,
                    *, repeat_yearly=False, zone_name=None):
        payload = self.card_payload(title, text, subtype, remind_at, repeat_yearly=repeat_yearly, zone_name=zone_name)
        if template_id is None and template_revision is not None:
            fail(422, "card_template_id_required")
        with self.db.tx() as s:
            body = {"kind": "card", **payload}
            if template_id is not None:
                body.update(template_id=template_id, template_revision=template_revision)
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            if template_id is not None:
                payload["template"] = self.card_template_snapshot(s, template_id, template_revision, subtype)
            result = view(self._add_card(s, payload))
            self.remember_result(s, key, body, result)
            return result

    def respond_card(self, id, revision, action, minutes, key):
        """Apply exactly one decision to a specific card under the owner writer lock."""
        body = {"kind": "card_response", "id": id, "revision": revision, "action": action, "minutes": minutes}
        with self.db.tx() as s:
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            card = self._apply_response(s, id, revision, action, minutes)
            result = view(card)
            self.remember_result(s, key, body, result)
            return result

    def _apply_response(self, s, id, revision, action, minutes=None, *, scheduled_at=None):
        """Mutate the original card inside the caller's owner transaction."""
        if action == "snooze":
            if scheduled_at is not None:
                if not aware_time(scheduled_at.isoformat()):
                    fail(422, "invalid_snooze_time")
            elif type(minutes) is not int or not 1 <= minutes <= 1440:
                fail(422, "invalid_snooze_minutes")
        elif action not in ("complete", "cancel", "acknowledge") or minutes is not None:
            fail(422, "invalid_card_response")
        card = self.get(s, id, "card")
        if card.status != "active" or card.revision != revision:
            fail(409, "revision_conflict")
        payload = json.loads(card.payload)
        kind = payload.get("subtype")
        if kind in ("note", "anniversary"):
            if action not in ("acknowledge", "cancel"):
                fail(422, "card_not_actionable")
            if action == "acknowledge" and kind == "anniversary" and not payload.get("reminded_at"):
                fail(409, "anniversary_not_delivered")
        elif kind not in ("todo", "reminder") or action == "acknowledge":
            fail(422, "card_not_actionable")
        # The last chat receipt remains valid across button actions. A new
        # chat edit instead moves the receipt to the new assistant bubble.
        payload.setdefault("chat_revision", card.revision)
        payload.pop("snoozed_turn_id", None)
        if action == "snooze":
            payload["remind_at"] = (scheduled_at or datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
            payload.pop("reminded_at", None)
            if delivery_id := payload.pop("due_turn_id", None):
                payload["snoozed_turn_id"] = delivery_id
            if payload["subtype"] == "todo":
                payload["todo_reminder"] = True
        elif action == "acknowledge" and kind == "anniversary" and payload.get("repeat_yearly"):
            if not aware_time(payload.get("next_remind_at")):
                fail(409, "missing_next_anniversary")
            payload["remind_at"] = payload.pop("next_remind_at")
            payload.pop("reminded_at")
            payload["acknowledged_at"] = now()
            if delivery_id := payload.pop("due_turn_id", None):
                payload["acknowledged_turn_id"] = delivery_id
        else:
            payload.pop("next_remind_at", None)
            card.status = "completed" if action in ("complete", "acknowledge") else "cancelled"
            payload[card.status + "_at"] = now()
            # Older mobile and Web clients use the timestamp as the active flag.
            payload["remind_at"] = None
        card.revision += 1
        card.payload = json.dumps(payload, ensure_ascii=False)
        self.db.emit(s, "owner", "card.updated", {"id": card.id, "revision": card.revision, "action": action})
        return card

    def card_template_snapshot(self, s, id, revision, subtype):
        record = self.get(s, id, "card_template")
        data = json.loads(record.payload)
        if record.status != "active" or not data["enabled"]:
            fail(409, "card_template_unavailable")
        if record.revision != revision:
            fail(409, "revision_conflict")
        if data["subtype"] != subtype:
            fail(422, "card_template_type_mismatch")
        return {"template_id": record.id, "revision": record.revision, **data}

    def update_card_template(self, id, revision, payload):
        with self.db.tx() as s:
            record = self.get(s, id, "card_template")
            if record.status != "active":
                fail(404, "card_template_unavailable")
            if record.revision != revision:
                fail(409, "revision_conflict")
            if payload is None:
                record.status = "deleted"
                event = "card_template.deleted"
            else:
                record.payload = json.dumps(payload, ensure_ascii=False)
                event = "card_template.updated"
            record.revision += 1
            self.db.emit(s, "owner", event, {"id": record.id, "revision": record.revision})
            return view(record)

    def material(self, title, text, key, request_body=None):
        with self.db.tx() as s:
            body = request_body or {"title": title, "text": text}
            cached = self.replay(s, key, body)
            if cached is not None:
                return cached
            material, course = self._queue_material(s, title, text)
            result = {"material": view(material), "course": view(course)}
            self.remember_result(s, key, body, result)
            return result

    def _queue_material(self, s, title, text):
        material = self.db.add(
            s,
            "owner",
            "material",
            {"title": title, "text": text, "source_type": "user_upload"},
        )
        course = self.db.add(
            s,
            "owner",
            "course",
            {
                "title": title,
                "source_ids": [material.id],
                "stage": "queued",
                "mastered": False,
                "steps_verified": 0,
                "steps_total": 3,
            },
        )
        self.db.add(
            s,
            "owner",
            "job",
            {
                "type": "study_text",
                "course_id": course.id,
                "source_ids": [material.id],
                "checkpoint": 0,
                "attempts": 0,
                "lease_until": None,
            },
            "queued",
        )
        self.db.emit(s, "owner", "learning.queued", {"course_id": course.id})
        return material, course

    def _latest_practice(self, s, course_id):
        latest = None
        for row in self.rows(s, "practice"):
            if row.status != "active":
                continue
            attempt = json.loads(row.payload)
            if attempt.get("course_id") != course_id or attempt.get("evaluation") == "ungraded":
                continue
            # Preserve the original stable ordering when reviews share a timestamp.
            if latest is None or attempt.get("reviewed_at", "") >= latest.get("reviewed_at", ""):
                latest = attempt
        return latest

    def acquire(self, course_id, key):
        with self.db.tx() as s:
            course = self.get(s, course_id, "course")
            d = json.loads(course.payload)
            if course.status != "active" or not d.get("mastered"):
                fail(409, "course_not_verified")
            if any(not self.source_eligible(self.get(s, x)) for x in d["source_ids"]):
                fail(409, "source_not_eligible")
            if d.get("practice_required") and (self._latest_practice(s, course_id) or {}).get("evaluation") != "passed":
                fail(409, "practice_not_currently_passed")
            body = {"course_id": course_id}
            old = self.replay(s, key, body)
            if old is not None:
                return old
            existing = [
                r
                for r in self.rows(s, "acquired_skill")
                if json.loads(r.payload).get("course_id") == course_id
                and r.status == "active"
            ]
            if existing:
                return view(existing[0])
            r = self.db.add(
                s,
                "owner",
                "acquired_skill",
                {
                    "course_id": course_id,
                    "title": d["title"],
                    "source_ids": d["source_ids"],
                    "summary": d.get("notes", ""),
                    "provenance": "user_learned",
                    "executable": False,
                },
            )
            self.db.emit(s, "owner", "skill.acquired", {"id": r.id})
            result = view(r)
            self.remember_result(s, key, body, result)
            return result

    def assess(self, id, revision, passed, evidence):
        with self.db.tx() as s:
            r = self.get(s, id, "course")
            d = json.loads(r.payload)
            if r.status != "active" or r.revision != revision:
                fail(409, "revision_conflict")
            if d["stage"] not in ("awaiting_assessment", "needs_practice"):
                fail(409, "course_not_ready")
            if not evidence.strip():
                fail(422, "assessment_evidence_required")
            if any(not self.source_eligible(self.get(s, x)) for x in d["source_ids"]):
                fail(409, "source_invalidated")
            if passed and d.get("practice_required"):
                if (self._latest_practice(s, id) or {}).get("evaluation") != "passed":
                    fail(409, "reviewed_practice_required")
                if not any(
                    evidence
                    in json.loads(self.get(s, source_id).payload).get("text", "")
                    for source_id in d["source_ids"]
                ):
                    fail(422, "exact_source_quote_required")
            d.update(
                stage="completed" if passed else "needs_practice",
                mastered=passed,
                assessment={"method": "owner_review", "evidence": evidence},
                steps_verified=3 if passed else 2,
            )
            r.payload = json.dumps(d)
            r.revision += 1
            self.db.emit(s, "owner", "learning.assessed", {"id": id, "passed": passed})
            return view(r)

    def configure(self, revision, data):
        if data.get("autonomous_paid"):
            fail(422, "capability_not_implemented_cannot_enable")
        if data.get("mac_installed_apps") and not data.get("mac_execute"):
            fail(422, "mac_execute_not_enabled")
        if data.get("mac_execute") and not (data.get("mac_allowed_apps") or data.get("mac_installed_apps")):
            fail(422, "mac_execute_requires_allowed_apps")
        if data.get("mac_file_write") and not data.get("mac_allowed_paths"):
            fail(422, "mac_file_write_requires_allowed_paths")
        if not 0 <= data.get("daily_minutes", 45) <= 240:
            fail(422, "invalid_daily_budget")
        with self.db.tx() as s:
            rows = [r for r in self.rows(s, "config") if r.status == "active"]
            if rows:
                r = rows[0]
                if r.revision != revision:
                    fail(409, "revision_conflict")
                r.revision += 1
                r.payload = json.dumps(data)
            else:
                if revision != 0:
                    fail(409, "revision_conflict")
                r = self.db.add(s, "owner", "config", data)
            if not data.get("mac_installed_apps"):
                from .home_consent import disable_routine
                disable_routine(self.db, s)
            self.db.emit(s, "owner", "config.updated", {"revision": r.revision})
            return view(r)

    def propose_note(self, title, text, key, template_id=None, template_revision=None):
        with self.db.tx() as s:
            body = {"title": title, "text": text, "action": "save_note"}
            if template_id is not None:
                body.update(template_id=template_id, template_revision=template_revision)
            elif template_revision is not None:
                fail(422, "card_template_id_required")
            old = self.replay(s, key, body)
            if old is not None:
                return old
            result = view(self._add_note_request(s, body))
            self.remember_result(s, key, body, result)
            return result

    def _add_note_request(self, s, body):
        if not body["title"].strip() or not body["text"].strip():
            fail(422, "empty_approval")
        payload = {
            "title": body["title"], "text": body["text"], "action": "save_note", "digest": digest(body),
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            "decision": None,
        }
        if body.get("template_id") is not None:
            payload["template"] = self.card_template_snapshot(
                s, body["template_id"], body["template_revision"], "approval"
            )
        proposal = self.db.add(s, "owner", "approval", payload)
        self.db.emit(s, "owner", "approval.proposed", {"id": proposal.id})
        return proposal

    def choose_note(self, id, revision, action_digest, choice, key):
        with self.db.tx() as s:
            body = {
                "id": id,
                "revision": revision,
                "digest": action_digest,
                "choice": choice,
            }
            old = self.replay(s, key, body)
            if old is not None:
                return old
            r = self.get(s, id, "approval")
            d = json.loads(r.payload)
            if (
                r.status != "active"
                or r.revision != revision
                or d.get("decision") is not None
            ):
                fail(409, "approval_already_changed")
            if d.get("action") != "save_note" or d["digest"] != action_digest:
                fail(409, "action_digest_mismatch")
            expires = aware_time(d.get("expires_at"))
            if not expires or expires <= datetime.now(timezone.utc):
                fail(409, "approval_expired")
            if choice not in ("allow_once", "reject"):
                fail(422, "unsupported_choice")
            d["decision"] = choice
            if choice == "allow_once":
                # Only this deterministic internal action is implemented. Never dispatch arbitrary model tools.
                artifact = self.db.add(
                    s,
                    "owner",
                    "note",
                    {
                        "title": d["title"],
                        "text": d["text"],
                        "approval_id": id,
                        "source_ids": [id],
                    },
                )
                # Retain the original /notes record while exposing a single archivable card.
                payload = self.card_payload(d["title"], d["text"], "note", None)
                payload["source_ids"] = [artifact.id]
                card = self._add_card(s, payload)
                artifact.payload = json.dumps({**json.loads(artifact.payload), "card_id": card.id}, ensure_ascii=False)
                d["artifact_id"] = artifact.id
                self.db.emit(
                    s,
                    "owner",
                    "action.executed",
                    {
                        "approval_id": id,
                        "artifact_id": artifact.id,
                        "surface": "database_note",
                    },
                )
            r.payload = json.dumps(d)
            r.revision += 1
            self.db.emit(s, "owner", "approval.resolved", {"id": id, "choice": choice})
            result = view(r)
            self.remember_result(s, key, body, result)
            return result
